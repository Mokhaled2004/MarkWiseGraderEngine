import io
import json
from pathlib import Path
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_optional_current_user
from src.core.credits import refresh_user_credits_if_needed
from src.correction.pdf_generator import (
    generate_diagnostic_pdf,
    generate_parent_report_pdf,
    generate_student_progress_pdf,
)
from src.correction.pdf.diagnostic_report import generate_audit_appendix_pdf
from src.correction.reports_service import (
    REPORTS_DIR,
    delete_submission_report,
    get_report_with_access_check,
    list_user_reports,
    normalize_report_for_pdf,
)
from src.correction.submission_grader import grade_submission_pipeline
from src.db.connection import get_db
from src.db.models import StudentSubmission, User

router = APIRouter(prefix="/corrections", tags=["corrections"])


@router.get("/reports")
async def list_reports(
    all: bool = False,
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lists saved student diagnostic reports from Neon DB (pass all=true for full system admin view)."""
    return await list_user_reports(current_user=current_user, db=db, include_all=all)


@router.get("/reports/nour-eitta")
async def get_nour_eitta_report():
    """Returns the calibrated evaluation report for candidate Nour Eitta."""
    report_file = REPORTS_DIR / "Nour_Eitta_S1_Report.json"
    if not report_file.exists():
        report_file = Path(
            "c:/Users/Owner/.vscode/programs/Corrector/AutoIGCSECorrector/data/reports/Nour_Eitta_S1_Report.json"
        )
    if not report_file.exists():
        raise HTTPException(status_code=404, detail="Nour Eitta report not found.")
    with open(report_file, "r", encoding="utf-8") as f:
        return json.load(f)


@router.get("/reports/{report_id}")
async def get_report_by_id(
    report_id: str,
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Fetches a specific diagnostic report by ID from Neon DB or disk with privacy/role enforcement."""
    return await get_report_with_access_check(report_id=report_id, current_user=current_user, db=db)


@router.get("/reports/{report_id}/pdf")
async def get_report_pdf(report_id: str, db: AsyncSession = Depends(get_db)):
    """Generates and downloads a styled PDF diagnostic report card for a student submission."""
    try:
        report_data = await get_report_with_access_check(report_id=report_id, current_user=None, db=db)
    except Exception:
        raise HTTPException(status_code=404, detail=f"Report {report_id} not found for PDF export.")

    normalized = normalize_report_for_pdf(report_data, include_parts=True)
    try:
        pdf_bytes = generate_diagnostic_pdf(normalized)
        student_slug = normalized.get("student_name", "Student").replace(" ", "_")
        filename = f"MarkWise_{student_slug}_Diagnostic_Report.pdf"
        return StreamingResponse(
            io.BytesIO(pdf_bytes),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f"attachment; filename={filename}",
                "Content-Length": str(len(pdf_bytes)),
            },
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to generate PDF: {str(e)}")


@router.post("/reports/audit-appendix-pdf")
async def post_audit_appendix_pdf(payload: Dict[str, Any] = Body(...)):
    """Generates the ReportLab Detailed Senior Examiner Audit & Pedagogical Insights appendix PDF."""
    report_data = payload.get("report") if isinstance(payload, dict) and "report" in payload else payload
    if not isinstance(report_data, dict):
        raise HTTPException(status_code=400, detail="Invalid report payload.")
    normalized = normalize_report_for_pdf(report_data, include_parts=True)
    try:
        pdf_bytes = generate_audit_appendix_pdf(normalized)
        return StreamingResponse(
            io.BytesIO(pdf_bytes),
            media_type="application/pdf",
            headers={"Content-Length": str(len(pdf_bytes))},
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to generate audit appendix PDF: {str(e)}")


@router.get("/reports/{report_id}/parent-pdf")
async def get_parent_report_pdf(report_id: str, db: AsyncSession = Depends(get_db)):
    """Generates and downloads a simplified, jargon-free 1-page Parent Report PDF for an exam/paper."""
    sub_row = None
    try:
        res = await db.execute(select(StudentSubmission).where(StudentSubmission.id == report_id))
        sub_row = res.scalars().first()
    except Exception:
        sub_row = None

    if sub_row and sub_row.report_data:
        report_data = dict(sub_row.report_data)
        if sub_row.teacher_score_override is not None:
            report_data["total_marks_awarded"] = sub_row.teacher_score_override
            report_data["percentage"] = sub_row.percentage
            report_data["grade"] = sub_row.grade
    else:
        try:
            report_data = await get_report_with_access_check(report_id=report_id, current_user=None, db=db)
        except Exception:
            raise HTTPException(status_code=404, detail=f"Report {report_id} not found for Parent PDF export.")

    normalized = normalize_report_for_pdf(report_data, include_parts=False)
    try:
        teacher_fb = (sub_row.teacher_feedback if sub_row else "") or ""
        pdf_bytes = generate_parent_report_pdf(normalized, teacher_feedback=teacher_fb)
        student_slug = normalized.get("student_name", "Student").replace(" ", "_")
        filename = f"MarkWise_{student_slug}_Parent_Report.pdf"
        return StreamingResponse(
            io.BytesIO(pdf_bytes),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f"attachment; filename={filename}",
                "Content-Length": str(len(pdf_bytes)),
            },
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to generate Parent PDF: {str(e)}")


@router.post("/student-progress-pdf")
async def export_student_progress_pdf(payload: dict):
    """Generates an overall Student Progress & Mistake Bank PDF summary."""
    try:
        pdf_bytes = generate_student_progress_pdf(payload)
        slug = str(payload.get("student_name", "Student")).replace(" ", "_")
        filename = f"MarkWise_{slug}_Progress_Summary.pdf"
        return StreamingResponse(
            io.BytesIO(pdf_bytes),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f"attachment; filename={filename}",
                "Content-Length": str(len(pdf_bytes)),
            },
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to generate Student Progress PDF: {str(e)}")


@router.delete("/reports/{report_id}")
async def delete_report(report_id: str):
    """Deletes a student submission report from Neon DB and disk."""
    return await delete_submission_report(report_id)


@router.post("/grade-submission")
async def grade_submission(
    file: UploadFile = File(...),
    student_name: str = Form("Candidate #1"),
    paper_code: str = Form("WST01"),
    subject_code: Optional[str] = Form(None),
    paper_id: Optional[str] = Form(None),
    paper_title: Optional[str] = Form(None),
    candidate_number: Optional[str] = Form("1042"),
    question_number: Optional[int] = Form(None),
    question_numbers: Optional[str] = Form(None),
    persist: bool = Form(True),
    grade_boundaries: Optional[str] = Form(None),
    is_batch: bool = Form(False),
    batch: bool = Form(False),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Grades an uploaded student answer sheet against official Edexcel mark scheme."""
    if current_user:
        if refresh_user_credits_if_needed(current_user):
            await db.commit()
            await db.refresh(current_user)

        if current_user.credits <= 0:
            raise HTTPException(
                status_code=402,
                detail="You have used all 10 free daily credits. Your credits refresh automatically every 24 hours at midnight.",
            )
        student_name = current_user.full_name or student_name

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Empty file uploaded")

    parsed_boundaries = None
    if grade_boundaries:
        try:
            loaded = json.loads(grade_boundaries)
            if isinstance(loaded, dict):
                parsed_boundaries = loaded
        except Exception:
            parsed_boundaries = None

    parsed_q_nums: Optional[List[int]] = None
    if question_numbers:
        nums = [int(x.strip()) for x in question_numbers.split(",") if x.strip().isdigit()]
        if nums:
            parsed_q_nums = sorted(set(nums))

    return await grade_submission_pipeline(
        content=content,
        filename=(file.filename or "").lower(),
        student_name=student_name,
        paper_code=paper_code,
        paper_id=paper_id,
        paper_title=paper_title,
        candidate_number=candidate_number,
        question_number=question_number,
        question_numbers=parsed_q_nums,
        persist=persist,
        grade_boundaries=parsed_boundaries,
        current_user=current_user,
        db=db,
    )


@router.post("/grade-submission/enqueue", status_code=202)
async def enqueue_grade_submission(
    file: UploadFile = File(...),
    student_name: str = Form("Candidate #1"),
    paper_code: str = Form("WST01"),
    subject_code: Optional[str] = Form(None),
    paper_id: Optional[str] = Form(None),
    paper_title: Optional[str] = Form(None),
    candidate_number: Optional[str] = Form("1042"),
    question_number: Optional[int] = Form(None),
    question_numbers: Optional[str] = Form(None),
    persist: bool = Form(True),
    grade_boundaries: Optional[str] = Form(None),
    is_batch: bool = Form(False),
    batch: bool = Form(False),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Non-blocking async enqueue: returns 202 Accepted + job_id immediately."""
    from src.correction.job_queue import enqueue_grading_job

    if current_user:
        if refresh_user_credits_if_needed(current_user):
            await db.commit()
            await db.refresh(current_user)
        if current_user.credits <= 0:
            raise HTTPException(
                status_code=402,
                detail="You have used all 10 free daily credits. Your credits refresh automatically every 24 hours at midnight.",
            )
        student_name = current_user.full_name or student_name

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Empty file uploaded")

    parsed_boundaries = None
    if grade_boundaries:
        try:
            loaded = json.loads(grade_boundaries)
            if isinstance(loaded, dict):
                parsed_boundaries = loaded
        except Exception:
            parsed_boundaries = None

    parsed_q_nums: Optional[List[int]] = None
    if question_numbers:
        nums = [int(x.strip()) for x in question_numbers.split(",") if x.strip().isdigit()]
        if nums:
            parsed_q_nums = sorted(set(nums))

    payload = {
        "filename": (file.filename or "script.pdf").lower(),
        "student_name": student_name,
        "paper_code": paper_code,
        "subject_code": subject_code or paper_code,
        "paper_id": paper_id,
        "paper_title": paper_title,
        "candidate_number": candidate_number,
        "question_number": question_number,
        "question_numbers": parsed_q_nums,
        "persist": persist,
        "grade_boundaries": parsed_boundaries,
        "user_id": current_user.id if current_user else None,
        "is_batch": bool(is_batch or batch),
    }

    if is_batch or batch:
        from src.correction.google_batch_service import enqueue_google_batch_job
        return await enqueue_google_batch_job(file_bytes=content, payload=payload)

    return await enqueue_grading_job(file_bytes=content, payload=payload)


@router.get("/jobs/{job_id}")
async def get_grade_job_status(job_id: str, refresh: bool = False):
    """Fast poll endpoint for queued grading jobs."""
    from src.correction.job_queue import get_grading_job

    job = await get_grading_job(job_id, refresh=refresh)
    if not job:
        raise HTTPException(status_code=404, detail="Grading job not found")
    return job


@router.post("/jobs/{job_id}/cancel")
async def cancel_grade_job(job_id: str):
    """Cancels a queued Neon grading job or an active Google Batch job."""
    from src.correction.job_queue import cancel_grading_job

    cancelled = await cancel_grading_job(job_id)
    if not cancelled:
        raise HTTPException(status_code=404, detail="Active grading job not found")
    return cancelled


@router.post("/batch/enqueue", status_code=202)
async def enqueue_batch_grading(
    files: List[UploadFile] = File(...),
    paper_code: str = Form("WST01"),
    subject_code: Optional[str] = Form(None),
    paper_id: Optional[str] = Form(None),
    paper_title: Optional[str] = Form(None),
    student_names: Optional[str] = Form(None),
    grade_boundaries: Optional[str] = Form(None),
    persist: bool = Form(True),
):
    """Enqueues multiple student scripts into a low-priority background batch (priority=10)."""
    import uuid
    from src.correction.job_queue import enqueue_grading_job

    if not files:
        raise HTTPException(status_code=400, detail="At least one script file is required.")

    names_list: List[str] = []
    if student_names:
        try:
            parsed_names = json.loads(student_names)
            if isinstance(parsed_names, list):
                names_list = [str(n) for n in parsed_names]
        except Exception:
            names_list = []

    parsed_boundaries = None
    if grade_boundaries:
        try:
            loaded = json.loads(grade_boundaries)
            if isinstance(loaded, dict):
                parsed_boundaries = loaded
        except Exception:
            parsed_boundaries = None

    batch_id = str(uuid.uuid4())
    queued_jobs = []
    for idx, f in enumerate(files):
        content = await f.read()
        if not content:
            continue
        s_name = names_list[idx] if idx < len(names_list) and names_list[idx] else f"Candidate #{idx + 1}"
        job_info = await enqueue_grading_job(
            file_bytes=content,
            batch_id=batch_id,
            priority=10,
            payload={
                "filename": (f.filename or f"script_{idx + 1}.pdf").lower(),
                "student_name": s_name,
                "paper_code": paper_code,
                "subject_code": subject_code or paper_code,
                "paper_id": paper_id,
                "paper_title": paper_title,
                "candidate_number": str(1000 + idx + 1),
                "persist": persist,
                "grade_boundaries": parsed_boundaries,
                "user_id": None,
            },
        )
        queued_jobs.append(job_info)

    if not queued_jobs:
        raise HTTPException(status_code=400, detail="All uploaded files were empty.")

    return {
        "batch_id": batch_id,
        "total_queued": len(queued_jobs),
        "jobs": queued_jobs,
    }


@router.get("/batch/{batch_id}")
async def get_batch_grading_status(batch_id: str):
    """Returns progress and completed reports for a background grading batch."""
    from src.correction.job_queue import get_batch_status

    batch = await get_batch_status(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    return batch
