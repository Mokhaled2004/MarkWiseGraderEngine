import io
from typing import Dict, List, Optional
import fitz  # PyMuPDF
from PIL import Image, ImageChops

# Standard 24-page Pearson Edexcel IAL Statistics S1 layout
STANDARD_24_PAGE_MAP = {
    1: [2, 3],
    2: [4, 5],
    3: [6, 7, 8, 9],
    4: [10, 11],
    5: [12, 13, 14, 15],
    6: [16, 17, 18, 19],
    7: [20, 21, 22, 23, 24],
}


def slice_pages_for_question(
    doc: fitz.Document,
    page_numbers: List[int],
    dpi: int = 180,
    max_width: int = 1600,
) -> bytes:
    """
    Deterministically extracts and vertically stitches the exact pages allocated
    for a question, optimizing resolution and JPEG compression for minimal tokens.
    page_numbers are 1-indexed (e.g. [2, 3] or [5]).
    """
    imgs: List[Image.Image] = []
    total_pages = len(doc)

    for p in page_numbers:
        p_idx = p - 1  # 0-indexed in PyMuPDF
        if 0 <= p_idx < total_pages:
            pix = doc[p_idx].get_pixmap(dpi=dpi)
            im = Image.open(io.BytesIO(pix.tobytes("png")))
            imgs.append(im)

    if not imgs:
        pix = doc[0].get_pixmap(dpi=dpi)
        imgs.append(Image.open(io.BytesIO(pix.tobytes("png"))))

    total_height = sum(im.height for im in imgs)
    max_w = max(im.width for im in imgs)
    combined = Image.new("RGB", (max_w, total_height), (255, 255, 255))

    y_offset = 0
    for im in imgs:
        combined.paste(im, (0, y_offset))
        y_offset += im.height

    if combined.width > max_width:
        ratio = max_width / combined.width
        new_size = (max_width, int(combined.height * ratio))
        combined = combined.resize(new_size, Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    combined.save(buf, format="JPEG", quality=90, optimize=True)
    return buf.getvalue()


def slice_pages_as_list(
    doc: fitz.Document,
    page_numbers: List[int],
    dpi: int = 180,
    max_width: int = 1600,
    quality: int = 90,
) -> List[bytes]:
    """
    Extracts each mapped PDF page as a separate sharp JPEG image (no vertical stitching),
    preserving small handwriting details (exponents, signs, subscripts) on multi-page answers.
    """
    pages_bytes: List[bytes] = []
    total_pages = len(doc)

    target_pages = [p for p in page_numbers if 1 <= p <= total_pages]
    if not target_pages and total_pages > 0:
        target_pages = [1]

    for p in target_pages:
        pix = doc[p - 1].get_pixmap(dpi=dpi)
        im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
        if im.width > max_width:
            ratio = max_width / im.width
            im = im.resize((max_width, int(im.height * ratio)), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=quality, optimize=True)
        pages_bytes.append(buf.getvalue())

    return pages_bytes


def render_page_thumbnails(doc: fitz.Document, dpi: int = 70, max_width: int = 600) -> List[bytes]:
    """Renders compact JPEG thumbnails for every page in a PDF document."""
    thumbs: List[bytes] = []
    for i in range(len(doc)):
        pix = doc[i].get_pixmap(dpi=dpi)
        im = Image.open(io.BytesIO(pix.tobytes("png")))
        if im.width > max_width:
            ratio = max_width / im.width
            im = im.resize((max_width, int(im.height * ratio)), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=65)
        thumbs.append(buf.getvalue())
    return thumbs


# ---------------------------------------------------------------------------
# Blank-page filtering (code-only, no model call)
# ---------------------------------------------------------------------------
# Printed exam pages are greyscale (text, ruled lines, hatched margins, barcodes),
# so any saturated pixel is candidate ink (blue/red pen, digital stylus, highlighter).
_INK_SATURATION_MIN = 80        # HSV saturation (0-255) that counts as coloured ink
_INK_VALUE_MIN = 40             # ignore near-black noise where hue is meaningless
_PAGE_INK_RATIO_MIN = 0.0004    # ~100 ink pixels on an A4 page at 50 dpi
_DOC_COLOURED_RATIO_MIN = 0.002 # document must clearly contain coloured ink to enable filtering


def _coloured_ink_ratio(page: "fitz.Page", dpi: int = 50) -> float:
    pix = page.get_pixmap(dpi=dpi)
    im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    _, s, v = im.convert("HSV").split()
    s_mask = s.point(lambda x: 255 if x >= _INK_SATURATION_MIN else 0)
    v_mask = v.point(lambda x: 255 if x >= _INK_VALUE_MIN else 0)
    ink = ImageChops.multiply(s_mask, v_mask)
    ink_px = ink.histogram()[255]
    return ink_px / float(im.width * im.height or 1)


def compute_page_ink_scores(doc: fitz.Document) -> Dict[int, float]:
    """Returns {1-indexed page number: coloured-ink pixel ratio} for every page."""
    scores: Dict[int, float] = {}
    for i in range(len(doc)):
        try:
            scores[i + 1] = _coloured_ink_ratio(doc[i])
        except Exception:
            scores[i + 1] = 1.0  # never drop a page we failed to analyse
    return scores


def _is_coloured_ink_document(ink_scores: Optional[Dict[int, float]]) -> bool:
    """True only when at least half of the pages clearly contain coloured ink (protects black-ink scans with 1 tinted page)."""
    if not ink_scores:
        return False
    coloured_pages = sum(1 for v in ink_scores.values() if v >= _DOC_COLOURED_RATIO_MIN)
    return coloured_pages >= max(2, len(ink_scores) // 2)


def filter_pages_with_ink(page_numbers: List[int], ink_scores: Optional[Dict[int, float]]) -> List[int]:
    """
    Drops blank "continued" pages for a question. Conservative by design:
    - Disabled entirely unless the majority of the script clearly uses coloured ink (black-ink scans are never filtered).
    - Always keeps at least one page (the one with the most ink).
    """
    if not page_numbers or not ink_scores:
        return page_numbers
    if not _is_coloured_ink_document(ink_scores):
        return page_numbers
    kept = [p for p in page_numbers if ink_scores.get(p, 1.0) >= _PAGE_INK_RATIO_MIN]
    if not kept:
        kept = [max(page_numbers, key=lambda p: ink_scores.get(p, 0.0))]
    return kept


def detect_blank_parts(
    doc: fitz.Document,
    page_numbers: List[int],
    part_labels: List[str],
    ink_scores: Optional[Dict[int, float]],
) -> List[str]:
    """
    Conservative per-part ink check for coloured-ink scripts with a PDF text layer.
    Locates each printed part label `(a)`, `(b)`, ... and checks whether the vertical
    band from that label down to the next label (or page bottom) has zero coloured ink.
    Never flags a part as blank unless the script uses coloured ink and the label band
    is cleanly bounded on the same page with < 0.00015 coloured-ink ratio.
    """
    if not page_numbers or not part_labels or not ink_scores:
        return []
    if not _is_coloured_ink_document(ink_scores):
        return []

    # Locate (page_idx, y0) for each requested part label in order
    label_positions: List[Optional[tuple]] = []
    search_idx = 0
    for p_num in page_numbers:
        if not (1 <= p_num <= len(doc)):
            continue
        page = doc[p_num - 1]
        words = page.get_text("words") or []
        if not words:
            continue
        # Scan words in vertical order for matching part labels like "(a)", "(b)"
        sorted_words = sorted(words, key=lambda w: (round(w[1], 1), w[0]))
        while search_idx < len(part_labels):
            target = part_labels[search_idx].strip().lower()
            found = None
            for w in sorted_words:
                txt = str(w[4]).strip().lower()
                if txt == target and w[0] < page.rect.width * 0.25:
                    if not label_positions or (
                        label_positions[-1] is None
                        or label_positions[-1][0] < p_num
                        or w[1] > label_positions[-1][1] + 10
                    ):
                        found = (p_num, float(w[1]))
                        break
            if found is None:
                break
            label_positions.append(found)
            search_idx += 1

    if len(label_positions) != len(part_labels):
        return []

    blank: List[str] = []
    for idx, label in enumerate(part_labels):
        pos = label_positions[idx]
        if pos is None:
            continue
        p_num, y_start = pos
        page = doc[p_num - 1]
        next_pos = label_positions[idx + 1] if idx + 1 < len(label_positions) else None
        # Only evaluate when bounded on the same page (or last part on last mapped page)
        if next_pos and next_pos[0] == p_num:
            y_end = next_pos[1] - 4
        elif next_pos is None and p_num == page_numbers[-1]:
            y_end = float(page.rect.height) - 20
        else:
            continue

        if y_end - y_start < 18:
            continue

        clip = fitz.Rect(0, max(0.0, y_start - 8), page.rect.width, min(page.rect.height, y_end))
        pix = page.get_pixmap(dpi=50, clip=clip)
        im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
        _, s, v = im.convert("HSV").split()
        s_mask = s.point(lambda x: 255 if x >= _INK_SATURATION_MIN else 0)
        v_mask = v.point(lambda x: 255 if x >= _INK_VALUE_MIN else 0)
        ink = ImageChops.multiply(s_mask, v_mask)
        ratio = ink.histogram()[255] / float(im.width * im.height or 1)
        if ratio < 0.00015:
            blank.append(label)

    return blank
