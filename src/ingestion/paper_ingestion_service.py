import json
import shutil
from typing import Any, Dict
from fastapi import HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import settings
from src.db.models import ExamPaper, MarkSchemeItem, Question, QuestionPart, SyllabusChapter
from src.ingestion.marker_engine import MarkerEngine
from src.ingestion.ms_parser import CambridgeMSParser
from src.ingestion.paper_catalog_service import get_paper_folder_name
from src.ingestion.qp_parser import CambridgeQPParser
from src.ingestion.validator import IngestionValidator
from src.ingestion.wiki_writer import WikiWriter

engine = MarkerEngine()


async def _upsert_syllabus_chapter(
    db: AsyncSession,
    subject_code: str,
    chapter_number: str | None,
    chapter_title: str | None,
) -> None:
    """Ensure an ingested question's chapter is synced into syllabus_chapters."""
    if not chapter_number or not chapter_title:
        return
    stmt = (
        pg_insert(SyllabusChapter)
        .values(
            subject_code=(subject_code or "WST01").strip().upper()[:10],
            chapter_number=chapter_number.strip()[:50],
            chapter_title=chapter_title.strip()[:200],
            order_index=0,
        )
        .on_conflict_do_update(
            index_elements=["subject_code", "chapter_number"],
            set_={"chapter_title": chapter_title.strip()[:200]},
        )
    )
    await db.execute(stmt)


async def ingest_paper_pair_pipeline(
    *,
    qp_file: UploadFile,
    ms_file: UploadFile,
    subject_code: str,
    subject_title: str,
    paper_number: int,
    session: str,
    variant: int,
    year: int,
    total_marks: int,
    db: AsyncSession,
) -> Dict[str, Any]:
    """Ingests official QP/MS PDFs, parses questions/rubrics, writes wiki, and persists to DB."""
    slug = WikiWriter.generate_slug(subject_code, year, session, paper_number, variant)
    qp_filename = f"{slug}_qp.pdf"
    ms_filename = f"{slug}_ms.pdf"

    qp_dest = settings.RAW_PDFS_DIR / qp_filename
    ms_dest = settings.RAW_PDFS_DIR / ms_filename
    with open(qp_dest, "wb") as f:
        shutil.copyfileobj(qp_file.file, f)
    with open(ms_dest, "wb") as f:
        shutil.copyfileobj(ms_file.file, f)

    qp_md = engine.convert_pdf_to_markdown(qp_dest)
    ms_md = engine.convert_pdf_to_markdown(ms_dest)

    parsed_questions = CambridgeQPParser.parse_questions(qp_md)
    parsed_ms_rows = CambridgeMSParser.parse_mark_scheme(ms_md)

    detected_meta = CambridgeQPParser.extract_paper_metadata(qp_md)
    if detected_meta.get("total_marks") and total_marks == 100 and detected_meta["total_marks"] != 100:
        total_marks = detected_meta["total_marks"]

    val_report = IngestionValidator.validate(total_marks, parsed_questions, parsed_ms_rows)
    wiki_info = WikiWriter.write_wiki_package(
        subject_code=subject_code,
        subject_title=subject_title,
        year=year,
        session=session,
        paper_num=paper_number,
        variant=variant,
        total_marks=total_marks,
        questions=parsed_questions,
        ms_rows=parsed_ms_rows,
    )

    stmt = select(ExamPaper).where(
        ExamPaper.subject_code == subject_code,
        ExamPaper.year == year,
        ExamPaper.session == session,
        ExamPaper.paper_number == paper_number,
        ExamPaper.variant == variant,
    )
    existing_paper = (await db.execute(stmt)).scalar_one_or_none()
    if existing_paper:
        await db.delete(existing_paper)
        await db.flush()

    paper = ExamPaper(
        subject_code=subject_code,
        subject_title=subject_title,
        paper_number=paper_number,
        session=session,
        variant=variant,
        year=year,
        total_marks=total_marks,
        status=val_report["status"],
        validation_notes="; ".join(val_report["discrepancies"]) if val_report["discrepancies"] else "Validated",
        qp_filename=qp_filename,
        ms_filename=ms_filename,
    )
    db.add(paper)
    await db.flush()

    ms_lookup = {r["question_identifier"]: r for r in parsed_ms_rows}
    for q_data in parsed_questions:
        q_obj = Question(
            paper_id=paper.id,
            number=q_data["number"],
            stem_md=q_data["stem_md"],
            page_number=q_data["page_number"],
            total_marks=q_data["total_marks"],
        )
        db.add(q_obj)
        await db.flush()
        await _upsert_syllabus_chapter(
            db, subject_code, q_data.get("chapter_number"), q_data.get("chapter_title")
        )

        for p_data in q_data["parts"]:
            p_obj = QuestionPart(
                question_id=q_obj.id,
                label=p_data["label"],
                full_identifier=p_data["full_identifier"],
                text_md=p_data["text_md"],
                marks_available=p_data["marks_available"],
                command_word=p_data["command_word"],
                order_index=p_data["order_index"],
            )
            db.add(p_obj)
            await db.flush()

            matching_ms = ms_lookup.get(p_data["full_identifier"])
            if matching_ms:
                db.add(
                    MarkSchemeItem(
                        part_id=p_obj.id,
                        target_answer=matching_ms["target_answer"],
                        mark_points=matching_ms["mark_points"],
                        guidance_notes=matching_ms["guidance_notes"],
                        tolerance_rule=matching_ms["tolerance_rule"],
                        raw_ms_text=matching_ms["raw_row"],
                    )
                )

    await db.commit()
    return {"success": True, "paper_id": paper.id, "slug": slug, "validation": val_report, "wiki": wiki_info}


async def ingest_question_json_pipeline(payload: dict, db: AsyncSession) -> Dict[str, Any]:
    """Ingests a structured Question JSON directly into Neon DB and writes canonical disk JSON."""
    if "question" not in payload:
        raise HTTPException(status_code=400, detail="Missing 'question' object in payload")

    q_data = payload["question"]
    paper_meta = payload.get("paper", {})

    subject_code = paper_meta.get("subject_code", "WST01")
    year = int(paper_meta.get("year", 2025))
    session = str(paper_meta.get("session", "May"))
    paper_number = int(paper_meta.get("paper_number", 1))
    variant = int(paper_meta.get("variant", 1))

    paper = None
    paper_id = paper_meta.get("id") or payload.get("paper_id")
    if paper_id:
        paper = await db.get(ExamPaper, paper_id)

    if not paper:
        stmt = select(ExamPaper).where(
            ExamPaper.subject_code == subject_code,
            ExamPaper.year == year,
            ExamPaper.paper_number == paper_number,
            ExamPaper.variant == variant,
        )
        paper = (await db.execute(stmt)).scalars().first()

    if not paper:
        paper = ExamPaper(
            board=paper_meta.get("board", "Pearson Edexcel"),
            qualification=paper_meta.get("qualification", "IAL"),
            subject_code=subject_code,
            subject_title=paper_meta.get("subject_title", "Statistics S1"),
            paper_number=paper_number,
            session=session,
            variant=variant,
            year=year,
            total_marks=paper_meta.get("total_marks", q_data.get("total_marks", 0)),
            duration_minutes=paper_meta.get("duration_minutes", 0),
            status="DRAFT",
        )
        db.add(paper)
        await db.flush()

    q_num = q_data.get("question_number", 1)
    existing_q = (
        await db.execute(select(Question).where(Question.paper_id == paper.id, Question.number == q_num))
    ).scalars().first()
    if existing_q:
        await db.delete(existing_q)
        await db.flush()

    page_nums = q_data.get("page_numbers") or [q_data.get("page_number", 1)]
    first_page = page_nums[0] if page_nums else q_data.get("page_number", 1)

    q_obj = Question(
        paper_id=paper.id,
        number=q_num,
        stem_md=q_data.get("stem_md", ""),
        page_number=first_page,
        page_numbers=page_nums,
        total_marks=q_data.get("total_marks", sum(p.get("marks", 0) for p in q_data.get("parts", []))),
    )
    db.add(q_obj)
    await db.flush()
    await _upsert_syllabus_chapter(
        db,
        paper.unit_code or paper.subject_code,
        q_data.get("chapter_number"),
        q_data.get("chapter_title"),
    )

    parts_created = 0
    for p_data in q_data.get("parts", []):
        lbl = str(p_data.get("part_label", "") or "")[:45]
        part = QuestionPart(
            question_id=q_obj.id,
            label=lbl,
            full_identifier=str(f"{q_num}{lbl}")[:95],
            text_md=p_data.get("text_md", ""),
            marks_available=p_data.get("marks", 1),
            command_word=str(p_data.get("command_word") or "")[:250],
            answer_type=str(p_data.get("answer_type") or "numeric")[:95],
            topic_tag=str(q_data.get("chapter_title") or "General")[:250],
            order_index=p_data.get("order_index", parts_created + 1),
        )
        db.add(part)
        await db.flush()

        db.add(
            MarkSchemeItem(
                part_id=part.id,
                target_answer=str(p_data.get("target_answer") or ""),
                accepted_forms=p_data.get("accepted_forms", []),
                mark_points=p_data.get("mark_scheme", []),
                guidance_notes="; ".join(str(m.get("guidance", "")) for m in p_data.get("mark_scheme", [])),
                tolerance_rule=str(p_data.get("tolerance") or "exact")[:95],
                raw_ms_text=json.dumps(p_data.get("mark_scheme", [])),
            )
        )
        parts_created += 1

    await db.commit()

    folder_name = get_paper_folder_name(
        subject_code=paper.subject_code if paper else subject_code,
        session=paper.session if paper else session,
        year=paper.year if paper else year,
        paper_number=paper.paper_number if paper else paper_number,
        variant=paper.variant if paper else variant,
    )
    save_dir = settings.DATA_DIR / "papers" / folder_name
    save_dir.mkdir(parents=True, exist_ok=True)
    file_path = save_dir / f"q{q_num}.json"
    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)

    try:
        public_dir = settings.BASE_DIR / "frontend" / "public" / "data" / "papers" / folder_name
        public_dir.mkdir(parents=True, exist_ok=True)
        with open(public_dir / f"q{q_num}.json", "w", encoding="utf-8") as f_pub:
            json.dump(payload, f_pub, indent=2, ensure_ascii=False)
    except Exception:
        pass

    return {
        "success": True,
        "message": f"Question {q_num} successfully ingested and saved to {folder_name}/q{q_num}.json & database.",
        "question_id": q_obj.id,
        "paper_id": paper.id,
        "question_number": q_num,
        "parts_count": parts_created,
        "total_marks": q_obj.total_marks,
        "folder_name": folder_name,
        "file_path": str(file_path),
    }
