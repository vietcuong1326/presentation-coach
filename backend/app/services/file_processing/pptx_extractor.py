import base64
import logging
import shutil
import subprocess
import tempfile
from typing import List, Dict, Any, Union, Optional, Iterable
from pathlib import Path
import io
import fitz  # PyMuPDF
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from app.core.errors import AppException
from app.services.file_processing.pdf_extractor import extract_images_from_pdf

logger = logging.getLogger(__name__)


def extract_text_from_pptx(file_source: Union[str, Path, bytes]) -> List[Dict[str, Any]]:
    """
    Extracts text per slide from a PowerPoint PPTX file.
    Returns:
        [
            {"page_number": 1, "text": "Slide 1 title and content"},
            {"page_number": 2, "text": "Slide 2 content"},
            ...
        ]
    """
    try:
        if isinstance(file_source, bytes):
            prs = Presentation(io.BytesIO(file_source))
        else:
            prs = Presentation(str(file_source))

        slides_content = []
        for slide_idx, slide in enumerate(prs.slides):
            text_runs = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    for paragraph in shape.text_frame.paragraphs:
                        text = paragraph.text.strip()
                        if text:
                            text_runs.append(text)
            
            combined_text = "\n".join(text_runs)
            slides_content.append({
                "page_number": slide_idx + 1,
                "text": combined_text,
            })

        return slides_content
    except Exception as e:
        raise AppException(
            code="PPTX_EXTRACTION_ERROR",
            message=f"Failed to extract text from PPTX slide file: {str(e)}",
            status_code=400,
        )


def _find_libreoffice_binary() -> Optional[str]:
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def _iter_picture_shapes(shapes: Iterable[Any]):
    """Yields picture shapes recursively, including those nested in grouped shapes."""
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
            yield shape
        elif shape.shape_type == MSO_SHAPE_TYPE.GROUP and hasattr(shape, "shapes"):
            yield from _iter_picture_shapes(shape.shapes)


def _encode_image_bytes_to_jpeg(
    img_bytes: bytes,
    ext: str,
    max_width: int = 960,
    jpg_quality: int = 75,
) -> Optional[bytes]:
    """Normalizes an embedded image into a bounded-width RGB JPEG using PyMuPDF."""
    doc = None
    try:
        doc = fitz.open(stream=img_bytes, filetype=ext.lower().lstrip("."))
        if len(doc) == 0:
            return None
        page = doc[0]
        rect = page.rect
        scale = min(1.0, max_width / rect.width) if rect.width > max_width else 1.0
        mat = fitz.Matrix(scale, scale)
        pix = page.get_pixmap(matrix=mat, alpha=False)
        return pix.tobytes("jpeg", jpg_quality=jpg_quality)
    except Exception:
        return None
    finally:
        if doc is not None:
            doc.close()


def _extract_embedded_images_from_pptx(
    file_source: Union[str, Path, bytes],
    max_images: int = 16,
    max_width: int = 960,
    jpg_quality: int = 75,
) -> List[Dict[str, Any]]:
    """Fallback extractor that pulls embedded picture shapes from PPTX slides."""
    if isinstance(file_source, bytes):
        if not file_source:
            return []
        prs = Presentation(io.BytesIO(file_source))
    else:
        prs = Presentation(str(file_source))

    images: List[Dict[str, Any]] = []
    for slide_idx, slide in enumerate(prs.slides):
        for shape in _iter_picture_shapes(slide.shapes):
            if len(images) >= max_images:
                return images
            try:
                img = shape.image
                jpeg_bytes = _encode_image_bytes_to_jpeg(
                    img.blob,
                    img.ext or "png",
                    max_width=max_width,
                    jpg_quality=jpg_quality,
                )
                if not jpeg_bytes:
                    continue
                images.append({
                    "page_number": slide_idx + 1,
                    "mime_type": "image/jpeg",
                    "image_base64": base64.b64encode(jpeg_bytes).decode("ascii"),
                    "source": "embedded_image",
                })
            except Exception:
                continue
    return images


def extract_images_from_pptx(
    file_source: Union[str, Path, bytes],
    max_slides: int = 16,
    max_width: int = 960,
    jpg_quality: int = 75,
) -> List[Dict[str, Any]]:
    """
    Extracts bounded JPEG slide images from a PPTX file.
    Prefers full-slide rendering via LibreOffice headless + PyMuPDF when available,
    and falls back to extracting embedded picture shapes via python-pptx.
    """
    if max_slides <= 0:
        return []
    if isinstance(file_source, bytes) and not file_source:
        return []

    soffice_bin = _find_libreoffice_binary()
    if soffice_bin:
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_path = Path(tmp_dir)
                if isinstance(file_source, bytes):
                    pptx_path = tmp_path / "slides.pptx"
                    pptx_path.write_bytes(file_source)
                else:
                    pptx_path = Path(file_source)

                lo_profile_uri = (tmp_path / "lo_profile").as_uri()
                res = subprocess.run(
                    [
                        soffice_bin,
                        f"-env:UserInstallation={lo_profile_uri}",
                        "--headless",
                        "--convert-to", "pdf",
                        "--outdir", str(tmp_path),
                        str(pptx_path),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=60,
                )
                pdf_path = tmp_path / f"{pptx_path.stem}.pdf"
                if res.returncode == 0 and pdf_path.exists() and pdf_path.stat().st_size > 0:
                    return extract_images_from_pdf(
                        pdf_path,
                        max_pages=max_slides,
                        max_width=max_width,
                        jpg_quality=jpg_quality,
                    )
                logger.warning("LibreOffice PPTX-to-PDF conversion did not produce a PDF; falling back to embedded images.")
        except Exception as exc:
            logger.warning("LibreOffice PPTX rendering failed (%s); falling back to embedded images.", exc)

    try:
        return _extract_embedded_images_from_pptx(
            file_source,
            max_images=max_slides,
            max_width=max_width,
            jpg_quality=jpg_quality,
        )
    except Exception as e:
        raise AppException(
            code="PPTX_IMAGE_EXTRACTION_ERROR",
            message=f"Failed to extract images from PPTX slide file: {str(e)}",
            status_code=400,
        )

