from __future__ import annotations

import asyncio
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace

from httpx import ASGITransport, AsyncClient
from fastapi.testclient import TestClient

from app.api import main as main_mod
from app.api.main import create_app
from app.domain.jobs import JobState


def _configure_summary(app) -> None:
    store = app.state.store
    store.set_setting("summary_provider", "openai")
    store.set_setting("summary_api_url", "https://api.example.com/v1/chat/completions")
    store.set_setting("summary_api_key", "test-key")
    store.set_setting("summary_model", "gpt-4o-mini")


def test_r10_text_upload_clears_source_path_and_supports_retry_and_resummarize(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "data"))
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    monkeypatch.setattr(app.state.job_queue, "submit", lambda *args, **kwargs: None)
    client = TestClient(app)
    _configure_summary(app)

    resp = client.post(
        "/api/v1/imports/local-file",
        headers={"X-File-Name": "notes.txt"},
        content="第一段知识库笔记内容，包含核心结论。".encode("utf-8"),
    )
    assert resp.status_code == 201, resp.text
    payload = resp.json()
    job_id = payload["job"]["id"]
    content_id = payload["content"]["id"]

    uploads_dir = tmp_path / "data" / "uploads"
    assert list(uploads_dir.glob("*")) == []
    stored_job = app.state.store.get_job(job_id)
    assert stored_job.metadata["source_path"] is None
    assert stored_job.metadata["managed_upload"] is True

    # Simulate failure after 24h (no checkpoint) and verify retry falls back to persisted transcript_text.
    stored_job.state = JobState.FAILED
    app.state.store.save_job(stored_job)
    retry_resp = client.post(f"/api/v1/jobs/{job_id}/retry")
    assert retry_resp.status_code == 200, retry_resp.text
    retry_job_id = retry_resp.json()["job"]["id"]
    assert app.state.store.get_job(retry_job_id).metadata["managed_upload"] is True

    # Complete the retried job and archive it, then verify resummarize works without source_path.
    archive_dir = tmp_path / "archives" / "item"
    archive_dir.mkdir(parents=True, exist_ok=True)
    retried = app.state.store.get_job(retry_job_id)
    retried.metadata["archive_path"] = str(archive_dir)
    retried.state = JobState.COMPLETED
    app.state.store.save_job(retried)
    app.state.store.upsert_summary(content_id, "旧总结", transcript_text="第一段知识库笔记内容，包含核心结论。")

    resum_resp = client.post(
        f"/api/v1/contents/{content_id}/resummarize",
        json={"reuse_content": True},
    )
    assert resum_resp.status_code == 201, resum_resp.text


def test_r10_audio_upload_preserves_on_failure_and_cleans_on_completion(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "data"))
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    monkeypatch.setattr(app.state.job_queue, "submit", lambda *args, **kwargs: None)
    client = TestClient(app)
    _configure_summary(app)
    app.state.store.set_setting("asr_engine", "cloud")
    app.state.store.set_setting("asr_api_url", "https://api.example.com/v1/audio/transcriptions")
    app.state.store.set_setting("asr_model", "whisper-1")
    app.state.store.set_setting("asr_api_key", "sk-asr")

    resp = client.post(
        "/api/v1/imports/local-file",
        headers={"X-File-Name": "voice.mp3"},
        content=b"ID3fake-audio-bytes",
    )
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["job"]["id"]
    stored_job = app.state.store.get_job(job_id)
    audio_path = Path(stored_job.metadata["audio_path"])
    assert audio_path.is_file()
    assert stored_job.metadata["audio_is_temp"] is True
    assert stored_job.metadata["managed_upload"] is True

    # Simulate ASR failure before transcript_ready: managed audio must stay for retry.
    monkeypatch.setattr(
        app.state.workflow,
        "_transcribe",
        lambda job: (_ for _ in ()).throw(RuntimeError("ASR 临时失败")),
    )
    app.state.workflow.run(job_id, None)
    assert app.state.store.get_job(job_id).state is JobState.FAILED
    assert audio_path.is_file()

    # Retry using the preserved uploaded audio, then cancel -> uploaded audio must be cleaned.
    retry_resp = client.post(f"/api/v1/jobs/{job_id}/retry")
    assert retry_resp.status_code == 200, retry_resp.text
    retry_job_id = retry_resp.json()["job"]["id"]
    cancel_resp = client.post(f"/api/v1/jobs/{retry_job_id}/cancel")
    assert cancel_resp.status_code == 200
    app.state.workflow.run(retry_job_id, None)
    assert not audio_path.exists()


def test_r10_upload_rejects_oversized_content_length_and_stream(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(main_mod, "MAX_LOCAL_UPLOAD_BYTES", 16)
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    client = TestClient(app)
    resp = client.post(
        "/api/v1/imports/local-file",
        headers={"X-File-Name": "huge.txt"},
        content=b"x" * 32,
    )
    assert resp.status_code == 413
    assert list((tmp_path / "data" / "uploads").glob("*")) == []

    # Streaming without Content-Length header also stops and cleans up partial file.
    def _chunks():
        yield b"1234567890"
        yield b"1234567890"

    stream_resp = client.post(
        "/api/v1/imports/local-file",
        headers={"X-File-Name": "stream.txt"},
        content=_chunks(),
    )
    assert stream_resp.status_code == 413
    assert list((tmp_path / "data" / "uploads").glob("*")) == []


def test_local_upload_processing_does_not_block_health_route(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "data"))
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    _configure_summary(app)
    monkeypatch.setattr(app.state.job_queue, "submit", lambda *args, **kwargs: None)
    client = TestClient(app)
    entered = Event()
    release = Event()
    entered_at: list[float] = []
    original_prepare = main_mod.prepare_local_import

    def slow_prepare(*args, **kwargs):
        entered_at.append(monotonic())
        entered.set()
        if not release.wait(timeout=5):
            raise TimeoutError("test did not release slow local import")
        return original_prepare(*args, **kwargs)

    monkeypatch.setattr(main_mod, "prepare_local_import", slow_prepare)
    def release_after_slow_call() -> None:
        if entered.wait(timeout=2):
            sleep(0.5)
            release.set()

    releaser = Thread(target=release_after_slow_call, daemon=True)
    releaser.start()

    async def exercise_routes() -> None:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as async_client:
            upload = asyncio.create_task(async_client.post(
                "/api/v1/imports/local-file",
                headers={"X-File-Name": "notes.txt"},
                content="上传处理期间仍应响应健康检查".encode("utf-8"),
            ))
            for _ in range(200):
                if entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered.is_set()
            health = await asyncio.wait_for(async_client.get("/health"), timeout=3)
            assert health.status_code == 200
            assert monotonic() - entered_at[0] < 0.4
            release.set()
            assert (await asyncio.wait_for(upload, timeout=5)).status_code == 201

    try:
        asyncio.run(exercise_routes())
    finally:
        release.set()
        releaser.join(timeout=1)
