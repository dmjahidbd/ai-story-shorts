#!/usr/bin/env python3
"""AI Content Platform — OCR provider adapters."""
import logging
from typing import Optional

from providers.base import OCRProvider

logger = logging.getLogger(__name__)


class TesseractOCRProvider(OCRProvider):
    """Tesseract OCR (free, local)."""

    def __init__(self):
        try:
            import pytesseract
            self.available = True
        except ImportError:
            self.available = False

    @property
    def name(self) -> str:
        return "tesseract"

    @property
    def is_free(self) -> bool:
        return True

    def extract_text(self, image_path: str, **kwargs) -> str:
        if not self.available:
            logger.error("pytesseract not installed. Install with: pip install pytesseract")
            return ""
        import pytesseract
        lang = kwargs.get("lang", "eng")
        return pytesseract.image_to_string(image_path, lang=lang)


def create_ocr_provider(provider_name: str = "tesseract") -> Optional[OCRProvider]:
    """Factory function to create an OCR provider."""
    providers = {
        "tesseract": TesseractOCRProvider,
    }
    factory = providers.get(provider_name)
    if factory:
        return factory()
    logger.warning(f"Unknown OCR provider: {provider_name}")
    return None
