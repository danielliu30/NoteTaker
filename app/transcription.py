import os
from typing import Protocol


class TranscriptionProvider(Protocol):
    def transcribe(self, audio: bytes) -> str: ...


class ManualProvider:
    # "Manual entry" path: the note body is already text, so transcription
    # is the identity function.
    def transcribe(self, audio: bytes) -> str:
        return audio.decode("utf-8", errors="replace")


class UnavailableTTSProvider:
    # Placeholder for a real TTS/STT integration. Selected via
    # BLUESATAQ_TRANSCRIPTION=tts; raises until implemented.
    def transcribe(self, audio: bytes) -> str:
        raise NotImplementedError("TTS transcription is not implemented")


def get_provider() -> TranscriptionProvider:
    if os.environ.get("BLUESATAQ_TRANSCRIPTION", "manual") == "tts":
        return UnavailableTTSProvider()
    return ManualProvider()
