#!/usr/bin/env python3
"""AI Content Platform — voice/TTS provider adapters."""
import logging
from typing import Optional

from providers.base import VoiceProvider

logger = logging.getLogger(__name__)


class EdgeTTSProvider(VoiceProvider):
    """edge-tts voice synthesis (free)."""

    def __init__(self):
        pass

    @property
    def name(self) -> str:
        return "edge-tts"

    @property
    def is_free(self) -> bool:
        return True

    def synthesize(self, text: str, voice: str = "en-US-GuyNeural", **kwargs) -> str:
        from pipeline import edge_tts
        output = kwargs.get("output", "output/audio.mp3")
        return edge_tts(text, voice, output)

    def list_voices(self) -> list:
        import subprocess
        try:
            result = subprocess.run(
                ["edge-tts", "--list-voices"],
                capture_output=True, text=True, timeout=10
            )
            voices = []
            for line in result.stdout.strip().split("\n"):
                if "|" in line:
                    parts = line.split("|")
                    if len(parts) >= 2:
                        voices.append({
                            "voice": parts[0].strip(),
                            "name": parts[1].strip(),
                        })
            return voices
        except Exception:
            return [
                {"voice": "en-US-GuyNeural", "name": "English (US) Male"},
                {"voice": "en-US-JennyNeural", "name": "English (US) Female"},
                {"voice": "en-GB-SoniaNeural", "name": "English (UK) Female"},
            ]


def create_voice_provider(provider_name: str = "edge-tts") -> Optional[VoiceProvider]:
    """Factory function to create a voice provider."""
    providers = {
        "edge-tts": EdgeTTSProvider,
    }
    factory = providers.get(provider_name)
    if factory:
        return factory()
    logger.warning(f"Unknown voice provider: {provider_name}")
    return None
