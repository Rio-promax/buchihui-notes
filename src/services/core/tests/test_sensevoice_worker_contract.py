"""SenseVoice worker contract file replacement for deprecated SenseVoice"""
from __future__ import annotations

import pytest
from app.adapters.asr import local as local_asr


def test_sensevoice_is_deprecated_and_removed() -> None:
    assert "sensevoice-small" not in local_asr.LOCAL_ASR_MODELS
    assert not hasattr(local_asr, "SenseVoiceWorker")
    assert not hasattr(local_asr, "_external_sensevoice_python")
