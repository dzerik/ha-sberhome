"""Audio beta controls keep standard HA navigation and safe request handling."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1] / "custom_components" / "sberhome"
LANGS = ("en", "ru", "be", "kk", "uz")
ERRORS = (
    "disabled",
    "auth_required",
    "unavailable",
    "unsupported_model",
    "codec_unavailable",
    "certificate_mismatch",
    "invalid_source",
    "playback_failed",
)


@pytest.mark.parametrize("language", ("strings", *LANGS))
def test_audio_entities_and_errors_are_localized(language: str) -> None:
    """Missing names/errors must never leak untranslated keys in native HA controls."""
    path = BASE / ("strings.json" if language == "strings" else f"translations/{language}.json")
    content = json.loads(path.read_text(encoding="utf-8"))
    for domain, key in (
        ("media_player", "audio_output"),
        ("switch", "audio_output_enabled"),
        ("button", "audio_test"),
        ("sensor", "audio_status"),
    ):
        assert content["entity"][domain][key]["name"].strip()
    for error in ERRORS:
        assert content["exceptions"][f"audio_{error}"]["message"].strip()
    states = content["entity"]["sensor"]["audio_status"]["state"]
    for state in ("disabled", "idle", "buffering", "playing", "error"):
        assert states[state].strip()
