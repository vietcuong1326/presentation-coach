import base64
from typing import List, Dict, Any, Union
from pathlib import Path
import io
import fitz  # PyMuPDF
from app.core.errors import AppException


def extract_text_from_pdf(file_source: Union[str, Path, bytes]) -> List[Dict[str, Any]]:
    """
    Extracts text per page from a PDF presentation file.
    Returns:
        [
            {"page_number": 1, "text": "Slide 1 title and content"},
            {"page_number": 2, "text": "Slide 2 content"},
            ...
        ]
    """
    try:
        if isinstance(file_source, bytes):
            doc = fitz.open(stream=file_source, filetype="pdf")
        else:
            doc = fitz.open(str(file_source))

        pages_content = []
        for page_idx in range(len(doc)):
            page = doc[page_idx]
            text = page.get_text("text").strip()
            pages_content.append({
                "page_number": page_idx + 1,
                "text": text,
            })

        doc.close()
        return pages_content
    except Exception as e:
        raise AppException(
            code="PDF_EXTRACTION_ERROR",
            message=f"Failed to extract text from PDF slide file: {str(e)}",
            status_code=400,
        )


def _select_sample_indices(total_items: int, max_items: int) -> List[int]:
    """Selects evenly spaced indices across [0, total_items - 1], always including first and last when possible."""
    if total_items <= 0 or max_items <= 0:
        return []
    if total_items <= max_items:
        return list(range(total_items))
    if max_items == 1:
        return [0]
    indices = sorted({round(i * (total_items - 1) / (max_items - 1)) for i in range(max_items)})
    return indices


def extract_images_from_pdf(
    file_source: Union[str, Path, bytes],
    max_pages: int = 16,
    max_width: int = 960,
    jpg_quality: int = 75,
) -> List[Dict[str, Any]]:
    """
    Renders bounded, compressed JPEG page images from a PDF presentation file.
    Returns:
        [
            {"page_number": 1, "mime_type": "image/jpeg", "image_base64": "...", "source": "rendered_page"},
            ...
        ]
    """
    if max_pages <= 0:
        return []

    doc = None
    try:
        if isinstance(file_source, bytes):
            if not file_source:
                return []
            doc = fitz.open(stream=file_source, filetype="pdf")
        else:
            doc = fitz.open(str(file_source))

        total_pages = len(doc)
        selected_indices = _select_sample_indices(total_pages, max_pages)

        images: List[Dict[str, Any]] = []
        for page_idx in selected_indices:
            page = doc[page_idx]
            rect = page.rect
            scale = min(2.0, max_width / rect.width) if rect.width > 0 else 1.0
            mat = fitz.Matrix(scale, scale)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            jpeg_bytes = pix.tobytes("jpeg", jpg_quality=jpg_quality)
            images.append({
                "page_number": page_idx + 1,
                "mime_type": "image/jpeg",
                "image_base64": base64.b64encode(jpeg_bytes).decode("ascii"),
                "source": "rendered_page",
            })

        return images
    except Exception as e:
        raise AppException(
            code="PDF_IMAGE_EXTRACTION_ERROR",
            message=f"Failed to render images from PDF slide file: {str(e)}",
            status_code=400,
        )
    finally:
        if doc is not None:
            doc.close()

