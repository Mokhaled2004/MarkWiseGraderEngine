import re
import logging
from typing import Any
import psycopg2
from src.config import settings

logger = logging.getLogger(__name__)

_SYLLABUS_CACHE: dict[str, list[dict[str, Any]]] = {}

_STOP_WORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "will", "not",
    "may", "are", "use", "used", "using", "such", "can", "also", "only", "data",
    "simple", "concepts", "ideas", "basic", "applied", "required", "expected",
}


def _extract_terms(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9µσ]+", text.lower())
    return {w for w in words if len(w) >= 3 and w not in _STOP_WORDS}


def load_syllabus_chapters(subject_code: str = "WST01") -> list[dict[str, Any]]:
    """Loads chapters and topics for a subject from Neon DB `syllabus_chapters`."""
    code = (subject_code or "").strip().upper()
    if not code:
        return []
    if code in _SYLLABUS_CACHE:
        return _SYLLABUS_CACHE[code]

    if not settings.DATABASE_URL:
        return []

    chapters: list[dict[str, Any]] = []
    try:
        conn = psycopg2.connect(settings.DATABASE_URL)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT chapter_number, chapter_title, topics, order_index
                    FROM syllabus_chapters
                    WHERE UPPER(subject_code) = %s
                    ORDER BY order_index ASC
                    """,
                    (code,),
                )
                for ch_num, ch_title, topics, order_idx in cur.fetchall():
                    topic_list = topics if isinstance(topics, list) else []
                    term_pool = _extract_terms(str(ch_title or ""))
                    for t in topic_list:
                        if isinstance(t, dict):
                            term_pool |= _extract_terms(str(t.get("point") or ""))
                            term_pool |= _extract_terms(str(t.get("guidance") or ""))
                    chapters.append(
                        {
                            "chapter_number": str(ch_num or "").strip(),
                            "chapter_title": str(ch_title or "").strip(),
                            "order_index": int(order_idx or 0),
                            "terms": term_pool,
                        }
                    )
        finally:
            conn.close()
        _SYLLABUS_CACHE[code] = chapters
    except Exception as exc:
        logger.warning("Failed to load syllabus_chapters for %s from Neon DB: %s", code, exc)

    return chapters


def classify_question_chapter(q_num: int, text: str, subject_code: str = "WST01") -> str:
    """Classifies a question into its official syllabus chapter using Neon DB `syllabus_chapters`."""
    chapters = load_syllabus_chapters(subject_code)
    if not chapters:
        return ""

    q_terms = _extract_terms(text or "")
    best_item = chapters[0]
    best_score = -1

    for ch in chapters:
        overlap = len(q_terms & ch["terms"])
        if overlap > best_score:
            best_score = overlap
            best_item = ch

    return f"{best_item['chapter_number']}: {best_item['chapter_title']}"
