from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageStat

from app.adapters.vision.frames import FRAME_HEIGHT, FRAME_WIDTH

_CIRCULAR_HUE_DISTANCE = tuple(min(value, 256 - value) for value in range(256))


@dataclass(frozen=True, slots=True)
class FrameScore:
    timestamp_seconds: float
    score: float
    raw_score: float
    motion_compensated_score: float
    is_black: bool


def score_frame_pair(
    previous_rgb: bytes,
    current_rgb: bytes,
    *,
    width: int = FRAME_WIDTH,
    height: int = FRAME_HEIGHT,
    motion_radius: int = 4,
) -> FrameScore:
    previous = Image.frombytes("RGB", (width, height), previous_rgb)
    current = Image.frombytes("RGB", (width, height), current_rgb)
    raw_score = _hsv_difference(previous, current, 0, 0)
    dx, dy = _estimate_translation(previous, current, motion_radius)
    compensated = _hsv_difference(previous, current, dx, dy)
    return FrameScore(
        timestamp_seconds=0.0,
        score=compensated,
        raw_score=raw_score,
        motion_compensated_score=compensated,
        is_black=is_black_frame(current_rgb, width=width, height=height),
    )


def is_black_frame(rgb: bytes, *, width: int = FRAME_WIDTH, height: int = FRAME_HEIGHT) -> bool:
    image = Image.frombytes("RGB", (width, height), rgb).convert("L")
    return image.getextrema()[1] <= 18 and ImageStat.Stat(image).mean[0] <= 8


class FrameScorer:
    """Score motion against the previous frame and a short stable-background model."""

    def __init__(
        self,
        *,
        fps: float = 1.0,
        width: int = FRAME_WIDTH,
        height: int = FRAME_HEIGHT,
        background_frames: int = 6,
        smoothing_frames: int = 1,
    ) -> None:
        if fps <= 0:
            raise ValueError("fps must be positive")
        self.fps = fps
        self.width = width
        self.height = height
        self.background_frames = max(1, background_frames)
        self._previous: bytes | None = None
        self._background: deque[Image.Image] = deque(maxlen=self.background_frames)
        self._smoothed: deque[float] = deque(maxlen=max(1, smoothing_frames))

    def score(self, rgb: bytes, *, timestamp_seconds: float) -> FrameScore:
        black = is_black_frame(rgb, width=self.width, height=self.height)
        raw_score = 0.0
        motion_score = 0.0
        if self._previous is not None and not black:
            pair = score_frame_pair(
                self._previous, rgb, width=self.width, height=self.height,
            )
            raw_score = pair.raw_score
            motion_score = pair.motion_compensated_score
            if self._background:
                background = _average_images(self._background)
                background_score = score_frame_pair(
                    background.tobytes(), rgb, width=self.width, height=self.height,
                ).motion_compensated_score
                motion_score = min(motion_score, background_score)
        if black:
            raw_score = 0.0
            motion_score = 0.0
        self._smoothed.append(motion_score)
        result = sum(self._smoothed) / len(self._smoothed)
        self._previous = rgb
        self._background.append(Image.frombytes("RGB", (self.width, self.height), rgb))
        return FrameScore(
            timestamp_seconds=timestamp_seconds,
            score=result,
            raw_score=raw_score,
            motion_compensated_score=motion_score,
            is_black=black,
        )


def choose_sampling_fps(duration_seconds: float, *, high_dynamic: bool = False) -> float:
    """Choose the planned scan rate from duration and short-clip motion class."""

    if duration_seconds < 0:
        raise ValueError("duration_seconds must not be negative")
    if duration_seconds >= 60 * 60:
        return 1.0
    if duration_seconds >= 5 * 60:
        return 2.0
    return 12.0 if high_dynamic else 8.0


def smoothing_window_frames(fps: float, baseline_frames: int, *, baseline_fps: float = 12) -> int:
    if fps <= 0 or baseline_fps <= 0:
        raise ValueError("fps values must be positive")
    return max(1, round(baseline_frames * fps / baseline_fps))


def frame_scorer_for_fps(
    fps: float, *, width: int = FRAME_WIDTH, height: int = FRAME_HEIGHT,
) -> FrameScorer:
    """Scale the six-frame background and smoothing windows from a 12fps baseline."""

    return FrameScorer(
        fps=fps,
        width=width,
        height=height,
        background_frames=smoothing_window_frames(fps, 6),
        smoothing_frames=smoothing_window_frames(fps, 3),
    )


def _average_images(images: deque[Image.Image]) -> Image.Image:
    average = images[0].copy()
    for index, image in enumerate(list(images)[1:], start=2):
        average = Image.blend(average, image, 1 / index)
    return average


def _estimate_translation(previous: Image.Image, current: Image.Image, radius: int) -> tuple[int, int]:
    if radius <= 0:
        return 0, 0
    factor = 4
    small_size = (max(1, previous.width // factor), max(1, previous.height // factor))
    before = previous.convert("L").resize(small_size, Image.Resampling.BOX)
    after = current.convert("L").resize(small_size, Image.Resampling.BOX)
    width, height = small_size
    max_shift = max(1, radius // factor)
    candidates = []
    for dy in range(-max_shift, max_shift + 1):
        for dx in range(-max_shift, max_shift + 1):
            x0 = max(0, -dx)
            x1 = min(width, width - dx)
            y0 = max(0, -dy)
            y1 = min(height, height - dy)
            if x1 <= x0 or y1 <= y0:
                continue
            left = before.crop((x0, y0, x1, y1))
            right = after.crop((x0 + dx, y0 + dy, x1 + dx, y1 + dy))
            difference = ImageStat.Stat(ImageChops.difference(left, right)).mean[0]
            candidates.append((difference, abs(dx) + abs(dy), dy, dx))
    _error, _distance, best_dy, best_dx = min(candidates)
    return best_dx * factor, best_dy * factor


def _hsv_difference(previous: Image.Image, current: Image.Image, dx: int, dy: int) -> float:
    width, height = previous.size
    x0 = max(0, -dx)
    x1 = min(width, width - dx)
    y0 = max(0, -dy)
    y1 = min(height, height - dy)
    if x1 <= x0 or y1 <= y0:
        return 255.0
    before_hsv = previous.convert("HSV").crop((x0, y0, x1, y1))
    after_hsv = current.convert("HSV").crop((x0 + dx, y0 + dy, x1 + dx, y1 + dy))
    before_hue, before_saturation, before_value = before_hsv.split()
    after_hue, after_saturation, after_value = after_hsv.split()

    hue_delta = ImageChops.difference(before_hue, after_hue).point(_CIRCULAR_HUE_DISTANCE)
    saturation_average = Image.blend(before_saturation, after_saturation, 0.5)
    weighted_hue = (
        ImageStat.Stat(hue_delta).mean[0] * ImageStat.Stat(saturation_average).mean[0] / 255
    )
    saturation_delta = ImageStat.Stat(
        ImageChops.difference(before_saturation, after_saturation)
    ).mean[0]
    value_delta = ImageStat.Stat(ImageChops.difference(before_value, after_value)).mean[0]
    return (weighted_hue + saturation_delta + value_delta) / 3
