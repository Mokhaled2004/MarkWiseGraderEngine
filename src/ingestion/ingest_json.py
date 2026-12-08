import asyncio
import json
import uuid
from pathlib import Path
from sqlalchemy import select
from src.db.connection import async_session_factory
from src.db.models import ExamPaper, Question, QuestionPart, MarkSchemeItem

async def ingest_file(json_path: str):
    p = Path(json_path)
    if not p.exists():
        print(f"Error: {json_path} does not exist")
        return False

    with open(p, "r", encoding="utf-8") as f:
        data = json.load(f)

    paper_meta = data["paper"]
    q_data = data["question"]

    async with async_session_factory() as db:
        res = await db.execute(
            select(ExamPaper).where(
                ExamPaper.subject_code == paper_meta["subject_code"],
                ExamPaper.year == paper_meta["year"],
            )
        )
        paper = res.scalars().first()
        if not paper:
            print("Paper not found in DB! Creating paper...")
            paper = ExamPaper(
                id=str(uuid.uuid4()),
                board=paper_meta.get("board", "Pearson Edexcel"),
                qualification=paper_meta.get("qualification", "IAL"),
                subject_code=paper_meta.get("subject_code", "WST01"),
                subject_title=paper_meta.get("subject_title", "Statistics S1"),
                paper_number=paper_meta.get("paper_number", 1),
                session=paper_meta.get("session", "May 2025"),
                variant=1,
                year=paper_meta.get("year", 2025),
                total_marks=75,
                duration_minutes=90,
                status="DRAFT"
            )
            db.add(paper)
            await db.commit()
            await db.refresh(paper)

        # Check existing question
        q_res = await db.execute(
            select(Question).where(
                Question.paper_id == paper.id,
                Question.number == q_data["question_number"],
            )
        )
        existing_q = q_res.scalars().first()
        if existing_q:
            await db.delete(existing_q)
            await db.commit()

        page_nums = q_data.get("page_numbers") or [q_data.get("page_number", 1)]
        first_page = page_nums[0] if page_nums else q_data.get("page_number", 1)

        q = Question(
            id=str(uuid.uuid4()),
            paper_id=paper.id,
            number=q_data["question_number"],
            stem_md=q_data["stem_md"],
            page_number=first_page,
            page_numbers=page_nums,
            total_marks=q_data["total_marks"]
        )
        db.add(q)

        for p_data in q_data["parts"]:
            label = p_data["part_label"]
            part = QuestionPart(
                id=str(uuid.uuid4()),
                question_id=q.id,
                label=label,
                full_identifier=f"{q.number}{label}",
                text_md=p_data["text_md"],
                marks_available=p_data["marks"],
                command_word=p_data.get("command_word", ""),
                answer_type=p_data.get("answer_type", "numeric"),
                topic_tag=q_data.get("chapter_title", "General"),
                order_index=p_data["order_index"]
            )
            db.add(part)

            ms_item = MarkSchemeItem(
                id=str(uuid.uuid4()),
                part_id=part.id,
                target_answer=p_data.get("target_answer", ""),
                accepted_forms=p_data.get("accepted_forms", []),
                mark_points=p_data.get("mark_scheme", []),
                guidance_notes="; ".join(m.get("guidance", "") for m in p_data.get("mark_scheme", [])),
                tolerance_rule=p_data.get("tolerance", "exact"),
                raw_ms_text=json.dumps(p_data.get("mark_scheme", []))
            )
            db.add(ms_item)

        await db.commit()
        print(f"SUCCESS: Ingested Question {q.number} ({len(q_data['parts'])} parts, {q.total_marks} marks) into Neon DB!")
        return True

if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else "../data/papers/WST01_May2025/q1.json"
    asyncio.run(ingest_file(path))
