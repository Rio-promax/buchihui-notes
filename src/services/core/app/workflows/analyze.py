"""Run one local analysis from normalized text through archive writing."""

from __future__ import annotations

import base64
import json
import hashlib
import logging
import shutil
import multiprocessing as mp
import mimetypes
import os
import shutil
import sys
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import dataclass, replace
from tempfile import TemporaryDirectory
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Lock, Thread, Timer, current_thread
from time import monotonic

from app.adapters.asr.local import (
    FasterWhisperTranscriber,
    LocalAsrError,
    build_audio_segment_ranges,
    is_local_model_ready,
    local_asr_runtime_available,
    local_model_path,
    materialize_audio_segment,
    _probe_audio_duration,
    resolved_local_model_identity,
)
from app.adapters.asr.runtime_installer import runtime_site_packages_dir
from app.adapters.vision.probe import ProbeResult
from app.adapters.vision.pack import MAX_BASE64_BYTES, MAX_SHEETS_PER_REQUEST, timeline_indices
from app.adapters.vision.decide import DEFAULT_SPEECH_THRESHOLD, DEFAULT_STATIC_THRESHOLD, decide_vision
from app.adapters.vision.sheet import StoryboardOutput, VISION_ALGO_VERSION
from app.adapters.vision.worker import (
    VISION_TEMP_PREFIX,
    VisionWorkerCancelled,
    cleanup_stale_vision_tempdirs,
    run_storyboard_isolated,
    run_vision_source_isolated,
    run_probe_isolated,
)
from app.paths import resolve_ffmpeg_binary, resolve_product_data_dir
from app.adapters.asr.openai_compatible import (
    DEFAULT_API_URL,
    DEFAULT_MODEL,
    DEFAULT_TIMEOUT_SECONDS as DEFAULT_ASR_TIMEOUT_SECONDS,
)
from app.adapters.sources.prepared import PreparedSource
from app.adapters.sources.xiaohongshu import cleanup_xhs_video
from app.adapters.summary.openai_compatible import (
    DEFAULT_SUMMARY_API_URL,
    DEFAULT_SUMMARY_MODEL,
    DEFAULT_SUMMARY_TIMEOUT_SECONDS,
    OpenAICompatibleSummarizer,
    SummaryProviderError,
    SummaryResult,
    SummarySettings,
    api_key_fingerprint,
    contains_summary_draft,
    normalize_summary_provider,
    resolve_summary_api_mode,
    summary_endpoint,
)
from app.archive.schema import build_record
from app.archive.writer import ArchiveBundle, write_archive
from app.db.store import SQLiteStore
from app.domain.jobs import (
    Job,
    JobErrorCode,
    JobState,
    checkpoint_config_fingerprint,
    stable_checkpoint_for,
)
from app.domain.models import (
    AnalysisRun,
    AnalysisSettings,
    ContentItem,
    ContentKind,
    SourcePlatform,
    SummaryStrength,
    Transcript,
    TranscriptSegment,
    new_id,
)
from app.knowledge.chunking import chunk_transcript
from app.knowledge.prompts import (
    DEFAULT_SUMMARY_PROMPT,
    DEFAULT_TEXT_SUMMARY_PROMPT,
    DEFAULT_XIAOHONGSHU_SUMMARY_PROMPT,
    prompt_hash,
    prompt_version,
)
from app.knowledge.skills import SkillFileError, load_skill_document
from app.knowledge.templates import DEFAULT_SUMMARY_TEMPLATE, get_summary_template
from app.knowledge.transcript import transcript_from_dict, transcript_to_dict
from app.logging_config import new_error_ref, redact_log_text
from app.workflows.usage_telemetry import record_experience_event
from app.workflows.diagnostics import provider_failure_type, task_failure
from app.workflows.preflight import cloud_asr_ready, local_asr_ready, summary_configuration_check

VISION_OPERATION_LOCK = Lock()


class SummaryGenerationError(RuntimeError):
    """Raised when a summary cannot be generated and must not be replaced by a transcript."""


class SummaryVisualUnavailable(SummaryGenerationError):
    """A visual-only source cannot be summarized by the configured model."""


@dataclass(frozen=True, slots=True)
class VisionStageResult:
    status: str
    video_path: Path | None = None
    probe: ProbeResult | None = None
    storyboard: StoryboardOutput | None = None
    sprite_static_ratio: float | None = None


def _storyboard_summary_index(manifest: dict[str, object], chunks: tuple) -> tuple[dict[str, object], ...]:
    sheets = manifest.get("sheets")
    if not isinstance(sheets, list):
        return ()
    entries: list[dict[str, object]] = []
    for sheet in sheets:
        if not isinstance(sheet, dict) or not isinstance(sheet.get("frames"), list):
            continue
        for frame in sheet["frames"]:
            if not isinstance(frame, dict):
                continue
            start = float(frame.get("start_seconds") or 0.0)
            end = float(frame.get("end_seconds") or 0.0)
            entries.append(
                {
                    "sheet_no": frame.get("sheet_no"),
                    "cell_no": frame.get("cell_no"),
                    "start_seconds": start,
                    "end_seconds": end,
                    "capture_seconds": float(frame.get("capture_seconds") or 0.0),
                    "chunk_ordinals": tuple(
                        chunk.ordinal
                        for chunk in chunks
                        if chunk.end_seconds > start and chunk.start_seconds < end
                    ),
                }
            )
    return tuple(entries)


def _merge_xhs_video_transcript(
    caption: Transcript, speech: Transcript | None,
) -> Transcript:
    caption_segments = tuple(
        TranscriptSegment(
            segment.start_seconds,
            segment.end_seconds,
            f"【笔记配文】{segment.text}",
            segment.speaker,
        )
        for segment in caption.segments
    )
    speech_segments = tuple(
        TranscriptSegment(
            segment.start_seconds,
            segment.end_seconds,
            f"【视频口播】{segment.text}",
            segment.speaker,
        )
        for segment in (speech.segments if speech is not None else ())
    )
    return Transcript(
        language=(speech.language if speech and speech.language else caption.language),
        source_kind="xhs_video",
        engine=speech.engine if speech else None,
        segments=caption_segments + speech_segments,
        position_kind="detail_only",
    )


class TranscriptCoverageError(RuntimeError):
    """Raised when a video transcript cannot be proven to cover the source."""


def resolve_effective_summary_prompt(
    platform: SourcePlatform,
    kind: ContentKind,
    configured_prompt: str | None,
) -> str | None:
    normalized_prompt = (configured_prompt or "").strip()
    if platform is SourcePlatform.XIAOHONGSHU and normalized_prompt in {
        "", DEFAULT_SUMMARY_PROMPT, DEFAULT_TEXT_SUMMARY_PROMPT,
    }:
        return DEFAULT_XIAOHONGSHU_SUMMARY_PROMPT
    if kind in {ContentKind.ARTICLE, ContentKind.IMAGE, ContentKind.PDF} and normalized_prompt in {
        "", DEFAULT_SUMMARY_PROMPT,
    }:
        return DEFAULT_TEXT_SUMMARY_PROMPT
    return configured_prompt


# TODO: 产品确认是否需要把片尾无声容差暴露为可配置规则。
_MAX_UNTRANSCRIBED_TAIL_SECONDS = 5.0
# Kept as a test/compatibility override for callers that explicitly patch the
# old setting.  The default path derives a soft budget from the recent RTF
# samples instead of applying a fixed deadline to the complete task.
ASR_CALL_DEADLINE_SECONDS = float(DEFAULT_ASR_TIMEOUT_SECONDS)
ASR_MODEL_STARTUP_TIMEOUT_SECONDS = 180.0
ASR_SEGMENT_NO_PROGRESS_TIMEOUT_SECONDS = 120.0
ASR_CANCEL_TIMEOUT_SECONDS = 10.0
ASR_SEGMENT_TARGET_SECONDS = 30.0
ASR_SEGMENT_MAX_SECONDS = 60.0
ASR_WORKER_IDLE_SECONDS = 600.0
ASR_DEFAULT_BATCH_SIZE = 1
ASR_BATCH_MEMORY_LIMIT_MB = 4096.0
_ASR_POLL_INTERVAL_SECONDS = 0.1
logger = logging.getLogger(__name__)


def asr_config_fingerprint(
    *,
    model_id: str,
    language: str | None,
    batch_size: int = 1,
    target_seconds: float = ASR_SEGMENT_TARGET_SECONDS,
    max_seconds: float = ASR_SEGMENT_MAX_SECONDS,
    model_sha256: str | None = None,
) -> str:
    """Return the stable identity of one product-level ASR segment set."""

    payload = {
        "engine": "faster-whisper",
        "model": model_id,
        "model_sha256": str(model_sha256).strip() if model_sha256 else None,
        "language": language or "auto",
        "vad": "product-ranges-v1",
        "batch_size": int(batch_size),
        "target_seconds": float(target_seconds),
        "max_seconds": float(max_seconds),
        "device": "cpu",
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _is_subtitle_source(source_kind: object) -> bool:
    """Return whether a prepared transcript came from a subtitle track."""

    return isinstance(source_kind, str) and "subtitle" in source_kind.casefold()


def _asr_stats(job) -> dict[str, object]:
    stats = job.metadata.get("asr_stats")
    if not isinstance(stats, dict):
        stats = {}
        job.metadata["asr_stats"] = stats
    phase_seconds = stats.get("phase_seconds")
    if not isinstance(phase_seconds, dict):
        stats["phase_seconds"] = {}
    return stats


def _update_asr_timing(
    job,
    stats: dict[str, object],
    *,
    completed_audio_seconds: float,
    total_audio_seconds: float,
    elapsed_seconds: float,
    completed: bool = False,
) -> None:
    """Persist live ASR elapsed/RTF/ETA from durable audio progress."""

    completed_audio = max(0.0, float(completed_audio_seconds))
    total_audio = max(0.0, float(total_audio_seconds))
    elapsed = max(0.0, float(elapsed_seconds))
    rtf = elapsed / completed_audio if completed_audio > 0.0 else None
    eta = 0.0 if completed else (
        max(0.0, total_audio - completed_audio) * rtf
        if rtf is not None
        else None
    )
    stats["completed_audio_seconds"] = completed_audio
    stats["asr_elapsed_seconds"] = elapsed
    stats["asr_rtf"] = rtf
    stats["asr_eta_seconds"] = eta
    job.metadata["asr_completed_audio_seconds"] = completed_audio
    job.metadata["asr_elapsed_seconds"] = elapsed
    if rtf is None:
        job.metadata.pop("asr_rtf", None)
    else:
        job.metadata["asr_rtf"] = rtf
    if eta is None:
        job.metadata.pop("asr_eta_seconds", None)
    else:
        job.metadata["asr_eta_seconds"] = eta


def _validate_video_transcript(
    transcript: Transcript, duration_seconds: float | None
) -> str:
    if not transcript.segments:
        return "M0"
    if duration_seconds is None:
        raise TranscriptCoverageError("无法确认视频时长，不能验证是否已完整识别视频内容")
    transcript_end = max((segment.end_seconds for segment in transcript.segments), default=0.0)
    if transcript_end + _MAX_UNTRANSCRIBED_TAIL_SECONDS < duration_seconds:
        return "M1"
    return "M2"


def _asr_process_entry(
    result_connection,
    engine: str,
    audio_path: str,
    language: str | None,
    cloud_settings: dict[str, object] | None,
    local_model_path: str | None,
    local_model_id: str | None,
    runtime_site_packages: str | None = None,
) -> None:
    """Run one ASR call in the narrowly scoped killable boundary."""

    try:
        if engine == "local":
            if not local_model_path or not local_model_id:
                raise RuntimeError("本地 ASR 配置不完整")
            if runtime_site_packages:
                if runtime_site_packages not in sys.path:
                    sys.path.insert(0, runtime_site_packages)
                os.environ["HF_HUB_OFFLINE"] = "1"
            from app.adapters.asr.local import FasterWhisperTranscriber

            transcriber = FasterWhisperTranscriber(Path(local_model_path), model_id=local_model_id)
            # This marks process startup, not completion of the model's full
            # decode.  The parent uses the event to separate model-startup
            # timeout from the per-segment no-progress timeout.
            result_connection.send({"event": "model_ready"})
            transcript = transcriber.transcribe(Path(audio_path), language=language)
        else:
            if not isinstance(cloud_settings, dict):
                raise RuntimeError("云端 ASR 配置不完整")
            from app.adapters.asr.openai_compatible import TranscriptionSettings
            from app.adapters.asr.provider_extensions import create_transcriber

            transcriber = create_transcriber(TranscriptionSettings(**cloud_settings))
            result_connection.send({"event": "model_ready"})
            transcript = transcriber.transcribe(Path(audio_path), language=language)
        result_connection.send({"ok": True, "transcript": transcript})
    except TimeoutError as error:
        try:
            result_connection.send(
                {
                    "ok": False,
                    "timed_out": True,
                    "error": str(error).strip() or type(error).__name__,
                }
            )
        except (BrokenPipeError, OSError):
            pass
    except BaseException as error:
        try:
            result_connection.send(
                {
                    "ok": False,
                    "error": str(error).strip() or type(error).__name__,
                    "failure_type": provider_failure_type(error),
                }
            )
        except (BrokenPipeError, OSError):
            pass
    finally:
        result_connection.close()


def _stop_asr_process(process) -> None:
    """Stop and reap one ASR child before the queue can run another job."""

    if process.is_alive():
        process.terminate()
    process.join(timeout=2)
    if process.is_alive():
        killer = getattr(process, "kill", None)
        if killer is not None:
            killer()
            # Do not let the queue release its sole execution slot until the
            # forced child has actually been reaped.
            process.join()


class AnalysisWorkflow:
    """The small MVP pipeline, deliberately kept in process while jobs are local."""

    def __init__(
        self,
        store: SQLiteStore,
        archive_root: Path,
        asr_model_root: Path | None = None,
        asr_runtime_root: Path | None = None,
        skills_root: Path | None = None,
        temp_root: Path | None = None,
        on_archived: Callable[[str, str], None] | None = None,
    ) -> None:
        self.store = store
        self.archive_root = archive_root
        cleanup_stale_vision_tempdirs()
        self.asr_model_root = asr_model_root or (resolve_product_data_dir() / "asr-models").resolve()
        self.asr_runtime_root = (asr_runtime_root or self.asr_model_root.parent).resolve()
        self.asr_operation_lock = Lock()
        self.vision_operation_lock = VISION_OPERATION_LOCK
        self.skills_root = skills_root or (resolve_product_data_dir() / "skills").resolve()
        self.temp_root = temp_root or archive_root / ".tmp"
        self.temp_root.mkdir(parents=True, exist_ok=True)
        self.on_archived = on_archived

    def close(self) -> None:
        """Stop the one resident local ASR worker during application shutdown."""
        pass



    def submit(
        self,
        source: PreparedSource,
        settings: AnalysisSettings,
        *,
        content_id: str | None = None,
        archive_group: str | None = None,
        import_batch_id: str | None = None,
        archive_index: int | None = None,
        archive_total: int | None = None,
        priority: int = 0,
        resume_checkpoint: str | None = None,
        resume_progress: int = 0,
        resume_checkpoint_dir: str | None = None,
        resume_checkpoint_saved_at: str | None = None,
        storyboard_reuse: dict[str, object] | None = None,
        submission_item_id: str | None = None,
        submission_binding: dict[str, object] | None = None,
        submission_receipt: dict[str, object] | None = None,
        submission_season_metadata: dict[str, object] | None = None,
        content_tag_ids: list[str] | tuple[str, ...] | None = None,
        initial_job_metadata: dict[str, object] | None = None,
    ) -> tuple[ContentItem, AnalysisRun, Job]:
        if content_id is None:
            content = self.store.create_content(
                kind=source.kind,
                title=source.title,
                platform=source.platform,
                canonical_url=source.source_url,
                access_url=source.access_url,
                thumbnail_url=source.thumbnail_url,
                author=source.author,
                language=source.transcript.language if source.transcript else None,
                duration_seconds=source.duration_seconds,
                content_hash=source.content_hash,
                published_at=source.published_at,
                acquisition_method=source.acquisition_method,
                processing_model=settings.model,
            )
        else:
            content = self.store.get_content(content_id)
        effective_prompt = resolve_effective_summary_prompt(
            content.source.platform,
            content.kind,
            settings.summary_prompt,
        )
        if effective_prompt != settings.summary_prompt:
            settings = replace(
                settings, summary_prompt=effective_prompt,
                summary_prompt_hash=prompt_hash(effective_prompt),
                prompt_version=prompt_version(effective_prompt),
            )
        source_kind = source.transcript.source_kind if source.transcript else None
        subtitle_hit = _is_subtitle_source(source_kind)
        if source.transcript is not None:
            asr_skipped_reason = "subtitle_hit" if subtitle_hit else "existing_transcript"
            asr_fallback_reason = None
        elif source.audio_path:
            asr_skipped_reason = None
            asr_fallback_reason = "subtitle_unavailable"
        else:
            asr_skipped_reason = None
            asr_fallback_reason = "not_applicable"
        job_id = new_id("job")
        job_metadata: dict[str, object] = {
            "source_path": source.source_path,
            "source_url": source.source_url,
            "source_bvid": source.source_bvid,
            "source_cid": source.source_cid,
            "source_platform": source.platform.value,
            "source_kind": source_kind,
            "acquisition_method": source.acquisition_method,
            "source_note": source.source_note,
            "thumbnail_url": source.thumbnail_url,
            "summary_image_path": source.summary_image_path,
            "summary_image_is_temp": source.summary_image_is_temp,
            "summary_image_meta": source.summary_image_meta,
            "summary_image_fallback": source.summary_image_fallback,
            "archive_path": None,
            "archive_batch_name": archive_group,
            "import_batch_id": import_batch_id,
            "archive_item_number": archive_index,
            "archive_total": archive_total,
            "summary_preview": None,
            "audio_path": source.audio_path,
            "audio_is_temp": source.audio_is_temp,
            "checkpoint_dir": resume_checkpoint_dir
            or str(self.archive_root / ".checkpoints" / job_id),
            "asr_stats": {
                "subtitle_hit": subtitle_hit,
                "asr_skipped": source.transcript is not None,
                "asr_skipped_reason": asr_skipped_reason,
                "asr_fallback_reason": asr_fallback_reason,
                "batch_size": ASR_DEFAULT_BATCH_SIZE,
                "batch_selection": "default_batch_1_until_fixed_sample_benchmark",
                "phase_seconds": {
                    "download": source.download_seconds,
                    "vad": None,
                    "model_load": None,
                    "asr": 0.0 if source.transcript is not None else None,
                    "merge": 0.0 if source.transcript is not None else None,
                    "summary": None,
                },
            },
        }
        if settings.vision_enabled:
            job_metadata["vision"] = (
                "queued"
                if resolve_ffmpeg_binary("ffmpeg") and resolve_ffmpeg_binary("ffprobe")
                else "failed"
            )
            if storyboard_reuse is not None:
                job_metadata["storyboard_reuse"] = storyboard_reuse
        # R8：写入断点配置身份，重试时据此判断旧摘要是否因换模型/提示词失效。
        job_metadata["checkpoint_config_fingerprint"] = checkpoint_config_fingerprint(
            model=str(settings.model or ""),
            prompt_hash=str(settings.summary_prompt_hash or ""),
            max_chunk_tokens=int(settings.max_chunk_tokens or 800),
            language=settings.language,
            vision_enabled=bool(settings.vision_enabled),
            algo_ver=VISION_ALGO_VERSION if settings.vision_enabled else None,
        )
        if resume_checkpoint_saved_at:
            job_metadata["checkpoint_saved_at"] = resume_checkpoint_saved_at
        if resume_checkpoint:
            job_metadata["last_stable_checkpoint"] = resume_checkpoint
            job_metadata["resume_checkpoint"] = resume_checkpoint
        if submission_item_id is not None and submission_binding is not None:
            job_metadata.update({
                "submission_item_id": submission_item_id,
                "submission_binding": submission_binding,
                "submission_receipt": submission_receipt or {},
            })
        if source.acquisition_method == "queued_link":
            job_metadata["deferred_link"] = True
            job_metadata["scan_import"] = True
        if submission_season_metadata is not None:
            job_metadata.update({
                "season_id": submission_season_metadata["season_id"],
                "collection_title": submission_season_metadata.get("collection_title"),
                "collection_total": submission_season_metadata.get("collection_total"),
            })
        if initial_job_metadata is not None:
            job_metadata.update(initial_job_metadata)
        run, job = self.store.create_analysis_run(
            content.id,
            settings,
            priority=priority,
            job_id=job_id,
            job_metadata=job_metadata,
            content_tag_ids=content_tag_ids,
            submission_item_id=submission_item_id,
            submission_binding=(
                dict(submission_binding) if submission_binding is not None else None
            ),
        )
        if content_tag_ids is not None:
            content = self.store.get_content(content.id)
        if resume_checkpoint:
            job.checkpoint = resume_checkpoint
            job.progress = max(0, min(99, int(resume_progress)))
        self.store.save_job(job)
        return content, run, job

    def _checkpoint_files_exist(self, checkpoint_dir: str | None, checkpoint: str) -> bool:
        """R8：失败收尾只确认稳定断点产物还在，内容可读性由 retry 判据负责。"""
        names = {
            "transcript_ready": ("transcript.json",),
            "chunks_ready": ("transcript.json", "chunks.json"),
            "summary_ready": ("transcript.json", "chunks.json", "summary.json"),
        }.get(checkpoint)
        if not names or not checkpoint_dir:
            return False
        directory = Path(checkpoint_dir)
        return all((directory / name).is_file() for name in names)

    def discard_checkpoints(self, job: Job) -> None:
        """Remove the task's intermediate materials when they are no longer resumable."""

        directory = Path(
            job.metadata.get("checkpoint_dir")
            or (self.archive_root / ".checkpoints" / job.id)
        ).resolve()
        root = (self.archive_root / ".checkpoints").resolve()
        # The path is persisted by ``submit`` as one task-owned directory.
        # Keep the root guard, but also allow a test/import-created explicit
        # task directory outside the default archive root to be reclaimed.
        if directory == root or directory == directory.parent or directory == Path(directory.anchor):
            return
        shutil.rmtree(directory, ignore_errors=True)

    def _transcribe(self, job) -> Transcript:
        """Transcribe the prepared audio through the selected local or cloud ASR."""

        audio_path = job.metadata.get("audio_path")
        if not audio_path or not Path(audio_path).is_file():
            raise RuntimeError("缺少可转写的音频文件，无法识别视频内容")
        if Path(audio_path).stat().st_size == 0:
            raise RuntimeError("可转写的音频文件为空，无法识别视频内容，请更换来源")
        run = self.store.get_analysis_run(job.analysis_run_id)
        asr_config = run.settings_snapshot.get("asr_config") or {}
        engine = asr_config.get("engine") or self.store.get_setting("asr_engine") or "cloud"
        # 云端未配置时不再直接失败：本地就绪就按本地转写，两边都不可用才报错。
        if (
            engine != "local"
            and not cloud_asr_ready(self.store)
            and local_asr_ready(
                self.store,
                self.asr_model_root,
                runtime_root=self.asr_runtime_root,
            )
        ):
            engine = "local"
            job.metadata["asr_engine_fallback"] = "cloud_not_configured"

        if engine == "local":
            live_local_model = (
                self.store.get_setting("asr_local_model")
                or self.store.get_setting("asr_model")
            )
            model_id = (
                live_local_model or asr_config.get("local_model")
                if job.metadata.get("asr_engine_fallback") == "cloud_not_configured"
                else asr_config.get("local_model") or live_local_model
            )
            if model_id == "sensevoice-small":
                raise WorkflowAsrError(
                    JobErrorCode.ASR_LOCAL_MODEL_NOT_INSTALLED,
                    "该本地模型已下线，请改用 Whisper 或云端 ASR",
                )
            if not local_asr_runtime_available(self.asr_runtime_root):
                raise WorkflowAsrError(
                    JobErrorCode.ASR_RUNTIME_UNAVAILABLE,
                    "本地 ASR 组件尚未安装，请在设置页安装本地组件后重试",
                )
            if not model_id or not is_local_model_ready(self.asr_model_root, model_id):
                raise WorkflowAsrError(
                    JobErrorCode.ASR_LOCAL_MODEL_NOT_INSTALLED,
                    "本地 ASR 模型尚未下载完成，请在设置页下载并选择一个本地模型后重试",
                )
            resolved_model_path = local_model_path(self.asr_model_root, model_id)
            transcriber = FasterWhisperTranscriber(resolved_model_path, model_id=model_id)
            language = run.settings_snapshot.get("language")
            sp = runtime_site_packages_dir(self.asr_runtime_root)
            runtime_sp_str = str(sp) if sp.is_dir() else None
            if transcriber.__class__.__module__ == "app.adapters.asr.local":
                transcript = self._run_isolated_asr(
                    job,
                    engine="local",
                    audio_path=str(audio_path),
                    language=language,
                    local_model_path=str(resolved_model_path),
                    local_model_id=model_id,
                    runtime_site_packages=runtime_sp_str,
                )
            else:
                transcript = transcriber.transcribe(Path(audio_path), language=language)
        else:
            configured_api_url = (
                self.store.get_setting("asr_cloud_api_url")
                or self.store.get_setting("asr_api_url")
            )
            configured_model = (
                self.store.get_setting("asr_cloud_model")
                or self.store.get_setting("asr_model")
            )
            model_id = configured_model or asr_config.get("cloud_model") or DEFAULT_MODEL
            api_key = self.store.get_secret_setting("asr_cloud_api_key", purpose="云端 ASR API Key") or self.store.get_secret_setting("asr_api_key", purpose="云端 ASR API Key")
            if not api_key:
                raise WorkflowAsrError(
                    JobErrorCode.ASR_CLOUD_NOT_CONFIGURED,
                    "无法识别视频内容：该视频没有公开字幕，且未配置 ASR 服务。"
                    "请在设置页配置云端 ASR，或下载并选择一个本地 ASR 模型后重试",
                )
            from app.adapters.asr.openai_compatible import TranscriptionSettings

            settings = TranscriptionSettings(
                api_url=configured_api_url or asr_config.get("cloud_api_url") or DEFAULT_API_URL,
                api_key=api_key,
                model=model_id,
                provider=(asr_config.get("cloud_provider") or self.store.get_setting("asr_provider")),
            )
            language = run.settings_snapshot.get("language")
            transcript = self._run_isolated_asr(
                job,
                engine="cloud",
                audio_path=str(audio_path),
                language=language,
                cloud_settings={
                    "api_url": settings.api_url,
                    "api_key": settings.api_key,
                    "model": settings.model,
                    "provider": settings.provider,
                    "timeout_seconds": settings.timeout_seconds,
                },
            )

        job.metadata["source_kind"] = transcript.source_kind
        job.metadata["asr_model"] = model_id
        return transcript



    def _run_isolated_asr(
        self,
        job: Job,
        *,
        engine: str,
        audio_path: str,
        language: str | None,
        cloud_settings: dict[str, object] | None = None,
        local_model_path: str | None = None,
        local_model_id: str | None = None,
        runtime_site_packages: str | None = None,
    ) -> Transcript:
        """Run one killable ASR call with startup and soft total budgets."""

        context = mp.get_context("spawn")
        parent_connection, child_connection = context.Pipe(duplex=False)
        process = context.Process(
            target=_asr_process_entry,
            args=(
                child_connection,
                engine,
                audio_path,
                language,
                cloud_settings,
                local_model_path,
                local_model_id,
                runtime_site_packages,
            ),
            name=f"asr-{job.id}",
            daemon=True,
        )
        try:
            process.start()
        except Exception:
            child_connection.close()
            parent_connection.close()
            raise
        child_connection.close()

        duration = float(job.metadata.get("asr_audio_seconds") or 0.0)
        if duration <= 0.0:
            duration = _probe_audio_duration(Path(audio_path))
        legacy_override = float(ASR_CALL_DEADLINE_SECONDS) != float(DEFAULT_ASR_TIMEOUT_SECONDS)
        total_budget = (
            max(0.01, float(ASR_CALL_DEADLINE_SECONDS))
            if legacy_override
            else self.store.asr_total_budget_seconds(
                engine=local_model_id or engine,
                device="cpu",
                audio_seconds=duration,
            )
        )
        job.metadata["asr_total_budget_seconds"] = total_budget
        job.metadata["asr_startup_timeout_seconds"] = ASR_MODEL_STARTUP_TIMEOUT_SECONDS
        deadline = monotonic() + total_budget
        startup_deadline = monotonic() + min(total_budget, ASR_MODEL_STARTUP_TIMEOUT_SECONDS)
        model_ready = False
        heartbeat_at = 0.0
        payload: dict[str, object] | None = None
        logger.info(
            "ASR call started job_id=%s engine=%s budget_seconds=%s",
            job.id,
            engine,
            total_budget,
        )
        try:
            while True:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    _stop_asr_process(process)
                    logger.warning("ASR call timed out job_id=%s engine=%s", job.id, engine)
                    raise WorkflowAsrError(
                        JobErrorCode.ASR_TIMEOUT,
                        f"ASR 转写超过动态预算 {max(1, int(total_budget))} 秒，已终止本次调用，请重试",
                    )
                try:
                    if parent_connection.poll(min(_ASR_POLL_INTERVAL_SECONDS, remaining)):
                        event = parent_connection.recv()
                        if isinstance(event, dict) and event.get("event") == "model_ready":
                            model_ready = True
                            continue
                        payload = event if isinstance(event, dict) else None
                        break
                except (EOFError, OSError):
                    break
                if not model_ready and monotonic() >= startup_deadline:
                    _stop_asr_process(process)
                    raise WorkflowAsrError(
                        JobErrorCode.ASR_TIMEOUT,
                        f"ASR Worker 启动超过 {max(1, int(ASR_MODEL_STARTUP_TIMEOUT_SECONDS))} 秒，请重试",
                    )
                if not process.is_alive():
                    # A child can exit between ``poll`` and ``is_alive`` while
                    # its final pipe payload is still buffered.
                    try:
                        if parent_connection.poll(0):
                            payload = parent_connection.recv()
                    except (EOFError, OSError):
                        pass
                    break
                now = monotonic()
                if now - heartbeat_at >= 5.0:
                    heartbeat_at = now
                    try:
                        latest = self.store.get_job(job.id)
                        if latest.attempt == job.attempt and latest.worker_id == job.worker_id:
                            latest.heartbeat(lease_seconds=300)
                            latest.metadata["asr_heartbeat_at"] = datetime.now(UTC).isoformat()
                            self.store.save_job(latest)
                    except (LookupError, ValueError):
                        pass
                latest = self.store.get_job(job.id)
                if latest.state is JobState.CANCELLED:
                    _stop_asr_process(process)
                    logger.info("ASR call cancelled job_id=%s engine=%s", job.id, engine)
                    raise WorkflowCancelled("任务已取消")
                if (
                    latest.state is JobState.PAUSED
                    or latest.attempt != job.attempt
                    or latest.worker_id != job.worker_id
                ):
                    _stop_asr_process(process)
                    logger.info(
                        "ASR call stopped for stale attempt job_id=%s engine=%s",
                        job.id,
                        engine,
                    )
                    raise WorkflowPaused("任务执行权已让出")

            if not isinstance(payload, dict):
                raise WorkflowAsrError(
                    JobErrorCode.UNKNOWN,
                    "ASR 调用进程异常退出，请重试",
                )
            if payload.get("timed_out") is True:
                raise WorkflowAsrError(
                    JobErrorCode.ASR_TIMEOUT,
                    "ASR 转写进程报告无进展超时，已终止本次调用，请重试",
                )
            if payload.get("ok") is not True:
                message = str(payload.get("error") or "ASR 调用失败，请重试")
                error = WorkflowAsrError(JobErrorCode.UNKNOWN, message)
                error.failure_type = payload.get("failure_type")
                raise error
            transcript = payload.get("transcript")
            if not isinstance(transcript, Transcript):
                raise WorkflowAsrError(
                    JobErrorCode.UNKNOWN,
                    "ASR 调用返回了无效转写结果，请重试",
                )
            self._assert_current_attempt(job)
            return transcript
        finally:
            _stop_asr_process(process)
            parent_connection.close()

    def _run_isolated_vision_probe(
        self,
        job: Job,
        video_path: str | Path,
        *,
        duration_seconds: float,
        fps: float = 1.0,
        cancel_event: Event | None = None,
    ) -> ProbeResult:
        """Run one numeric video probe in a spawn worker with one global slot."""

        timeout_seconds = min(180.0, max(45.0, duration_seconds * 0.08))
        last_checked = 0.0
        stopped = False

        def should_cancel() -> bool:
            nonlocal last_checked, stopped
            if cancel_event is not None and cancel_event.is_set():
                stopped = True
                return True
            now = monotonic()
            if now - last_checked < 0.25:
                return stopped
            last_checked = now
            try:
                latest = self.store.get_job(job.id)
            except LookupError:
                stopped = True
                return stopped
            stopped = (
                latest.state in {JobState.CANCELLED, JobState.PAUSED}
                or latest.attempt != job.attempt
                or latest.worker_id != job.worker_id
            )
            return stopped

        with self.vision_operation_lock:
            self._assert_current_attempt(job)
            try:
                result = run_probe_isolated(
                    video_path,
                    fps=fps,
                    timeout_seconds=timeout_seconds,
                    should_cancel=should_cancel,
                )
            except VisionWorkerCancelled:
                self._assert_current_attempt(job)
                raise
            self._assert_current_attempt(job)
            return result

    def _prepare_vision_input(
        self,
        job: Job,
        source_path: str | None,
        source_url: str | None,
        workspace: Path,
        cancel_event: Event,
        *,
        allow_sprite: bool = True,
    ) -> VisionStageResult:
        if cancel_event.is_set():
            raise VisionWorkerCancelled("vision preparation cancelled")
        handoff_path = job.metadata.get("vision_video_path") or job.metadata.get("xhs_video_path")
        video_path = Path(handoff_path) if isinstance(handoff_path, str) else None
        if video_path is None or not video_path.is_file():
            video_path = Path(source_path) if isinstance(source_path, str) else None
        if video_path is None or not video_path.is_file():
            if not isinstance(source_url, str) or not source_url.strip():
                return VisionStageResult("failed")
            platform = str(job.metadata.get("source_platform") or "")
            if platform == SourcePlatform.XIAOHONGSHU.value:
                return VisionStageResult(
                    "skipped_oversize"
                    if job.metadata.get("vision") == "skipped_oversize"
                    else "failed"
                )
            if platform != SourcePlatform.BILIBILI.value:
                return VisionStageResult("failed")
            cookie = self.store.get_bilibili_session_cookie()
            bvid, cid = job.metadata.get("source_bvid"), job.metadata.get("source_cid")
            if allow_sprite and isinstance(bvid, str) and (isinstance(cid, int) or isinstance(cid, str) and cid.isdecimal()):
                static_ratio = run_vision_source_isolated(
                    "videoshot", (bvid, int(cid), cookie), workspace,
                    should_cancel=cancel_event.is_set,
                )
                if static_ratio is not None:
                    return VisionStageResult("sprite_ready", sprite_static_ratio=static_ratio)
            if cancel_event.is_set():
                raise VisionWorkerCancelled("vision download cancelled")
            if not resolve_ffmpeg_binary("ffmpeg") or not resolve_ffmpeg_binary("ffprobe"):
                return VisionStageResult("failed")
            downloaded = run_vision_source_isolated(
                "download", (source_url, workspace / "download", cookie),
                workspace, should_cancel=cancel_event.is_set,
            )
            if downloaded.status != "downloaded" or downloaded.video_path is None:
                return VisionStageResult(downloaded.status)
            video_path = downloaded.video_path
        self._assert_current_attempt(job)
        probe = self._run_isolated_vision_probe(
            job, video_path, duration_seconds=180.0, cancel_event=cancel_event,
        )
        if probe.static_ratio < DEFAULT_STATIC_THRESHOLD:
            return VisionStageResult("probe_ready", video_path, probe)
        storyboard = self._render_vision_storyboard(job, video_path, probe, workspace, cancel_event)
        return VisionStageResult(
            "completed" if storyboard.image_paths else "failed", None, probe, storyboard,
        )

    def _render_vision_storyboard(
        self,
        job: Job,
        video_path: Path,
        probe: ProbeResult,
        workspace: Path,
        cancel_event: Event,
    ) -> StoryboardOutput:
        try:
            if cancel_event.is_set():
                raise VisionWorkerCancelled("vision storyboard cancelled")
            with self.vision_operation_lock:
                self._assert_current_attempt(job)
                output = run_storyboard_isolated(
                    video_path, probe.duration_seconds,
                    probe.duration_seconds < 300 and probe.rough_cut_count > 0,
                    workspace, portrait=probe.height > probe.width,
                    should_cancel=cancel_event.is_set,
                )
                self._assert_current_attempt(job)
                return output
        finally:
            if video_path.is_relative_to(workspace / "download"):
                try:
                    video_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Could not remove temporary vision video")

    def _cleanup_vision_video(self, job: Job) -> bool:
        metadata = job.metadata
        source_value = metadata.get("source_path")
        source_path = Path(source_value).resolve() if isinstance(source_value, str) and source_value else None
        changed = False
        for key, temporary in (
            ("vision_video_path", bool(metadata.get("vision_video_is_temp"))),
            ("xhs_video_path", True),
        ):
            value = metadata.get(key)
            if isinstance(value, str) and value and temporary:
                candidate = Path(value)
                if source_path is None or candidate.resolve() != source_path:
                    cleanup_xhs_video(candidate)
                    cleanup_target = (
                        candidate.parent
                        if candidate.parent.name.startswith("knowledge-xhs-video-")
                        else candidate
                    )
                    if cleanup_target.exists():
                        continue
                metadata.pop(key, None)
                changed = True
            elif key in metadata:
                metadata.pop(key, None)
                changed = True
        if "vision_video_path" not in metadata and metadata.pop("vision_video_is_temp", None) is not None:
            changed = True
        return changed

    @staticmethod
    def _speech_coverage(transcript: Transcript | None, duration_seconds: float) -> float:
        if transcript is None or duration_seconds <= 0:
            return 0.0
        spoken_seconds = sum(
            max(0.0, segment.end_seconds - segment.start_seconds)
            for segment in transcript.segments
        )
        return min(1.0, spoken_seconds / duration_seconds)

    def _complete_vision_stage(
        self,
        job: Job,
        transcript: Transcript | None,
        duration_seconds: float,
        workspace: Path,
        executor: ThreadPoolExecutor,
        future,
        cancel_event: Event,
        deadline_at: float,
    ) -> VisionStageResult:
        def result_before_deadline(pending_future):
            while not pending_future.done():
                self._assert_current_attempt(job)
                remaining = deadline_at - monotonic()
                if remaining <= 0:
                    raise FutureTimeoutError()
                try:
                    return pending_future.result(timeout=min(0.25, remaining))
                except FutureTimeoutError:
                    if pending_future.done():
                        return pending_future.result()
            return pending_future.result()

        result = result_before_deadline(future)
        sprite_decision = None
        if result.sprite_static_ratio is not None:
            decision = decide_vision(
                result.sprite_static_ratio, self._speech_coverage(transcript, duration_seconds),
                static_threshold=DEFAULT_STATIC_THRESHOLD,
                speech_threshold=DEFAULT_SPEECH_THRESHOLD,
            )
            job.metadata["vision_decision"] = decision.to_metadata()
            if decision.decision == "skip":
                return VisionStageResult("skipped")
            sprite_decision = decision
            if deadline_at <= monotonic():
                raise FutureTimeoutError()
            result = result_before_deadline(executor.submit(
                self._prepare_vision_input, job, None, job.metadata.get("source_url"),
                workspace, cancel_event, allow_sprite=False,
            ))
        if result.probe is None:
            return result
        decision = sprite_decision or decide_vision(
            result.probe.static_ratio,
            self._speech_coverage(transcript, duration_seconds),
            static_threshold=DEFAULT_STATIC_THRESHOLD,
            speech_threshold=DEFAULT_SPEECH_THRESHOLD,
        )
        job.metadata["vision_decision"] = decision.to_metadata()
        if decision.decision == "skip":
            return VisionStageResult("skipped", result.video_path, result.probe)
        if result.status == "completed":
            return result
        if result.video_path is None:
            return VisionStageResult("failed", None, result.probe)
        if deadline_at <= monotonic():
            raise FutureTimeoutError()
        render_future = executor.submit(
            self._render_vision_storyboard,
            job,
            result.video_path,
            result.probe,
            workspace,
            cancel_event,
        )
        storyboard = result_before_deadline(render_future)
        return VisionStageResult(
            "completed" if storyboard.image_paths else "failed",
            result.video_path,
            result.probe,
            storyboard,
        )

    @staticmethod
    def _storyboard_from_reuse(value: object) -> StoryboardOutput | None:
        if not isinstance(value, dict):
            return None
        manifest = value.get("manifest")
        files = value.get("files")
        if not isinstance(manifest, dict) or not isinstance(files, dict):
            return None
        sheets = manifest.get("sheets")
        if not isinstance(sheets, list):
            return None
        ordered_paths: list[Path] = []
        for sheet in sorted(
            (item for item in sheets if isinstance(item, dict)),
            key=lambda item: int(item.get("sheet_no") or 0),
        ):
            filename = Path(str(sheet.get("file") or "")).name
            path_value = files.get(filename)
            if not isinstance(path_value, str) or not Path(path_value).is_file():
                return None
            ordered_paths.append(Path(path_value))
        if len(ordered_paths) != len(sheets) or not ordered_paths:
            return None
        render = manifest.get("render")
        quality = render.get("jpeg_quality", 85) if isinstance(render, dict) else 85
        return StoryboardOutput(tuple(ordered_paths), manifest, 0, int(quality))

    def _summary_settings_for_run(self, run: AnalysisRun) -> SummarySettings:
        snapshot = run.settings_snapshot
        summary_config = dict(snapshot.get("summary_config") or {})
        api_url = str(summary_config.get("api_url") or DEFAULT_SUMMARY_API_URL).strip()
        api_mode = summary_config.get("api_mode")
        try:
            api_mode = resolve_summary_api_mode(api_url, api_mode)
            current_api_url = str(
                self.store.get_setting("summary_api_url") or DEFAULT_SUMMARY_API_URL
            ).strip()
            current_api_mode = resolve_summary_api_mode(
                current_api_url,
                self.store.get_setting("summary_api_mode"),
            )
            expected_endpoint = summary_endpoint(api_url, api_mode)
            current_endpoint = summary_endpoint(current_api_url, current_api_mode)
        except SummaryProviderError as error:
            raise SummaryGenerationError(f"总结接口配置无效：{error}") from error
        expected_provider = normalize_summary_provider(
            str(snapshot.get("summary_provider") or "openai-compatible")
        )
        current_provider = normalize_summary_provider(
            str(self.store.get_setting("summary_provider") or "openai-compatible")
        )
        try:
            timeout_seconds = int(
                summary_config.get("timeout_seconds", DEFAULT_SUMMARY_TIMEOUT_SECONDS)
            )
        except (TypeError, ValueError) as error:
            raise SummaryGenerationError("总结服务请求超时时间配置无效") from error
        model = str(
            snapshot.get("model") or summary_config.get("model") or DEFAULT_SUMMARY_MODEL
        ).strip()
        if not model or model.startswith("local"):
            model = DEFAULT_SUMMARY_MODEL
        current_model = str(
            self.store.get_setting("summary_model") or DEFAULT_SUMMARY_MODEL
        ).strip()
        if current_model.startswith("local"):
            current_model = DEFAULT_SUMMARY_MODEL
        model_override = bool(summary_config.get("model_override"))
        configuration_changed = (
            (expected_provider, expected_endpoint)
            != (current_provider, current_endpoint)
            or (not model_override and model != current_model)
        )
        if summary_config and configuration_changed:
            raise SummaryGenerationError(
                "总结配置已更新：任务使用的是旧的供应商、地址或模型，请按当前配置重试"
            )
        api_key = self.store.get_secret_setting(
            "summary_api_key",
            purpose="总结模型 API Key",
        ) or ""
        expected_key_fingerprint = str(summary_config.get("api_key_fingerprint") or "")
        if expected_key_fingerprint and api_key_fingerprint(api_key) != expected_key_fingerprint:
            raise SummaryGenerationError(
                "总结 API Key 已更新：任务使用的是旧密钥，请按当前配置重试"
            )
        return SummarySettings(
            api_url=api_url,
            api_key=api_key,
            model=model,
            timeout_seconds=timeout_seconds,
            api_mode=api_mode,
        )

    def _generate_introduction_with_ai(
        self,
        content: ContentItem,
        run: AnalysisRun,
        summary_markdown: str,
    ) -> str:
        summarizer = OpenAICompatibleSummarizer(self._summary_settings_for_run(run))
        return summarizer.generate_introduction(
            title=content.title,
            summary_markdown=summary_markdown,
        )

    @staticmethod
    def _persist_summary_image_to_archive(job: Job, archive_directory: Path) -> None:
        source_value = job.metadata.get("summary_image_path")
        if not isinstance(source_value, str) or not source_value.strip():
            return
        source_path = Path(source_value)
        if not source_path.is_file():
            return
        target_path = archive_directory / "summary_image.jpg"
        try:
            if source_path.resolve() != target_path.resolve():
                shutil.copy2(source_path, target_path)
            if job.metadata.get("summary_image_is_temp") and source_path.resolve() != target_path.resolve():
                source_path.unlink(missing_ok=True)
            job.metadata["summary_image_path"] = str(target_path)
            job.metadata["summary_image_is_temp"] = False
        except OSError as error:
            logger.warning("Failed to persist summary image into archive %s: %s", archive_directory, error)

    @staticmethod
    def _encode_summary_image_data_url(image_path: str | None) -> str | None:
        if not isinstance(image_path, str) or not image_path.strip():
            return None
        path = Path(image_path)
        if not path.is_file():
            return None
        try:
            raw = path.read_bytes()
        except OSError:
            return None
        if not raw:
            return None
        encoded = base64.b64encode(raw).decode("ascii")
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            mime_type = "image/png"
        elif raw.startswith(b"\xff\xd8\xff"):
            mime_type = "image/jpeg"
        elif raw.startswith((b"GIF87a", b"GIF89a")):
            mime_type = "image/gif"
        elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
            mime_type = "image/webp"
        else:
            detected, _encoding = mimetypes.guess_type(path.name)
            mime_type = detected if detected and detected.startswith("image/") else "image/jpeg"
        return f"data:{mime_type};base64,{encoded}"

    @staticmethod
    def _should_fallback_to_text_only(error: SummaryProviderError) -> bool:
        message = str(error).lower()
        if "http 413" in message or any(
            marker in message
            for marker in ("payload too large", "request entity too large", "request body too large")
        ):
            return True
        image_error = any(
            marker in message
            for marker in ("image", "vision", "multimodal", "input_image", "image_url", "图片", "画面")
        )
        return image_error and any(
            marker in message
            for marker in ("http 400", "http 415", "http 422", "unsupported", "not supported", "rejected", "invalid")
        )

    def _summarize_with_ai(
        self,
        content: ContentItem,
        run: AnalysisRun,
        chunks: tuple,
        strength: SummaryStrength,
        template: str | None = None,
        material_level: str = "M2",
        summary_image_path: str | None = None,
        summary_image_paths: tuple[str, ...] = (),
        storyboard_index: tuple[dict[str, object], ...] = (),
        metadata_sink: dict[str, object] | None = None,
        video_cover_only: bool = False,
        xhs_video: bool = False,
        xhs_voiceover_available: bool | None = None,
    ):
        if material_level == "M0":
            raise SummaryGenerationError("M0 材料不足，不能生成正文总结")
        snapshot = run.settings_snapshot
        prompt = str(snapshot.get("summary_prompt") or DEFAULT_SUMMARY_PROMPT).strip()
        expected_prompt_hash = snapshot.get("summary_prompt_hash")
        if expected_prompt_hash and prompt_hash(prompt) != expected_prompt_hash:
            raise SummaryGenerationError("任务使用的总结 Prompt 快照已损坏，不能继续生成总结")
        if material_level == "M1":
            prompt += (
                "\n\n本次材料等级为 M1：只覆盖当前已处理的部分材料。明确写出已覆盖范围和缺口，"
                "不得把部分内容写成全片或全文结论。"
            )
        extra_instruction = str(snapshot.get("extra_instruction") or "").strip()
        if extra_instruction:
            prompt += (
                "\n\n本次补充要求：输出语言、篇幅、结构或侧重点与默认要求冲突时，"
                "以本次补充要求为准。总结中的事实仍须以来源材料为依据。\n"
                f"{extra_instruction}"
            )

        skill_content: str | None = None
        skill_snapshot = snapshot.get("summary_skill") or {}
        if skill_snapshot:
            skill_path = str(skill_snapshot.get("path") or "")
            try:
                skill = load_skill_document(self.skills_root, skill_path)
            except SkillFileError as error:
                raise SummaryGenerationError(f"总结使用的 Skill 文件不可用：{error}") from error
            expected_skill_hash = str(skill_snapshot.get("sha256") or "")
            if expected_skill_hash and skill.sha256 != expected_skill_hash:
                raise SummaryGenerationError(f"总结使用的 Skill 文件已发生变化：{skill.path}")
            skill_content = skill.content

        summarizer = OpenAICompatibleSummarizer(self._summary_settings_for_run(run))
        kwargs: dict[str, object] = {
            "chunks": chunks,
            "title": content.title,
            "strength": strength,
            "prompt": prompt,
            "skill": skill_content,
        }
        if content.kind in {ContentKind.ARTICLE, ContentKind.IMAGE, ContentKind.PDF}:
            kwargs["text_material"] = True
        if content.kind is ContentKind.IMAGE and not chunks:
            kwargs["image_only"] = True
        if video_cover_only:
            kwargs["video_cover_only"] = True
        if xhs_video:
            kwargs["xhs_video"] = True
            kwargs["xhs_voiceover_available"] = xhs_voiceover_available
        if template is not None:
            get_summary_template(template)
            kwargs["template"] = template
        style_id = snapshot.get("summary_style") or "general"
        if style_id != "general":
            kwargs["style"] = style_id

        entries_by_sheet: dict[int, list[dict[str, object]]] = {}
        for entry in storyboard_index:
            sheet_no = entry.get("sheet_no")
            if isinstance(sheet_no, int):
                entries_by_sheet.setdefault(sheet_no, []).append(entry)

        sheets = []
        for sheet_no, path in enumerate(summary_image_paths, 1):
            encoded = self._encode_summary_image_data_url(path)
            if encoded is not None:
                entries = entries_by_sheet.get(sheet_no, [])
                start = min((float(item["start_seconds"]) for item in entries), default=float(sheet_no))
                end = max((float(item["end_seconds"]) for item in entries), default=start)
                dwell = max(
                    (float(item["end_seconds"]) - float(item["start_seconds"]) for item in entries),
                    default=0.0,
                )
                sheets.append(((start + end) / 2, dwell, sheet_no, encoded))
        sheets.sort(key=lambda item: item[0])
        cover = self._encode_summary_image_data_url(summary_image_path) if summary_image_path else None
        sizes = [len(encoded.partition(",")[2]) for _, _, _, encoded in sheets]
        if cover and (
            len(sheets) + 1 > MAX_SHEETS_PER_REQUEST
            or sum(sizes) + len(cover.partition(",")[2]) > MAX_BASE64_BYTES
        ):
            cover = None
        for limit in range(min(len(sheets), MAX_SHEETS_PER_REQUEST), -1, -1):
            kept = timeline_indices(sheets, limit, timestamp=lambda item: item[0], dwell=lambda item: item[1])
            if sum(sizes[index] for index in kept) <= MAX_BASE64_BYTES:
                break
        image_data_urls = tuple(sheets[index][3] for index in kept) + ((cover,) if cover else ())
        if not chunks and not image_data_urls:
            if metadata_sink is not None:
                metadata_sink["summary_image_used"] = False
                metadata_sink["material_source"] = "source_preview"
            return None
        if image_data_urls:
            kwargs["image_data_urls"] = image_data_urls
            kwargs["storyboard_index"] = tuple(
                {**entry, "sheet_no": number}
                for number, index in enumerate(kept, 1)
                for entry in entries_by_sheet.get(sheets[index][2], ())
            )
            if metadata_sink is not None:
                metadata_sink["summary_image_used"] = True

        try:
            return summarizer.summarize_chunks(**kwargs)
        except SummaryProviderError as error:
            if image_data_urls and self._should_fallback_to_text_only(error):
                if not chunks:
                    message = (
                        "总结模型不支持图片理解，无法生成可靠的图片总结。"
                        if content.kind is ContentKind.IMAGE
                        else "总结模型不支持图片理解，无法生成封面预览。"
                        if video_cover_only
                        else "总结模型不支持图片理解，无法生成可靠的画面总结。"
                    )
                    if metadata_sink is not None:
                        metadata_sink["summary_image_used"] = False
                        metadata_sink["summary_image_fallback"] = "model_unsupported_image"
                    raise SummaryVisualUnavailable(message) from error
                logger.warning(
                    "Summary model rejected image input for %s, falling back to text-only: %s",
                    content.id,
                    redact_log_text(str(error)),
                )
                if metadata_sink is not None:
                    metadata_sink["summary_image_used"] = False
                    metadata_sink["summary_image_fallback"] = "model_unsupported_image"
                    metadata_sink["vision"] = "failed"
                kwargs.pop("image_data_urls", None)
                kwargs.pop("storyboard_index", None)
                if not chunks:
                    if metadata_sink is not None:
                        metadata_sink["material_source"] = "source_preview"
                    return None
                return summarizer.summarize_chunks(**kwargs)
            raise

    def generate_partial_summary(
        self,
        content_id: str,
        *,
        start_seconds: float,
        end_seconds: float,
        template: str,
        chapter_title: str | None = None,
    ):
        if end_seconds <= start_seconds:
            raise ValueError("局部总结结束时间必须大于开始时间")
        entry = self.store.get_history_entry(content_id)
        transcript_path = entry.job.metadata.get("transcript_path")
        if not isinstance(transcript_path, str) or not Path(transcript_path).is_file():
            archive_path = entry.job.metadata.get("archive_path")
            if isinstance(archive_path, str):
                candidate = Path(archive_path) / "transcript.json"
                transcript_path = str(candidate) if candidate.is_file() else None
        if not isinstance(transcript_path, str) or not Path(transcript_path).is_file():
            raise RuntimeError("当前任务没有可用于局部生成的转写材料")
        try:
            transcript = transcript_from_dict(
                json.loads(Path(transcript_path).read_text(encoding="utf-8"))
            )
        except (OSError, ValueError, TypeError) as error:
            raise RuntimeError("转写材料损坏，无法进行局部生成") from error
        selected = tuple(
            segment
            for segment in transcript.segments
            if segment.end_seconds > start_seconds and segment.start_seconds < end_seconds
        )
        if not selected:
            raise ValueError("指定范围没有可用的转写材料")
        partial_transcript = Transcript(
            transcript.language,
            transcript.source_kind,
            transcript.engine,
            tuple(
                TranscriptSegment(
                    max(0.0, segment.start_seconds),
                    segment.end_seconds,
                    segment.text,
                    segment.speaker,
                )
                for segment in selected
            ),
            version=transcript.version,
        )
        chunks = chunk_transcript(
            partial_transcript,
            max_tokens=int(entry.run.settings_snapshot.get("max_chunk_tokens", 800)),
        )
        template_info = get_summary_template(template)
        summary = self._summarize_with_ai(
            entry.content,
            entry.run,
            chunks,
            SummaryStrength(
                entry.run.settings_snapshot.get(
                    "strength", SummaryStrength.STANDARD.value
                )
            ),
            template=template_info.id,
            material_level="M1",
        )
        versions = self.store.list_summary_versions(content_id)
        parent_version_id = versions[0].id if versions else None
        return self.store.create_summary_version(
            content_id,
            summary.markdown,
            template=template_info.id,
            origin="partial",
            parent_version_id=parent_version_id,
            chapter_title=chapter_title,
            source_start_seconds=start_seconds,
            source_end_seconds=end_seconds,
            summary_strength=entry.run.settings_snapshot.get("strength"),
            summary_style=entry.run.settings_snapshot.get("summary_style"),
            material_level="M1",
            source_version=transcript.version,
            source_scope={"start_seconds": start_seconds, "end_seconds": end_seconds},
            processed_source_refs=[
                f"transcript:segment:{ordinal}"
                for ordinal, segment in enumerate(transcript.segments, start=1)
                if segment.end_seconds > start_seconds and segment.start_seconds < end_seconds
            ],
            provider=str(entry.run.settings_snapshot.get("summary_provider") or "unknown"),
            model=str(entry.run.settings_snapshot.get("model") or "unknown"),
            prompt_version=entry.run.prompt_version,
        )
    def _checkpoint_path(self, job: Job, name: str) -> Path:
        directory = Path(
            job.metadata.get("checkpoint_dir")
            or (self.archive_root / ".checkpoints" / job.id)
        )
        directory.mkdir(parents=True, exist_ok=True)
        return directory / f"{name}.json"

    def _write_checkpoint(self, job: Job, name: str, value: object) -> None:
        path = self._checkpoint_path(job, name)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        job.metadata[f"{name}_path"] = str(path)
        job.metadata["checkpoint_saved_at"] = datetime.now(UTC).isoformat()

    def _read_checkpoint(self, job: Job, name: str) -> object | None:
        raw_path = job.metadata.get(f"{name}_path")
        path = Path(raw_path) if isinstance(raw_path, str) else self._checkpoint_path(job, name)
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise RuntimeError(f"阶段性产物 {name} 已损坏，无法恢复") from error

    def _chunks_to_dict(self, chunks: tuple) -> list[dict[str, object]]:
        return [
            {
                "ordinal": chunk.ordinal,
                "start_seconds": chunk.start_seconds,
                "end_seconds": chunk.end_seconds,
                "text": chunk.text,
                "text_hash": chunk.text_hash,
                "token_count": chunk.token_count,
                "chapter_title": chunk.chapter_title,
            }
            for chunk in chunks
        ]

    def _chunks_from_dict(self, value: object, *, allow_empty: bool = False) -> tuple:
        if not isinstance(value, list):
            raise RuntimeError("分段阶段性产物格式无效，无法恢复")
        from app.domain.models import Chunk

        chunks = tuple(Chunk(**item) for item in value if isinstance(item, dict))
        if not chunks and not allow_empty:
            raise RuntimeError("分段阶段性产物没有内容，无法恢复")
        return chunks

    def _summary_to_dict(self, summary: SummaryResult) -> dict[str, object]:
        return {
            "markdown": summary.markdown,
            "overview": summary.overview,
            "key_points": list(getattr(summary, "key_points", ())),
        }

    def _summary_from_dict(self, value: object) -> SummaryResult | None:
        if not isinstance(value, dict):
            raise RuntimeError("总结阶段性产物格式无效，无法恢复")
        markdown = str(value.get("markdown") or "")
        if contains_summary_draft(markdown):
            return None
        return SummaryResult(
            markdown=markdown,
            overview=str(value.get("overview") or ""),
            key_points=tuple(str(item) for item in value.get("key_points", []) if item),
        )

    def run(self, job_id: str, transcript: Transcript | None, *, acquire_source=None) -> None:
        """Advance a job and reuse persisted checkpoints after a restart."""

        vision_executor = None
        vision_future = None
        vision_workspace = None
        vision_cancel_event = None
        vision_enabled = False
        vision_deadline = None
        vision_timer = None
        storyboard_output = None
        xhs_caption_transcript = None
        try:
            job = self.store.get_job(job_id)
            if job.state in {
                JobState.CANCELLED,
                JobState.COMPLETED,
                JobState.PAUSED,
                JobState.FAILED,
            }:
                return
            if "resume_checkpoint" in job.metadata:
                candidate = job.metadata.get("resume_checkpoint")
                resume_checkpoint = candidate if isinstance(candidate, str) else None
            else:
                resume_checkpoint = job.checkpoint
            job.claim("local-worker", lease_seconds=300)
            job.metadata["active_stage"] = "queue"
            self.store.save_job(job)
            run = self.store.get_analysis_run(job.analysis_run_id)
            content = self.store.get_content(run.content_id)
            caption_snapshot = job.metadata.get("xhs_caption_transcript")
            if (
                job.metadata.get("xhs_video_note")
                and isinstance(caption_snapshot, dict)
            ):
                try:
                    xhs_caption_transcript = transcript_from_dict(caption_snapshot)
                except (TypeError, ValueError):
                    xhs_caption_transcript = None
            if transcript is not None and transcript.source_kind == "xhs_video":
                xhs_caption_transcript = None
            elif (
                job.metadata.get("xhs_video_note")
                and transcript is not None
            ):
                if xhs_caption_transcript is None:
                    xhs_caption_transcript = transcript
                    job.metadata["xhs_caption_transcript"] = transcript_to_dict(transcript)
                transcript = None
            vision_enabled = (
                bool(run.settings_snapshot.get("vision_enabled"))
                and (
                    content.kind is ContentKind.VIDEO
                    or (
                        content.source.platform is SourcePlatform.XIAOHONGSHU
                        and bool(
                            job.metadata.get("xhs_video_url")
                            or job.metadata.get("vision_video_path")
                            or job.metadata.get("storyboard_reuse")
                        )
                    )
                    or bool(job.metadata.get("storyboard_reuse"))
                )
            )
            xhs_video_pending = (
                job.metadata.get("source_platform") == SourcePlatform.XIAOHONGSHU.value
                and job.metadata.get("deferred_link")
                and bool(job.metadata.get("xhs_video_url"))
            )
            if vision_enabled:
                storyboard_output = self._storyboard_from_reuse(
                    job.metadata.get("storyboard_reuse")
                )
                if storyboard_output is not None:
                    job.metadata["vision"] = "reused"
                else:
                    job.metadata.pop("storyboard_reuse", None)

            def start_vision_stage() -> None:
                nonlocal vision_executor, vision_future, vision_workspace, vision_cancel_event, vision_deadline, vision_timer
                if not vision_enabled or vision_future is not None or storyboard_output is not None:
                    return
                if vision_workspace is None:
                    vision_workspace = TemporaryDirectory(prefix=VISION_TEMP_PREFIX)
                if vision_executor is None:
                    vision_executor = ThreadPoolExecutor(
                        max_workers=1, thread_name_prefix="video-vision"
                    )
                if vision_cancel_event is None:
                    vision_cancel_event = Event()
                job.metadata["vision"] = "running"
                self.store.save_job(job)
                duration = float(content.duration_seconds or 0.0)
                budget = min(180.0, max(45.0, duration * 0.08))
                vision_deadline = monotonic() + budget
                vision_timer = Timer(budget, vision_cancel_event.set)
                vision_timer.daemon = True
                vision_timer.start()
                vision_future = vision_executor.submit(
                    self._prepare_vision_input,
                    job,
                    job.metadata.get("vision_video_path") or job.metadata.get("source_path"),
                    job.metadata.get("source_url"),
                    Path(vision_workspace.name),
                    vision_cancel_event,
                )

            check = summary_configuration_check(self.store)
            if check.blocking:
                job.metadata["failure"] = dict(
                    stage="queue", type=check.code, reason=check.message,
                    suggestion=check.action, action="settings",
                )
                self.store.save_job(job)
                raise SummaryGenerationError(check.message)
            if run.settings_snapshot.get("summary_config"):
                try:
                    self._summary_settings_for_run(run)
                except SummaryGenerationError as error:
                    job.metadata["failure"] = dict(
                        stage="queue",
                        type="summary_not_configured",
                        reason=str(error),
                        suggestion="请在设置页检查总结配置后重试",
                        action="settings",
                    )
                    self.store.save_job(job)
                    raise
            if resume_checkpoint is None:
                job.update_progress(max(job.progress, 10), checkpoint="source_ready")
            else:
                # Keep the committed checkpoint visible while the resumed
                # attempt re-enters the pipeline.  Each subsequent stage
                # writes its own in-progress marker through ``_advance``.
                job.update_progress(max(job.progress, 10), checkpoint=resume_checkpoint)
            self.store.save_job(job)
            self._assert_current_attempt(job)
            self._set_run_status(job.analysis_run_id, "processing")
            # 认领即进入取材：取源是网络操作，可能持续几十秒；这期间不能一直显示排队中。
            if job.state is JobState.QUEUED:
                job.transition(JobState.ACQUIRING)
            job.metadata["active_stage"] = "source"
            self.store.save_job(job)
            vision_asr_engine = (
                (run.settings_snapshot.get("asr_config") or {}).get("engine")
                or run.settings_snapshot.get("asr_engine")
                or self.store.get_setting("asr_engine")
                or "cloud"
            )
            vision_cloud_ready = cloud_asr_ready(self.store)
            vision_local_ready = local_asr_ready(
                self.store,
                self.asr_model_root,
                runtime_root=self.asr_runtime_root,
            )
            vision_can_parallelize = (
                vision_asr_engine != "local" and vision_cloud_ready
            )
            if job.metadata.get("deferred_link"):
                source = acquire_source(job, transcript)
                try:
                    self._assert_current_attempt(job)
                except (WorkflowPaused, WorkflowCancelled):
                    if source.audio_is_temp:
                        cleanup_temporary_audio(source.audio_path)
                    if getattr(source, "summary_image_is_temp", False) and getattr(source, "summary_image_path", None):
                        try:
                            Path(source.summary_image_path).unlink(missing_ok=True)
                        except OSError:
                            pass
                    raise
                transcript = source.transcript
                job.metadata.update({
                    "deferred_link": False,
                    "source_url": source.source_url,
                    "source_bvid": source.source_bvid,
                    "source_cid": source.source_cid,
                    "source_kind": transcript.source_kind if transcript else None,
                    "source_note": source.source_note,
                    "acquisition_method": source.acquisition_method,
                    "source_path": source.source_path,
                    "audio_path": source.audio_path,
                    "audio_is_temp": source.audio_is_temp,
                    "summary_image_path": source.summary_image_path,
                    "summary_image_is_temp": source.summary_image_is_temp,
                    "summary_image_meta": source.summary_image_meta,
                    "summary_image_fallback": source.summary_image_fallback,
                })
                if transcript is not None:
                    self._write_checkpoint(job, "transcript", transcript_to_dict(transcript))
                    job.metadata["resume_checkpoint"] = "transcript_ready"
                self.store.save_job(job)
            content = self.store.get_content(run.content_id)
            if (
                vision_enabled
                and xhs_video_pending
                and vision_future is None
                and job.metadata.get("vision") not in {"failed", "skipped_oversize"}
            ):
                start_vision_stage()
            visual_mode = job.metadata.get("visual_only_mode")
            if transcript is None and content.kind is ContentKind.IMAGE:
                visual_mode = "image_only"
                transcript = Transcript(
                    language=run.settings_snapshot.get("language"),
                    source_kind="image_only",
                    engine=None,
                    segments=(),
                    source_coverage_complete=True,
                )
            elif transcript is None and content.kind is ContentKind.VIDEO and not job.metadata.get("audio_path"):
                visual_mode = (
                    "video_cover"
                    if self._encode_summary_image_data_url(job.metadata.get("summary_image_path"))
                    else "video_unavailable"
                )
                job.metadata["video_cover_fallback_reason"] = (
                    "video_audio_unavailable" if visual_mode == "video_cover"
                    else "video_audio_and_cover_unavailable"
                )
                transcript = Transcript(
                    language=run.settings_snapshot.get("language"),
                    source_kind="video_cover_preview",
                    engine=None,
                    segments=(),
                )
            if visual_mode:
                job.metadata["visual_only_mode"] = visual_mode
                self.store.save_job(job)
            if transcript is None and resume_checkpoint in {"transcript_ready", "chunks_ready", "summary_ready"}:
                saved_transcript = self._read_checkpoint(job, "transcript")
                if saved_transcript is not None:
                    transcript = transcript_from_dict(saved_transcript)
                    if transcript.source_kind == "xhs_video":
                        xhs_caption_transcript = None
                    job.metadata["source_kind"] = transcript.source_kind
                    job.metadata.setdefault("stage_results", {})["transcription"] = "reused"
            if vision_enabled and not xhs_video_pending and (
                transcript is not None
                or vision_can_parallelize
                or not (vision_cloud_ready or vision_local_ready)
                or not job.metadata.get("audio_path")
            ):
                start_vision_stage()
            stats = _asr_stats(job)
            if visual_mode:
                stats["asr_skipped"] = True
                stats["asr_skipped_reason"] = visual_mode
                stats["asr_fallback_reason"] = job.metadata.get("video_cover_fallback_reason")
                stats["asr_elapsed_seconds"] = 0.0
                stats["asr_rtf"] = 0.0
                stats["phase_seconds"]["asr"] = 0.0
                stats["phase_seconds"]["merge"] = 0.0
            elif transcript is not None:
                subtitle_hit = _is_subtitle_source(transcript.source_kind)
                stats["subtitle_hit"] = subtitle_hit
                stats["asr_skipped"] = True
                stats["asr_skipped_reason"] = (
                    "subtitle_hit" if subtitle_hit else "existing_transcript"
                )
                stats["asr_fallback_reason"] = None
                stats["asr_elapsed_seconds"] = 0.0
                stats["asr_rtf"] = 0.0
                stats["phase_seconds"]["asr"] = 0.0
                stats["phase_seconds"]["merge"] = 0.0
            elif job.metadata.get("audio_path"):
                stats["asr_skipped"] = False
                stats["asr_skipped_reason"] = None
                stats["asr_fallback_reason"] = "subtitle_unavailable"

            job = self._advance(job, JobState.EXTRACTING, 25, "text_loaded")
            effective_engine = (
                (run.settings_snapshot.get("asr_config") or {}).get("engine")
                or run.settings_snapshot.get("asr_engine")
                or self.store.get_setting("asr_engine")
                or "cloud"
            )
            selected_asr_ready = (
                local_asr_ready(
                    self.store,
                    self.asr_model_root,
                    runtime_root=self.asr_runtime_root,
                )
                if effective_engine == "local"
                else cloud_asr_ready(self.store)
                or local_asr_ready(
                    self.store,
                    self.asr_model_root,
                    runtime_root=self.asr_runtime_root,
                )
            )
            if transcript is None and not selected_asr_ready and not vision_enabled:
                if xhs_caption_transcript is not None:
                    transcript = _merge_xhs_video_transcript(
                        xhs_caption_transcript,
                        None,
                    )
                    xhs_caption_transcript = None
                    stats["asr_skipped"] = True
                    stats["asr_skipped_reason"] = "asr_unconfigured_caption_fallback"
                elif content.kind is ContentKind.VIDEO and not job.metadata.get("audio_path"):
                    visual_mode = (
                        "video_cover"
                        if self._encode_summary_image_data_url(job.metadata.get("summary_image_path"))
                        else "video_unavailable"
                    )
                    job.metadata["visual_only_mode"] = visual_mode
                    job.metadata["video_cover_fallback_reason"] = (
                        "asr_not_configured" if visual_mode == "video_cover"
                        else "asr_not_configured_and_cover_unavailable"
                    )
                    stats["asr_skipped"] = True
                    stats["asr_skipped_reason"] = visual_mode
                    stats["asr_fallback_reason"] = job.metadata["video_cover_fallback_reason"]
                    transcript = Transcript(
                        language=run.settings_snapshot.get("language"),
                        source_kind="video_cover_preview",
                        engine=None,
                        segments=(),
                    )
                    self.store.save_job(job)
                elif content.kind is not ContentKind.VIDEO:
                    raise WorkflowAsrError(
                        JobErrorCode.ASR_CLOUD_NOT_CONFIGURED,
                        "未取得可用字幕，且未配置可用的语音识别",
                    )
            job = self._advance(job, JobState.TRANSCRIBING, 40, "transcribing")
            cloud_vision_join = (
                transcript is None and vision_future is not None and vision_can_parallelize
            )
            xhs_material = job.metadata.get("xhs_video_material")
            audio_unavailable = (
                isinstance(xhs_material, dict)
                and xhs_material["asr_status"] in {"no_speech", "failed"}
                and not job.metadata.get("audio_path")
            )
            if transcript is None and not audio_unavailable and (
                selected_asr_ready or (not vision_enabled and not job.metadata.get("xhs_video_note"))
            ):
                with self.asr_operation_lock:
                    try:
                        transcript = self._transcribe(job)
                    except (WorkflowPaused, WorkflowCancelled):
                        raise
                    except Exception as error:
                        material = job.metadata.get("xhs_video_material")
                        if isinstance(material, dict):
                            material["asr_status"] = (
                                "unavailable" if isinstance(error, WorkflowAsrError) and error.code in {
                                    JobErrorCode.ASR_CLOUD_NOT_CONFIGURED,
                                    JobErrorCode.ASR_LOCAL_MODEL_NOT_INSTALLED,
                                    JobErrorCode.ASR_RUNTIME_UNAVAILABLE,
                                } else "failed"
                            )
                            self.store.save_job(job)
                        if not job.metadata.get("xhs_video_note"):
                            raise
                        logger.warning(
                            "XHS video ASR failed; checking remaining evidence for %s: %s",
                            content.id,
                            redact_log_text(str(error)),
                        )
                        job.metadata["xhs_video_asr_fallback"] = "caption"
            if vision_enabled and vision_future is None and job.metadata.get("vision") not in {"failed", "skipped_oversize"}:
                start_vision_stage()
            if vision_enabled and vision_future is not None:
                try:
                    vision_result = self._complete_vision_stage(
                        job,
                        transcript,
                        float(content.duration_seconds or 0.0),
                        Path(vision_workspace.name),
                        vision_executor,
                        vision_future,
                        vision_cancel_event,
                        min(vision_deadline, monotonic() + 45.0) if cloud_vision_join else vision_deadline,
                    )
                    storyboard_output = vision_result.storyboard
                    job.metadata["vision"] = vision_result.status
                    if storyboard_output is not None:
                        job.metadata["storyboard_manifest"] = storyboard_output.manifest
                        job.metadata["storyboard_paths"] = [
                            str(path) for path in storyboard_output.image_paths
                        ]
                except (FutureTimeoutError, VisionWorkerCancelled):
                    vision_cancel_event.set()
                    job.metadata["vision"] = "timeout_skipped"
                except (WorkflowPaused, WorkflowCancelled):
                    raise
                except Exception as error:
                    job.metadata["vision"] = "failed"
                    logger.warning(
                        "Vision stage failed for %s: %s",
                        content.id,
                        redact_log_text(str(error)),
                    )
                vision_timer.cancel()
                vision_executor.shutdown(wait=True, cancel_futures=True)
                vision_executor = None
                if not vision_cancel_event.is_set() and vision_workspace is not None:
                    shutil.rmtree(Path(vision_workspace.name) / "download", ignore_errors=True)
                self.store.save_job(job)
            if job.metadata.get("xhs_video_note"):
                if transcript is not None:
                    if transcript.source_kind == "xhs_video":
                        voiceover_available = any(
                            segment.text.strip().startswith("【视频口播】")
                            for segment in transcript.segments
                        )
                    else:
                        voiceover_available = (
                            transcript.source_kind == "asr"
                            and any(segment.text.strip() for segment in transcript.segments)
                        )
                    job.metadata["xhs_voiceover_available"] = voiceover_available
                else:
                    job.metadata.setdefault("xhs_voiceover_available", False)
            material = job.metadata.get("xhs_video_material")
            if isinstance(material, dict):
                if material["asr_status"] == "pending":
                    if job.metadata.get("xhs_video_asr_fallback"):
                        material["asr_status"] = "failed"
                    elif transcript is not None and transcript.source_kind == "asr":
                        material["asr_status"] = "transcribed" if job.metadata.get("xhs_voiceover_available") else "no_speech"
                    else:
                        material["asr_status"] = "unavailable"
                if material["vision_status"] == "pending":
                    material["vision_status"] = (
                        "ready" if storyboard_output is not None and storyboard_output.image_paths
                        else "failed"
                    )
                self.store.save_job(job)
            if xhs_caption_transcript is not None:
                transcript = _merge_xhs_video_transcript(
                    xhs_caption_transcript,
                    transcript,
                )
                xhs_caption_transcript = None
                job.metadata.pop("xhs_caption_transcript", None)
            if job.metadata.get("xhs_video_note") and not (
                (transcript is not None and any(segment.text.strip() for segment in transcript.segments))
                or (storyboard_output is not None and storyboard_output.image_paths)
            ):
                job.metadata["failure"] = {
                    "stage": "source", "type": "xhs_video_material_insufficient",
                    "reason": "没有可总结的视频内容",
                    "suggestion": "请检查口播转写或重新导入并开启画面识别",
                    "action": "change_source",
                }
                self.store.save_job(job)
                raise SummaryGenerationError("没有可总结的视频内容")
            if transcript is None and vision_enabled:
                if storyboard_output is None or not storyboard_output.image_paths:
                    if job.metadata.get("vision") != "skipped":
                        raise SummaryGenerationError("未取得可用字幕，且未能提取可用画面。请检查视频来源后重试。")
                    raise WorkflowAsrError(
                        JobErrorCode.ASR_CLOUD_NOT_CONFIGURED,
                        "未取得可用字幕，且未能提取可用画面。请配置 ASR，或检查视频来源后重试。",
                    )
                transcript = Transcript(
                    content.language,
                    "vision_only",
                    "vision",
                    (),
                )
            if (
                vision_enabled
                and not transcript.segments
                and storyboard_output is not None
                and storyboard_output.image_paths
            ):
                job.metadata["material_source"] = "vision_only"
            if transcript is None:
                raise WorkflowAsrError(
                    JobErrorCode.ASR_CLOUD_NOT_CONFIGURED,
                    "未取得可用字幕，且未配置可用的语音识别",
                )
            self._assert_current_attempt(job)
            if (
                content.kind is ContentKind.VIDEO
                and transcript.source_kind == "asr"
                and not transcript.segments
            ):
                visual_mode = (
                    "video_cover"
                    if self._encode_summary_image_data_url(job.metadata.get("summary_image_path"))
                    else "video_unavailable"
                )
                job.metadata["visual_only_mode"] = visual_mode
                job.metadata["video_cover_fallback_reason"] = (
                    "asr_no_speech" if visual_mode == "video_cover"
                    else "asr_no_speech_and_cover_unavailable"
                )
                stats["asr_fallback_reason"] = job.metadata["video_cover_fallback_reason"]
            # 两条 ASR 路径（faster-whisper 单次、云端）都要记录
            # 「跑通了但没有文本」，否则 M0 只能落到通用空态，分不清是否无人声。
            # 字幕源空段落不算无语音，仍走通用空态。
            job.metadata["asr_no_speech"] = (
                transcript.source_kind == "asr" and not transcript.segments
            )
            self._write_checkpoint(job, "transcript", transcript_to_dict(transcript))
            results = job.metadata.setdefault("stage_results", {})
            if "transcription" not in results:
                results["transcription"] = "skipped" if stats.get("asr_skipped") else "completed"
            job.update_progress(max(job.progress, 45), checkpoint="transcript_ready")
            self._assert_current_attempt(job)
            self.store.save_job(job)
            run = self.store.get_analysis_run(job.analysis_run_id)
            content = self.store.get_content(run.content_id)
            if (
                content.kind is ContentKind.VIDEO
                and job.metadata.get("xhs_video_note")
                and any(
                    segment.text.strip().startswith("【笔记配文】")
                    for segment in transcript.segments
                )
            ):
                material_level = "M1"
            elif content.kind is ContentKind.IMAGE:
                material_level = "M2" if visual_mode == "image_only" and job.metadata.get("summary_image_path") else "M0"
            elif visual_mode == "video_cover":
                material_level = "M1"
            elif visual_mode == "video_unavailable" and not (
                storyboard_output is not None and storyboard_output.image_paths
            ):
                material_level = "M0"
            elif content.kind is ContentKind.VIDEO:
                if (
                    job.metadata.get("xhs_video_note")
                    and transcript.source_kind == "xhs_video"
                    and transcript.segments
                    and content.duration_seconds is None
                ):
                    material_level = "M1"
                else:
                    material_level = _validate_video_transcript(
                        transcript, content.duration_seconds
                    )
                if storyboard_output is not None and storyboard_output.image_paths:
                    material_level = "M1"
            else:
                material_level = (
                    "M2" if transcript.segments and transcript.source_coverage_complete is True
                    else "M1" if transcript.segments else "M0"
                )
            summary_strength = SummaryStrength(
                run.settings_snapshot.get("strength", SummaryStrength.STANDARD.value)
            )
            job.metadata["material_level"] = material_level
            job.metadata["summary_strength"] = (
                None if material_level == "M0" else summary_strength.value
            )
            self.store.save_job(job)

            job = self._advance(job, JobState.CHUNKING, 55, "chunking")
            chunk_limit = int(run.settings_snapshot["max_chunk_tokens"])
            chunks = None
            if resume_checkpoint in {"chunks_ready", "summary_ready"}:
                saved_chunks = self._read_checkpoint(job, "chunks")
                if saved_chunks is not None:
                    chunks = self._chunks_from_dict(
                        saved_chunks,
                        allow_empty=bool(
                            job.metadata.get("visual_only_mode")
                            or job.metadata.get("material_source") == "vision_only"
                        ),
                    )
                    job.metadata.setdefault("stage_results", {})["chunking"] = "reused"
            if chunks is None:
                chunks = chunk_transcript(transcript, max_tokens=chunk_limit)
            self._assert_current_attempt(job)
            self._write_checkpoint(job, "chunks", self._chunks_to_dict(chunks))
            job.metadata.setdefault("stage_results", {}).setdefault("chunking", "completed")
            job.update_progress(max(job.progress, 60), checkpoint="chunks_ready")
            self._assert_current_attempt(job)
            self.store.save_job(job)

            job = self._advance(job, JobState.SUMMARIZING, 70, "summarizing")
            summary = None
            summary_started = monotonic()
            if resume_checkpoint == "summary_ready":
                saved_summary = self._read_checkpoint(job, "summary")
                if saved_summary is not None:
                    summary = self._summary_from_dict(saved_summary)
                    if summary is not None:
                        job.metadata.setdefault("stage_results", {})["summary"] = "reused"
            if summary is None:
                if material_level == "M0":
                    if content.kind is ContentKind.IMAGE:
                        empty_text = (
                            "图片下载失败，无法生成图像总结。"
                            if job.metadata.get("summary_image_fallback") == "image_download_failed"
                            else "图片材料不可用，无法生成图像总结。"
                        )
                    elif visual_mode == "video_unavailable":
                        empty_text = (
                            "未取得可用音轨，且封面不可用，无法识别该视频内容。"
                            if job.metadata.get("video_cover_fallback_reason") == "video_audio_and_cover_unavailable"
                            else "ASR 未取得语音内容，且封面不可用，无法识别该视频内容。"
                        )
                    else:
                        empty_text = (
                            "未检测到可转写的语音内容。本文无相关字幕。"
                            "该视频可能是纯音乐、纯画面或无人声演示；"
                            "可改用带字幕的来源，或手动补充正文。"
                            if job.metadata.get("asr_no_speech")
                            else "尚未取得可用正文材料。"
                        )
                    summary = SummaryResult(
                        markdown=f"# 来源预览\n\n## 材料\n\n{empty_text}",
                        overview=empty_text,
                        key_points=(),
                    )
                    job.metadata["summary_kind"] = "source_preview"
                else:
                    try:
                        summary = self._summarize_with_ai(
                            content,
                            run,
                            chunks,
                            summary_strength,
                            material_level=material_level,
                            summary_image_path=job.metadata.get("summary_image_path"),
                            summary_image_paths=(
                                tuple(str(path) for path in storyboard_output.image_paths)
                                if storyboard_output is not None
                                else ()
                            ),
                            storyboard_index=(
                                _storyboard_summary_index(storyboard_output.manifest, chunks)
                                if storyboard_output is not None
                                else ()
                            ),
                            metadata_sink=job.metadata,
                            video_cover_only=(
                                visual_mode == "video_cover"
                                and not (
                                    storyboard_output is not None
                                    and storyboard_output.image_paths
                                )
                            ),
                            xhs_video=bool(job.metadata.get("xhs_video_note")),
                            xhs_voiceover_available=(
                                bool(job.metadata.get("xhs_voiceover_available"))
                                if job.metadata.get("xhs_video_note")
                                else None
                            ),
                        )
                    except SummaryVisualUnavailable as error:
                        material_level = "M0"
                        job.metadata["material_level"] = material_level
                        job.metadata["summary_strength"] = None
                        job.metadata["summary_kind"] = "source_preview"
                        summary = SummaryResult(
                            markdown=f"# 来源预览\n\n## 材料\n\n{error}",
                            overview=str(error),
                            key_points=(),
                        )
                    except SummaryGenerationError:
                        raise
                    except Exception as error:
                        raise SummaryGenerationError(f"总结生成失败：{error}") from error
                    if summary is None:
                        material_level = "M0"
                        job.metadata["material_level"] = material_level
                        job.metadata["summary_strength"] = None
                        empty_text = "没有可用于总结的画面或转写。可改用带字幕的来源，或配置 ASR 后重试。"
                        summary = SummaryResult(
                            markdown=f"# 来源预览\n\n## 材料\n\n{empty_text}",
                            overview=empty_text,
                            key_points=(),
                        )
                        job.metadata["summary_kind"] = "source_preview"
            stats = _asr_stats(job)
            stats["phase_seconds"]["summary"] = max(0.0, monotonic() - summary_started)
            if not summary.markdown.strip():
                raise SummaryGenerationError("总结生成失败，未产生可用总结内容，请重试")
            if material_level == "M1" and job.metadata.get("material_source") == "vision_only":
                notice = "> 仅基于画面生成。语音未分析。"
                if notice not in summary.markdown:
                    summary = replace(summary, markdown=f"{summary.markdown.rstrip()}\n\n{notice}\n")
            self._assert_current_attempt(job)
            self._write_checkpoint(job, "summary", self._summary_to_dict(summary))
            summary_config = run.settings_snapshot.get("summary_config") or {}
            skill_snapshot = run.settings_snapshot.get("summary_skill") or {}
            if material_level != "M0" and not content.introduction and summary.markdown.strip():
                job.update_progress(max(job.progress, 80), checkpoint="introduction_generating")
                self._assert_current_attempt(job)
                self.store.save_job(job)
                try:
                    self._assert_current_attempt(job)
                    introduction = self._generate_introduction_with_ai(
                        content,
                        run,
                        summary.markdown,
                    )
                    content = self.store.update_content(
                        content.id,
                        introduction=introduction,
                    )
                except Exception as error:
                    # A short recognition phrase is optional metadata. Keep the
                    # saved summary and archive successful when this second AI
                    # request is unavailable; the library backfill can retry it.
                    logger.warning("AI introduction generation failed for %s: %s", content.id, error)
            job.metadata.setdefault("stage_results", {}).setdefault(
                "summary", "skipped" if material_level == "M0" else "completed"
            )
            job.update_progress(max(job.progress, 75), checkpoint="summary_ready")
            self._assert_current_attempt(job)
            self.store.save_job(job)
            if material_level != "M0":
                record_experience_event(self.store, "summary_success", entity_id=job.id)
            job = self._advance(job, JobState.ARCHIVING, 85, "archiving")
            record = build_record(
                content,
                tags=self.store.tag_names(content.id),
                model=str(run.settings_snapshot["model"]),
                prompt_version=run.prompt_version,
                transcript_source=transcript.source_kind,
                analyzed_at=datetime.now(UTC),
                asr_model=job.metadata.get("asr_model")
                or run.settings_snapshot.get("asr_engine"),
                analysis_mode="ai",
                summary_engine="openai-compatible",
                summary_provider=run.settings_snapshot.get("summary_provider"),
                summary_api_url=(
                    str(summary_config.get("api_url"))
                    if summary_config.get("api_url")
                    else None
                ),
                prompt_hash=run.settings_snapshot.get("summary_prompt_hash"),
                skill_path=skill_snapshot.get("path"),
                skill_hash=skill_snapshot.get("sha256"),
                confidence=None,
                summary_template=run.settings_snapshot.get("summary_template"),
                summary_style=run.settings_snapshot.get("summary_style"),
                summary_strength=(
                    None if material_level == "M0" else summary_strength.value
                ),
                material_level=material_level,
            )
            self._assert_current_attempt(job)
            if isinstance(material, dict):
                record["xhs_video_material"] = dict(material)
            paths = write_archive(
                self.archive_root,
                ArchiveBundle(
                    record=record,
                    summary_markdown=summary.markdown,
                    transcript=transcript_to_dict(transcript),
                    storyboard_manifest=(
                        storyboard_output.manifest
                        if storyboard_output is not None and storyboard_output.image_paths
                        else None
                    ),
                    storyboard_files=(
                        {
                            path.name: path
                            for path in storyboard_output.image_paths
                        }
                        if storyboard_output is not None and storyboard_output.image_paths
                        else None
                    ),
                ),
                batch_name=job.metadata.get("archive_batch_name"),
                item_number=job.metadata.get("archive_item_number"),
            )

            job.metadata["archive_path"] = str(paths.directory)
            if storyboard_output is not None and storyboard_output.image_paths:
                job.metadata["storyboard_manifest"] = storyboard_output.manifest
                job.metadata["storyboard_paths"] = [
                    str(paths.directory / "storyboard" / path.name)
                    for path in storyboard_output.image_paths
                ]
                job.metadata.pop("storyboard_reuse", None)
            self._persist_summary_image_to_archive(job, paths.directory)
            job.metadata["summary_preview"] = summary.overview
            self._assert_current_attempt(job)
            self.store.upsert_summary(
                content.id,
                summary.markdown,
                transcript_text="\n".join(segment.text for segment in transcript.segments),
                source_note=job.metadata.get("source_note"),
                processing_model=str(run.settings_snapshot.get("model") or ""),
            )
            if material_level != "M0" and (
                (self.store.get_setting("ai_tag_recommendation_enabled") or "false").lower()
                == "true"
            ):
                try:
                    self._assert_current_attempt(job)
                    job.metadata["tag_suggestions"] = self._generate_tag_suggestions(content, summary)
                except Exception:
                    # Suggestions are optional metadata; archive success must
                    # not be turned into a failed task when the tag provider
                    # is unavailable.
                    logger.warning("AI tag suggestion failed for %s", content.id, exc_info=True)
                    job.metadata["tag_suggestions"] = []
            else:
                job.metadata["tag_suggestions"] = []
            if material_level != "M0" and not job.metadata.get("summary_version_id"):
                self._assert_current_attempt(job)
                processed_source_refs = [
                    f"transcript:segment:{ordinal}"
                    for ordinal, _segment in enumerate(transcript.segments, start=1)
                ]
                storyboard_sheets = (
                    (storyboard_output.manifest.get("sheets") or [])
                    if storyboard_output is not None and job.metadata.get("summary_image_used")
                    else []
                )
                processed_source_refs.extend(
                    f"vision:sheet:{int(sheet['sheet_no']):02d}"
                    for sheet in storyboard_sheets
                    if isinstance(sheet, dict) and isinstance(sheet.get("sheet_no"), int)
                )
                vision_frames = [
                    frame
                    for sheet in storyboard_sheets
                    if isinstance(sheet, dict)
                    for frame in sheet.get("frames", [])
                    if isinstance(frame, dict)
                ]
                version = self.store.create_summary_version(
                    content.id,
                    summary.markdown,
                    template=str(
                        run.settings_snapshot.get("summary_template")
                        or DEFAULT_SUMMARY_TEMPLATE
                    ),
                    origin="original",
                    summary_strength=summary_strength.value,
                    summary_style=run.settings_snapshot.get("summary_style"),
                    material_level=material_level,
                    source_version=transcript.version,
                    source_scope={
                        "start_seconds": min(
                            (segment.start_seconds for segment in transcript.segments),
                            default=None,
                        ),
                        "end_seconds": max(
                            (segment.end_seconds for segment in transcript.segments),
                            default=None,
                        ),
                        "source_kind": transcript.source_kind,
                        "visual_start_seconds": min(
                            (float(frame.get("start_seconds") or 0.0) for frame in vision_frames),
                            default=None,
                        ),
                        "visual_end_seconds": max(
                            (float(frame.get("end_seconds") or 0.0) for frame in vision_frames),
                            default=None,
                        ),
                    },
                    processed_source_refs=processed_source_refs,
                    expected_source_refs=(
                        processed_source_refs if material_level == "M2" else None
                    ),
                    provider=str(run.settings_snapshot.get("summary_provider") or "unknown"),
                    model=str(run.settings_snapshot.get("model") or "unknown"),
                    prompt_version=run.prompt_version,
                )
                job.metadata["summary_version_id"] = version.id
            self._assert_current_attempt(job)
            job.transition(JobState.COMPLETED)
            stage_results = job.metadata.setdefault("stage_results", {})
            stage_results["archive"] = "completed"
            if self.on_archived is not None:
                stage_results.setdefault("embedding", "pending")
            job.update_progress(100, checkpoint="indexed")
            self.store.save_job(job)
            record_experience_event(self.store, "archive_success", entity_id=content.id)
            stale_jobs = self.store.clear_stale_asr_checkpoints(
                content.id,
                keep_job_id=job.id,
            )
            for stale_job in stale_jobs:
                self.discard_checkpoints(stale_job)
                if stale_job.metadata.get("audio_is_temp"):
                    cleanup_temporary_audio(stale_job.metadata.get("audio_path"))
            self._set_run_status(job.analysis_run_id, "completed")
            if self.on_archived is not None:
                try:
                    self.on_archived(content.id, job.id)
                except Exception:
                    logger.warning("Failed to enqueue async embedding for %s", content.id, exc_info=True)
        except (WorkflowPaused, WorkflowCancelled):
            return
        except Exception as error:
            try:
                self._assert_current_attempt(job)
            except (WorkflowPaused, WorkflowCancelled):
                return
            self._mark_failed(job_id, error)
        finally:
            try:
                latest = self.store.get_job(job_id)
            except LookupError:
                latest = None
            resumable_checkpoints = {"transcript_ready", "chunks_ready", "summary_ready"}
            if latest and latest.state is JobState.CANCELLED:
                # Cancellation is terminal for this attempt.  Do not leave
                # pending/processing ASR rows that an application restart
                # could accidentally reclaim.
                self.store.clear_asr_checkpoints(job_id)
            # R8：失败产物保留供 24 小时内续跑。判据用元数据的稳定断点，
            # 而非失败瞬间的 summarizing；超期由 retry 侧判据触发清理。
            failed_stable = (
                latest.metadata.get("resume_checkpoint")
                if latest and latest.state is JobState.FAILED
                else None
            )
            failed_keep = failed_stable in resumable_checkpoints and self._checkpoint_files_exist(
                latest.metadata.get("checkpoint_dir"), failed_stable
            )
            attempt_owner = bool(
                latest
                and latest.attempt == job.attempt
                and (
                    latest.worker_id == job.worker_id
                    or latest.state in {JobState.COMPLETED, JobState.CANCELLED, JobState.FAILED}
                )
            )
            if attempt_owner and latest and (
                latest.state in {JobState.COMPLETED, JobState.CANCELLED}
                or (latest.state is JobState.FAILED and not failed_keep)
            ):
                self.discard_checkpoints(latest)
            if attempt_owner and latest and latest.metadata.get("audio_is_temp"):
                keep_managed_audio = (
                    latest.state is JobState.FAILED
                    and bool(latest.metadata.get("managed_upload"))
                    and not failed_keep
                    and not (
                        isinstance(latest.metadata.get("source_path"), str)
                        and Path(latest.metadata["source_path"]).is_file()
                    )
                )
                if latest.state in {JobState.COMPLETED, JobState.CANCELLED} or (
                    latest.state is JobState.FAILED and not keep_managed_audio
                ):
                    cleanup_temporary_audio(latest.metadata.get("audio_path"))
            if (
                attempt_owner
                and latest
                and latest.metadata.get("summary_image_is_temp")
                and (
                    latest.state in {JobState.COMPLETED, JobState.CANCELLED}
                    or (latest.state is JobState.FAILED and not failed_keep)
                )
                and latest.metadata.get("summary_image_path")
            ):
                try:
                    Path(str(latest.metadata["summary_image_path"])).unlink(missing_ok=True)
                except OSError:
                    pass
            if vision_timer is not None:
                vision_timer.cancel()
            if vision_cancel_event is not None:
                vision_cancel_event.set()
            if vision_executor is not None:
                vision_executor.shutdown(wait=True, cancel_futures=True)
                vision_executor = None
            if vision_workspace is not None:
                vision_workspace.cleanup()
                vision_workspace = None
            try:
                latest_after_vision = self.store.get_job(job_id)
            except LookupError:
                latest_after_vision = None
            if (
                latest_after_vision
                and latest_after_vision.attempt == job.attempt
                and latest_after_vision.state in {
                    JobState.COMPLETED,
                    JobState.CANCELLED,
                    JobState.FAILED,
                }
                and self._cleanup_vision_video(latest_after_vision)
            ):
                self.store.save_job(latest_after_vision)
    def _assert_current_attempt(self, job):
        latest = self.store.get_job(job.id)
        if latest.state is JobState.CANCELLED:
            raise WorkflowCancelled("任务已取消")
        if latest.state is JobState.PAUSED:
            raise WorkflowPaused("任务已暂停")
        if latest.attempt != job.attempt or latest.worker_id != job.worker_id:
            raise WorkflowPaused("任务执行权已让出")
        return latest

    def _advance(self, job, state: JobState, progress: int, checkpoint: str):
        self._assert_current_attempt(job)
        stage = {
            JobState.EXTRACTING: "source", JobState.TRANSCRIBING: "transcription",
            JobState.CHUNKING: "chunking", JobState.SUMMARIZING: "summary",
            JobState.ARCHIVING: "archive", JobState.INDEXING: "archive",
        }[state]
        previous = job.metadata.get("active_stage")
        if previous == "source" and stage != "source":
            job.metadata.setdefault("stage_results", {})["source"] = "completed"
        job.metadata["active_stage"] = stage
        job.transition(state)
        job.update_progress(max(job.progress, progress), checkpoint=checkpoint)
        self._assert_current_attempt(job)
        return self.store.save_job(job)

    def _generate_tag_suggestions(self, content: ContentItem, summary: SummaryResult) -> list[dict[str, object]]:
        """Return unconfirmed candidates from the user's existing tag vocabulary.

        The candidate list is deliberately kept in job metadata; only an
        explicit content update creates Content–Tag relations. A later model
        provider can replace this vocabulary matcher without changing that
        persistence boundary.
        """

        haystack = " ".join(
            [content.title, summary.overview, *getattr(summary, "key_points", ())]
        ).casefold()
        suggestions: list[dict[str, object]] = []
        for tag in self.store.list_tags():
            if tag.name.casefold() in haystack:
                suggestions.append({"name": tag.name, "confidence": 0.8})
        return suggestions

    def _mark_failed(self, job_id: str, error: Exception) -> None:
        job = self.store.get_job(job_id)
        if job.state in {JobState.CANCELLED, JobState.COMPLETED, JobState.FAILED, JobState.PAUSED}:
            return
        # TODO: provider-side HTTP errors need a documented, provider-neutral taxonomy.
        error_code = (
            error.code if isinstance(error, WorkflowAsrError)
            else JobErrorCode.SUMMARY_GENERATION_FAILED if isinstance(error, SummaryGenerationError)
            else JobErrorCode.TRANSCRIPT_INCOMPLETE if isinstance(error, TranscriptCoverageError)
            else JobErrorCode.UNKNOWN
        )
        job.metadata.setdefault("failure", task_failure(job, error, error_code.value))
        error_ref = new_error_ref()
        error_type = type(error).__name__
        trace_lines = traceback.format_exception(type(error), error, error.__traceback__)
        trace_tail = redact_log_text("".join(trace_lines[-25:]))
        trace_bytes = trace_tail.encode("utf-8")[-4096:]
        trace_tail = trace_bytes.decode("utf-8", errors="ignore")
        job.metadata["error_ref"] = error_ref
        job.metadata["error_type"] = error_type[:100]
        job.metadata["error_trace_tail"] = trace_tail
        logger.error(
            "job failed id=%s ref=%s code=%s type=%s",
            job_id,
            error_ref,
            error_code.value,
            error_type,
            exc_info=(type(error), error, error.__traceback__),
        )
        stable_checkpoint = stable_checkpoint_for(job.checkpoint)
        if stable_checkpoint is None:
            stored_checkpoint = job.metadata.get("last_stable_checkpoint")
            stable_checkpoint = (
                stored_checkpoint if isinstance(stored_checkpoint, str) else None
            )
        job.metadata["last_stable_checkpoint"] = stable_checkpoint
        job.metadata["resume_checkpoint"] = stable_checkpoint
        job.fail(error_code, str(error))
        self.store.save_job(job)
        self._set_run_status(
            job.analysis_run_id,
            "failed",
            error_code=error_code,
            error_message=str(error),
        )

    def _set_run_status(
        self,
        run_id: str,
        status: str,
        *,
        error_code: JobErrorCode | str | None = None,
        error_message: str | None = None,
    ) -> None:
        run = self.store.get_analysis_run(run_id)
        run.status = status
        run.updated_at = datetime.now(UTC)
        if isinstance(error_code, JobErrorCode):
            run.error_code = error_code.value
        else:
            run.error_code = error_code or (
                JobErrorCode.UNKNOWN.value if error_message else None
            )
        run.error_message = error_message
        self.store.save_analysis_run(run)


class WorkflowPaused(RuntimeError):
    """Raised when a worker notices that the user paused the job."""


class WorkflowCancelled(RuntimeError):
    """Raised when a worker notices that the user cancelled the job."""


class WorkflowAsrError(RuntimeError):
    def __init__(self, code: JobErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


def cleanup_temporary_audio(audio_path: str | None) -> None:
    """Remove only audio the current import marked as a temporary download."""

    if not audio_path:
        return
    try:
        path = Path(audio_path)
        parent = path.parent
        if parent.is_dir() and parent.name.startswith("knowledge-asr-"):
            shutil.rmtree(parent, ignore_errors=True)
        elif path.is_file():
            path.unlink()
    except OSError:
        pass
