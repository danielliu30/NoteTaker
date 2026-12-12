import pytest

from app import transcription


def test_manual_provider_passthrough():
    assert (
        transcription.ManualProvider().transcribe("hello".encode()) == "hello"
    )


def test_unavailable_tts_raises():
    with pytest.raises(NotImplementedError):
        transcription.UnavailableTTSProvider().transcribe(b"audio")


def test_get_provider_defaults_to_manual(monkeypatch):
    monkeypatch.delenv("BLUESATAQ_TRANSCRIPTION", raising=False)
    assert isinstance(
        transcription.get_provider(), transcription.ManualProvider
    )


def test_get_provider_tts_selection(monkeypatch):
    monkeypatch.setenv("BLUESATAQ_TRANSCRIPTION", "tts")
    assert isinstance(
        transcription.get_provider(), transcription.UnavailableTTSProvider
    )
