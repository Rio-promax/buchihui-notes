from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from app.adapters.vision.frames import frame_dimensions, iter_rgb_frames
from app.adapters.vision.score import (
    FrameScore,
    choose_sampling_fps,
    frame_scorer_for_fps,
)

BASELINE_FPS = 12.0
LONG_SHOT_SECONDS = 3.0
LONG_SHOT_SCORE_PER_FRAME = 4.0
FALLBACK_SEGMENT_SECONDS = 30.0


@dataclass(frozen=True, slots=True)
class CutPoint:
    timestamp_seconds: float
    score: float
    motion_compensated_score: float


@dataclass(frozen=True, slots=True)
class SamplePoint:
    timestamp_seconds: float
    source: str


@dataclass(frozen=True, slots=True)
class VideoScanResult:
    sample_fps: float
    frame_scores: tuple[FrameScore, ...]
    cut_points: tuple[CutPoint, ...]
    sample_points: tuple[SamplePoint, ...]


def integral_threshold(fps: float) -> float:
    if fps <= 0:
        raise ValueError("fps must be positive")
    return LONG_SHOT_SCORE_PER_FRAME * fps * LONG_SHOT_SECONDS


def detect_cut_points(
    scores: Sequence[FrameScore], *, min_interval_seconds: float = 0.4
) -> list[CutPoint]:
    if min_interval_seconds < 0:
        raise ValueError("min_interval_seconds must not be negative")
    cuts: list[CutPoint] = []
    for index in range(1, len(scores) - 1):
        current = scores[index]
        if current.is_black:
            continue
        peak_score = current.raw_score
        neighbor_score = max(
            scores[index - 1].raw_score,
            scores[index + 1].raw_score,
        )
        main_cut = (
            peak_score >= 12
            and peak_score > 2.5 * neighbor_score
            and current.motion_compensated_score >= 20
        )
        camera_cut = peak_score >= 6 and current.motion_compensated_score >= 60
        strong_cut = peak_score >= 80
        if not (main_cut or camera_cut or strong_cut):
            continue
        candidate = CutPoint(
            current.timestamp_seconds,
            peak_score,
            current.motion_compensated_score,
        )
        if cuts and candidate.timestamp_seconds - cuts[-1].timestamp_seconds < min_interval_seconds:
            if candidate.score > cuts[-1].score:
                cuts[-1] = candidate
            continue
        cuts.append(candidate)
    return cuts


def sampling_windows(
    duration_seconds: float,
    *,
    semantic_segments: Iterable[tuple[float, float]] | None = None,
    fallback_seconds: float = FALLBACK_SEGMENT_SECONDS,
) -> list[tuple[float, float, str]]:
    if duration_seconds < 0:
        raise ValueError("duration_seconds must not be negative")
    if fallback_seconds <= 0:
        raise ValueError("fallback_seconds must be positive")

    windows: list[tuple[float, float, str]] = []
    for raw_start, raw_end in semantic_segments or ():
        start = max(0.0, float(raw_start))
        end = min(duration_seconds, float(raw_end))
        if end > start:
            windows.append((start, end, "semantic"))
    if windows:
        return windows

    start = 0.0
    while start < duration_seconds:
        end = min(duration_seconds, start + fallback_seconds)
        windows.append((start, end, "30s_fallback"))
        start = end
    return windows


def sample_integrated_motion(
    scores: Sequence[FrameScore],
    *,
    duration_seconds: float,
    fps: float,
    semantic_segments: Iterable[tuple[float, float]] | None = None,
) -> list[SamplePoint]:
    threshold = integral_threshold(fps)
    windows = sampling_windows(duration_seconds, semantic_segments=semantic_segments)
    samples: list[SamplePoint] = []
    score_index = 0
    ordered_scores = sorted(scores, key=lambda item: item.timestamp_seconds)

    for start, end, source in windows:
        integral = 0.0
        while (
            score_index < len(ordered_scores)
            and ordered_scores[score_index].timestamp_seconds < start
        ):
            score_index += 1
        current_index = score_index
        while (
            current_index < len(ordered_scores)
            and ordered_scores[current_index].timestamp_seconds < end
        ):
            item = ordered_scores[current_index]
            if not item.is_black:
                integral += max(0.0, item.motion_compensated_score)
                if integral >= threshold:
                    samples.append(SamplePoint(item.timestamp_seconds, source))
                    integral = 0.0
            current_index += 1
        score_index = current_index
    return samples


def scan_video(
    video_path: str | Path,
    *,
    duration_seconds: float,
    high_dynamic: bool = False,
    semantic_segments: Iterable[tuple[float, float]] | None = None,
    portrait: bool = False,
    stop_event=None,
    pid_file: str | Path | None = None,
) -> VideoScanResult:
    fps = choose_sampling_fps(duration_seconds, high_dynamic=high_dynamic)
    width, height = frame_dimensions(portrait=portrait)
    scorer = frame_scorer_for_fps(fps, width=width, height=height)
    frame_scores = tuple(
        scorer.score(rgb, timestamp_seconds=index / fps)
        for index, rgb in enumerate(
            iter_rgb_frames(
                video_path,
                fps=fps,
                width=width,
                height=height,
                stop_event=stop_event,
                pid_file=pid_file,
            )
        )
    )
    return VideoScanResult(
        sample_fps=fps,
        frame_scores=frame_scores,
        cut_points=tuple(detect_cut_points(frame_scores)),
        sample_points=tuple(
            sample_integrated_motion(
                frame_scores,
                duration_seconds=duration_seconds,
                fps=fps,
                semantic_segments=semantic_segments,
            )
        ),
    )
