from __future__ import annotations

import itertools

import pytest

from app.adapters.vision.decide import (
    decide_vision,
    finalize_parallel_precheck,
    precheck_parallel,
)


@pytest.mark.parametrize(
    ("static_ratio", "expected"),
    [
        (0.539999, "qualitative"),
        (0.54, "full"),
        (0.599999, "full"),
        (0.6, "full"),
        (0.66, "full"),
    ],
)
def test_final_static_threshold_and_gray_boundaries(static_ratio: float, expected: str) -> None:
    assert decide_vision(static_ratio, 0.0).decision == expected


@pytest.mark.parametrize(
    ("speech_coverage", "expected"),
    [
        (0.224999, "qualitative"),
        (0.225, "qualitative"),
        (0.249999, "qualitative"),
        (0.25, "qualitative"),
        (0.274999, "qualitative"),
        (0.275, "skip"),
    ],
)
def test_final_speech_threshold_and_gray_boundaries(
    speech_coverage: float, expected: str
) -> None:
    assert decide_vision(0.539999, speech_coverage).decision == expected


def test_final_matrix_high_or_static_gray_is_full() -> None:
    for static_ratio, speech_coverage in itertools.product(
        (0.54, 0.599999, 0.6, 0.66), (0.0, 0.225, 0.25, 0.275, 1.0)
    ):
        assert decide_vision(static_ratio, speech_coverage).decision == "full"


def test_parallel_precheck_never_downloads_in_static_gray_or_low_zone() -> None:
    for static_ratio in (0.0, 0.539999, 0.54, 0.599999):
        precheck = precheck_parallel(static_ratio)
        assert precheck.decision == "pending"
        assert precheck.can_start_download is False

    eager = precheck_parallel(0.6)
    assert eager.decision == "full_eager"
    assert eager.can_start_download is True


def test_parallel_and_serial_final_decisions_are_identical_at_boundaries() -> None:
    for static_ratio, speech_coverage in itertools.product(
        (0.0, 0.539999, 0.54, 0.599999, 0.6, 0.66, 1.0),
        (0.0, 0.224999, 0.225, 0.25, 0.274999, 0.275, 1.0),
    ):
        serial = decide_vision(static_ratio, speech_coverage)
        parallel = finalize_parallel_precheck(
            precheck_parallel(static_ratio), speech_coverage
        )
        assert parallel == serial


def test_parallel_finalization_preserves_custom_static_threshold() -> None:
    precheck = precheck_parallel(0.48, static_threshold=0.5)
    assert finalize_parallel_precheck(precheck, 0.0) == decide_vision(
        0.48, 0.0, static_threshold=0.5
    )


def test_decision_metadata_includes_thresholds_gray_zones_and_reason() -> None:
    result = decide_vision(0.58, 0.25)
    metadata = result.to_metadata()

    assert metadata["decision"] == "full"
    assert metadata["static_ratio"] == 0.58
    assert metadata["speech_coverage"] == 0.25
    assert metadata["static_in_gray_zone"] is True
    assert metadata["speech_in_gray_zone"] is True
    assert metadata["reason"]


def test_invalid_ratios_are_rejected() -> None:
    with pytest.raises(ValueError):
        decide_vision(1.01, 0.0)
    with pytest.raises(ValueError):
        decide_vision(0.0, -0.01)
