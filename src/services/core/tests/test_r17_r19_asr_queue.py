from __future__ import annotations

import hashlib
import io
import json
import subprocess
import time
import zipfile
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.adapters.asr import local as local_asr
from app.adapters.asr import openai_compatible, runtime_installer
from app.adapters.sources import local_media
from app.api.main import create_app
from app.domain.jobs import JobState
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform, Transcript, TranscriptSegment


def test_r17_pause_preserves_partial_files_and_status(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "data"))
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'r17.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    client = TestClient(app)

    partial_dir = app.state.asr_model_root / ".small.partial"
    partial_dir.mkdir(parents=True, exist_ok=True)
    completed_cfg = partial_dir / "config.json"
    completed_cfg.write_text('{"model": "small"}', encoding="utf-8")

    started = Event()
    release = Event()

    def fake_download(url, part_file, dest_file, *, progress_cb=None, cancel_event=None, timeout=1800):
        # config.json must NOT be re-downloaded because it is already complete
        assert dest_file.name != "config.json"
        if progress_cb:
            progress_cb(50, 100)
        started.set()
        while not (cancel_event and cancel_event.is_set()) and not release.is_set():
            time.sleep(0.01)
        if cancel_event and cancel_event.is_set():
            raise InterruptedError("Download cancelled")

    monkeypatch.setattr(local_asr, "download_file_with_resume", fake_download)
    monkeypatch.setattr(local_asr, "local_asr_download_available", lambda: True)

    start_resp = client.post("/api/v1/asr/local-models/small/download")
    assert start_resp.status_code == 202
    assert started.wait(timeout=3.0)

    pause_resp = client.post("/api/v1/asr/local-models/small/pause")
    assert pause_resp.status_code == 200
    assert pause_resp.json()["status"] == "paused"

    # Wait for background thread to exit; status must stay "paused" (NOT overwritten to "cancelled"),
    # and config.json in .small.partial must still exist.
    for _ in range(50):
        with app.state.asr_download_lock:
            if "small" not in app.state.asr_download_controls:
                break
        time.sleep(0.02)
    assert app.state.asr_downloads["small"]["status"] == "paused"
    assert completed_cfg.is_file()


def test_r17_runtime_installer_stages_and_preserves_existing_on_failure(tmp_path: Path, monkeypatch) -> None:
    asr_root = tmp_path / "asr"
    live_sp = runtime_installer.runtime_site_packages_dir(asr_root)
    (live_sp / "faster_whisper").mkdir(parents=True, exist_ok=True)
    sentinel = live_sp / "faster_whisper" / "existing.txt"
    sentinel.write_text("keep-me", encoding="utf-8")

    # Build a valid wheel zip without faster_whisper to trigger staging validation failure
    bad_wheel = tmp_path / "bad.whl"
    with zipfile.ZipFile(bad_wheel, "w") as zf:
        zf.writestr("other_pkg/__init__.py", "")
    wheel_sha = hashlib.sha256(bad_wheel.read_bytes()).hexdigest()

    downloads_dir = asr_root / ".downloads" / "runtime"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    (downloads_dir / "bad.whl").write_bytes(bad_wheel.read_bytes())

    catalog = {
        "runtime": {
            "faster-whisper": {
                "abi": "cp312-win_amd64",
                "packages": ["faster-whisper"],
                "wheels": [{"filename": "bad.whl", "sha256": wheel_sha, "size": bad_wheel.stat().st_size}],
            }
        }
    }
    progress_updates: list[tuple[int, int]] = []
    with pytest.raises(RuntimeError, match="faster_whisper"):
        runtime_installer.install_whisper_runtime_from_catalog(
            asr_root,
            catalog,
            progress_cb=lambda done, total: progress_updates.append((done, total)),
        )
    assert sentinel.read_text(encoding="utf-8") == "keep-me"
    assert progress_updates


def test_r19_manually_paused_job_cannot_be_revived_and_media_cleanup(tmp_path: Path, monkeypatch) -> None:
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'r19.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    client = TestClient(app)
    store = app.state.store

    c = store.create_content(
        kind=ContentKind.ARTICLE,
        title="抢占竞态测试",
        platform=SourcePlatform.LOCAL,
        canonical_url=None,
        content_hash="h_r19",
    )
    _, job = store.create_analysis_run(c.id, AnalysisSettings("test-model"))
    job.state = JobState.PAUSED
    job.metadata["switch_requeue"] = True
    store.save_job(job)

    pause_resp = client.post(f"/api/v1/jobs/{job.id}/pause")
    assert pause_resp.status_code == 200
    reloaded = store.get_job(job.id)
    assert "switch_requeue" not in reloaded.metadata
    assert app.state.job_queue.revive_provider(job.id) is False

    # local_media._probe_duration handles malformed JSON safely
    monkeypatch.setattr(local_media, "resolve_ffmpeg_binary", lambda name: "ffprobe" if name == "ffprobe" else "ffmpeg")
    monkeypatch.setattr(
        local_media.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=0, stdout="{bad-json"),
    )
    assert local_media._probe_duration(tmp_path / "video.mp4") is None

    # local_media._audio_for_asr cleans temp_dir on timeout
    created_dirs: list[Path] = []
    orig_mkdtemp = local_media.tempfile.mkdtemp

    def track_mkdtemp(**kw):
        d = Path(orig_mkdtemp(**kw))
        created_dirs.append(d)
        return str(d)

    monkeypatch.setattr(local_media.tempfile, "mkdtemp", track_mkdtemp)
    monkeypatch.setattr(
        local_media.subprocess,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("ffmpeg", 600)),
    )
    with pytest.raises(local_media.LocalMediaError, match="超时"):
        local_media._audio_for_asr(tmp_path / "video.mp4")
    assert created_dirs and not created_dirs[0].exists()

    # Custom endpoint is NOT blocked at 25MB
    fake_audio = tmp_path / "big.mp3"
    fake_audio.write_bytes(b"a" * (26 * 1024 * 1024))
    transcriber = openai_compatible.OpenAICompatibleTranscriber(
        openai_compatible.TranscriptionSettings(
            api_url="https://custom-asr.internal/v1/audio/transcriptions",
            api_key="key",
            model="whisper-1",
        )
    )
    monkeypatch.setattr(
        transcriber,
        "_request_transcription",
        lambda *a, **kw: b'{"text": "custom ok", "language": "zh"}',
    )
    tx = transcriber.transcribe(fake_audio)
    assert tx.segments[0].text == "custom ok"
