#!/usr/bin/env python3
"""AI Content Platform — text generation provider adapters.

Wraps existing Gemini, OpenAI, Claude, Groq, OpenRouter, and Pollinations
text generation into a unified interface.
"""
import json
import logging
from typing import Any, Dict, Optional

from providers.base import TextProvider

logger = logging.getLogger(__name__)


class GeminiTextProvider(TextProvider):
    """Google Gemini text generation adapter."""

    def __init__(self, api_key: str, model: str = "gemini-2.0-flash"):
        self.api_key = api_key
        self.model = model

    @property
    def name(self) -> str:
        return "gemini"

    @property
    def is_free(self) -> bool:
        return False

    def generate(self, prompt: str, **kwargs) -> str:
        from pipeline import gemini_generate
        return gemini_generate(prompt, self.api_key, self.model)

    def generate_json(self, prompt: str, **kwargs) -> Dict[str, Any]:
        from pipeline import gemini_generate, compat_json
        text = gemini_generate(prompt, self.api_key, self.model)
        return compat_json(text)


class OpenAITextProvider(TextProvider):
    """OpenAI text generation adapter."""

    def __init__(self, api_key: str, model: str = "gpt-4o-mini"):
        self.api_key = api_key
        self.model = model

    @property
    def name(self) -> str:
        return "openai"

    @property
    def is_free(self) -> bool:
        return False

    def generate(self, prompt: str, **kwargs) -> str:
        from pipeline import openai_generate
        return openai_generate(prompt, self.api_key, self.model)

    def generate_json(self, prompt: str, **kwargs) -> Dict[str, Any]:
        from pipeline import openai_generate, compat_json
        text = openai_generate(prompt, self.api_key, self.model)
        return compat_json(text)


class ClaudeTextProvider(TextProvider):
    """Anthropic Claude text generation adapter."""

    def __init__(self, api_key: str, model: str = "claude-sonnet-4-20250514"):
        self.api_key = api_key
        self.model = model

    @property
    def name(self) -> str:
        return "anthropic"

    @property
    def is_free(self) -> bool:
        return False

    def generate(self, prompt: str, **kwargs) -> str:
        from pipeline import anthropic_generate
        return anthropic_generate(prompt, self.api_key, self.model)

    def generate_json(self, prompt: str, **kwargs) -> Dict[str, Any]:
        from pipeline import anthropic_generate, anthropic_json
        text = anthropic_generate(prompt, self.api_key, self.model)
        return anthropic_json(text)


class GroqTextProvider(TextProvider):
    """Groq text generation adapter (free tier)."""

    def __init__(self, api_key: str, model: str = "llama-3.1-8b-instant"):
        self.api_key = api_key
        self.model = model

    @property
    def name(self) -> str:
        return "groq"

    @property
    def is_free(self) -> bool:
        return True

    def generate(self, prompt: str, **kwargs) -> str:
        from pipeline import groq_generate
        return groq_generate(prompt, self.api_key, self.model)

    def generate_json(self, prompt: str, **kwargs) -> Dict[str, Any]:
        from pipeline import groq_generate, compat_json
        text = groq_generate(prompt, self.api_key, self.model)
        return compat_json(text)


class OpenRouterTextProvider(TextProvider):
    """OpenRouter text generation adapter (free models available)."""

    def __init__(self, api_key: str, model: str = "meta-llama/llama-3-8b-instruct:free"):
        self.api_key = api_key
        self.model = model

    @property
    def name(self) -> str:
        return "openrouter"

    @property
    def is_free(self) -> bool:
        return ":free" in self.model

    def generate(self, prompt: str, **kwargs) -> str:
        from pipeline import openrouter_generate
        return openrouter_generate(prompt, self.api_key, self.model)

    def generate_json(self, prompt: str, **kwargs) -> Dict[str, Any]:
        from pipeline import openrouter_generate, compat_json
        text = openrouter_generate(prompt, self.api_key, self.model)
        return compat_json(text)


class PollinationsTextProvider(TextProvider):
    """Pollinations text generation adapter (free, no key needed)."""

    def __init__(self, api_key: str = "", model: str = "pollinations"):
        self.api_key = api_key
        self.model = model

    @property
    def name(self) -> str:
        return "pollinations"

    @property
    def is_free(self) -> bool:
        return True

    def generate(self, prompt: str, **kwargs) -> str:
        from pipeline import pollinations_generate
        return pollinations_generate(prompt, self.api_key)

    def generate_json(self, prompt: str, **kwargs) -> Dict[str, Any]:
        from pipeline import pollinations_generate, compat_json
        text = pollinations_generate(prompt, self.api_key)
        return compat_json(text)


def create_text_provider(provider_name: str, api_key: str = "", model: str = "") -> Optional[TextProvider]:
    """Factory function to create a text provider.

    Args:
        provider_name: Provider identifier
        api_key: API key (optional for some providers)
        model: Model name (optional)

    Returns:
        TextProvider instance or None
    """
    providers = {
        "gemini": lambda: GeminiTextProvider(api_key, model or "gemini-2.0-flash"),
        "openai": lambda: OpenAITextProvider(api_key, model or "gpt-4o-mini"),
        "anthropic": lambda: ClaudeTextProvider(api_key, model or "claude-sonnet-4-20250514"),
        "groq": lambda: GroqTextProvider(api_key, model or "llama-3.1-8b-instant"),
        "openrouter": lambda: OpenRouterTextProvider(api_key, model or "meta-llama/llama-3-8b-instruct:free"),
        "pollinations": lambda: PollinationsTextProvider(api_key, "pollinations"),
    }
    factory = providers.get(provider_name)
    if factory:
        return factory()
    logger.warning(f"Unknown text provider: {provider_name}")
    return None
