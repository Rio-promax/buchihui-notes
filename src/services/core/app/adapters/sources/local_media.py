"""Inspect a local media file and use an adjacent subtitle when available."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import wave
from dataclasses import replace
from pathlib import Path

from app.adapters.sources.local_text import LocalTextError, import_text_file
from app.adapters.sources.prepared import PreparedSource
from app.domain.models import ContentKind
from app.paths import resolve_ffmpeg_binary

MEDIA_SUFFIXES = frozenset({".mp3", ".m4a", ".wav", ".ogg", ".mp4", ".mkv", ".mov", ".webm"})
AUDIO_SUFFIXES = frozenset({".mp3", ".m4a", ".wav", ".ogg"})
FFMPEG_TIMEOUT_SECONDS = 600
FFPROBE_TIMEOUT_SECONDS = 30


class LocalMediaError(ValueError):
    pass


def import_media_file(path: Path, *, title: str | None, language: str | None) -> PreparedSource:
    if not path.is_file():
        raise LocalMediaError("找不到本地媒体文件")
    if path.suffix.lower() not in MEDIA_SUFFIXES:
        raise LocalMediaError("当前仅支持常见音频和视频文件")

    resolved_title = (title or path.stem).strip() or path.stem
    subtitle_path = _find_sidecar_subtitle(path)
    if subtitle_path is not None:
        try:
            subtitle = import_text_file(subtitle_path, title=resolved_title, language=language)
        except LocalTextError as error:
            raise LocalMediaError(str(error)) from error
        return replace(
            subtitle,
            kind=ContentKind.VIDEO,
            title=resolved_title,
            content_hash=_file_hash(path),
            source_path=str(path.resolve()),
            source_url=path.resolve().as_uri(),
            acquisition_method="local_media_with_sidecar_subtitle",
            # 转写时长不能证明媒体总时长；探测不到总时长时由工作流拒绝生成总结。
            duration_seconds=_probe_duration(path),
        )

    # 无字幕：交给 ASR（音频文件直接用；视频先提取音轨）。
    audio_path = _audio_for_asr(path)
    audio_is_temp = audio_path != path
    try:
        return PreparedSource(
            kind=ContentKind.VIDEO,
            title=resolved_title,
            transcript=None,
            content_hash=_file_hash(path),
            source_path=str(path.resolve()),
            source_url=path.resolve().as_uri(),
            acquisition_method=(
                "local_audio_for_asr" if path.suffix.lower() in AUDIO_SUFFIXES else "local_media_extracted_audio"
            ),
            duration_seconds=_probe_duration(path),
            audio_path=str(audio_path),
            audio_is_temp=audio_is_temp,
        )
    except Exception:
        if audio_is_temp:
            shutil.rmtree(audio_path.parent, ignore_errors=True)
        raise


def _audio_for_asr(path: Path) -> Path:
    if path.suffix.lower() in AUDIO_SUFFIXES:
        if path.stat().st_size == 0:
            raise LocalMediaError("无法识别音频内容：音频文件为空，请更换来源")
        return path
    ffmpeg = resolve_ffmpeg_binary("ffmpeg")
    if ffmpeg is None:
        raise LocalMediaError(
            "无法识别视频内容：没有找到同名字幕，且缺少 ffmpeg 无法提取音轨。"
            "请提供字幕文件或安装 ffmpeg 后重试。"
        )
    temp_dir = Path(tempfile.mkdtemp(prefix="knowledge-asr-"))
    wav_path = temp_dir / f"{path.stem}.wav"
    try:
        process = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-i",
                str(path),
                "-vn",
                "-acodec",
                "pcm_s16le",
                "-ar",
                "16000",
                "-ac",
                "1",
                str(wav_path),
            ],
            capture_output=True,
            check=False,
            encoding="utf-8",
            errors="replace",
            timeout=FFMPEG_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise LocalMediaError("无法识别视频内容：音频提取超时，请提供字幕文件后重试") from error
    except OSError as error:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise LocalMediaError("无法识别视频内容：无法启动 ffmpeg 提取音轨") from error
    if process.returncode != 0 or not wav_path.is_file():
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise LocalMediaError("无法识别视频内容：音频提取失败（ffmpeg 返回错误），请提供字幕文件后重试")
    if wav_path.stat().st_size == 0:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise LocalMediaError("无法识别视频内容：提取的音频文件为空，请更换来源")
    return wav_path


def _find_sidecar_subtitle(path: Path) -> Path | None:
    for suffix in (".srt", ".vtt", ".txt", ".md"):
        candidate = path.with_suffix(suffix)
        if candidate.is_file():
            return candidate
    return None


def _probe_duration(path: Path) -> float | None:
    ffprobe = resolve_ffmpeg_binary("ffprobe")
    if ffprobe is None:
        if path.suffix.lower() == ".wav":
            try:
                with wave.open(str(path), "rb") as wav_file:
                    frame_rate = wav_file.getframerate()
                    if frame_rate > 0:
                        return wav_file.getnframes() / frame_rate
            except (EOFError, OSError, wave.Error):
                pass
        return None
    payload = _probe_media_entries(path, ffprobe, "format=duration")
    try:
        duration = payload.get("format", {}).get("duration") if payload is not None else None
        parsed = float(duration) if duration is not None else None
        return parsed if parsed is not None and 0 < parsed < float("inf") else None
    except (AttributeError, TypeError, ValueError):
        return None


def _probe_media_entries(path: Path, ffprobe: str, entries: str) -> dict | None:
    try:
        process = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                entries,
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            check=False,
            encoding="utf-8",
            errors="replace",
            timeout=FFPROBE_TIMEOUT_SECONDS,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if process.returncode != 0:
        return None
    try:
        payload = json.loads(process.stdout or "")
        return payload if isinstance(payload, dict) else None
    except json.JSONDecodeError:
        return None


def probe_media_has_audio(path: Path) -> bool | None:
    ffprobe = resolve_ffmpeg_binary("ffprobe")
    payload = _probe_media_entries(path, ffprobe, "stream=codec_type") if ffprobe else None
    streams = payload.get("streams") if payload is not None else None
    if not isinstance(streams, list) or not any(
        isinstance(stream, dict) and stream.get("codec_type") == "video" for stream in streams
    ):
        return None
    return any(isinstance(stream, dict) and stream.get("codec_type") == "audio" for stream in streams)


def probe_media_duration(path: Path) -> float | None:
    """Expose the existing bounded ffprobe duration check to source acquisition."""

    return _probe_duration(path)


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()
