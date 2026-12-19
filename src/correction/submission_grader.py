import asyncio
import datetime
import hashlib
import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import fitz
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import settings
from src.correction.grader import (
    calculate_grade,
    grade_question_from_image_async,
    index_pdf_pages_visually,
    slice_pages_as_list,
    slice_pages_for_question,
)
from src.correction.pdf_slicer import compute_page_ink_scores, detect_blank_parts, filter_pages_with_ink
from src.correction.reports_service import REPORTS_DIR
from src.db.models import (
    ExamPaper,
    MarkSchemeItem,
    Question,
    QuestionPart,
    StudentSubmission,
    User,
)

# In-memory mark scheme cache: {cache_key: (monotonic_ts, paper_id, loaded_questions)}
_PAPER_RUBRIC_CACHE: Dict[str, Tuple[float, str, List[Tuple[Path, Dict[str, Any]]]]] = {}


def resolve_paper_dir(
    paper_id: Optional[str],
    paper_title: Optional[str],
    paper_code: str,
) -> Path:
    """Resolves the ingested rubric directory by paper_id, paper_title, or paper_code."""
    all_paper_dirs = [d for d in (settings.DATA_DIR / "papers").glob("*") if d.is_dir()]

    if paper_id:
        p_clean = paper_id.lower().replace("_", "").replace("-", "")
        for d in all_paper_dirs:
            d_clean = d.name.lower().replace("_", "").replace("-", "")
            if d_clean in p_clean or p_clean in d_clean:
                return d
            q1 = d / "q1.json"
            if q1.exists():
                try:
                    with open(q1, "r", encoding="utf-8") as f:
                        if json.load(f).get("paper", {}).get("id") == paper_id:
                            return d
                except Exception:
                    pass

    if paper_title:
        title_clean = paper_title.lower().replace(" ", "").replace("_", "").replace("-", "")
        for d in all_paper_dirs:
            if d.name.lower().replace("_", "").replace("-", "") in title_clean:
                return d

    matching = [d for d in all_paper_dirs if d.name.upper().startswith((paper_code or "WST01").upper())]
    return matching[0] if matching else (settings.DATA_DIR / "papers" / "WST01_May2025")


def load_paper_questions(
    papers_dir: Path,
    question_number: Optional[int],
    question_numbers: Optional[List[int]] = None,
) -> List[Tuple[Path, Dict[str, Any]]]:
    """Loads sorted question rubric JSONs from the target paper directory."""
    available_q_files = sorted(
        list(papers_dir.glob("q*.json")),
        key=lambda p: int(p.stem[1:]) if p.stem[1:].isdigit() else 999,
    )
    if not available_q_files:
        raise HTTPException(
            status_code=404, detail=f"No ingested question rubrics found for paper {papers_dir.name}."
        )

    target_set = set(question_numbers) if question_numbers else ({question_number} if question_number is not None else None)
    questions_to_grade: List[Tuple[Path, Dict[str, Any]]] = []
    for q_file in available_q_files:
        try:
            with open(q_file, "r", encoding="utf-8") as f:
                q_data = json.load(f)
                q_num = q_data.get("question", {}).get("question_number")
                if target_set is None or q_num in target_set:
                    questions_to_grade.append((q_file, q_data))
        except Exception:
            continue

    if not questions_to_grade:
        raise HTTPException(
            status_code=404,
            detail=f"Selected question(s) mark scheme not found in {papers_dir.name}.",
        )
    return questions_to_grade


async def load_paper_questions_from_db(
    db: AsyncSession,
    paper_id: Optional[str],
    paper_title: Optional[str],
    paper_code: str,
    question_number: Optional[int],
    question_numbers: Optional[List[int]] = None,
) -> Tuple[str, List[Tuple[Path, Dict[str, Any]]]]:
    """Loads ingested question rubrics and mark schemes from PostgreSQL (with 5-min in-memory cache)."""
    target_nums = sorted(set(question_numbers)) if question_numbers else ([question_number] if question_number is not None else None)
    q_key = ",".join(map(str, target_nums)) if target_nums else "all"
    cache_k = f"{paper_id or ''}|{paper_title or ''}|{paper_code or ''}|{q_key}"
    cached_entry = _PAPER_RUBRIC_CACHE.get(cache_k)
    if cached_entry and (time.monotonic() - cached_entry[0]) < 300.0:
        return cached_entry[1], cached_entry[2]

    paper: Optional[ExamPaper] = None

    if paper_id:
        res = await db.execute(select(ExamPaper).where(ExamPaper.id == paper_id))
        paper = res.scalars().first()

    if paper is None and paper_code:
        res = await db.execute(
            select(ExamPaper).where(ExamPaper.subject_code.ilike(paper_code.strip()))
        )
        candidates = res.scalars().all()
        if candidates:
            if paper_title:
                t_lower = paper_title.lower()
                for c in candidates:
                    if (c.session and c.session.lower() in t_lower) and (
                        c.year and str(c.year) in t_lower
                    ):
                        paper = c
                        break
            if paper is None:
                paper = candidates[0]

    if paper is None:
        return "", []

    q_stmt = select(Question).where(Question.paper_id == paper.id).order_by(Question.number)
    if target_nums:
        q_stmt = q_stmt.where(Question.number.in_(target_nums))
    q_res = await db.execute(q_stmt)
    questions = q_res.scalars().all()
    if not questions:
        return paper.id, []

    q_ids = [q.id for q in questions]
    parts_res = await db.execute(
        select(QuestionPart)
        .where(QuestionPart.question_id.in_(q_ids))
        .order_by(QuestionPart.order_index, QuestionPart.id)
    )
    all_parts = parts_res.scalars().all()

    part_ids = [p.id for p in all_parts]
    ms_by_part: Dict[str, MarkSchemeItem] = {}
    if part_ids:
        ms_res = await db.execute(
            select(MarkSchemeItem).where(MarkSchemeItem.part_id.in_(part_ids))
        )
        for ms in ms_res.scalars().all():
            ms_by_part[ms.part_id] = ms

    parts_by_q: Dict[str, List[QuestionPart]] = {}
    for part in all_parts:
        parts_by_q.setdefault(part.question_id, []).append(part)

    paper_meta = {
        "id": paper.id,
        "subject_code": paper.subject_code,
        "subject_title": paper.subject_title,
        "session": paper.session,
        "year": paper.year,
        "paper_number": paper.paper_number,
    }

    loaded: List[Tuple[Path, Dict[str, Any]]] = []
    for q in questions:
        q_parts = parts_by_q.get(q.id, [])
        chapter_title = (
            q_parts[0].topic_tag if q_parts and q_parts[0].topic_tag else "General"
        )
        page_nums = (
            q.page_numbers
            if isinstance(q.page_numbers, list) and q.page_numbers
            else ([q.page_number] if q.page_number else [])
        )
        q_data: Dict[str, Any] = {
            "paper": paper_meta,
            "question": {
                "question_number": q.number,
                "total_marks": q.total_marks,
                "chapter_title": chapter_title,
                "stem_md": q.stem_md or "",
                "page_numbers": page_nums,
                "parts": [
                    {
                        "part_label": part.label,
                        "marks": part.marks_available,
                        "command_word": part.command_word or "",
                        "text_md": part.text_md or "",
                        "target_answer": (
                            ms.target_answer
                            if (ms := ms_by_part.get(part.id)) and ms.target_answer
                            else ""
                        ),
                        "accepted_forms": (
                            ms.accepted_forms
                            if ms and isinstance(ms.accepted_forms, list)
                            else []
                        ),
                        "tolerance": (
                            ms.tolerance_rule if ms and ms.tolerance_rule else "exact"
                        ),
                        "mark_scheme": (
                            ms.mark_points if ms and isinstance(ms.mark_points, list) else []
                        ),
                    }
                    for part in q_parts
                ],
            },
        }
        loaded.append((Path(f"db_q{q.number}.json"), q_data))

    _PAPER_RUBRIC_CACHE[cache_k] = (time.monotonic(), paper.id, loaded)
    return paper.id, loaded


async def grade_submission_pipeline(
    *,
    content: bytes,
    filename: str,
    student_name: str,
    paper_code: str,
    paper_id: Optional[str],
    paper_title: Optional[str],
    candidate_number: Optional[str],
    question_number: Optional[int],
    question_numbers: Optional[List[int]] = None,
    persist: bool = True,
    grade_boundaries: Optional[Dict[str, Any]] = None,
    current_user: Optional[User],
    db: AsyncSession,
    checkpoint_questions: Optional[Dict[str, Dict[str, Any]]] = None,
    cached_page_map: Optional[Dict[int, List[int]]] = None,
    on_question_done: Optional[Any] = None,
    defer_on_partial: bool = False,
) -> Dict[str, Any]:
    """Runs page slicing/indexing, concurrent AI grading, DB persistence, and disk export."""
    t_paper_start = time.perf_counter()
    pdf_doc = None
    fallback_images: List[bytes] = []

    if filename.endswith(".pdf"):
        try:
            pdf_doc = fitz.open(stream=content, filetype="pdf")
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid PDF file: {e}")
    elif filename.endswith((".png", ".jpg", ".jpeg", ".webp")):
        fallback_images = [content]
    else:
        raise HTTPException(status_code=400, detail="Unsupported format. Upload a PDF or JPG/PNG image.")

    questions_to_grade: List[Tuple[Path, Dict[str, Any]]] = []
    paper_label = paper_id or paper_code

    if db is not None:
        db_paper_id, questions_to_grade = await load_paper_questions_from_db(
            db, paper_id, paper_title, paper_code, question_number, question_numbers
        )
        if db_paper_id:
            paper_label = db_paper_id
        # Release any read transaction before long-running AI vision calls so Neon doesn't drop an idle transaction
        try:
            await db.rollback()
        except Exception:
            pass

    if not questions_to_grade:
        papers_dir = resolve_paper_dir(paper_id, paper_title, paper_code)
        questions_to_grade = load_paper_questions(papers_dir, question_number, question_numbers)
        paper_label = papers_dir.name

    page_map: Dict[int, List[int]] = {}

    if pdf_doc:
        if cached_page_map:
            page_map = {int(k): [int(p) for p in v] for k, v in cached_page_map.items()}
            print(f"[MarkWise Slicer] Reusing checkpointed page_map for '{paper_label}': {page_map}")
        else:
            doc_len = len(pdf_doc)
            print(f"[MarkWise Slicer] Received PDF with {doc_len} pages for paper '{paper_label}' ({len(questions_to_grade)} questions). Running AI Visual Indexer...")
            page_map = await index_pdf_pages_visually(pdf_doc, subject_code=paper_code)
            # Fill any unclaimed continuation pages between consecutive questions (e.g. "Question N continued")
            claimed = {p for ps in page_map.values() for p in ps}
            ordered_qs = sorted(
                ((q, min(ps)) for q, ps in page_map.items() if ps),
                key=lambda item: item[1],
            )
            for idx_q, (q_num, start_p) in enumerate(ordered_qs):
                next_start = ordered_qs[idx_q + 1][1] if idx_q + 1 < len(ordered_qs) else doc_len + 1
                for p_gap in range(start_p + 1, next_start):
                    if p_gap not in claimed:
                        page_map[q_num].append(p_gap)
                        claimed.add(p_gap)
                page_map[q_num] = sorted(set(page_map[q_num]))
            print(f"[MarkWise Slicer] AI Visual Indexer mapped questions: {page_map}")

    t_ink_start = time.perf_counter()
    pdf_lock = asyncio.Lock()
    if pdf_doc:
        async with pdf_lock:
            ink_scores: Optional[Dict[int, float]] = await asyncio.to_thread(
                compute_page_ink_scores, pdf_doc
            )
    else:
        ink_scores = None
    ink_filter_s = round(time.perf_counter() - t_ink_start, 2)

    async def grade_single_question(q_data: Dict[str, Any], q_idx: int) -> Dict[str, Any]:
        q_info = q_data.get("question", {})
        q_num = q_info.get("question_number", q_idx + 1)
        q_max = q_info.get("total_marks", 0)
        chapter_title = q_info.get("chapter_title", "General")

        if checkpoint_questions and str(q_num) in checkpoint_questions:
            prev_q = checkpoint_questions[str(q_num)]
            if isinstance(prev_q, dict) and not prev_q.get("is_failed"):
                print(f"[Checkpoint] Q{q_num} already graded — skipping.")
                return prev_q

        q_img = None
        blank_parts: List[str] = []
        q_pages: List[int] = []
        if pdf_doc and q_num in page_map and page_map[q_num]:
            mapped_pages = page_map[q_num]
            pages_to_slice = filter_pages_with_ink(mapped_pages, ink_scores)
            q_pages = pages_to_slice if pages_to_slice else mapped_pages
            part_labels = [str(p.get("part_label", "")) for p in q_info.get("parts", [])]
            async with pdf_lock:
                blank_parts = await asyncio.to_thread(
                    detect_blank_parts, pdf_doc, pages_to_slice, part_labels, ink_scores
                )
            skipped = [p for p in mapped_pages if p not in pages_to_slice]
            print(
                f"[MarkWise Grader] Q{q_num} -> Slicing pages {pages_to_slice}"
                f"{f' (skipped blank {skipped})' if skipped else ''}"
                f"{f' (blank parts {blank_parts})' if blank_parts else ''}"
            )
            async with pdf_lock:
                q_img = await asyncio.to_thread(slice_pages_as_list, pdf_doc, pages_to_slice, 180)
        elif fallback_images:
            q_pages = [min(q_idx + 1, len(fallback_images))]
            q_img = fallback_images[min(q_idx, len(fallback_images) - 1)]

        if not q_img:
            return {
                "question_number": q_num,
                "chapter_title": chapter_title,
                "total_marks": q_max,
                "marks_awarded": 0,
                "pages": q_pages,
                "page_number": q_pages[-1] if q_pages else None,
                "parts": [],
                "examiner_feedback": f"Question {q_num} was omitted / no relevant pages found in this submission script.",
                "strengths": [],
                "common_pitfalls": [],
            }

        try:
            eval_result = await asyncio.wait_for(
                grade_question_from_image_async(q_img, q_data, blank_parts=blank_parts), timeout=240.0
            )
            t_usage = eval_result.pop("_token_usage", None) or {}
            q_info_obj = q_data.get("question", q_data)
            official_parts_list = q_info_obj.get("parts", []) if isinstance(q_info_obj, dict) else []
            parts_out = eval_result.get("parts_grading") or []
            if official_parts_list and len(parts_out) == 0:
                raise RuntimeError(f"Empty parts_grading returned for Question {q_num} (expected {len(official_parts_list)} parts).")
            q_result = {
                "question_number": q_num,
                "chapter_title": chapter_title,
                "total_marks": q_max,
                "marks_awarded": eval_result.get("student_marks_awarded", 0),
                "pages": q_pages,
                "page_number": q_pages[-1] if q_pages else None,
                "parts": parts_out,
                "examiner_feedback": eval_result.get("question_feedback", "Graded against official Edexcel mark scheme."),
                "strengths": eval_result.get("strengths", []),
                "common_pitfalls": eval_result.get("common_pitfalls_observed", []),
                "needs_manual_review": bool(eval_result.get("needs_manual_review")),
                "review_notes": eval_result.get("review_notes", []),
                "pipeline": eval_result.get("_pipeline", {}),
                "token_usage": t_usage,
            }
            if on_question_done is not None:
                try:
                    await on_question_done(q_num, q_result, page_map)
                except Exception as cb_err:
                    print(f"[Checkpoint] Callback note for Q{q_num}: {cb_err}")
            return q_result
        except Exception as e:
            err_summary = f"{type(e).__name__}: {str(e)[:180]}"
            print(f"[Grader Error] Question {q_num} failed all retries: {err_summary}")
            return {
                "question_number": q_num,
                "chapter_title": chapter_title,
                "total_marks": q_max,
                "marks_awarded": 0,
                "is_failed": True,
                "error_detail": err_summary,
                "parts": [],
                "examiner_feedback": f"EVALUATION FAILED ({err_summary}). Please re-run grading for this script.",
                "strengths": [],
                "common_pitfalls": [],
            }

    t_ai_start = time.perf_counter()
    tasks = [grade_single_question(q_data, idx) for idx, (_, q_data) in enumerate(questions_to_grade)]
    graded_questions = await asyncio.gather(*tasks)

    # Automatic 1x recovery retry for any question that failed due to transient API timeout/error
    failed_indices = [i for i, q in enumerate(graded_questions) if q.get("is_failed")]
    if failed_indices:
        print(f"[Recovery] Retrying {len(failed_indices)} failed question(s): {[graded_questions[i].get('question_number') for i in failed_indices]}")
        retry_results = await asyncio.gather(*(grade_single_question(questions_to_grade[i][1], i) for i in failed_indices))
        for idx_pos, new_q in zip(failed_indices, retry_results):
            graded_questions[idx_pos] = new_q

    ai_grading_s = round(time.perf_counter() - t_ai_start, 2)
    total_paper_s = round(time.perf_counter() - t_paper_start, 2)
    print(f"[Timer] Paper '{paper_label}' graded in {total_paper_s}s (ink_filter={ink_filter_s}s, ai_grading={ai_grading_s}s)")

    still_failed = [q.get("question_number") for q in graded_questions if q.get("is_failed")]
    if defer_on_partial and still_failed:
        return {
            "_deferred": True,
            "partial_questions": {
                str(q.get("question_number")): q
                for q in graded_questions
                if not q.get("is_failed")
            },
            "page_map": {str(k): v for k, v in page_map.items()},
            "failed_questions": still_failed,
        }

    from src.correction.rubric_auditor import validate_paper_totals
    totals = validate_paper_totals(graded_questions)
    total_awarded = totals["total_marks_awarded"]
    total_available = totals["total_marks_available"]

    def _prefix_q(q_num: int, item: str) -> str:
        s = str(item).strip()
        if not s:
            return ""
        if s.lower().startswith(f"q{q_num}"):
            return s
        return f"Q{q_num}: {s}"

    all_strengths = [
        _prefix_q(q.get("question_number", 0), s)
        for q in sorted(graded_questions, key=lambda x: x.get("question_number", 0))
        for s in q.get("strengths", [])
        if str(s).strip()
    ]
    # Prioritize pitfalls from questions that actually lost marks (across all questions, not just Q1-Q3)
    questions_with_losses = sorted(
        [q for q in graded_questions if (q.get("total_marks", 0) - q.get("marks_awarded", 0)) > 0],
        key=lambda x: (x.get("total_marks", 0) - x.get("marks_awarded", 0)),
        reverse=True,
    )
    all_improvements = [
        _prefix_q(q.get("question_number", 0), p)
        for q in questions_with_losses
        for p in q.get("common_pitfalls", [])
        if str(p).strip()
    ]
    is_partial_scope = question_number is not None or bool(question_numbers)
    effective_boundaries = None if is_partial_scope else grade_boundaries
    grade_info = calculate_grade(total_awarded, total_available, boundaries=effective_boundaries)
    failed_questions = sorted(
        q.get("question_number", 0) for q in graded_questions if q.get("is_failed")
    )
    if failed_questions:
        grade_info = {
            "grade": "INCOMPLETE",
            "title": f"INCOMPLETE: Q{', Q'.join(map(str, failed_questions))} not graded",
            "badge_color": "amber",
            "percentage": "—",
        }

    sum_prompt_tokens = sum((q.get("token_usage") or {}).get("prompt_tokens", 0) for q in graded_questions)
    sum_completion_tokens = sum((q.get("token_usage") or {}).get("completion_tokens", 0) for q in graded_questions)
    sum_total_tokens = sum((q.get("token_usage") or {}).get("total_tokens", 0) for q in graded_questions) or (
        sum_prompt_tokens + sum_completion_tokens
    )
    from src.core.usage_logger import estimate_gemini_cost_usd
    models_used = list({(q.get("token_usage") or {}).get("model") for q in graded_questions if (q.get("token_usage") or {}).get("model")})
    est_cost_usd = round(
        sum(
            estimate_gemini_cost_usd(
                str((q.get("token_usage") or {}).get("model") or "gemini-3-flash-preview"),
                int((q.get("token_usage") or {}).get("prompt_tokens", 0) or 0),
                int((q.get("token_usage") or {}).get("completion_tokens", 0) or 0),
                int((q.get("token_usage") or {}).get("thoughts_tokens", 0) or 0),
            )
            for q in graded_questions
        ),
        6,
    )

    if current_user:
        current_user.credits = max(0, current_user.credits - 1)

    submission_id = str(uuid.uuid4())
    final_paper_title = paper_title or "Pearson Edexcel IAL Statistics S1 (May 2025)"
    final_paper_id = paper_id or "paper-wst01-may2025-p1"

    report: Dict[str, Any] = {
        "submission_id": submission_id,
        "user_id": current_user.id if current_user else None,
        "student_name": student_name,
        "candidate_number": candidate_number,
        "paper_code": paper_code,
        "paper_id": final_paper_id,
        "paper_title": final_paper_title,
        "submission_time": datetime.datetime.now().strftime("%d %b %Y, %H:%M"),
        "pages_processed": len(pdf_doc) if pdf_doc else len(fallback_images),
        "total_marks_awarded": total_awarded,
        "total_marks_available": total_available,
        "percentage": grade_info["percentage"],
        "grade": grade_info["grade"],
        "grade_title": grade_info["title"],
        "badge_color": grade_info["badge_color"],
        "credits_remaining": current_user.credits if current_user else 10,
        "questions": sorted(graded_questions, key=lambda x: x.get("question_number", 0)),
        "strengths_summary": list(dict.fromkeys(all_strengths))[:6],
        "improvement_summary": list(dict.fromkeys(all_improvements))[:8],
        "needs_manual_review": any(q.get("needs_manual_review") for q in graded_questions),
        "manual_review_items": [n for q in sorted(graded_questions, key=lambda x: x.get("question_number", 0)) for n in q.get("review_notes", [])],
        "is_incomplete": bool(failed_questions),
        "failed_questions": failed_questions,
        "timings": {
            "total_seconds": total_paper_s,
            "ink_filter_seconds": ink_filter_s,
            "ai_grading_seconds": ai_grading_s,
            "per_question": [
                {
                    "question_number": q.get("question_number"),
                    **(q.get("pipeline") or {}),
                }
                for q in sorted(graded_questions, key=lambda x: x.get("question_number", 0))
            ],
        },
        "token_usage": {
            "prompt_tokens": sum_prompt_tokens,
            "completion_tokens": sum_completion_tokens,
            "total_tokens": sum_total_tokens,
            "model": models_used[0] if models_used else "gemini-3.1-flash-lite",
            "estimated_cost_usd": est_cost_usd,
        },
    }

    from src.correction.golden_rules import enrich_report_with_golden_rules
    await enrich_report_with_golden_rules(report)

    if persist:
        await persist_submission_report(
            report=report,
            submission_id=submission_id,
            paper_id=final_paper_id,
            student_name=student_name,
            candidate_number=candidate_number,
            total_awarded=total_awarded,
            total_available=total_available,
            grade_info=grade_info,
            current_user=current_user,
            db=db,
        )
    return report


async def persist_submission_report(
    *,
    report: Dict[str, Any],
    submission_id: str,
    paper_id: str,
    student_name: str,
    candidate_number: Optional[str],
    total_awarded: int,
    total_available: int,
    grade_info: Dict[str, str],
    current_user: Optional[User],
    db: AsyncSession,
) -> None:
    """Persists graded submission to Neon DB and writes local JSON copies."""
    try:
        submission_row = StudentSubmission(
            id=submission_id,
            paper_id=paper_id,
            user_id=current_user.id if current_user else None,
            student_name=student_name,
            candidate_number=candidate_number,
            total_marks_awarded=total_awarded,
            total_marks_available=total_available,
            percentage=grade_info["percentage"],
            grade=grade_info["grade"],
            report_data=report,
            created_at=datetime.datetime.utcnow(),
        )
        db.add(submission_row)
        await db.commit()
        if current_user:
            await db.refresh(current_user)
            report["credits_remaining"] = current_user.credits
        print(
            f"[DB Success] Saved submission {submission_id} for '{student_name}' "
            f"(user: {current_user.id if current_user else 'guest'}, "
            f"credits remaining: {current_user.credits if current_user else 'N/A'}) into Neon DB!"
        )
    except Exception as e:
        await db.rollback()
        print(f"[DB Warning] Could not persist submission to Neon DB: {e}")

    if getattr(settings, "SAVE_LOCAL_JSON_REPORTS", False):
        out_file = REPORTS_DIR / f"{student_name.replace(' ', '_')}_{submission_id[:8]}.json"
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
