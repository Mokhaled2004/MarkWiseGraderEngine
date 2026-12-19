"""
Google-managed overnight batch grading service (`is_batch=True`).
Submits papers to Gemini's Batch API (50% cost, <=24h turnaround) and polls
until complete, then audits and enriches the final report.
"""

import asyncio
import base64
import json
import logging
import os
import uuid
from typing import Any, Dict, List, Optional

import fitz
import httpx
from sqlalchemy import text

from src.db.connection import async_session_factory
from src.correction.json_utils import extract_json_object
from src.correction.pdf_slicer import (
    compute_page_ink_scores,
    filter_pages_with_ink,
    slice_pages_as_list,
)
from src.correction.providers.gemini_client import _extract_candidate_text
from src.correction.providers.google_batch_client import (
    cancel_google_batch,
    poll_google_batch,
    submit_google_batch,
)
from src.correction.rubric_auditor import audit_and_enforce_rubric, calculate_grade
from src.correction.subjects import get_subject_adapter

logger = logging.getLogger("uvicorn.error")


async def ensure_google_batch_table() -> None:
    async with async_session_factory() as session:
        await session.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS google_batch_jobs (
                    id VARCHAR(100) PRIMARY KEY,
                    is_batch BOOLEAN NOT NULL DEFAULT TRUE,
                    google_batch_name VARCHAR(255) NOT NULL,
                    status VARCHAR(40) NOT NULL DEFAULT 'batch_submitted',
                    estimated_eta VARCHAR(80) NOT NULL DEFAULT 'Within 24 hours',
                    payload_json JSONB NOT NULL,
                    question_contexts_json JSONB NOT NULL,
                    result_json JSONB,
                    error_text TEXT,
                    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                    finished_at TIMESTAMP
                );
                """
            )
        )
        await session.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_google_batch_status ON google_batch_jobs (status, created_at);"
            )
        )
        await session.commit()


async def enqueue_google_batch_job(
    *,
    file_bytes: bytes,
    payload: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Indexes the uploaded script, builds one Gemini GenerateContentRequest per question,
    submits the batch to Google's Batch API, and stores the job with is_batch=True.
    """
    from src.correction.grader import index_pdf_pages_visually
    from src.correction.submission_grader import (
        load_paper_questions,
        load_paper_questions_from_db,
        resolve_paper_dir,
    )

    await ensure_google_batch_table()

    filename = str(payload.get("filename") or "script.pdf").lower()
    paper_code = str(payload.get("paper_code") or "WST01")
    subject_code = str(payload.get("subject_code") or paper_code)
    paper_id = payload.get("paper_id")
    paper_title = payload.get("paper_title")
    question_number = payload.get("question_number")
    question_numbers = payload.get("question_numbers")

    pdf_doc = None
    fallback_images: List[bytes] = []
    if filename.endswith(".pdf"):
        pdf_doc = fitz.open(stream=file_bytes, filetype="pdf")
    else:
        fallback_images = [file_bytes]

    questions_to_grade = []
    async with async_session_factory() as session:
        _, questions_to_grade = await load_paper_questions_from_db(
            session, paper_id, paper_title, paper_code, question_number, question_numbers
        )
    if not questions_to_grade:
        papers_dir = resolve_paper_dir(paper_id, paper_title, paper_code)
        questions_to_grade = load_paper_questions(papers_dir, question_number, question_numbers)

    page_map: Dict[int, List[int]] = {}
    ink_scores: Optional[Dict[int, float]] = None
    if pdf_doc:
        page_map = await index_pdf_pages_visually(pdf_doc, subject_code=subject_code)
        ink_scores = await asyncio.to_thread(compute_page_ink_scores, pdf_doc)

    first_paper_meta = (
        questions_to_grade[0][1].get("paper", {})
        if questions_to_grade and isinstance(questions_to_grade[0][1], dict)
        else {}
    )
    unit_code = str(
        first_paper_meta.get("unit_code")
        or (str(paper_id).split("_")[0] if paper_id and "_" in str(paper_id) else "")
        or paper_code
    )
    adapter = get_subject_adapter(subject_code, unit_code)
    assets = adapter.load_assets(subject_code, unit_code)

    job_id = str(uuid.uuid4())
    batch_requests: List[Dict[str, Any]] = []
    question_contexts: Dict[str, Any] = {}

    for idx, (_, q_data) in enumerate(questions_to_grade):
        q_info = q_data.get("question", q_data)
        q_num = int(q_info.get("question_number", idx + 1))
        pages = page_map.get(q_num, []) if pdf_doc else []
        img_list: List[bytes] = []
        if pdf_doc and pages:
            ink_pages = filter_pages_with_ink(pages, ink_scores) or pages
            img_list = await asyncio.to_thread(slice_pages_as_list, pdf_doc, ink_pages, 180)
        elif fallback_images:
            img_list = [fallback_images[min(idx, len(fallback_images) - 1)]]

        if not img_list:
            continue

        sys_p, usr_p = adapter.build_marking_messages(
            q_data, assets, locked_transcription=None, images_attached=True
        )
        parts: List[Dict[str, Any]] = []
        for p_idx, img_bytes in enumerate(img_list):
            b64_img = base64.b64encode(img_bytes).decode("utf-8")
            if len(img_list) > 1:
                parts.append({"text": f"--- STUDENT PAGE {p_idx + 1} ---"})
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64_img}})
        parts.append({"text": usr_p})

        custom_key = f"q_{q_num}"
        batch_requests.append(
            {
                "request": {
                    "contents": [{"parts": parts}],
                    "systemInstruction": {"parts": [{"text": sys_p}]},
                    "generationConfig": {
                        "response_mime_type": "application/json",
                        "temperature": 0.0,
                        "maxOutputTokens": 8192,
                    },
                },
                "metadata": {"key": custom_key},
            }
        )
        question_contexts[custom_key] = {
            "question_data": q_data,
            "pages": pages,
        }

    if not batch_requests:
        raise RuntimeError("No readable question pages found for Google Batch submission.")

    submitted = await submit_google_batch(
        batch_requests,
        display_name=f"markwise-{paper_code}-{job_id[:8]}",
    )

    async with async_session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO google_batch_jobs
                  (id, is_batch, google_batch_name, status, estimated_eta, payload_json, question_contexts_json, created_at)
                VALUES
                  (:id, TRUE, :batch_name, 'batch_submitted', 'Within 24 hours', CAST(:payload AS JSONB), CAST(:contexts AS JSONB), NOW())
                """
            ),
            {
                "id": job_id,
                "batch_name": submitted["batch_name"],
                "payload": json.dumps(payload),
                "contexts": json.dumps(question_contexts),
            },
        )
        await session.commit()

    return {
        "job_id": job_id,
        "is_batch": True,
        "batch": True,
        "status": "batch_submitted",
        "estimated_eta": "Within 24 hours",
        "message": "Submitted for batch grading — your graded report will be ready within 24 hours.",
    }


async def get_google_batch_job(job_id: str, refresh: bool = False) -> Optional[Dict[str, Any]]:
    try:
        async with async_session_factory() as session:
            res = await session.execute(
                text(
                    """
                    SELECT id, is_batch, google_batch_name, status, estimated_eta,
                           payload_json, question_contexts_json, result_json, error_text,
                           created_at, finished_at
                    FROM google_batch_jobs
                    WHERE id = :id
                    LIMIT 1
                    """
                ),
                {"id": job_id},
            )
            row = res.mappings().first()
            if not row:
                return None

        if refresh and row["status"] in ("batch_submitted", "batch_running"):
            try:
                await _process_google_batch_row(dict(row))
                async with async_session_factory() as session:
                    res2 = await session.execute(
                        text(
                            """
                            SELECT id, is_batch, status, estimated_eta, result_json, error_text, created_at, finished_at
                            FROM google_batch_jobs
                            WHERE id = :id
                            LIMIT 1
                            """
                        ),
                        {"id": job_id},
                    )
                    row2 = res2.mappings().first()
                    if row2:
                        row = row2
            except Exception as exc:
                logger.warning(f"[GoogleBatch] On-demand refresh error for {job_id}: {exc}")

        return {
            "job_id": row["id"],
            "is_batch": True,
            "batch": True,
            "status": row["status"],
            "estimated_eta": row["estimated_eta"],
            "report": row["result_json"],
            "error": row["error_text"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
        }
    except Exception:
        return None


async def cancel_google_batch_job(job_id: str) -> Optional[Dict[str, Any]]:
    """Cancels an active Google Batch job in Google's API and marks it cancelled in Neon."""
    try:
        async with async_session_factory() as session:
            res = await session.execute(
                text(
                    """
                    SELECT id, google_batch_name, status
                    FROM google_batch_jobs
                    WHERE id = :id
                    LIMIT 1
                    """
                ),
                {"id": job_id},
            )
            row = res.mappings().first()
            if not row:
                return None

            if row["status"] in ("completed", "failed"):
                return {
                    "job_id": job_id,
                    "is_batch": True,
                    "status": row["status"],
                    "already_finished": True,
                }

            batch_name = str(row["google_batch_name"] or "")
            if batch_name and row["status"] in ("batch_submitted", "batch_running"):
                try:
                    await cancel_google_batch(batch_name)
                except Exception as exc:
                    logger.warning(f"[GoogleBatch] Cancel upstream note for {job_id}: {exc}")

            await session.execute(
                text(
                    "UPDATE google_batch_jobs SET status = 'cancelled', finished_at = NOW() WHERE id = :id AND status IN ('batch_submitted', 'batch_running')"
                ),
                {"id": job_id},
            )
            await session.commit()
            return {"job_id": job_id, "is_batch": True, "status": "cancelled"}
    except Exception:
        return None


async def _notify_platform_batch_sync(job_id: str) -> None:
    """Best-effort webhook so MarkWisePlatform updates student_submissions & notifies the teacher immediately."""
    platform_url = (
        os.getenv("PLATFORM_URL")
        or os.getenv("MARKWISE_PLATFORM_URL")
        or os.getenv("FRONTEND_URL")
        or ""
    ).strip().rstrip("/")
    if not platform_url:
        return

    headers: Dict[str, str] = {"Content-Type": "application/json"}
    secret = (os.getenv("BATCH_WEBHOOK_SECRET") or "").strip()
    if secret:
        headers["x-webhook-secret"] = secret

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.post(
                f"{platform_url}/api/grading/batch-sync",
                json={"batch_job_id": job_id},
                headers=headers,
            )
            if res.status_code >= 400:
                logger.warning(f"[GoogleBatch] Platform webhook returned HTTP {res.status_code} for {job_id}")
    except Exception as exc:
        logger.warning(f"[GoogleBatch] Platform webhook error for {job_id}: {exc}")


async def _process_google_batch_row(row: Dict[str, Any]) -> None:
    job_id = str(row["id"])
    batch_name = str(row["google_batch_name"])
    polled = await poll_google_batch(batch_name)
    state = polled.get("state", "")

    if not polled.get("done"):
        return

    if state in ("JOB_STATE_FAILED", "JOB_STATE_CANCELLED") or polled.get("error"):
        new_status = "cancelled" if state == "JOB_STATE_CANCELLED" else "failed"
        err_msg = json.dumps(polled.get("error") or state)
        async with async_session_factory() as session:
            await session.execute(
                text(
                    "UPDATE google_batch_jobs SET status = :st, error_text = :err, finished_at = NOW() WHERE id = :id"
                ),
                {"id": job_id, "st": new_status, "err": err_msg[:1500]},
            )
            await session.commit()
        await _notify_platform_batch_sync(job_id)
        return

    contexts = row["question_contexts_json"] or {}
    payload = row["payload_json"] or {}
    responses = polled.get("responses") or []

    graded_questions: List[Dict[str, Any]] = []
    for item in responses:
        meta = item.get("metadata") or {}
        key = str(meta.get("key") or "")
        ctx = contexts.get(key)
        if not ctx:
            continue
        q_data = ctx["question_data"]
        q_info = q_data.get("question", q_data)
        raw_resp = item.get("response") or {}
        text_out = _extract_candidate_text(raw_resp)
        try:
            raw_eval = extract_json_object(text_out)
            audited = audit_and_enforce_rubric(raw_eval, q_data)
            graded_questions.append(
                {
                    "question_number": q_info.get("question_number"),
                    "chapter_title": q_info.get("chapter_title", "General"),
                    "total_marks": q_info.get("total_marks", 0),
                    "marks_awarded": audited.get("student_marks_awarded", 0),
                    "pages": ctx.get("pages", []),
                    "parts": audited.get("parts_grading", []),
                    "examiner_feedback": audited.get("question_feedback", ""),
                    "strengths": audited.get("strengths", []),
                    "common_pitfalls_observed": audited.get("common_pitfalls_observed", []),
                }
            )
        except Exception as exc:
            logger.warning(f"[GoogleBatch] Failed parsing response for {job_id}/{key}: {exc}")

    total_awarded = sum(int(q.get("marks_awarded", 0) or 0) for q in graded_questions)
    total_available = sum(int(q.get("total_marks", 0) or 0) for q in graded_questions)
    pct = round((total_awarded / total_available) * 100, 1) if total_available > 0 else 0.0
    grade_info = calculate_grade(
        total_awarded,
        total_available,
        boundaries=payload.get("grade_boundaries"),
    )

    report = {
        "submission_id": str(uuid.uuid4()),
        "is_batch": True,
        "batch": True,
        "paper_id": payload.get("paper_id") or payload.get("paper_code"),
        "student_name": payload.get("student_name") or "Candidate #1",
        "candidate_number": payload.get("candidate_number") or "1042",
        "total_marks_awarded": total_awarded,
        "total_marks_available": total_available,
        "percentage": f"{pct}%",
        "grade": grade_info["grade"],
        "grade_title": grade_info["title"],
        "badge_color": grade_info["badge_color"],
        "questions": sorted(graded_questions, key=lambda x: x.get("question_number", 0)),
    }

    try:
        from src.correction.golden_rules import enrich_report_with_golden_rules
        await enrich_report_with_golden_rules(report)
    except Exception:
        pass

    async with async_session_factory() as session:
        await session.execute(
            text(
                "UPDATE google_batch_jobs SET status = 'completed', result_json = CAST(:res AS JSONB), finished_at = NOW() WHERE id = :id"
            ),
            {"id": job_id, "res": json.dumps(report)},
        )
        await session.commit()
    await _notify_platform_batch_sync(job_id)


async def google_batch_poller_loop(stop_event: asyncio.Event) -> None:
    """Periodically polls active Google Gemini Batch jobs and finalizes reports."""
    await ensure_google_batch_table()
    while not stop_event.is_set():
        try:
            async with async_session_factory() as session:
                res = await session.execute(
                    text(
                        """
                        SELECT id, google_batch_name, payload_json, question_contexts_json
                        FROM google_batch_jobs
                        WHERE status IN ('batch_submitted', 'batch_running')
                        ORDER BY created_at ASC
                        LIMIT 10
                        """
                    )
                )
                rows = res.mappings().all()
            for row in rows:
                if stop_event.is_set():
                    break
                await _process_google_batch_row(dict(row))
        except Exception as exc:
            logger.warning(f"[GoogleBatch] Poller error: {exc}")

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=60.0)
        except asyncio.TimeoutError:
            pass
