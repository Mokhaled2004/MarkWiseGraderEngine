import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import settings
from src.db.connection import async_session_factory
from src.db.models import StudentSubmission, TeacherStudentLink, User

REPORTS_DIR = settings.REPORTS_DIR
REPORTS_DIR.mkdir(parents=True, exist_ok=True)


async def list_user_reports(
    current_user: Optional[User],
    db: AsyncSession,
    include_all: bool = False,
) -> List[Dict[str, Any]]:
    """Lists saved student diagnostic reports from Neon DB, optionally across the full system."""
    reports: List[Dict[str, Any]] = []

    try:
        stmt = select(StudentSubmission).order_by(StudentSubmission.created_at.desc())

        if not include_all:
            if current_user:
                if current_user.role == "student":
                    stmt = stmt.where(StudentSubmission.user_id == current_user.id)
                elif current_user.role == "teacher":
                    link_stmt = select(TeacherStudentLink.student_id).where(
                        TeacherStudentLink.teacher_id == current_user.id
                    )
                    student_ids = (await db.execute(link_stmt)).scalars().all()
                    accessible_ids = list(student_ids) + [current_user.id]
                    stmt = stmt.where(StudentSubmission.user_id.in_(accessible_ids))
            else:
                stmt = stmt.where(StudentSubmission.user_id.is_(None))

        result = await db.execute(stmt)
        for sub in result.scalars().all():
            rep_data = sub.report_data or {}
            reports.append(
                {
                    "id": sub.id,
                    "user_id": sub.user_id,
                    "student_name": sub.student_name,
                    "candidate_number": sub.candidate_number or rep_data.get("candidate_number", "1042"),
                    "paper_code": rep_data.get("paper_code", "WST01"),
                    "paper_title": rep_data.get("paper_title", "Pearson Edexcel IAL Statistics S1 (May 2025)"),
                    "total_marks_awarded": (
                        sub.teacher_score_override
                        if sub.teacher_score_override is not None
                        else sub.total_marks_awarded
                    ),
                    "total_marks_available": sub.total_marks_available,
                    "percentage": sub.percentage,
                    "grade": sub.grade,
                    "teacher_feedback": sub.teacher_feedback,
                    "submission_time": sub.created_at.strftime("%d %b %Y, %H:%M") if sub.created_at else "",
                    "pages_processed": rep_data.get("pages_processed", 0),
                }
            )
        return reports
    except Exception as e:
        print(f"[DB Warning] Could not list submissions from DB: {e}. Falling back to disk.")

    if not current_user or current_user.role == "admin":
        for f in sorted(REPORTS_DIR.glob("*.json"), key=os.path.getmtime, reverse=True):
            try:
                with open(f, "r", encoding="utf-8") as fp:
                    data = json.load(fp)
                    reports.append(
                        {
                            "id": data.get("submission_id", f.stem),
                            "user_id": None,
                            "student_name": data.get("student_name", "Student"),
                            "candidate_number": data.get("candidate_number", "1042"),
                            "paper_code": data.get("paper_code", "WST01"),
                            "paper_title": data.get(
                                "paper_title", "Pearson Edexcel IAL Statistics S1 (May 2025)"
                            ),
                            "total_marks_awarded": data.get("total_marks_awarded", 0),
                            "total_marks_available": data.get("total_marks_available", 75),
                            "percentage": data.get("percentage", "0%"),
                            "grade": data.get("grade", "U"),
                            "teacher_feedback": None,
                            "submission_time": data.get("submission_time", ""),
                            "pages_processed": data.get("pages_processed", 0),
                        }
                    )
            except Exception:
                continue
    return reports


async def get_report_with_access_check(
    report_id: str,
    current_user: Optional[User],
    db: AsyncSession,
) -> Dict[str, Any]:
    """Fetches a diagnostic report by ID from Neon DB or disk with role/ownership checks."""
    try:
        result = await db.execute(select(StudentSubmission).where(StudentSubmission.id == report_id))
        sub = result.scalars().first()
        if sub:
            if sub.user_id and current_user:
                if current_user.role == "student" and sub.user_id != current_user.id:
                    raise HTTPException(
                        status_code=403, detail="You do not have permission to view this student's report."
                    )
                elif current_user.role == "teacher":
                    link_stmt = select(TeacherStudentLink.student_id).where(
                        TeacherStudentLink.teacher_id == current_user.id
                    )
                    student_ids = (await db.execute(link_stmt)).scalars().all()
                    if sub.user_id != current_user.id and sub.user_id not in student_ids:
                        raise HTTPException(
                            status_code=403, detail="You do not have permission to view this report."
                        )
            if sub.report_data:
                return sub.report_data
    except HTTPException:
        raise
    except Exception as e:
        print(f"[DB Warning] Error querying report {report_id} from DB: {e}")

    for f in REPORTS_DIR.glob("*.json"):
        try:
            with open(f, "r", encoding="utf-8") as fp:
                data = json.load(fp)
                if data.get("submission_id") == report_id or f.stem == report_id:
                    return data
        except Exception:
            continue
    raise HTTPException(status_code=404, detail=f"Report {report_id} not found.")


def normalize_report_for_pdf(report_data: Dict[str, Any], include_parts: bool = True) -> Dict[str, Any]:
    """Normalizes past-paper and classified/auto report shapes for PDF generation."""
    normalized = dict(report_data)
    raw_qs = normalized.get("questions") or []
    norm_qs = []
    for idx, q in enumerate(raw_qs):
        if "grading" in q or "paper_info" in q:
            p_info = q.get("paper_info") or {}
            g = q.get("grading") or {}
            entry: Dict[str, Any] = {
                "question_number": p_info.get("question_number", idx + 1),
                "chapter_title": (
                    p_info.get("chapter_title")
                    or p_info.get("paper_title")
                    or ("Classified Question" if include_parts else "Classified Topic")
                ),
                "total_marks": g.get("total_marks_available", p_info.get("total_marks", 0)),
                "marks_awarded": g.get("student_marks_awarded", 0),
                "strengths": g.get("strengths", []),
                "common_pitfalls": g.get("common_pitfalls_observed", []),
            }
            if include_parts:
                entry["examiner_feedback"] = g.get("question_feedback") or q.get("message") or ""
                entry["parts"] = g.get("parts_grading", [])
            norm_qs.append(entry)
        else:
            norm_qs.append(q)
    normalized["questions"] = norm_qs
    return normalized


async def delete_submission_report(report_id: str) -> Dict[str, Any]:
    """Deletes a student submission report from Neon DB and disk."""
    deleted_from_db = False
    try:
        async with async_session_factory() as db:
            res = await db.execute(delete(StudentSubmission).where(StudentSubmission.id == report_id))
            await db.commit()
            deleted_from_db = res.rowcount > 0
    except Exception as e:
        print(f"Error deleting from DB: {e}")

    for f in REPORTS_DIR.glob("*.json"):
        try:
            with open(f, "r", encoding="utf-8") as fp:
                data = json.load(fp)
                if data.get("submission_id") == report_id or f.stem == report_id:
                    f.unlink()
        except Exception:
            pass

    return {"status": "success", "id": report_id, "deleted_from_db": deleted_from_db}
