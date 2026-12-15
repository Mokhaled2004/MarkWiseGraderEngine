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
) -> Dict[str, Any]:
    """Persists a new grading job into Neon Postgres and returns immediately."""
    job_id = str(uuid.uuid4())
    async with async_session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO grading_jobs (id, status, payload_json, file_bytes, attempts, created_at)
                VALUES (:id, 'queued', CAST(:payload AS JSONB), :file_bytes, 0, NOW())
                """
            ),
            {
                "id": job_id,
                "payload": json.dumps(payload),
                "file_bytes": file_bytes,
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
        "status": "queued",
        "queue_position": queue_position,
    }


async def get_grading_job(job_id: str) -> Optional[Dict[str, Any]]:
    """Fetches current status and (if completed) report payload for a grading job."""
    async with async_session_factory() as session:
        res = await session.execute(
            text(
                """
                SELECT id, status, result_json, error_text, attempts, created_at, started_at, finished_at
                FROM grading_jobs
                WHERE id = :id
                LIMIT 1
                """
            ),
            {"id": job_id},
        )
        row = res.mappings().first()
        if not row:
            return None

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

        return {
            "job_id": row["id"],
            "status": row["status"],
            "queue_position": queue_pos,
            "report": row["result_json"],
            "error": row["error_text"],
            "attempts": row["attempts"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "started_at": row["started_at"].isoformat() if row["started_at"] else None,
            "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
        }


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

        res = await session.execute(
            text(
                """
                WITH next_job AS (
                    SELECT id
                    FROM grading_jobs
                    WHERE status = 'queued'
                    ORDER BY created_at ASC
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                UPDATE grading_jobs j
                SET status = 'processing',
                    started_at = NOW(),
                    attempts = j.attempts + 1
                FROM next_job
                WHERE j.id = next_job.id
                RETURNING j.id, j.payload_json, j.file_bytes, j.attempts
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
        }


async def _mark_job_completed(job_id: str, report: Dict[str, Any]) -> None:
    async with async_session_factory() as session:
        await session.execute(
            text(
                """
                UPDATE grading_jobs
                SET status = 'completed',
                    result_json = CAST(:result AS JSONB),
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
                )

        await _mark_job_completed(job_id, report)
        logger.info(f"[JobQueue] Completed {job_type} grading job {job_id}")
    except Exception as exc:
        logger.error(f"[JobQueue] Grading job {job_id} ({job_type}) failed: {exc}")
        await _mark_job_failed(job_id, "Grading could not be completed right now. Please try again.")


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
    _STOP_EVENT = asyncio.Event()
    concurrency = max(1, int(getattr(settings, "GRADER_WORKER_CONCURRENCY", 4)))
    _WORKER_TASKS = [
        asyncio.create_task(_worker_loop(i + 1, _STOP_EVENT))
        for i in range(concurrency)
    ]
    logger.info(f"[JobQueue] Started {concurrency} Neon Postgres grading worker(s)")


async def stop_worker_pool() -> None:
    global _STOP_EVENT, _WORKER_TASKS
    if _STOP_EVENT:
        _STOP_EVENT.set()
    if _WORKER_TASKS:
        await asyncio.gather(*_WORKER_TASKS, return_exceptions=True)
        _WORKER_TASKS = []
