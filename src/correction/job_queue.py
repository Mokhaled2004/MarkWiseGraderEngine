"""
Neon Postgres-backed async grading job queue using FOR UPDATE SKIP LOCKED.
Zero external broker cost — safe across multiple horizontally scaled worker replicas.
"""

import asyncio
import base64
import json
import logging
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy import select, text
from src.config import settings
from src.db.connection import async_session_factory
from src.db.models import User

logger = logging.getLogger("uvicorn.error")

_WORKER_TASKS: List[asyncio.Task] = []
_STOP_EVENT: Optional[asyncio.Event] = None


async def enqueue_grading_job(
    *,
    file_bytes: bytes,
    payload: Dict[str, Any],
    batch_id: Optional[str] = None,
    priority: int = 0,
) -> Dict[str, Any]:
    """Persists a new grading job into Neon Postgres and returns immediately."""
    job_id = str(uuid.uuid4())
    async with async_session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO grading_jobs (id, status, payload_json, file_bytes, attempts, batch_id, priority, created_at)
                VALUES (:id, 'queued', CAST(:payload AS JSONB), :file_bytes, 0, :batch_id, :priority, NOW())
                """
            ),
            {
                "id": job_id,
                "payload": json.dumps(payload),
                "file_bytes": file_bytes,
                "batch_id": batch_id,
                "priority": int(priority),
            },
        )
        pos_res = await session.execute(
            text(
                """
                SELECT COUNT(*) FROM grading_jobs
                WHERE status IN ('queued', 'processing')
                """
            )
        )
        queue_position = int(pos_res.scalar() or 1)
        await session.commit()

    return {
        "job_id": job_id,
        "batch_id": batch_id,
        "priority": int(priority),
        "status": "queued",
        "queue_position": queue_position,
    }


async def get_batch_status(batch_id: str) -> Optional[Dict[str, Any]]:
    """Returns aggregated progress and per-job statuses for a non-realtime batch."""
    async with async_session_factory() as session:
        res = await session.execute(
            text(
                """
                SELECT id, status, result_json, error_text, created_at, finished_at
                FROM grading_jobs
                WHERE batch_id = :batch_id
                ORDER BY created_at ASC
                """
            ),
            {"batch_id": batch_id},
        )
        rows = res.mappings().all()
        if not rows:
            return None

        counts = {"queued": 0, "processing": 0, "completed": 0, "failed": 0}
        jobs = []
        for r in rows:
            st = str(r["status"] or "queued")
            counts[st] = counts.get(st, 0) + 1
            jobs.append(
                {
                    "job_id": r["id"],
                    "status": st,
                    "report": r["result_json"],
                    "error": r["error_text"],
                    "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
                }
            )
        return {
            "batch_id": batch_id,
            "total": len(rows),
            "counts": counts,
            "done": counts["queued"] == 0 and counts["processing"] == 0,
            "jobs": jobs,
        }


async def get_grading_job(job_id: str, refresh: bool = False) -> Optional[Dict[str, Any]]:
    """Fetches current status and (if completed) report payload for a grading job."""
    async with async_session_factory() as session:
        res = await session.execute(
            text(
                """
                SELECT id, status, result_json, error_text, attempts,
                       defer_count, partial_results_json,
                       created_at, started_at, finished_at
                FROM grading_jobs
                WHERE id = :id
                LIMIT 1
                """
            ),
            {"id": job_id},
        )
        row = res.mappings().first()
        if not row:
            from src.correction.google_batch_service import get_google_batch_job
            return await get_google_batch_job(job_id, refresh=refresh)

        queue_pos: Optional[int] = None
        if row["status"] == "queued":
            p_res = await session.execute(
                text(
                    """
                    SELECT COUNT(*) FROM grading_jobs
                    WHERE status = 'queued' AND created_at <= :created_at
                    """
                ),
                {"created_at": row["created_at"]},
            )
            queue_pos = int(p_res.scalar() or 1)

        partial_raw = row["partial_results_json"]
        completed_q_count = 0
        if isinstance(partial_raw, dict) and isinstance(partial_raw.get("questions"), dict):
            completed_q_count = len(partial_raw["questions"])

        return {
            "job_id": row["id"],
            "is_batch": False,
            "batch": False,
            "status": row["status"],
            "queue_position": queue_pos,
            "defer_count": int(row["defer_count"] or 0),
            "completed_questions": completed_q_count,
            "report": row["result_json"],
            "error": row["error_text"],
            "attempts": row["attempts"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "started_at": row["started_at"].isoformat() if row["started_at"] else None,
            "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
        }


async def cancel_grading_job(job_id: str) -> Optional[Dict[str, Any]]:
    """Cancels a queued, deferred, or processing Neon job or an active Google Batch job."""
    async with async_session_factory() as session:
        res = await session.execute(
            text(
                """
                UPDATE grading_jobs
                SET status = 'cancelled', finished_at = NOW()
                WHERE id = :id AND status IN ('queued', 'processing', 'deferred')
                RETURNING id, status
                """
            ),
            {"id": job_id},
        )
        row = res.mappings().first()
        await session.commit()
        if row:
            return {"job_id": row["id"], "is_batch": False, "status": "cancelled"}

    from src.correction.google_batch_service import cancel_google_batch_job
    return await cancel_google_batch_job(job_id)


async def _claim_next_job() -> Optional[Dict[str, Any]]:
    """
    Atomically claims the oldest queued job using FOR UPDATE SKIP LOCKED.
    Also re-queues stale 'processing' jobs older than 12 minutes (crash recovery).
    """
    async with async_session_factory() as session:
        # Recover orphaned jobs if a worker replica died mid-grading
        await session.execute(
            text(
                """
                UPDATE grading_jobs
                SET status = 'queued', started_at = NULL
                WHERE status = 'processing'
                  AND started_at < NOW() - INTERVAL '12 minutes'
                  AND attempts < 3
                """
            )
        )

        # First try claiming a fresh queued job
        res = await session.execute(
            text(
                """
                WITH next_job AS (
                    SELECT id
                    FROM grading_jobs
                    WHERE status = 'queued'
                    ORDER BY priority ASC, created_at ASC
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                UPDATE grading_jobs j
                SET status = 'processing',
                    started_at = NOW(),
                    attempts = j.attempts + 1
                FROM next_job
                WHERE j.id = next_job.id
                RETURNING j.id, j.payload_json, j.file_bytes, j.attempts, j.partial_results_json, j.defer_count
                """
            )
        )
        row = res.mappings().first()
        await session.commit()
        if row:
            return {
                "id": row["id"],
                "payload": row["payload_json"] if isinstance(row["payload_json"], dict) else json.loads(row["payload_json"]),
                "file_bytes": bytes(row["file_bytes"]) if row["file_bytes"] is not None else b"",
                "attempts": int(row["attempts"] or 1),
                "partial_results": row["partial_results_json"] if isinstance(row["partial_results_json"], dict) else None,
                "defer_count": int(row["defer_count"] or 0),
            }

        # Check if any deferred job is due for smoke-test + resume
        due_res = await session.execute(
            text(
                """
                SELECT COUNT(*) FROM grading_jobs
                WHERE status = 'deferred' AND (next_retry_at IS NULL OR next_retry_at <= NOW())
                """
            )
        )
        due_count = int(due_res.scalar() or 0)
        if due_count == 0:
            return None

    # Smoke-test strong Gemini models outside DB transaction before resuming deferred jobs
    from src.correction.providers.gemini_client import smoke_test_gemini_model
    healthy = await smoke_test_gemini_model()
    async with async_session_factory() as session:
        if not healthy:
            await session.execute(
                text(
                    """
                    UPDATE grading_jobs
                    SET next_retry_at = NOW() + INTERVAL '90 seconds'
                    WHERE status = 'deferred' AND (next_retry_at IS NULL OR next_retry_at <= NOW())
                    """
                )
            )
            await session.commit()
            print("[JobQueue] Smoke test failed (503/timeout) — deferred jobs pushed +90s.")
            return None

        res = await session.execute(
            text(
                """
                WITH next_def AS (
                    SELECT id
                    FROM grading_jobs
                    WHERE status = 'deferred' AND (next_retry_at IS NULL OR next_retry_at <= NOW())
                    ORDER BY priority ASC, created_at ASC
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                UPDATE grading_jobs j
                SET status = 'processing',
                    started_at = NOW()
                FROM next_def
                WHERE j.id = next_def.id
                RETURNING j.id, j.payload_json, j.file_bytes, j.attempts, j.partial_results_json, j.defer_count
                """
            )
        )
        row = res.mappings().first()
        await session.commit()
        if not row:
            return None
        return {
            "id": row["id"],
            "payload": row["payload_json"] if isinstance(row["payload_json"], dict) else json.loads(row["payload_json"]),
            "file_bytes": bytes(row["file_bytes"]) if row["file_bytes"] is not None else b"",
            "attempts": int(row["attempts"] or 1),
            "partial_results": row["partial_results_json"] if isinstance(row["partial_results_json"], dict) else None,
            "defer_count": int(row["defer_count"] or 0),
        }


async def _mark_job_completed(job_id: str, report: Dict[str, Any]) -> None:
    async with async_session_factory() as session:
        await session.execute(
            text(
                """
                UPDATE grading_jobs
                SET status = 'completed',
                    result_json = CAST(:result AS JSONB),
                    partial_results_json = NULL,
                    file_bytes = NULL,
                    error_text = NULL,
                    finished_at = NOW()
                WHERE id = :id
                """
            ),
            {"id": job_id, "result": json.dumps(report)},
        )
        await session.commit()


async def _mark_job_failed(job_id: str, error_msg: str) -> None:
    async with async_session_factory() as session:
        await session.execute(
            text(
                """
                UPDATE grading_jobs
                SET status = 'failed',
                    partial_results_json = NULL,
                    file_bytes = NULL,
                    error_text = :err,
                    finished_at = NOW()
                WHERE id = :id
                """
            ),
            {"id": job_id, "err": str(error_msg)[:500]},
        )
        await session.commit()


class _QueuedUploadFile:
    """Minimal UploadFile-compatible wrapper for queued classified grading jobs."""

    def __init__(self, filename: str, content: bytes):
        self.filename = filename
        self._content = content

    async def read(self) -> bytes:
        return self._content


async def _process_job(job: Dict[str, Any]) -> None:
    from src.correction.submission_grader import grade_submission_pipeline
    from src.correction.classified_service import match_and_grade_classified

    job_id = job["id"]
    payload = job["payload"]
    file_bytes = job["file_bytes"]
    job_type = str(payload.get("job_type") or "pastpaper")
    user_id = payload.get("user_id")
    partial_raw = job.get("partial_results") or {}
    defer_count = int(job.get("defer_count") or 0)

    ckpt_questions: Dict[str, Any] = dict(partial_raw.get("questions") or {}) if isinstance(partial_raw, dict) else {}
    ckpt_page_map: Optional[Dict[int, List[int]]] = None
    if isinstance(partial_raw, dict) and isinstance(partial_raw.get("page_map"), dict) and partial_raw["page_map"]:
        ckpt_page_map = {int(k): [int(p) for p in v] for k, v in partial_raw["page_map"].items()}

    ckpt_lock = asyncio.Lock()

    async def _save_question_checkpoint(q_num: int, q_res: Dict[str, Any], p_map: Dict[int, List[int]]) -> None:
        async with ckpt_lock:
            ckpt_questions[str(q_num)] = q_res
            snapshot = {
                "questions": ckpt_questions,
                "page_map": {str(k): v for k, v in p_map.items()},
            }
            async with async_session_factory() as s:
                await s.execute(
                    text("UPDATE grading_jobs SET partial_results_json = CAST(:ckpt AS JSONB) WHERE id = :id"),
                    {"id": job_id, "ckpt": json.dumps(snapshot)},
                )
                await s.commit()

    try:
        async with async_session_factory() as db_session:
            if job_type == "classified":
                raw_items = json.loads(file_bytes.decode("utf-8")) if file_bytes else []
                uploads = [
                    _QueuedUploadFile(
                        filename=str(item.get("filename") or "classified.png"),
                        content=base64.b64decode(item.get("b64") or ""),
                    )
                    for item in raw_items
                ]
                report = await match_and_grade_classified(
                    files=uploads,
                    subject_code=str(payload.get("subject_code") or "WST01"),
                    cached_questions=payload.get("cached_questions"),
                    db=db_session,
                )
            else:
                current_user: Optional[User] = None
                if user_id:
                    u_res = await db_session.execute(select(User).where(User.id == user_id))
                    current_user = u_res.scalar_one_or_none()

                report = await grade_submission_pipeline(
                    content=file_bytes,
                    filename=str(payload.get("filename") or "script.pdf"),
                    student_name=str(payload.get("student_name") or "Candidate #1"),
                    paper_code=str(payload.get("paper_code") or "WST01"),
                    paper_id=payload.get("paper_id"),
                    paper_title=payload.get("paper_title"),
                    candidate_number=payload.get("candidate_number"),
                    question_number=payload.get("question_number"),
                    question_numbers=payload.get("question_numbers"),
                    persist=bool(payload.get("persist", True)),
                    grade_boundaries=payload.get("grade_boundaries"),
                    current_user=current_user,
                    db=db_session,
                    checkpoint_questions=ckpt_questions or None,
                    cached_page_map=ckpt_page_map,
                    on_question_done=_save_question_checkpoint,
                    defer_on_partial=(defer_count < 12),
                )

        if isinstance(report, dict) and report.get("_deferred"):
            snapshot = {
                "questions": report.get("partial_questions") or ckpt_questions,
                "page_map": report.get("page_map") or {},
            }
            failed_qs = report.get("failed_questions") or []
            async with async_session_factory() as session:
                await session.execute(
                    text(
                        """
                        UPDATE grading_jobs
                        SET status = 'deferred',
                            defer_count = defer_count + 1,
                            next_retry_at = NOW() + INTERVAL '90 seconds',
                            started_at = NULL,
                            partial_results_json = CAST(:ckpt AS JSONB),
                            error_text = :err
                        WHERE id = :id
                        """
                    ),
                    {
                        "id": job_id,
                        "ckpt": json.dumps(snapshot),
                        "err": f"Deferred ({defer_count + 1}/12) waiting for model recovery on Q{failed_qs}"[:400],
                    },
                )
                await session.commit()
            logger.info(f"[JobQueue] Deferred grading job {job_id} (saved {len(snapshot['questions'])} Qs, pending Q{failed_qs})")
            return

        await _mark_job_completed(job_id, report)
        logger.info(f"[JobQueue] Completed {job_type} grading job {job_id}")
    except Exception as exc:
        logger.exception(f"[JobQueue] Grading job {job_id} ({job_type}) failed: {exc}")
        await _mark_job_failed(job_id, f"{type(exc).__name__}: {str(exc)[:300]}")


async def _worker_loop(worker_idx: int, stop_event: asyncio.Event) -> None:
    logger.info(f"[JobQueue] Worker #{worker_idx} started")
    while not stop_event.is_set():
        try:
            job = await _claim_next_job()
            if job:
                await _process_job(job)
                continue
        except Exception as exc:
            logger.warning(f"[JobQueue] Worker #{worker_idx} poll error: {exc}")

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            pass
    logger.info(f"[JobQueue] Worker #{worker_idx} stopped")


async def start_worker_pool() -> None:
    global _STOP_EVENT, _WORKER_TASKS
    if _WORKER_TASKS:
        return
    try:
        async with async_session_factory() as session:
            await session.execute(text("ALTER TABLE grading_jobs ADD COLUMN IF NOT EXISTS batch_id VARCHAR(100);"))
            await session.execute(text("ALTER TABLE grading_jobs ADD COLUMN IF NOT EXISTS priority INTEGER NOT NULL DEFAULT 0;"))
            await session.execute(text("ALTER TABLE grading_jobs ADD COLUMN IF NOT EXISTS partial_results_json JSONB;"))
            await session.execute(text("ALTER TABLE grading_jobs ADD COLUMN IF NOT EXISTS next_retry_at TIMESTAMP;"))
            await session.execute(text("ALTER TABLE grading_jobs ADD COLUMN IF NOT EXISTS defer_count INTEGER NOT NULL DEFAULT 0;"))
            await session.execute(text("CREATE INDEX IF NOT EXISTS idx_grading_jobs_priority ON grading_jobs (status, priority, created_at);"))
            await session.execute(text("CREATE INDEX IF NOT EXISTS idx_grading_jobs_batch ON grading_jobs (batch_id);"))
            await session.commit()
    except Exception as exc:
        logger.warning(f"[JobQueue] Batch column migration note: {exc}")

    from src.correction.google_batch_service import google_batch_poller_loop

    _STOP_EVENT = asyncio.Event()
    concurrency = max(1, int(getattr(settings, "GRADER_WORKER_CONCURRENCY", 4)))
    _WORKER_TASKS = [
        asyncio.create_task(_worker_loop(i + 1, _STOP_EVENT))
        for i in range(concurrency)
    ]
    _WORKER_TASKS.append(asyncio.create_task(google_batch_poller_loop(_STOP_EVENT)))
    logger.info(f"[JobQueue] Started {concurrency} Neon Postgres grading worker(s) + Google Batch poller")


async def stop_worker_pool() -> None:
    global _STOP_EVENT, _WORKER_TASKS
    if _STOP_EVENT:
        _STOP_EVENT.set()
    if _WORKER_TASKS:
        await asyncio.gather(*_WORKER_TASKS, return_exceptions=True)
        _WORKER_TASKS = []
