import datetime
import io
import json
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
import fitz
from fastapi import HTTPException, UploadFile
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from src.correction.classified_matcher import (
    load_db_questions_for_subject,
    load_file_papers_for_subject,
    match_question_candidate,
)
from src.config import settings
from src.correction.grader import (
    GRADER_MODELS,
    INDEXER_MODELS,
    audit_and_enforce_rubric,
    build_marking_prompt,
    call_vision_async,
)

CLASSIFIED_REPORTS_DIR = settings.REPORTS_DIR / "classified"
CLASSIFIED_REPORTS_DIR.mkdir(parents=True, exist_ok=True)

FINGERPRINT_PROMPT = """You are a fast OCR question fingerprint extractor.
Look at the PRINTED text, math formulas, and printed problem statements in this image.
IGNORE student handwriting for this step.
Extract ONLY this compact JSON:
{
  "question_number_hint": <integer or null if not printed>,
  "paper_session_hint": <string like 'May 2025' or 'WST01' or null if not visible>,
  "distinctive_phrases": ["3 to 5 key mathematical phrases, symbols, or variable definitions seen in the printed question"],
  "numeric_data": ["all distinct numbers, constants, probabilities, or coordinates printed in the problem stem"],
  "stem_summary": "one concise sentence summarizing the mathematical context"
}
Output STRICT valid JSON only. Keep it short to minimize tokens."""


def prepare_image_for_ai(raw_bytes: bytes, max_width: int = 1200) -> bytes:
    """Optimizes and compresses uploaded question image to minimize tokens and payload size."""
    try:
        im = Image.open(io.BytesIO(raw_bytes))
        if im.mode in ("RGBA", "P"):
            im = im.convert("RGB")
        if im.width > max_width:
            ratio = max_width / im.width
            im = im.resize((max_width, int(im.height * ratio)), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=82, optimize=True)
        return buf.getvalue()
    except Exception:
        return raw_bytes


def extract_pages_from_upload(filename: str, raw_bytes: bytes) -> List[Dict[str, Any]]:
    """Extracts normalized JPEG page items from uploaded images or multi-page PDFs."""
    items: List[Dict[str, Any]] = []
    if filename.lower().endswith(".pdf"):
        try:
            doc = fitz.open(stream=raw_bytes, filetype="pdf")
            for p_idx in range(len(doc)):
                pix = doc[p_idx].get_pixmap(dpi=130)
                im = Image.open(io.BytesIO(pix.tobytes("png")))
                if im.mode in ("RGBA", "P"):
                    im = im.convert("RGB")
                if im.width > 1200:
                    ratio = 1200 / im.width
                    im = im.resize((1200, int(im.height * ratio)), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=82, optimize=True)
                items.append(
                    {
                        "page_index": p_idx + 1,
                        "filename": f"{filename} (Page {p_idx + 1})",
                        "bytes": buf.getvalue(),
                    }
                )
        except Exception as e:
            print(f"[Classified] Error parsing PDF {filename}: {e}")
    else:
        items.append({"page_index": 1, "filename": filename, "bytes": prepare_image_for_ai(raw_bytes)})
    return items


async def match_and_grade_classified(
    *,
    files: List[UploadFile],
    subject_code: str,
    cached_questions: Optional[str],
    db: AsyncSession,
) -> Dict[str, Any]:
    """Unpacks uploads, matches/fingerprints questions, grades them, and archives history."""
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded.")

    extracted_image_items: List[Dict[str, Any]] = []
    for f in files:
        f_bytes = await f.read()
        if f_bytes:
            extracted_image_items.extend(extract_pages_from_upload(f.filename or "question.jpg", f_bytes))

    if not extracted_image_items:
        raise HTTPException(
            status_code=400, detail="Uploaded file(s) could not be parsed as images or PDFs."
        )

    sub = subject_code.upper().strip()
    candidate_questions = await load_db_questions_for_subject(sub, db)
    existing_keys = {
        f"{q['subject_code']}_{q['session']}_{q['year']}_q{q['question_number']}"
        for q in candidate_questions
    }
    for fq in load_file_papers_for_subject(sub):
        key = f"{fq['subject_code']}_{fq['session']}_{fq['year']}_q{fq['question_number']}"
        if key not in existing_keys:
            existing_keys.add(key)
            candidate_questions.append(fq)

    if not candidate_questions:
        return {
            "status": "not_found",
            "matched": False,
            "confidence": 0.0,
            "message": f"No past papers are currently ingested for subject '{sub}'. Please ingest past papers into the wiki first.",
            "questions": [],
        }

    parsed_cache: List[Dict[str, Any]] = []
    if cached_questions:
        try:
            raw_c = json.loads(cached_questions)
            if isinstance(raw_c, list):
                parsed_cache = raw_c
        except Exception:
            parsed_cache = []

    processed_questions = []
    seen_matched_q_nums = set()
    MATCH_THRESHOLD = 0.45

    for idx, item in enumerate(extracted_image_items):
        img_bytes = item["bytes"]
        item_name = item["filename"]
        best_cand = None
        confidence = 0.0
        diagnostics: Dict[str, Any] = {}

        if parsed_cache:
            cache_entry = (
                parsed_cache[idx]
                if idx < len(parsed_cache)
                else (parsed_cache[-1] if len(parsed_cache) == 1 else None)
            )
            if cache_entry:
                c_qnum = cache_entry.get("question_number")
                c_sess = str(cache_entry.get("session_name") or cache_entry.get("session") or "").lower()
                c_year = cache_entry.get("year")
                for cand in candidate_questions:
                    if cand.get("question_number") == c_qnum:
                        cand_sess = str(cand.get("session") or "").lower()
                        if (not c_sess or c_sess in cand_sess or cand_sess in c_sess) and (
                            not c_year or str(cand.get("year")) == str(c_year)
                        ):
                            best_cand = cand
                            confidence = 1.0
                            diagnostics = {"cached": True}
                            break

        if not best_cand:
            try:
                fingerprint = await call_vision_async(
                    img_bytes,
                    FINGERPRINT_PROMPT,
                    mime_type="image/jpeg",
                    enable_thinking=False,
                    models_override=INDEXER_MODELS,
                )
            except Exception as e:
                processed_questions.append(
                    {
                        "source_file": item_name,
                        "matched": False,
                        "confidence": 0.0,
                        "status": "scan_failed",
                        "message": f"OCR scan failed: {str(e)}",
                    }
                )
                continue

            best_cand, confidence, diagnostics = match_question_candidate(fingerprint, candidate_questions)
            if not best_cand or confidence < MATCH_THRESHOLD:
                processed_questions.append(
                    {
                        "source_file": item_name,
                        "matched": False,
                        "confidence": round(confidence * 100, 1),
                        "status": "not_found",
                        "message": f"Question not found in {sub} past paper bank.",
                        "fingerprint": fingerprint,
                        "diagnostics": diagnostics,
                    }
                )
                continue

        dedup_key = f"{best_cand['session']}_{best_cand['question_number']}"
        if dedup_key in seen_matched_q_nums:
            continue
        seen_matched_q_nums.add(dedup_key)

        grading_payload = {
            "paper": {
                "board": "Pearson Edexcel",
                "qualification": "IAL",
                "subject_code": best_cand["subject_code"],
                "subject_title": best_cand["paper_title"],
                "session": best_cand["session"],
                "year": best_cand["year"],
            },
            "question": {
                "question_number": best_cand["question_number"],
                "total_marks": best_cand["total_marks"],
                "chapter_title": best_cand["chapter_title"],
                "stem_md": best_cand["stem_md"],
                "parts": [
                    {
                        "part_label": p.get("part_label") or p.get("label", "(a)"),
                        "marks": p.get("marks") or p.get("marks_available", 1),
                        "text_md": p.get("text_md", ""),
                        "target_answer": p.get("target_answer", ""),
                        "accepted_forms": p.get("accepted_forms", []),
                        "mark_scheme": p.get("mark_scheme", []),
                    }
                    for p in best_cand["parts"]
                ],
            },
        }

        try:
            raw_grade_result = await call_vision_async(
                img_bytes,
                build_marking_prompt(grading_payload),
                mime_type="image/jpeg",
                enable_thinking=True,
                thinking_budget=settings.GEMINI_THINKING_BUDGET,
                models_override=GRADER_MODELS,
            )
            final_grading = audit_and_enforce_rubric(raw_grade_result, grading_payload)
            processed_questions.append(
                {
                    "source_file": item_name,
                    "matched": True,
                    "status": "graded",
                    "confidence": round(confidence * 100, 1),
                    "paper_info": {
                        "subject_code": best_cand["subject_code"],
                        "paper_title": best_cand["paper_title"],
                        "session": f"{best_cand['session']} {best_cand['year']}",
                        "session_name": best_cand["session"],
                        "year": best_cand["year"],
                        "question_number": best_cand["question_number"],
                        "total_marks": best_cand["total_marks"],
                        "chapter_title": best_cand["chapter_title"],
                        "stem_md": best_cand["stem_md"],
                    },
                    "diagnostics": diagnostics,
                    "grading": final_grading,
                }
            )
        except Exception as e:
            processed_questions.append(
                {
                    "source_file": item_name,
                    "matched": True,
                    "confidence": round(confidence * 100, 1),
                    "status": "grade_failed",
                    "message": f"Question matched but grading failed: {str(e)}",
                    "paper_info": {
                        "subject_code": best_cand["subject_code"],
                        "question_number": best_cand["question_number"],
                    },
                }
            )

    matched_questions = [q for q in processed_questions if q.get("matched") and q.get("grading")]
    unmatched_questions = [q for q in processed_questions if not q.get("matched")]
    total_awarded = sum(q["grading"]["student_marks_awarded"] for q in matched_questions)
    total_available = sum(q["grading"]["total_marks_available"] for q in matched_questions)
    percentage = f"{round((total_awarded / max(1, total_available)) * 100, 1)}%"

    submission_id = f"cls-{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    report_payload = {
        "id": submission_id,
        "submission_time": datetime.datetime.now().strftime("%d %b %Y, %H:%M"),
        "subject_code": sub,
        "status": "success" if matched_questions else "not_found",
        "total_files_uploaded": len(files),
        "total_pages_scanned": len(extracted_image_items),
        "total_questions_detected": len(processed_questions),
        "matched_count": len(matched_questions),
        "unmatched_count": len(unmatched_questions),
        "total_marks_awarded": total_awarded,
        "total_marks_available": total_available,
        "percentage": percentage,
        "questions": processed_questions,
    }

    try:
        with open(CLASSIFIED_REPORTS_DIR / f"{submission_id}.json", "w", encoding="utf-8") as f:
            json.dump(report_payload, f, indent=2)
    except Exception as e:
        print(f"[Classified History Error] Could not save history: {e}")

    return report_payload


def list_classified_history_items(subject_code: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists saved classified submissions sorted by modification time descending."""
    history: List[Dict[str, Any]] = []
    sub_filter = subject_code.upper().strip() if subject_code else None
    for f in sorted(CLASSIFIED_REPORTS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            with open(f, "r", encoding="utf-8") as fp:
                data = json.load(fp)
                if sub_filter and data.get("subject_code") != sub_filter:
                    continue
                history.append(
                    {
                        "id": data.get("id", f.stem),
                        "submission_time": data.get("submission_time", ""),
                        "subject_code": data.get("subject_code", "WST01"),
                        "status": data.get("status", "success"),
                        "matched_count": data.get("matched_count", 0),
                        "unmatched_count": data.get("unmatched_count", 0),
                        "total_marks_awarded": data.get("total_marks_awarded", 0),
                        "total_marks_available": data.get("total_marks_available", 0),
                        "percentage": data.get("percentage", "0%"),
                        "total_pages_scanned": data.get("total_pages_scanned", 1),
                    }
                )
        except Exception:
            continue
    return history
