from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.adapters.asr import local
from app.api import main as api_main
from app.db.store import SQLiteStore
from app.domain.models import (
    AnalysisSettings,
    ContentKind,
    SourcePlatform,
    Transcript,
    TranscriptSegment,
)
from app.workflows import analyze, preflight


def test_local_transcription_uses_imported_adapter_and_isolated_site_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SQLiteStore("sqlite:///:memory:")
    asr_root = tmp_path / "asr"
    model_root = asr_root / "models"
    site_packages = asr_root / "runtime" / "site-packages"
    site_packages.mkdir(parents=True)
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"audio")
    workflow = analyze.AnalysisWorkflow(store, tmp_path / "archive", model_root, asr_root)
    content = store.create_content(
        kind=ContentKind.AUDIO,
        title="本地 ASR 回归",
        platform=SourcePlatform.LOCAL,
    )
    _, job = store.create_analysis_run(
        content.id,
        AnalysisSettings(
            model="summary",
            asr_config={"engine": "local", "local_model": "small"},
        ),
    )
    job.metadata["audio_path"] = str(audio_path)
    transcript = Transcript("zh-CN", "asr", "small", (TranscriptSegment(0, 1, "文本"),))
    captured: dict[str, object] = {}
    monkeypatch.setattr(analyze, "local_asr_runtime_available", lambda root: root == asr_root)
    monkeypatch.setattr(analyze, "is_local_model_ready", lambda *_args: True)
    monkeypatch.setattr(analyze, "runtime_site_packages_dir", lambda _root: site_packages)

    def run_isolated(_job, **kwargs):
        captured.update(kwargs)
        return transcript

    workflow._run_isolated_asr = run_isolated

    assert analyze.local_model_path is local.local_model_path
    assert analyze.FasterWhisperTranscriber is local.FasterWhisperTranscriber
    assert workflow._transcribe(job) is transcript
    assert captured["local_model_path"] == str(model_root / "small")
    assert captured["runtime_site_packages"] == str(site_packages)


def test_isolated_asr_passes_site_packages_to_worker_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, object] = {}

    class FakeConnection:
        def close(self) -> None:
            pass

    class FakeProcess:
        def start(self) -> None:
            raise RuntimeError("test stopped before worker start")

    class FakeContext:
        def Pipe(self, *, duplex: bool):
            assert duplex is False
            return FakeConnection(), FakeConnection()

        def Process(self, **kwargs):
            captured["args"] = kwargs["args"]
            return FakeProcess()

    store = SQLiteStore("sqlite:///:memory:")
    workflow = analyze.AnalysisWorkflow(store, tmp_path / "archive")
    monkeypatch.setattr(analyze.mp, "get_context", lambda _method: FakeContext())
    job = SimpleNamespace(id="test-job", metadata={})
    site_packages = str(tmp_path / "runtime" / "site-packages")

    with pytest.raises(RuntimeError, match="stopped before worker start"):
        workflow._run_isolated_asr(
            job,
            engine="local",
            audio_path="audio.wav",
            language=None,
            local_model_path="models/small",
            local_model_id="small",
            runtime_site_packages=site_packages,
        )

    assert captured["args"][-1] == site_packages


def test_materialize_audio_segment_uses_resolved_ffmpeg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audio_path = tmp_path / "source.mp3"
    audio_path.write_bytes(b"audio")
    ffmpeg_path = str(tmp_path / "runtime" / "ffmpeg.exe")
    captured: dict[str, object] = {}

    def fake_run(command, *, check, **_kwargs):
        captured["command"] = command
        assert check is True
        Path(command[-1]).write_bytes(b"wav")

    monkeypatch.setattr(local, "resolve_ffmpeg_binary", lambda _name: ffmpeg_path)
    monkeypatch.setattr(local.shutil, "which", lambda *_args: None)
    monkeypatch.setattr(local.subprocess, "run", fake_run)

    segment = local.materialize_audio_segment(
        audio_path,
        start_seconds=0,
        end_seconds=10,
        directory=tmp_path / "segments",
    )

    assert segment.is_file()
    assert captured["command"][0] == ffmpeg_path


@pytest.mark.parametrize("model_id", ["__cleared__", "sensevoice-small"])
def test_local_asr_ready_rejects_invalid_model_markers(
    model_id: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Store:
        def get_setting(self, key: str):
            return model_id if key == "asr_local_model" else None

    monkeypatch.setattr(
        preflight,
        "local_asr_runtime_available",
        lambda *_args: pytest.fail("invalid model marker must short-circuit runtime check"),
    )
    monkeypatch.setattr(
        preflight,
        "is_local_model_ready",
        lambda *_args: pytest.fail("invalid model marker must not be probed"),
    )

    assert not preflight.local_asr_ready(Store(), tmp_path / "models")


def test_local_asr_ready_checks_runtime_under_model_root_parent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Store:
        def get_setting(self, key: str):
            return "small" if key == "asr_local_model" else None

    model_root = tmp_path / "asr" / "models"
    runtime_roots: list[Path] = []
    monkeypatch.setattr(
        preflight,
        "local_asr_runtime_available",
        lambda root: runtime_roots.append(root) or True,
    )
    monkeypatch.setattr(preflight, "is_local_model_ready", lambda *_args: True)

    assert preflight.local_asr_ready(Store(), model_root)
    assert runtime_roots == [model_root.parent]


def test_runtime_install_response_checks_the_selected_asr_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asr_root = tmp_path / "asr"
    runtime_roots: list[Path] = []
    monkeypatch.setattr(
        api_main,
        "local_asr_runtime_available",
        lambda root: runtime_roots.append(root) or True,
    )

    response = api_main._local_asr_runtime_install_response({}, "", asr_root)

    assert response.runtime_available
    assert runtime_roots == [asr_root]
