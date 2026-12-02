"""Local scanned document and image OCR engine using rapidocr-onnxruntime."""
from pathlib import Path
from typing import Dict, Any, List
import io

_ocr_instance = None


class OCRUnavailableError(RuntimeError):
    """Raised when the optional OCR engine is not installed on this server."""


def get_ocr_engine():
    """Lazy singleton getter for the local RapidOCR engine.

    The heavy OCR/OpenCV stack is only imported the first time a scanned
    document or photo is processed, so app start-up stays fast and the app
    still runs on hosts where OCR cannot be installed.
    """
    global _ocr_instance
    if _ocr_instance is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except Exception as exc:  # ImportError, or cv2 system-library errors
            raise OCRUnavailableError(
                "Photo/scan reading is not available on this server. "
                "Please upload a text PDF, Excel or CSV file instead."
            ) from exc
        _ocr_instance = RapidOCR()
    return _ocr_instance


def extract_ocr_from_image(image_path_or_bytes: Any) -> Dict[str, Any]:
    """Run local OCR on an image file (PNG/JPG) or image bytes.
    
    Returns:
        dict containing:
            - text: consolidated recognized text
            - lines: list of recognized text strings
            - avg_confidence: float between 0.0 and 1.0
    """
    engine = get_ocr_engine()

    if isinstance(image_path_or_bytes, (str, Path)):
        img_path = str(Path(image_path_or_bytes).resolve())
        result, _ = engine(img_path)
    elif isinstance(image_path_or_bytes, bytes):
        from PIL import Image
        image = Image.open(io.BytesIO(image_path_or_bytes))
        result, _ = engine(image)
    else:
        result, _ = engine(image_path_or_bytes)

    if not result:
        return {"text": "", "lines": [], "avg_confidence": 0.0}

    lines: List[str] = []
    confidences: List[float] = []

    for item in result:
        # RapidOCR returns [box, text, score]
        if len(item) >= 3:
            _, text, score = item[0], item[1], float(item[2])
            if text.strip():
                lines.append(text.strip())
                confidences.append(score)

    consolidated_text = "\n".join(lines)
    avg_confidence = round(sum(confidences) / len(confidences), 3) if confidences else 0.0

    return {
        "text": consolidated_text,
        "lines": lines,
        "avg_confidence": avg_confidence,
    }


def extract_ocr_from_scanned_pdf(pdf_path: Path) -> Dict[str, Any]:
    """Extract text from scanned PDF pages by rendering them and running RapidOCR."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(pdf_path))
    all_lines: List[str] = []
    all_scores: List[float] = []

    for page in pdf:
        pil_image = page.render(scale=2.0).to_pil()
        res = extract_ocr_from_image(pil_image)
        all_lines.extend(res["lines"])
        if res["lines"]:
            all_scores.append(res["avg_confidence"])

    consolidated = "\n".join(all_lines)
    overall_conf = round(sum(all_scores) / len(all_scores), 3) if all_scores else 0.0

    return {
        "text": consolidated,
        "lines": all_lines,
        "avg_confidence": overall_conf,
    }
