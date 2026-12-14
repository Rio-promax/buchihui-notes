"""11-26 R1-R4b 核心功能与契约测试（纯函数与直接路由调用，无 TestClient）"""
from __future__ import annotations

import asyncio
import hashlib
import io
import urllib.request
from pathlib import Path
import pytest
from fastapi import BackgroundTasks, HTTPException, Request

from app.meta import APP_VERSION
from app.paths import (
    resolve_product_data_dir,
    resolve_ffmpeg_binary,
)
from app.knowledge import rag
from app.api.main import create_app
from app.adapters.asr import runtime_installer
from app.workflows import analyze
from app.db.store import SQLiteStore
from app.domain.models import ContentKind, SourcePlatform, AnalysisSettings


def test_r1_paths_and_ffmpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "custom-data"))
    monkeypatch.delenv("PRODUCT_PACKAGED", raising=False)
    assert resolve_product_data_dir() == (tmp_path / "custom-data").resolve()

    monkeypatch.delenv("PRODUCT_DATA_DIR", raising=False)
    monkeypatch.setenv("PRODUCT_PACKAGED", "1")
    resolved = resolve_product_data_dir()
    assert "MultisourceKB" in str(resolved)

    ffmpeg_dir = tmp_path / "ffmpeg-bin"
    ffmpeg_dir.mkdir()
    fake_ffmpeg = ffmpeg_dir / ("ffmpeg.exe" if Path("a.exe").suffix or True else "ffmpeg")
    fake_ffmpeg.write_bytes(b"MZ")
    monkeypatch.setenv("PRODUCT_FFMPEG_DIR", str(ffmpeg_dir))
    bin_path = resolve_ffmpeg_binary("ffmpeg")
    assert bin_path is not None
    assert Path(bin_path).resolve() == fake_ffmpeg.resolve()

    assert APP_VERSION == "0.3.0"


def test_r1_timezone_fix(monkeypatch: pytest.MonkeyPatch) -> None:
    class DummyZoneInfo:
        def __init__(self, key: str):
            if key == "Asia/Shanghai":
                raise KeyError("Asia/Shanghai")

    monkeypatch.setattr(rag, "ZoneInfo", DummyZoneInfo)
    bounds = rag._datetime_bounds({"gte": "2026-11-26T00:00:00"})
    assert bounds is not None
    start_dt, end_dt = bounds
    assert start_dt.year == 2025 or start_dt.day == 25


def test_r1_dev_rag_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRODUCT_DEV_MODE", "0")
    app = create_app("sqlite:///:memory:")
    dev_route = None
    for route in app.routes:
        if getattr(route, "path", None) == "/dev/rag":
            dev_route = route.endpoint
            break
    assert dev_route is not None
    with pytest.raises(HTTPException) as exc_info:
        try:
            dev_route()
        except TypeError:
            asyncio.run(dev_route())
    assert exc_info.value.status_code == 404


def test_r4_native_streaming_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path))
    
    app = create_app("sqlite:///:memory:")
    app.state.store.set_setting("summary_api_url", "https://example.test/v1/chat/completions")
    app.state.store.set_setting("summary_api_key", "test-key")
    app.state.store.set_setting("summary_model", "test-model")
    import_endpoint = None
    for route in app.routes:
        if getattr(route, "path", None) == "/api/v1/imports/local-file":
            import_endpoint = route.endpoint
            break
    assert import_endpoint is not None

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/imports/local-file",
        "headers": [],
        "app": app,
    }
    async def dummy_receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    req = Request(scope, receive=dummy_receive)
    async def mock_stream():
        yield b"hello "
        yield b"markdown content"
    req.stream = mock_stream  # type: ignore

    response = asyncio.run(
        import_endpoint(
            req,
            background_tasks=BackgroundTasks(),
            x_file_name="笔记%20test.txt",
            summary_style=None,
            strength="standard",
            extra_instruction=None,
            duplicate_action="regenerate",
            vision_enabled=False,
        )
    )
    assert response is not None
    assert "笔记 test" in (response.content.title or "")
    assert response.content.id is not None


class _BytesMockResponse:
    def __init__(self, data: bytes, code: int = 200):
        self.code = code
        self.headers = {}
        self._buf = io.BytesIO(data)

    def getcode(self):
        return self.code

    def read(self, size=-1):
        return self._buf.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


def test_r4b_runtime_installer_sha256_mismatch(tmp_path: Path, mock_http) -> None:
    import httpx

    mock_http(lambda _req: httpx.Response(200, content=b"some content"))

    partial_file = tmp_path / "model.bin.partial"
    target_file = tmp_path / "model.bin"
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        runtime_installer.download_file_with_resume(
            "https://example.test/model.bin",
            partial_file,
            target_file,
            expected_sha256="wrongsha256"
        )
    assert not partial_file.exists()


def test_r4b_runtime_installer_resume(tmp_path: Path, mock_http) -> None:
    import httpx

    partial_file = tmp_path / "model.bin.partial"
    partial_file.write_bytes(b"hello ")

    requested_headers = {}

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal requested_headers
        requested_headers = dict(req.headers)
        return httpx.Response(206, content=b"world")

    mock_http(handler)

    target_file = tmp_path / "model.bin"
    expected_hash = hashlib.sha256(b"hello world").hexdigest()

    runtime_installer.download_file_with_resume(
        "https://example.test/model.bin",
        partial_file,
        target_file,
        expected_sha256=expected_hash
    )
    assert target_file.read_bytes() == b"hello world"
    assert requested_headers.get("range") == "bytes=6-"
    assert not partial_file.exists()


def test_r4b_local_asr_models_and_sensevoice_deprecation(tmp_path: Path) -> None:
    from app.adapters.asr import local
    assert "sensevoice-small" not in local.LOCAL_ASR_MODELS
    assert len(local.LOCAL_ASR_MODELS) == 5

    store = SQLiteStore("sqlite:///:memory:")
    store.set_setting("asr_engine", "local")
    store.set_setting("asr_local_model", "sensevoice-small")
    assert store.get_setting("asr_local_model") == "sensevoice-small"

    audio = tmp_path / "dummy.wav"
    audio.write_bytes(b"RIFF0000WAVE")
    workflow = analyze.AnalysisWorkflow(store, tmp_path / "archive")
    content = store.create_content(kind=ContentKind.AUDIO, title="t", platform=SourcePlatform.LOCAL)
    _, job = store.create_analysis_run(
        content.id,
        AnalysisSettings(
            model="test",
            asr_config={"engine": "local", "local_model": "sensevoice-small"},
        ),
    )
    job.metadata["audio_path"] = str(audio)

    with pytest.raises(analyze.WorkflowAsrError, match="该本地模型已下线"):
        workflow._transcribe(job)


def test_r4b_asr_process_entry_injection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import inspect
    sig = inspect.signature(analyze._asr_process_entry)
    assert "runtime_site_packages" in sig.parameters
