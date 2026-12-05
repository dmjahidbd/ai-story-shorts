#!/usr/bin/env python3
"""AI Content Platform — Long Video Studio: Document Extraction.

Extracts text from uploaded documents (PDF, DOCX, TXT, images with OCR)
for use in long-form video projects.
"""
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Add parent dir to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from models import Project, Story

logger = logging.getLogger(__name__)

# Upload directory for documents
UPLOAD_DIR = Path(__file__).parent.parent.parent / "output" / "long_video" / "uploads"


class DocumentExtractor:
    """Extracts text from various document formats for story content."""

    SUPPORTED_EXTENSIONS = {
        ".pdf": "pdf",
        ".docx": "docx",
        ".txt": "txt",
        ".text": "txt",
        ".jpg": "image",
        ".jpeg": "image",
        ".png": "image",
        ".bmp": "image",
        ".tiff": "image",
        ".tif": "image",
    }

    def __init__(self):
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

    def extract_from_file(self, file_path: Path, project_id: Optional[int] = None) -> Dict[str, Any]:
        """Extract text from an uploaded file.

        Args:
            file_path: Path to the uploaded file
            project_id: Optional project ID to associate with

        Returns:
            Dictionary with extracted text, metadata, and quality info
        """
        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")

        ext = file_path.suffix.lower()
        file_type = self.SUPPORTED_EXTENSIONS.get(ext)

        if not file_type:
            raise ValueError(f"Unsupported file type: {ext}")

        logger.info(f"Extracting text from {file_path.name} ({file_type})...")

        if file_type == "txt":
            result = self._extract_txt(file_path)
        elif file_type == "pdf":
            result = self._extract_pdf(file_path)
        elif file_type == "docx":
            result = self._extract_docx(file_path)
        elif file_type == "image":
            result = self._extract_image_ocr(file_path)
        else:
            raise ValueError(f"Unsupported file type: {file_type}")

        # Save extracted text
        output_dir = UPLOAD_DIR / str(datetime.now().strftime("%Y%m%d_%H%M%S"))
        output_dir.mkdir(parents=True, exist_ok=True)
        extracted_file = output_dir / f"{file_path.stem}_extracted.txt"
        extracted_file.write_text(result["text"])

        metadata_file = output_dir / f"{file_path.stem}_metadata.json"
        metadata_file.write_text(json.dumps(result["metadata"], indent=2))

        result["output_dir"] = str(output_dir)
        result["extracted_file"] = str(extracted_file)

        logger.info(
            f"Extracted {len(result['text'])} characters from {file_path.name}, "
            f"quality: {result['quality']}"
        )
        return result

    def extract_and_create_story(self, file_path: Path, project_id: int) -> Story:
        """Extract text from a file and create a story record.

        Args:
            file_path: Path to the uploaded file
            project_id: Project ID to associate with

        Returns:
            Created Story instance
        """
        result = self.extract_from_file(file_path, project_id)

        # Get project config for metadata
        project = Project.get(project_id)
        if not project:
            raise ValueError(f"Project {project_id} not found")

        # Create story from extracted text
        story = Story(
            project_id=project_id,
            content=result["text"],
            genre=project.config.get("genre", "story"),
            language=project.config.get("language", "en"),
            duration_target=self._estimate_duration(result["text"]),
            status="finalized",
        )
        story.save()

        # Update project status
        project.status = "active"
        project.save()

        logger.info(f"Story created from document for project {project_id}")
        return story

    def _extract_txt(self, file_path: Path) -> Dict[str, Any]:
        """Extract text from a plain text file."""
        text = file_path.read_text(encoding="utf-8", errors="replace")
        word_count = len(text.split())

        return {
            "text": text.strip(),
            "quality": "high" if word_count > 100 else "low",
            "metadata": {
                "file_type": "txt",
                "word_count": word_count,
                "char_count": len(text),
                "line_count": text.count("\n") + 1,
            },
        }

    def _extract_pdf(self, file_path: Path) -> Dict[str, Any]:
        """Extract text from a PDF file using PyPDF2 or pdfplumber."""
        text = ""
        metadata = {
            "file_type": "pdf",
            "pages": 0,
        }

        # Try pdfplumber first (better text extraction)
        try:
            import pdfplumber
            with pdfplumber.open(file_path) as pdf:
                pages = []
                for page in pdf.pages:
                    page_text = page.extract_text() or ""
                    pages.append(page_text)
                text = "\n\n".join(pages)
                metadata["pages"] = len(pdf.pages)
            logger.info(f"Extracted PDF using pdfplumber: {len(pdf.pages)} pages")
        except ImportError:
            logger.warning("pdfplumber not installed, trying PyPDF2...")
            try:
                import PyPDF2
                with open(file_path, "rb") as f:
                    reader = PyPDF2.PdfReader(f)
                    pages = []
                    for page in reader.pages:
                        page_text = page.extract_text() or ""
                        pages.append(page_text)
                    text = "\n\n".join(pages)
                    metadata["pages"] = len(reader.pages)
                logger.info(f"Extracted PDF using PyPDF2: {len(reader.pages)} pages")
            except ImportError:
                logger.warning("Neither pdfplumber nor PyPDF2 installed, trying pdftotext CLI...")
                text = self._extract_pdf_cli(file_path)
                metadata["pages"] = 0  # Unknown
        except Exception as e:
            logger.error(f"PDF extraction failed: {e}, trying CLI fallback...")
            text = self._extract_pdf_cli(file_path)

        word_count = len(text.split()) if text else 0
        metadata["word_count"] = word_count
        metadata["char_count"] = len(text)

        # Check if text extraction was successful
        if word_count < 10:
            # PDF might be scanned — suggest OCR
            metadata["needs_ocr"] = True
            return {
                "text": text.strip() if text else "",
                "quality": "low",
                "metadata": metadata,
            }

        return {
            "text": text.strip(),
            "quality": "high" if word_count > 500 else "medium" if word_count > 100 else "low",
            "metadata": metadata,
        }

    def _extract_pdf_cli(self, file_path: Path) -> str:
        """Fallback PDF extraction using pdftotext CLI tool."""
        try:
            import subprocess
            result = subprocess.run(
                ["pdftotext", str(file_path), "-"],
                capture_output=True, text=True, timeout=60
            )
            if result.returncode == 0:
                return result.stdout
        except (FileNotFoundError, subprocess.TimeoutExpired) as e:
            logger.warning(f"pdftotext not available: {e}")
        return ""

    def _extract_docx(self, file_path: Path) -> Dict[str, Any]:
        """Extract text from a DOCX file using python-docx."""
        text = ""
        metadata = {
            "file_type": "docx",
            "paragraphs": 0,
        }

        try:
            import docx
            doc = docx.Document(str(file_path))
            paragraphs = []
            for para in doc.paragraphs:
                if para.text.strip():
                    paragraphs.append(para.text.strip())
            text = "\n\n".join(paragraphs)
            metadata["paragraphs"] = len(paragraphs)
        except ImportError:
            logger.error("python-docx not installed. Install with: pip install python-docx")
            raise RuntimeError(
                "python-docx is required for DOCX extraction. "
                "Install with: pip install python-docx"
            )

        word_count = len(text.split()) if text else 0
        metadata["word_count"] = word_count
        metadata["char_count"] = len(text)

        return {
            "text": text.strip(),
            "quality": "high" if word_count > 500 else "medium" if word_count > 100 else "low",
            "metadata": metadata,
        }

    def _extract_image_ocr(self, file_path: Path) -> Dict[str, Any]:
        """Extract text from an image using OCR (Tesseract or API)."""
        text = ""
        metadata = {
            "file_type": "image",
            "ocr_engine": "none",
        }

        # Try Tesseract first
        text = self._ocr_tesseract(file_path)
        if text:
            metadata["ocr_engine"] = "tesseract"

        # Fallback to OCR provider if available
        if not text or len(text.split()) < 10:
            text = self._ocr_provider(file_path)
            if text:
                metadata["ocr_engine"] = "provider"

        word_count = len(text.split()) if text else 0
        metadata["word_count"] = word_count
        metadata["char_count"] = len(text)

        quality = "high" if word_count > 100 else "medium" if word_count > 10 else "low"

        return {
            "text": text.strip(),
            "quality": quality,
            "metadata": metadata,
        }

    def _ocr_tesseract(self, file_path: Path) -> str:
        """Extract text using Tesseract OCR CLI."""
        try:
            import subprocess
            result = subprocess.run(
                ["tesseract", str(file_path), "stdout"],
                capture_output=True, text=True, timeout=120
            )
            if result.returncode == 0:
                return result.stdout
        except (FileNotFoundError, subprocess.TimeoutExpired) as e:
            logger.warning(f"Tesseract not available: {e}")
        return ""

    def _ocr_provider(self, file_path: Path) -> str:
        """Extract text using an OCR provider."""
        try:
            from providers.ocr import TesseractOCRProvider
            provider = TesseractOCRProvider()
            return provider.process(str(file_path))
        except Exception as e:
            logger.warning(f"OCR provider failed: {e}")
        return ""

    def _estimate_duration(self, text: str) -> int:
        """Estimate video duration in seconds based on word count.

        Average narration speed: ~150 words per minute.
        """
        word_count = len(text.split())
        minutes = word_count / 150
        return int(minutes * 60)

    def validate_file(self, file_path: Path) -> Tuple[bool, str]:
        """Validate an uploaded file before extraction.

        Args:
            file_path: Path to the file

        Returns:
            Tuple of (is_valid, error_message)
        """
        if not file_path.exists():
            return False, "File not found"

        ext = file_path.suffix.lower()
        if ext not in self.SUPPORTED_EXTENSIONS:
            return False, f"Unsupported file type: {ext}"

        # Check file size (max 50MB)
        max_size = 50 * 1024 * 1024
        if file_path.stat().st_size > max_size:
            return False, f"File too large: {file_path.stat().st_size / 1024 / 1024:.1f}MB (max 50MB)"

        return True, ""
