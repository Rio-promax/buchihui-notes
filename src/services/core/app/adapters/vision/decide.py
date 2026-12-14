from __future__ import annotations

from dataclasses import asdict, dataclass

DEFAULT_STATIC_THRESHOLD = 0.60
DEFAULT_SPEECH_THRESHOLD = 0.25
GRAY_BAND_RATIO = 0.10


@dataclass(frozen=True, slots=True)
class VisionDecision:
    decision: str
    static_ratio: float
    speech_coverage: float
    static_in_gray_zone: bool
    speech_in_gray_zone: bool
    reason: str

    def to_metadata(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ParallelPrecheck:
    decision: str
    static_ratio: float
    static_threshold: float
    static_in_gray_zone: bool
    can_start_download: bool


def decide_vision(
    static_ratio: float,
    speech_coverage: float,
    *,
    static_threshold: float = DEFAULT_STATIC_THRESHOLD,
    speech_threshold: float = DEFAULT_SPEECH_THRESHOLD,
) -> VisionDecision:
    _validate_ratio("static_ratio", static_ratio)
    _validate_ratio("speech_coverage", speech_coverage)
    _validate_threshold("static_threshold", static_threshold)
    _validate_threshold("speech_threshold", speech_threshold)

    static_low = static_threshold * (1 - GRAY_BAND_RATIO)
    static_high = static_threshold * (1 + GRAY_BAND_RATIO)
    speech_low = speech_threshold * (1 - GRAY_BAND_RATIO)
    speech_high = speech_threshold * (1 + GRAY_BAND_RATIO)
    static_in_gray_zone = static_low <= static_ratio < static_high
    speech_in_gray_zone = speech_low <= speech_coverage < speech_high

    if static_ratio >= static_threshold or static_in_gray_zone:
        decision = "full"
        reason = "high_static_or_conservative_static_gray"
    elif speech_coverage < speech_high:
        decision = "qualitative"
        reason = "low_static_and_low_or_gray_speech"
    else:
        decision = "skip"
        reason = "low_static_and_normal_speech"

    return VisionDecision(
        decision=decision,
        static_ratio=static_ratio,
        speech_coverage=speech_coverage,
        static_in_gray_zone=static_in_gray_zone,
        speech_in_gray_zone=speech_in_gray_zone,
        reason=reason,
    )


def precheck_parallel(
    static_ratio: float,
    *,
    static_threshold: float = DEFAULT_STATIC_THRESHOLD,
) -> ParallelPrecheck:
    _validate_ratio("static_ratio", static_ratio)
    _validate_threshold("static_threshold", static_threshold)
    gray_low = static_threshold * (1 - GRAY_BAND_RATIO)
    gray_high = static_threshold * (1 + GRAY_BAND_RATIO)
    static_in_gray_zone = gray_low <= static_ratio < gray_high
    can_start_download = static_ratio >= static_threshold
    return ParallelPrecheck(
        decision="full_eager" if can_start_download else "pending",
        static_ratio=static_ratio,
        static_threshold=static_threshold,
        static_in_gray_zone=static_in_gray_zone,
        can_start_download=can_start_download,
    )


def finalize_parallel_precheck(
    precheck: ParallelPrecheck,
    speech_coverage: float,
    *,
    static_threshold: float | None = None,
    speech_threshold: float = DEFAULT_SPEECH_THRESHOLD,
) -> VisionDecision:
    return decide_vision(
        precheck.static_ratio,
        speech_coverage,
        static_threshold=(
            precheck.static_threshold if static_threshold is None else static_threshold
        ),
        speech_threshold=speech_threshold,
    )


def _validate_ratio(name: str, value: float) -> None:
    if not 0 <= value <= 1:
        raise ValueError(f"{name} must be between 0 and 1")


def _validate_threshold(name: str, value: float) -> None:
    if not 0 < value < 1:
        raise ValueError(f"{name} must be between 0 and 1")
