"""Select and pack video frames into bounded storyboard sheets."""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import groupby
from math import ceil

from PIL import Image

MAX_SHEETS_PER_REQUEST = 12
MAX_BASE64_BYTES = 4_000_000
SHEET_INTERVAL_SECONDS = 240.0
_TIER_CAPACITY = {"small": 9, "medium": 4, "full": 1}


@dataclass(frozen=True, slots=True)
class FrameCandidate:
    start_seconds: float
    end_seconds: float
    capture_seconds: float
    layout_tier: str
    priority: float = 0.0
    is_key_page: bool = False
    is_cut: bool = False
    change_score: float = 0.0
    edge_density: float | None = None
    source: str = "scan"
    image: Image.Image | None = field(default=None, compare=False, repr=False)
    portrait: bool = False


@dataclass(frozen=True, slots=True)
class SheetPlan:
    layout_tier: str
    frames: tuple[FrameCandidate, ...]
    start_seconds: float
    end_seconds: float
    priority: float
    portrait: bool = False


def candidates_from_scan(
    scan_result, *, duration_seconds: float, portrait: bool = False,
) -> list[FrameCandidate]:
    if duration_seconds <= 0:
        return []

    cuts = sorted(
        (point for point in scan_result.cut_points if 0 < point.timestamp_seconds < duration_seconds),
        key=lambda point: point.timestamp_seconds,
    )
    boundaries = [0.0, *(point.timestamp_seconds for point in cuts), duration_seconds]
    candidates: list[FrameCandidate] = []
    for start, end in zip(boundaries, boundaries[1:]):
        if end <= start:
            continue
        cut = next((point for point in cuts if abs(point.timestamp_seconds - start) < 1e-6), None)
        key_page = end - start >= 3.0
        candidates.append(
            FrameCandidate(
                start_seconds=start,
                end_seconds=end,
                capture_seconds=(start + end) / 2,
                layout_tier="small",
                priority=2.0 if key_page else 1.0,
                is_key_page=key_page,
                is_cut=cut is not None,
                change_score=cut.score if cut is not None else 0.0,
                source="stable_middle" if key_page else "cut_segment",
                portrait=portrait,
            )
        )

    for sample in scan_result.sample_points:
        timestamp = min(duration_seconds, max(0.0, sample.timestamp_seconds))
        if any(abs(frame.capture_seconds - timestamp) <= 0.5 for frame in candidates):
            continue
        candidates.append(
            FrameCandidate(
                start_seconds=max(0.0, timestamp - 0.5),
                end_seconds=min(duration_seconds, timestamp + 0.5),
                capture_seconds=timestamp,
                layout_tier="small",
                priority=0.5,
                source=sample.source,
                portrait=portrait,
            )
        )
    return sorted(candidates, key=lambda frame: frame.capture_seconds)


def _sheet_budget(duration_seconds: float) -> int:
    if duration_seconds <= 0:
        return 1
    if duration_seconds <= SHEET_INTERVAL_SECONDS:
        return min(3, MAX_SHEETS_PER_REQUEST)
    return min(
        MAX_SHEETS_PER_REQUEST,
        max(1, ceil(duration_seconds / SHEET_INTERVAL_SECONDS)),
    )


def timeline_indices(items, limit, *, timestamp, dwell):
    """Keep the endpoints and prefer longer dwell within each time bucket."""
    if len(items) <= limit:
        return list(range(len(items)))
    if limit < 2:
        return []
    if limit == 2:
        return [0, len(items) - 1]
    start, end = timestamp(items[0]), timestamp(items[-1])
    buckets = {}
    for index in range(1, len(items) - 1):
        fraction = (timestamp(items[index]) - start) / (end - start) if end > start else index / (len(items) - 1)
        bucket = min(limit - 3, int(fraction * (limit - 2)))
        if bucket not in buckets or dwell(items[index]) > dwell(items[buckets[bucket]]):
            buckets[bucket] = index
    return [0, *sorted(buckets.values()), len(items) - 1]


def select_frame_candidates(frames: list[FrameCandidate], limit: int) -> list[FrameCandidate]:
    return [frames[index] for index in timeline_indices(
        frames, limit, timestamp=lambda frame: frame.capture_seconds,
        dwell=lambda frame: frame.end_seconds - frame.start_seconds,
    )]


def pack_candidates(
    candidates: list[FrameCandidate] | tuple[FrameCandidate, ...],
    *,
    duration_seconds: float,
    high_dynamic: bool = False,
) -> list[SheetPlan]:
    del high_dynamic  # Short clips use the same three-sheet ceiling to retain cut coverage.
    budget = _sheet_budget(duration_seconds)
    plans: list[SheetPlan] = []

    frames_by_time = sorted(candidates, key=lambda frame: frame.capture_seconds)
    for (tier, portrait), group in groupby(
        frames_by_time, key=lambda frame: (frame.layout_tier, frame.portrait),
    ):
        tier_frames = list(group)
        capacity = _TIER_CAPACITY[tier]
        for offset in range(0, len(tier_frames), capacity):
            frames = tuple(tier_frames[offset : offset + capacity])
            plans.append(
                SheetPlan(
                    layout_tier=tier,
                    frames=frames,
                    start_seconds=min(frame.start_seconds for frame in frames),
                    end_seconds=max(frame.end_seconds for frame in frames),
                    priority=max(frame.priority for frame in frames),
                    portrait=portrait,
                )
            )
    return [plans[index] for index in timeline_indices(
        plans, budget,
        timestamp=lambda plan: (plan.start_seconds + plan.end_seconds) / 2,
        dwell=lambda plan: max(frame.end_seconds - frame.start_seconds for frame in plan.frames),
    )]
