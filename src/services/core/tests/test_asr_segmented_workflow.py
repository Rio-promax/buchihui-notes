from __future__ import annotations

from pathlib import Path

from app.db.store import SQLiteStore
from app.api.main import create_app
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform
from app.workflows import analyze
from fastapi.testclient import TestClient


def test_segment_range_and_store_checkpoint_helpers_retained(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'asr.sqlite').as_posix()}")
    content = store.create_content(
        kind=ContentKind.AUDIO,
        title="分片辅助保留测试",
        platform=SourcePlatform.LOCAL,
        duration_seconds=65.0,
    )
    _, job = store.create_analysis_run(content.id, AnalysisSettings(model="summary"))
    ranges = analyze.build_audio_segment_ranges(65.0)
    assert len(ranges) == 3
    fingerprint = analyze.asr_config_fingerprint(model_id="small", language="zh")
    store.create_asr_segments(
        job.id,
        fingerprint,
        [
            {"segment_index": index, "start_seconds": start, "end_seconds": end}
            for index, (start, end) in enumerate(ranges)
        ],
    )
    assert len(store.list_asr_segments(job.id, fingerprint)) == 3
    progress = store.asr_segment_progress(job.id, fingerprint)
    assert progress["total"] == 3


def test_cancel_job_clears_asr_segment_checkpoints(tmp_path: Path) -> None:
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archive"))
    store = client.app.state.store
    content = store.create_content(
        kind=ContentKind.AUDIO,
        title="取消清理测试",
        platform=SourcePlatform.LOCAL,
    )
    _run, job = store.create_analysis_run(content.id, AnalysisSettings(model="summary"))
    store.create_asr_segments(
        job.id,
        "cancel-config",
        [{"segment_index": 0, "start_seconds": 0.0, "end_seconds": 30.0}],
    )

    response = client.post(f"/api/v1/jobs/{job.id}/cancel")

    assert response.status_code == 200
    assert store.list_asr_segments(job.id, "cancel-config") == []


def test_delete_content_cancels_runs_and_cleans_task_asr_artifacts(tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    client = TestClient(create_app("sqlite:///:memory:", archive))
    store = client.app.state.store
    content = store.create_content(
        kind=ContentKind.AUDIO,
        title="内容级 ASR 清理",
        platform=SourcePlatform.LOCAL,
    )
    _run, job = store.create_analysis_run(content.id, AnalysisSettings(model="summary"))
    audio_dir = tmp_path / "knowledge-asr-delete"
    audio_dir.mkdir()
    audio = audio_dir / "source.mp3"
    audio.write_bytes(b"temporary audio")
    checkpoint_dir = archive / ".checkpoints" / job.id
    checkpoint_dir.mkdir(parents=True)
    (checkpoint_dir / "transcript.json").write_text("{}", encoding="utf-8")
    job.metadata.update(
        {
            "audio_path": str(audio),
            "audio_is_temp": True,
            "checkpoint_dir": str(checkpoint_dir),
        }
    )
    store.save_job(job)
    store.create_asr_segments(
        job.id,
        "delete-config",
        [{"segment_index": 0, "start_seconds": 0.0, "end_seconds": 30.0}],
    )

    try:
        response = client.delete(f"/api/v1/contents/{content.id}")

        assert response.status_code == 200
        deleted_job = store.get_job(job.id)
        assert deleted_job.state.value == "cancelled"
        assert store.list_asr_segments(job.id, "delete-config") == []
        assert not checkpoint_dir.exists()
        assert not audio_dir.exists()
        assert client.post(f"/api/v1/jobs/{job.id}/resume").status_code == 409
    finally:
        client.app.state.workflow.close()
