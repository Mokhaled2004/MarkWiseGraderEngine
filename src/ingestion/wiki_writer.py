import json
from datetime import datetime
from pathlib import Path
from typing import Any
from src.config import settings
from src.ingestion.qp_parser import ExtractedQuestion
from src.ingestion.ms_parser import ParsedMarkSchemeRow

class WikiWriter:
    """Writes extracted past papers and mark schemes into clean, human-auditable Markdown Wiki files."""

    @classmethod
    def generate_slug(cls, subject_code: str, year: int, session: str, paper_num: int, variant: int) -> str:
        session_clean = session.lower().replace("/", "").replace(" ", "")
        return f"{subject_code}_{year}_{session_clean}_p{paper_num}v{variant}"

    @classmethod
    def write_wiki_package(
        cls,
        subject_code: str,
        subject_title: str,
        year: int,
        session: str,
        paper_num: int,
        variant: int,
        total_marks: int,
        questions: list[ExtractedQuestion],
        ms_rows: list[ParsedMarkSchemeRow]
    ) -> dict[str, str]:
        slug = cls.generate_slug(subject_code, year, session, paper_num, variant)
        
        # 1. Write Mark Scheme Markdown Table
        ms_content = cls._generate_mark_scheme_md(
            slug, subject_code, subject_title, year, session, paper_num, variant, total_marks, ms_rows
        )
        ms_file = settings.WIKI_DIR / "mark_schemes" / f"{slug}.md"
        ms_file.write_text(ms_content, encoding="utf-8")

        # 2. Write Questions Markdown File
        q_content = cls._generate_questions_md(
            slug, subject_code, subject_title, year, session, paper_num, variant, questions
        )
        q_file = settings.WIKI_DIR / "questions" / f"{slug}_questions.md"
        q_file.write_text(q_content, encoding="utf-8")

        # 3. Export structured JSON for full fidelity & programmatic access
        json_payload = {
            "slug": slug,
            "subject_code": subject_code,
            "subject_title": subject_title,
            "year": year,
            "session": session,
            "paper_number": paper_num,
            "variant": variant,
            "total_marks": total_marks,
            "generated_at": datetime.utcnow().isoformat(),
            "questions": questions,
            "mark_scheme": [dict(r) for r in ms_rows]
        }
        json_file = settings.DATA_DIR / "papers" / f"{slug}.json"
        json_file.parent.mkdir(parents=True, exist_ok=True)
        json_file.write_text(json.dumps(json_payload, indent=2, ensure_ascii=False), encoding="utf-8")

        # Also save copy in wiki/questions/
        wiki_json_file = settings.WIKI_DIR / "questions" / f"{slug}.json"
        wiki_json_file.write_text(json.dumps(json_payload, indent=2, ensure_ascii=False), encoding="utf-8")

        # 4. Update Master Index & Log
        cls._append_log(slug, subject_code, year, session, paper_num, variant, len(questions), len(ms_rows))
        cls._update_master_index()

        return {
            "slug": slug,
            "ms_path": str(ms_file),
            "questions_path": str(q_file)
        }

    @classmethod
    def _generate_mark_scheme_md(
        cls, slug: str, subject: str, title: str, year: int, session: str, paper: int, variant: int, total_marks: int, rows: list[ParsedMarkSchemeRow]
    ) -> str:
        lines = [
            "---",
            f"slug: {slug}",
            f"subject_code: \"{subject}\"",
            f"subject_title: \"{title}\"",
            f"year: {year}",
            f"session: \"{session}\"",
            f"paper_number: {paper}",
            f"variant: {variant}",
            f"total_marks: {total_marks}",
            f"generated_at: \"{datetime.utcnow().isoformat()}\"",
            "---",
            "",
            f"# Cambridge IGCSE {title} ({subject})",
            f"### Official Mark Scheme — {session.upper()} {year} Paper {paper}{variant}",
            f"**Total Marks:** {total_marks}",
            "",
            "## Structured Mark Scheme Rubrics",
            "",
            "| Question | Answer | Marks | Type | Guidance & Partial Marks |",
            "|:---|:---|:---:|:---:|:---|"
        ]

        for r in rows:
            m_type = ", ".join(p["code"] for p in r["mark_points"]) if r["mark_points"] else "B"
            guidance = r["guidance_notes"].replace("\n", "<br>")
            lines.append(f"| **{r['question_identifier']}** | {r['target_answer']} | {r['marks']} | {m_type} | {guidance} |")

        return "\n".join(lines)

    @classmethod
    def _generate_questions_md(
        cls, slug: str, subject: str, title: str, year: int, session: str, paper: int, variant: int, questions: list[ExtractedQuestion]
    ) -> str:
        lines = [
            "---",
            f"slug: {slug}",
            f"subject_code: \"{subject}\"",
            f"year: {year}",
            f"session: \"{session}\"",
            f"paper_number: {paper}",
            f"variant: {variant}",
            "---",
            "",
            f"# Cambridge IGCSE {title} ({subject}) — Questions Bank",
            f"### Exam Paper — {session.upper()} {year} Paper {paper}{variant}",
            ""
        ]

        for q in questions:
            lines.append(f"## Question {q['number']} ({q['total_marks']} Marks)")
            if q["stem_md"]:
                lines.append(f"{q['stem_md']}\n")

            for p in q["parts"]:
                topic_info = f" — *{p['topic_tag']}*" if p.get("topic_tag") else ""
                lines.append(f"### ({p['label']}) [{p['marks_available']} mark{'s' if p['marks_available'] > 1 else ''}]{topic_info}")
                lines.append(f"{p['text_md']}\n")

        return "\n".join(lines)

    @classmethod
    def _append_log(cls, slug: str, subject: str, year: int, session: str, paper: int, variant: int, q_count: int, ms_count: int):
        log_file = settings.WIKI_DIR / "log.md"
        entry = f"- `{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}` | Ingested **{slug}** ({subject} {year} {session} P{paper}V{variant}) — {q_count} Questions, {ms_count} Mark Scheme Rows\n"
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(entry)

    @classmethod
    def _update_master_index(cls):
        index_file = settings.WIKI_DIR / "index.md"
        ms_dir = settings.WIKI_DIR / "mark_schemes"
        files = sorted(list(ms_dir.glob("*.md")))

        lines = [
            "# AutoIGCSE Wiki — Ingested Papers Catalog",
            "",
            "This catalog lists all verified Cambridge IGCSE Question Papers and Mark Schemes.",
            "",
            "| Paper Slug | Mark Scheme | Questions | Status |",
            "|:---|:---:|:---:|:---:|"
        ]

        for f in files:
            slug = f.stem
            q_file = settings.WIKI_DIR / "questions" / f"{slug}_questions.md"
            q_exists = "✓ Ready" if q_file.exists() else "Missing"
            lines.append(f"| `{slug}` | [Mark Scheme](mark_schemes/{slug}.md) | [Questions](questions/{slug}_questions.md) | {q_exists} |")

        index_file.write_text("\n".join(lines), encoding="utf-8")
