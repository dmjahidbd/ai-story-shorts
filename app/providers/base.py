#!/usr/bin/env python3
"""AI Content Platform — provider adapter base classes."""
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional


class TextProvider(ABC):
    """Base class for text generation providers."""

    @abstractmethod
    def generate(self, prompt: str, **kwargs) -> str:
        """Generate text from a prompt.

        Args:
            prompt: The text prompt
            **kwargs: Additional provider-specific arguments

        Returns:
            Generated text
        """
        pass

    @abstractmethod
    def generate_json(self, prompt: str, **kwargs) -> Dict[str, Any]:
        """Generate structured JSON from a prompt.

        Args:
            prompt: The text prompt
            **kwargs: Additional provider-specific arguments

        Returns:
            Parsed JSON dict
        """
        pass

    @property
    @abstractmethod
    def name(self) -> str:
        """Provider name identifier."""
        pass

    @property
    def is_free(self) -> bool:
        """Whether this provider is free."""
        return False


class ImageProvider(ABC):
    """Base class for image generation providers."""

    @abstractmethod
    def generate_image(self, prompt: str, **kwargs) -> str:
        """Generate an image from a text prompt.

        Args:
            prompt: The text prompt describing the image
            **kwargs: Additional provider-specific arguments

        Returns:
            Path to the generated image file
        """
        pass

    @property
    @abstractmethod
    def name(self) -> str:
        """Provider name identifier."""
        pass

    @property
    def is_free(self) -> bool:
        """Whether this provider is free."""
        return False


class VoiceProvider(ABC):
    """Base class for voice/TTS providers."""

    @abstractmethod
    def synthesize(self, text: str, voice: str = "", **kwargs) -> str:
        """Synthesize speech from text.

        Args:
            text: The text to speak
            voice: Voice identifier
            **kwargs: Additional provider-specific arguments

        Returns:
            Path to the generated audio file
        """
        pass

    @abstractmethod
    def list_voices(self) -> list:
        """List available voices.

        Returns:
            List of voice identifiers
        """
        pass

    @property
    @abstractmethod
    def name(self) -> str:
        """Provider name identifier."""
        pass

    @property
    def is_free(self) -> bool:
        """Whether this provider is free."""
        return False


class VideoProvider(ABC):
    """Base class for video generation providers."""

    @abstractmethod
    def generate_video(self, prompt: str, **kwargs) -> str:
        """Generate a video from a text prompt.

        Args:
            prompt: The text prompt describing the video
            **kwargs: Additional provider-specific arguments

        Returns:
            Path to the generated video file
        """
        pass

    @property
    @abstractmethod
    def name(self) -> str:
        """Provider name identifier."""
        pass

    @property
    def is_free(self) -> bool:
        """Whether this provider is free."""
        return False


class OCRProvider(ABC):
    """Base class for OCR providers."""

    @abstractmethod
    def extract_text(self, image_path: str, **kwargs) -> str:
        """Extract text from an image.

        Args:
            image_path: Path to the image file
            **kwargs: Additional provider-specific arguments

        Returns:
            Extracted text
        """
        pass

    @property
    @abstractmethod
    def name(self) -> str:
        """Provider name identifier."""
        pass

    @property
    def is_free(self) -> bool:
        """Whether this provider is free."""
        return False
