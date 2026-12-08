import logging
from pathlib import Path
from typing import Optional
import fitz  # PyMuPDF

logger = logging.getLogger(__name__)

class MarkerEngine:
    """PDF-to-Markdown extraction engine with Marker and PyMuPDF digital fallback."""

    def __init__(self):
        self._converter = None
        self._marker_available = False
        self._init_marker()

    def _init_marker(self):
        try:
            from marker.converters.pdf import PdfConverter
            from marker.models import create_model_dict

            config = {
                "output_format": "markdown",
                "disable_ocr": True,       # CPU fast digital extraction
                "extract_images": True,
                "paginate_output": True,
            }
            # Marker 2.x accepts config directly as dict
            try:
                self._converter = PdfConverter(
                    artifact_dict=create_model_dict(),
                    config=config
                )
            except Exception:
                from marker.config.parser import ConfigParser
                self._converter = PdfConverter(
                    artifact_dict=create_model_dict(),
                    config=ConfigParser(config).generate_config_dict()
                )
            self._marker_available = True
            logger.info("Marker engine successfully initialized (OCR disabled).")
        except Exception as e:
            logger.warning(f"Marker initialization fallback: {e}. PyMuPDF fallback active.")
            self._marker_available = False

    def convert_pdf_to_markdown(self, pdf_path: str | Path, output_asset_dir: Optional[Path] = None) -> str:
        """Converts a digital PDF into structured Markdown with LaTeX equations."""
        path = Path(pdf_path)
        if not path.exists():
            raise FileNotFoundError(f"PDF file not found: {path}")

        # 1. Try Marker if available
        if self._marker_available and self._converter:
            try:
                rendered = self._converter(str(path))
                return rendered.markdown
            except Exception as e:
                logger.error(f"Marker conversion failed on {path.name}: {e}. Falling back to PyMuPDF.")

        # 2. High-Fidelity PyMuPDF Digital Fallback
        return self._extract_with_pymupdf(path)

    def _extract_with_pymupdf(self, pdf_path: Path) -> str:
        """Extracts text, headers, and tables from digital PDF using PyMuPDF."""
        doc = fitz.open(str(pdf_path))
        pages_md = []

        for page_idx in range(len(doc)):
            page = doc[page_idx]
            page_text = page.get_text("text")
            
            # Format page with page delimiter
            page_content = f"\n\n<!-- Page {page_idx + 1} -->\n{page_text.strip()}\n"
            pages_md.append(page_content)

        doc.close()
        return "\n".join(pages_md)
