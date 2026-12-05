#!/usr/bin/env python3
"""AI Content Platform — image generation provider adapters."""
import logging
from typing import Optional

from providers.base import ImageProvider

logger = logging.getLogger(__name__)


class PollinationsImageProvider(ImageProvider):
    """Pollinations image generation (free)."""

    def __init__(self, api_key: str = ""):
        self.api_key = api_key

    @property
    def name(self) -> str:
        return "pollinations"

    @property
    def is_free(self) -> bool:
        return True

    def generate_image(self, prompt: str, **kwargs) -> str:
        from pipeline import pollinations_image
        return pollinations_image(prompt, self.api_key, **kwargs)


class PexelsImageProvider(ImageProvider):
    """Pexels stock photos (free)."""

    def __init__(self, api_key: str = ""):
        self.api_key = api_key

    @property
    def name(self) -> str:
        return "pexels"

    @property
    def is_free(self) -> bool:
        return True

    def generate_image(self, prompt: str, **kwargs) -> str:
        from pipeline import pexels_image
        return pexels_image(prompt, self.api_key, **kwargs)


class GeminiImageProvider(ImageProvider):
    """Gemini image generation."""

    def __init__(self, api_key: str, model: str = "gemini-2.0-flash"):
        self.api_key = api_key
        self.model = model

    @property
    def name(self) -> str:
        return "gemini"

    @property
    def is_free(self) -> bool:
        return False

    def generate_image(self, prompt: str, **kwargs) -> str:
        from pipeline import gemini_image
        return gemini_image(prompt, self.api_key, self.model, **kwargs)


class OpenAIImageProvider(ImageProvider):
    """OpenAI DALL-E image generation."""

    def __init__(self, api_key: str, model: str = "dall-e-3"):
        self.api_key = api_key
        self.model = model

    @property
    def name(self) -> str:
        return "openai"

    @property
    def is_free(self) -> bool:
        return False

    def generate_image(self, prompt: str, **kwargs) -> str:
        from pipeline import openai_image
        return openai_image(prompt, self.api_key, self.model, **kwargs)


def create_image_provider(provider_name: str, api_key: str = "", **kwargs) -> Optional[ImageProvider]:
    """Factory function to create an image provider."""
    providers = {
        "pollinations": lambda: PollinationsImageProvider(api_key),
        "pexels": lambda: PexelsImageProvider(api_key),
        "gemini": lambda: GeminiImageProvider(api_key),
        "openai": lambda: OpenAIImageProvider(api_key),
    }
    factory = providers.get(provider_name)
    if factory:
        return factory()
    logger.warning(f"Unknown image provider: {provider_name}")
    return None
