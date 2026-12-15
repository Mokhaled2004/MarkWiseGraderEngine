import base64
import json
from typing import List, Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from src.correction.classified_service import (
    CLASSIFIED_REPORTS_DIR,
    list_classified_history_items,
    match_and_grade_classified,
)
from src.db.connection import get_db

router = APIRouter(prefix="/classified", tags=["classified"])


@router.post("/match-and-grade")
async def match_and_grade_classified_submission(
    files: List[UploadFile] = File(...),
    subject_code: str = Form("WST01"),
    cached_questions: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
):
    """Classified multi-image / PDF auto-matcher and grader."""
    return await match_and_grade_classified(
        files=files, subject_code=subject_code, cached_questions=cached_questions, db=db
    )


@router.post("/match-and-grade/enqueue", status_code=202)
async def enqueue_classified_submission(
    files: List[UploadFile] = File(...),
    subject_code: str = Form("WST01"),
    cached_questions: Optional[str] = Form(None),
):
    """Non-blocking async enqueue for classified grading; returns 202 + job_id."""
    from src.correction.job_queue import enqueue_grading_job

    serialized_files = []
    for f in files:
        raw = await f.read()
        if not raw:
            continue
        serialized_files.append({
            "filename": f.filename or "classified.png",
            "b64": base64.b64encode(raw).decode("ascii"),
        })
    if not serialized_files:
        raise HTTPException(status_code=400, detail="No non-empty files uploaded.")

    return await enqueue_grading_job(
        file_bytes=json.dumps(serialized_files).encode("utf-8"),
        payload={
            "job_type": "classified",
            "subject_code": subject_code,
            "cached_questions": cached_questions,
        },
    )


@router.get("/history")
async def list_classified_history(subject_code: Optional[str] = None):
    """Returns saved classified submissions history sorted by date descending."""
    return list_classified_history_items(subject_code=subject_code)


@router.get("/history/{submission_id}")
async def get_classified_submission_detail(submission_id: str):
    """Returns full diagnostic breakdown of a past classified submission."""
    f = CLASSIFIED_REPORTS_DIR / f"{submission_id}.json"
    if not f.exists():
        raise HTTPException(status_code=404, detail="Classified submission not found.")
    try:
        with open(f, "r", encoding="utf-8") as fp:
            return json.load(fp)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to read report: {str(e)}")


@router.delete("/history/{submission_id}")
async def delete_classified_submission(submission_id: str):
    """Deletes a classified submission from history."""
    f = CLASSIFIED_REPORTS_DIR / f"{submission_id}.json"
    if f.exists():
        f.unlink()
        return {"status": "deleted", "id": submission_id}
    raise HTTPException(status_code=404, detail="Submission not found.")
