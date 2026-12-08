import json
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.config import settings
from src.db.models import ExamPaper, Question, QuestionPart


def normalize_session(s: Optional[str]) -> str:
    s_low = (s or "").lower()
    if "jan" in s_low:
        return "jan"
    if "oct" in s_low or "nov" in s_low:
        return "oct"
    if "may" in s_low or "jun" in s_low:
        return "may"
    return s_low.strip()


def get_paper_folder_name(
    subject_code: str, session: str, year: int, paper_number: int = 1, variant: int = 1
) -> str:
    """Generates the canonical directory name under data/papers."""
    clean_sub = (subject_code or "WST01").strip().upper()
    raw_session = (session or "May").strip()
    s_lower = raw_session.lower()

    if "jan" in s_lower:
        clean_sess = "Jan"
    elif "oct" in s_lower or "nov" in s_lower:
        clean_sess = "Oct"
    elif "may" in s_lower or "jun" in s_lower:
        clean_sess = "May"
    else:
        clean_sess = "".join([c for c in raw_session if c.isalpha()]).capitalize() or "May"

    p_suffix = f"_P{paper_number}" if paper_number and paper_number > 1 else ""
    v_suffix = f"_V{variant}" if variant and variant > 1 else ""
    return f"{clean_sub}_{clean_sess}{year}{p_suffix}{v_suffix}"


def _parse_paper_slug(paper_id: str) -> Dict[str, Any]:
    parts = paper_id.lower().replace("paper-", "").split("-")
    sub = parts[0].upper() if len(parts) > 0 and parts[0] else "WST01"
    yr = 2026
    sess = "May"
    pnum = 1
    var = 1
    if len(parts) > 1 and parts[1]:
        sess_yr = parts[1]
        yr_digits = "".join(filter(str.isdigit, sess_yr))
        sess_chars = "".join(filter(str.isalpha, sess_yr))
        if yr_digits:
            yr = int(yr_digits)
        if sess_chars:
            sess = sess_chars.capitalize()
    for p in parts[2:]:
        if p.startswith("p") and p[1:].isdigit():
            pnum = int(p[1:])
        elif p.startswith("v") and p[1:].isdigit():
            var = int(p[1:])
    return {"subject_code": sub, "year": yr, "session": sess, "paper_number": pnum, "variant": var}


def get_disk_papers() -> List[Dict[str, Any]]:
    """Scans settings.DATA_DIR / 'papers' to find all ingested paper directories on disk."""
    papers_dir = settings.DATA_DIR / "papers"
    if not papers_dir.exists():
        return []
    disk_papers: List[Dict[str, Any]] = []
    for folder in sorted(papers_dir.glob("*"), reverse=True):
        if not folder.is_dir():
            continue
        q_files = sorted(
            list(folder.glob("q*.json")),
            key=lambda p: int(p.stem[1:]) if p.stem[1:].isdigit() else 999,
        )
        if not q_files:
            continue
        try:
            with open(q_files[0], "r", encoding="utf-8") as f:
                first_q = json.load(f)
            paper_meta = first_q.get("paper", {})
            total_marks = 0
            for qf in q_files:
                try:
                    with open(qf, "r", encoding="utf-8") as q_file_handle:
                        total_marks += json.load(q_file_handle).get("question", {}).get("total_marks", 0)
                except Exception:
                    pass

            sess = paper_meta.get("session") or folder.name.split("_")[-1]
            yr = int(paper_meta.get("year", 2025))
            sub = paper_meta.get("subject_code", "WST01")
            paper_num = int(paper_meta.get("paper_number", 1))
            v_val = int(paper_meta.get("variant", 1))
            if "_V" in folder.name.upper():
                try:
                    v_part = folder.name.upper().split("_V")[-1]
                    v_val = int("".join(filter(str.isdigit, v_part)))
                except Exception:
                    pass
            v_slug = f"-v{v_val}" if v_val > 1 else ""
            paper_id = paper_meta.get("id") or f"paper-{sub.lower()}-{folder.name.lower()}-p{paper_num}{v_slug}"
            sub_title = paper_meta.get("subject_title", "Statistics S1")
            variant_str = f" (Variant {v_val})" if v_val > 1 else ""
            display_title = (
                f"{sub_title} ({sess}){variant_str}"
                if str(yr) in sess
                else f"{sub_title} ({sess} {yr}){variant_str}"
            )

            disk_papers.append(
                {
                    "id": paper_id,
                    "folder_name": folder.name,
                    "board": paper_meta.get("board", "Pearson Edexcel"),
                    "qualification": paper_meta.get("qualification", "International Advanced Level (IAL)"),
                    "subject_code": sub,
                    "subject_title": sub_title,
                    "paper_title": display_title,
                    "paper_number": paper_num,
                    "session": sess,
                    "variant": v_val,
                    "year": yr,
                    "total_marks": total_marks if total_marks > 0 else 75,
                    "duration_minutes": int(paper_meta.get("duration_minutes", 90)),
                    "status": "INGESTED",
                    "questions_count": len(q_files),
                    "questionsCount": len(q_files),
                    "created_at": None,
                    "validation_notes": None,
                }
            )
        except Exception:
            continue
    return disk_papers


async def list_all_papers(db: AsyncSession) -> List[Dict[str, Any]]:
    """Lists all ingested papers merging DB records and disk directories."""
    papers_list: List[Dict[str, Any]] = []
    try:
        stmt = (
            select(ExamPaper)
            .options(selectinload(ExamPaper.questions))
            .order_by(ExamPaper.year.desc(), ExamPaper.session.desc())
        )
        result = await db.execute(stmt)
        for p in result.scalars().all():
            q_cnt = len(p.questions) if p.questions else 0
            papers_list.append(
                {
                    "id": p.id,
                    "board": p.board,
                    "qualification": p.qualification,
                    "subject_code": p.subject_code,
                    "subject_title": p.subject_title,
                    "paper_number": p.paper_number,
                    "session": p.session,
                    "variant": p.variant,
                    "year": p.year,
                    "total_marks": p.total_marks,
                    "duration_minutes": p.duration_minutes,
                    "status": p.status,
                    "questions_count": q_cnt,
                    "questionsCount": q_cnt,
                    "validation_notes": p.validation_notes,
                    "created_at": p.created_at.isoformat() if p.created_at else None,
                }
            )
    except Exception:
        pass

    disk_papers = get_disk_papers()
    existing_ids = {p["id"] for p in papers_list}
    existing_meta = {
        (
            p["subject_code"].upper(),
            p["year"],
            normalize_session(p["session"]),
            int(p.get("paper_number") or 1),
            int(p.get("variant") or 1),
        )
        for p in papers_list
    }

    for dp in disk_papers:
        dp_id = dp["id"]
        dp_meta = (
            dp["subject_code"].upper(),
            dp["year"],
            normalize_session(dp["session"]),
            int(dp.get("paper_number") or 1),
            int(dp.get("variant") or 1),
        )
        if dp_id in existing_ids or dp_meta in existing_meta:
            for p in papers_list:
                p_meta = (
                    p["subject_code"].upper(),
                    p["year"],
                    normalize_session(p["session"]),
                    int(p.get("paper_number") or 1),
                    int(p.get("variant") or 1),
                )
                if (p["id"] == dp_id or p_meta == dp_meta) and dp["questions_count"] > p.get("questions_count", 0):
                    p["questions_count"] = dp["questions_count"]
                    p["questionsCount"] = dp["questions_count"]
        else:
            papers_list.append(dp)
            existing_ids.add(dp_id)
            existing_meta.add(dp_meta)

    return papers_list


def _serialize_paper_summary(paper: ExamPaper, folder_name: str) -> Dict[str, Any]:
    return {
        "id": paper.id,
        "board": paper.board,
        "qualification": paper.qualification,
        "subject_code": paper.subject_code,
        "subject_title": paper.subject_title,
        "paper_number": paper.paper_number,
        "session": paper.session,
        "variant": paper.variant,
        "year": paper.year,
        "total_marks": paper.total_marks,
        "duration_minutes": paper.duration_minutes,
        "status": paper.status,
        "validation_notes": paper.validation_notes,
        "folder_name": folder_name,
        "created_at": paper.created_at.isoformat() if paper.created_at else None,
    }


async def create_paper_record(payload: Any, db: AsyncSession) -> Dict[str, Any]:
    folder_name = get_paper_folder_name(
        payload.subject_code, payload.session, payload.year, payload.paper_number, payload.variant
    )
    (settings.DATA_DIR / "papers" / folder_name).mkdir(parents=True, exist_ok=True)

    if payload.id:
        existing_by_id = await db.get(ExamPaper, payload.id)
        if existing_by_id:
            return _serialize_paper_summary(existing_by_id, folder_name)

    stmt = select(ExamPaper).where(
        ExamPaper.subject_code == payload.subject_code,
        ExamPaper.year == payload.year,
        ExamPaper.session == payload.session,
        ExamPaper.paper_number == payload.paper_number,
        ExamPaper.variant == payload.variant,
    )
    existing = (await db.execute(stmt)).scalars().first()
    if existing:
        return _serialize_paper_summary(existing, folder_name)

    new_paper = ExamPaper(
        id=payload.id or str(uuid.uuid4()),
        board=payload.board,
        qualification=payload.qualification,
        subject_code=payload.subject_code,
        subject_title=payload.subject_title,
        paper_number=payload.paper_number,
        session=payload.session,
        variant=payload.variant,
        year=payload.year,
        total_marks=payload.total_marks,
        duration_minutes=payload.duration_minutes,
        status=payload.status,
    )
    db.add(new_paper)
    await db.commit()
    await db.refresh(new_paper)
    return _serialize_paper_summary(new_paper, folder_name)


async def get_question_file_data(
    *,
    subject_code: Optional[str],
    year: Optional[int],
    session: str,
    q_num: int,
    paper_number: int,
    variant: int,
    paper_id: Optional[str],
    db: AsyncSession,
) -> Dict[str, Any]:
    target_sub = (subject_code or "WST01").upper()
    target_sess = session or "May"
    target_yr = int(year) if year else 2026
    target_pnum = int(paper_number) if paper_number else 1
    target_var = int(variant) if variant else 1

    paper_obj = None
    if paper_id:
        paper_obj = await db.get(ExamPaper, paper_id)
        if not paper_obj:
            paper_obj = (await db.execute(select(ExamPaper).where(ExamPaper.id.ilike(f"%{paper_id}%")))).scalars().first()
        if paper_obj:
            target_sub = paper_obj.subject_code.upper()
            target_sess = paper_obj.session
            target_yr = paper_obj.year
            target_pnum = paper_obj.paper_number
            target_var = paper_obj.variant
        elif "paper-" in paper_id:
            parsed = _parse_paper_slug(paper_id)
            target_sub = parsed["subject_code"]
            target_yr = parsed["year"]
            target_sess = parsed["session"]
            target_pnum = parsed["paper_number"]
            target_var = parsed["variant"]

    target_sess_norm = normalize_session(target_sess)
    folder_name = get_paper_folder_name(target_sub, target_sess, target_yr, target_pnum, target_var)
    exact_file = settings.DATA_DIR / "papers" / folder_name / f"q{q_num}.json"
    if exact_file.exists() and exact_file.stat().st_size > 10:
        try:
            with open(exact_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                data_sess = normalize_session(data.get("paper", {}).get("session"))
                data_yr = data.get("paper", {}).get("year")
                if data_sess == target_sess_norm and (not data_yr or int(data_yr) == target_yr):
                    return data
        except Exception:
            pass

    db_q = None
    try:
        if paper_obj:
            stmt_db = (
                select(Question)
                .where(Question.paper_id == paper_obj.id, Question.number == q_num)
                .options(selectinload(Question.parts).selectinload(QuestionPart.mark_scheme_item), selectinload(Question.paper))
            )
            db_q = (await db.execute(stmt_db)).scalars().first()

        if not db_q:
            stmt_cand = (
                select(Question)
                .join(ExamPaper)
                .where(
                    ExamPaper.subject_code.ilike(target_sub),
                    ExamPaper.year == target_yr,
                    ExamPaper.paper_number == target_pnum,
                    ExamPaper.variant == target_var,
                    Question.number == q_num,
                )
                .options(selectinload(Question.parts).selectinload(QuestionPart.mark_scheme_item), selectinload(Question.paper))
            )
            for cand in (await db.execute(stmt_cand)).scalars().all():
                if cand.paper and normalize_session(cand.paper.session) == target_sess_norm:
                    db_q = cand
                    break
    except Exception as e:
        print(f"[get_question_file] DB lookup error: {e}")

    if db_q:
        p_ref = db_q.paper or paper_obj
        parts_list = []
        for p in db_q.parts:
            ms = p.mark_scheme_item
            parts_list.append(
                {
                    "part_label": p.label,
                    "order_index": p.order_index,
                    "marks": p.marks_available,
                    "command_word": p.command_word,
                    "answer_type": p.answer_type,
                    "text_md": p.text_md,
                    "target_answer": ms.target_answer if ms else "",
                    "accepted_forms": ms.accepted_forms if ms else [],
                    "tolerance": ms.tolerance_rule if ms else "exact",
                    "mark_scheme": ms.mark_points if ms else [],
                }
            )
        return {
            "paper": {
                "board": p_ref.board if p_ref else "Pearson Edexcel",
                "qualification": p_ref.qualification if p_ref else "International Advanced Level (IAL)",
                "subject_code": p_ref.subject_code if p_ref else target_sub,
                "subject_title": p_ref.subject_title if p_ref else "Statistics S1",
                "paper_number": p_ref.paper_number if p_ref else target_pnum,
                "session": p_ref.session if p_ref else target_sess,
                "variant": p_ref.variant if p_ref else target_var,
                "year": p_ref.year if p_ref else target_yr,
                "total_marks": p_ref.total_marks if p_ref else 75,
                "duration_minutes": p_ref.duration_minutes if p_ref else 90,
            },
            "question": {
                "question_number": db_q.number,
                "total_marks": db_q.total_marks,
                "page_number": db_q.page_number,
                "page_numbers": db_q.page_numbers or [db_q.page_number],
                "stem_md": db_q.stem_md,
                "parts": parts_list,
            },
        }

    raise HTTPException(
        status_code=404, detail=f"Question {q_num} file not found for {target_sub} {target_sess} {target_yr}"
    )


async def get_paper_saved_question_numbers(paper_id: str, db: AsyncSession) -> Dict[str, Any]:
    saved_nums = set()
    paper_obj = await db.get(ExamPaper, paper_id)
    if not paper_obj:
        paper_obj = (await db.execute(select(ExamPaper).where(ExamPaper.id.ilike(f"%{paper_id}%")))).scalars().first()

    target_sub = target_sess = target_yr = None
    target_pnum = 1
    target_var = 1

    if paper_obj:
        target_sub = paper_obj.subject_code
        target_sess = paper_obj.session
        target_yr = paper_obj.year
        target_pnum = paper_obj.paper_number
        target_var = paper_obj.variant
        res = await db.execute(select(Question.number).where(Question.paper_id == paper_obj.id))
        for num in res.scalars().all():
            saved_nums.add(int(num))
    else:
        parsed = _parse_paper_slug(paper_id)
        target_sub = parsed["subject_code"]
        target_yr = parsed["year"]
        target_sess = parsed["session"]
        target_pnum = parsed["paper_number"]
        target_var = parsed["variant"]
        sess_norm = normalize_session(target_sess)
        res_cand = (
            await db.execute(
                select(ExamPaper).where(
                    ExamPaper.subject_code.ilike(target_sub),
                    ExamPaper.year == target_yr,
                    ExamPaper.paper_number == target_pnum,
                    ExamPaper.variant == target_var,
                )
            )
        ).scalars().all()
        for cand in res_cand:
            if normalize_session(cand.session) == sess_norm:
                res_q = await db.execute(select(Question.number).where(Question.paper_id == cand.id))
                for num in res_q.scalars().all():
                    saved_nums.add(int(num))
                break

    if target_sub and target_sess and target_yr:
        folder_name = get_paper_folder_name(target_sub, target_sess, target_yr, target_pnum, target_var)
        exact_folder = settings.DATA_DIR / "papers" / folder_name
        if exact_folder.exists() and exact_folder.is_dir():
            for qf in exact_folder.glob("q*.json"):
                if qf.stat().st_size > 10 and qf.stem[1:].isdigit():
                    saved_nums.add(int(qf.stem[1:]))

    return {"paper_id": paper_id, "saved_questions": sorted(list(saved_nums))}


async def get_paper_full_details(paper_id: str, db: AsyncSession) -> Dict[str, Any]:
    paper = None
    try:
        stmt = (
            select(ExamPaper)
            .where(ExamPaper.id == paper_id)
            .options(
                selectinload(ExamPaper.questions)
                .selectinload(Question.parts)
                .selectinload(QuestionPart.mark_scheme_item)
            )
        )
        paper = (await db.execute(stmt)).scalar_one_or_none()
    except Exception:
        paper = None

    if paper and paper.questions:
        questions_data = []
        for q in paper.questions:
            parts_data = []
            for p in q.parts:
                ms = p.mark_scheme_item
                parts_data.append(
                    {
                        "id": p.id,
                        "label": p.label,
                        "full_identifier": p.full_identifier,
                        "text_md": p.text_md,
                        "marks_available": p.marks_available,
                        "command_word": p.command_word,
                        "answer_type": p.answer_type,
                        "topic_tag": p.topic_tag,
                        "rubric": {
                            "target_answer": ms.target_answer if ms else "",
                            "marks": ms.mark_points if ms else [],
                            "guidance": ms.guidance_notes if ms else "",
                            "tolerance": ms.tolerance_rule if ms else "exact",
                            "raw_row": ms.raw_ms_text if ms else "",
                        }
                        if ms
                        else None,
                    }
                )
            questions_data.append(
                {
                    "id": q.id,
                    "number": q.number,
                    "stem_md": q.stem_md,
                    "page_number": q.page_number,
                    "page_numbers": q.page_numbers or [q.page_number],
                    "total_marks": q.total_marks,
                    "parts": parts_data,
                }
            )
        return {
            "paper": {
                "id": paper.id,
                "subject_code": paper.subject_code,
                "subject_title": paper.subject_title,
                "paper_number": paper.paper_number,
                "session": paper.session,
                "variant": paper.variant,
                "year": paper.year,
                "total_marks": paper.total_marks,
                "status": paper.status,
                "questions_count": len(questions_data),
                "questionsCount": len(questions_data),
                "validation_notes": paper.validation_notes,
                "qp_filename": paper.qp_filename,
                "ms_filename": paper.ms_filename,
            },
            "questions": questions_data,
        }

    papers_dir = settings.DATA_DIR / "papers"
    target_folder = None
    if papers_dir.exists():
        id_clean = paper_id.lower().replace("_", "").replace("-", "")
        for folder in papers_dir.glob("*"):
            if not folder.is_dir():
                continue
            folder_clean = folder.name.lower().replace("_", "").replace("-", "")
            if folder_clean in id_clean or id_clean in folder_clean:
                target_folder = folder
                break
            q1 = folder / "q1.json"
            if q1.exists():
                try:
                    with open(q1, "r", encoding="utf-8") as q1_f:
                        if json.load(q1_f).get("paper", {}).get("id") == paper_id:
                            target_folder = folder
                            break
                except Exception:
                    pass

    if target_folder:
        q_files = sorted(
            list(target_folder.glob("q*.json")),
            key=lambda p: int(p.stem[1:]) if p.stem[1:].isdigit() else 999,
        )
        questions_data = []
        paper_info: Dict[str, Any] = {}
        total_paper_marks = 0
        for q_file in q_files:
            try:
                with open(q_file, "r", encoding="utf-8") as qf:
                    q_json = json.load(qf)
                if not paper_info and q_json.get("paper"):
                    paper_info = q_json["paper"]
                q_obj = q_json.get("question", {})
                q_num = q_obj.get("question_number", 1)
                q_marks = q_obj.get("total_marks", 0)
                total_paper_marks += q_marks
                parts_data = [
                    {
                        "id": f"{paper_id}-q{q_num}-{p.get('part_label', '')}",
                        "label": p.get("part_label", ""),
                        "full_identifier": f"{q_num}{p.get('part_label', '')}",
                        "text_md": p.get("text_md", ""),
                        "marks_available": p.get("marks", 0),
                        "command_word": p.get("command_word", ""),
                        "answer_type": p.get("answer_type", "numeric"),
                        "topic_tag": q_obj.get("chapter_title", "General"),
                        "rubric": {
                            "target_answer": p.get("target_answer", ""),
                            "marks": p.get("mark_scheme", []),
                            "guidance": "; ".join(m.get("guidance", "") for m in p.get("mark_scheme", [])),
                            "tolerance": p.get("tolerance", "exact"),
                            "raw_row": json.dumps(p.get("mark_scheme", [])),
                        },
                    }
                    for p in q_obj.get("parts", [])
                ]
                questions_data.append(
                    {
                        "id": f"{paper_id}-q{q_num}",
                        "number": q_num,
                        "stem_md": q_obj.get("stem_md", ""),
                        "page_number": q_obj.get("page_number", 1),
                        "page_numbers": q_obj.get("page_numbers", [q_obj.get("page_number", 1)]),
                        "total_marks": q_marks,
                        "parts": parts_data,
                    }
                )
            except Exception:
                continue

        sess = paper_info.get("session") or target_folder.name.split("_")[-1]
        yr = int(paper_info.get("year", 2025))
        sub = paper_info.get("subject_code", "WST01")
        sub_title = paper_info.get("subject_title", "Statistics S1")
        return {
            "paper": {
                "id": paper_id,
                "subject_code": sub,
                "subject_title": sub_title,
                "paper_title": f"{sub_title} ({sess} {yr})",
                "paper_number": paper_info.get("paper_number", 1),
                "session": sess,
                "variant": 1,
                "year": yr,
                "total_marks": total_paper_marks if total_paper_marks > 0 else 75,
                "status": "INGESTED",
                "questions_count": len(questions_data),
                "questionsCount": len(questions_data),
                "validation_notes": None,
                "qp_filename": None,
                "ms_filename": None,
            },
            "questions": questions_data,
        }

    raise HTTPException(status_code=404, detail="Exam paper not found")


async def delete_paper_and_assets(paper_id: str, db: AsyncSession) -> Dict[str, Any]:
    stmt = select(ExamPaper).where(ExamPaper.id == paper_id).options(selectinload(ExamPaper.questions))
    paper = (await db.execute(stmt)).scalar_one_or_none()
    if not paper:
        paper = (await db.execute(select(ExamPaper).where(ExamPaper.id.ilike(f"%{paper_id}%")))).scalars().first()

    if paper:
        try:
            await db.execute(text("DELETE FROM student_submissions WHERE paper_id = :pid"), {"pid": paper.id})
        except Exception as e:
            print(f"[delete_paper] Notice cleaning student_submissions: {e}")

        for q in (paper.questions or []):
            await db.delete(q)
        await db.flush()

        try:
            folder_name = get_paper_folder_name(
                paper.subject_code, paper.session, paper.year, paper.paper_number, paper.variant
            )
            for d in (
                settings.DATA_DIR / "papers" / folder_name,
                settings.BASE_DIR / "frontend" / "public" / "data" / "papers" / folder_name,
            ):
                if d.exists() and d.is_dir():
                    shutil.rmtree(d, ignore_errors=True)
        except Exception as e:
            print(f"[delete_paper] Warning deleting paper directory: {e}")

        await db.delete(paper)
        await db.commit()

    return {"success": True, "message": "Paper and associated data deleted successfully"}
