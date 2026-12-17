import json
import re
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models import ExamPaper, Question, QuestionPart, MarkSchemeItem
from src.config import settings

# In-memory question cache for sub-millisecond instant matching
_IN_MEMORY_QUESTIONS_CACHE: Dict[str, List[Dict[str, Any]]] = {}

def load_file_papers_for_subject(subject_code: str, force_reload: bool = False) -> List[Dict[str, Any]]:
    """
    Loads candidate papers and questions from wiki/questions, data/papers, and frontend public data.
    Caches results in memory for sub-millisecond retrieval speed.
    """
    sub = subject_code.upper().strip()
    if not force_reload and sub in _IN_MEMORY_QUESTIONS_CACHE:
        return _IN_MEMORY_QUESTIONS_CACHE[sub]

    questions: List[Dict[str, Any]] = []

    search_dirs = [
        Path("wiki/questions"),
        settings.WIKI_DIR / "questions",
        Path("data/papers"),
        settings.DATA_DIR / "papers",
        Path("frontend/public/data/papers"),
        Path("../frontend/public/data/papers")
    ]

    seen_keys = set()

    for s_dir in search_dirs:
        if not s_dir.exists():
            continue

        # 1. Look for subfolders like WST01_May2025 containing q1.json .. q7.json
        for subfolder in s_dir.glob(f"*{sub}*"):
            if subfolder.is_dir():
                for q_file in subfolder.glob("q*.json"):
                    try:
                        with open(q_file, "r", encoding="utf-8") as f:
                            data = json.load(f)
                            p_info = data.get("paper", {})
                            q_info = data.get("question", {})
                            q_num = q_info.get("question_number", 1)
                            session = p_info.get("session", subfolder.name)
                            year = p_info.get("year", 2025)
                            key = f"{sub}_{session}_{year}_q{q_num}"
                            if key not in seen_keys:
                                seen_keys.add(key)
                                questions.append({
                                    "source": "json_split",
                                    "subject_code": sub,
                                    "paper_title": p_info.get("subject_title", f"Statistics {sub}"),
                                    "session": session,
                                    "year": year,
                                    "paper_number": p_info.get("paper_number", 1),
                                    "question_number": q_num,
                                    "total_marks": q_info.get("total_marks", 0),
                                    "chapter_title": q_info.get("chapter_title", "General"),
                                    "stem_md": q_info.get("stem_md", ""),
                                    "parts": q_info.get("parts", []),
                                    "raw_data": data
                                })
                    except Exception as e:
                        print(f"[Matcher] Error reading {q_file}: {e}")

        # 2. Look for full paper json files like WST01_2025_june_p1v1.json
        for p_file in s_dir.glob(f"*{sub}*.json"):
            if p_file.is_file():
                try:
                    with open(p_file, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        p_sub = data.get("subject_code", "")
                        if p_sub.upper() == sub:
                            session = data.get("session", "May/June")
                            year = data.get("year", 2025)
                            for q in data.get("questions", []):
                                q_num = q.get("number", 1)
                                key = f"{sub}_{session}_{year}_q{q_num}"
                                if key not in seen_keys:
                                    seen_keys.add(key)
                                    questions.append({
                                        "source": "json_full",
                                        "subject_code": sub,
                                        "paper_title": data.get("subject_title", f"Statistics {sub}"),
                                        "session": session,
                                        "year": year,
                                        "paper_number": data.get("paper_number", 1),
                                        "question_number": q_num,
                                        "total_marks": q.get("total_marks", 0),
                                        "chapter_title": q.get("parts", [{}])[0].get("topic_tag", "General") if q.get("parts") else "General",
                                        "stem_md": q.get("stem_md", ""),
                                        "parts": [
                                            {
                                                "part_label": p.get("label", ""),
                                                "marks": p.get("marks_available", 1),
                                                "text_md": p.get("text_md", ""),
                                                "target_answer": p.get("target_answer", ""),
                                                "accepted_forms": p.get("accepted_forms", []),
                                                "mark_scheme": p.get("mark_scheme", [])
                                            }
                                            for p in q.get("parts", [])
                                        ],
                                        "raw_data": q
                                    })
                except Exception as e:
                    print(f"[Matcher] Error reading full paper {p_file}: {e}")

    _IN_MEMORY_QUESTIONS_CACHE[sub] = questions
    return questions


async def load_db_questions_for_subject(subject_code: str, db: AsyncSession) -> List[Dict[str, Any]]:
    """
    Loads candidate questions for the subject directly from Neon DB.
    """
    db_questions: List[Dict[str, Any]] = []
    sub = subject_code.upper().strip()

    try:
        stmt = (
            select(Question)
            .join(ExamPaper, Question.paper_id == ExamPaper.id)
            .where(or_(ExamPaper.subject_code.ilike(sub), ExamPaper.unit_code.ilike(sub)))
            .options(
                selectinload(Question.paper),
                selectinload(Question.parts).selectinload(QuestionPart.mark_scheme_item)
            )
        )
        result = await db.execute(stmt)
        questions = result.scalars().all()

        for q in questions:
            paper = q.paper
            db_questions.append({
                "source": "db",
                "id": q.id,
                "subject_code": paper.subject_code,
                "paper_title": paper.subject_title or f"Statistics {sub}",
                "session": paper.session,
                "year": paper.year,
                "paper_number": paper.paper_number,
                "question_number": q.number,
                "total_marks": q.total_marks,
                "chapter_title": "General",
                "stem_md": q.stem_md or "",
                "parts": [
                    {
                        "part_label": p.label,
                        "marks": p.marks_available,
                        "text_md": p.text_md,
                        "target_answer": p.mark_scheme_item.target_answer if p.mark_scheme_item else "",
                        "accepted_forms": p.mark_scheme_item.accepted_forms if p.mark_scheme_item else [],
                        "mark_scheme": p.mark_scheme_item.mark_points if p.mark_scheme_item else []
                    }
                    for p in q.parts
                ]
            })
    except Exception as e:
        print(f"[Matcher DB Warning] Could not load questions from DB: {e}")

    return db_questions


def extract_keywords_and_numbers(text: str) -> Tuple[set, set]:
    """
    Extracts distinct alphanumeric tokens and numeric constants from markdown text.
    """
    clean = re.sub(r'[^\w\s\.\,\-\+\=]', ' ', text.lower())
    words = set(re.findall(r'\b[a-z]{3,}\b', clean))
    
    # Extract numerical tokens (integers, decimals, fractions)
    numbers = set(re.findall(r'\b\d+(?:\.\d+)?\b', clean))
    return words, numbers


def match_question_candidate(
    extracted_fingerprint: Dict[str, Any],
    candidate_questions: List[Dict[str, Any]]
) -> Tuple[Optional[Dict[str, Any]], float, Dict[str, Any]]:
    """
    Calculates probability match between extracted metadata and candidate past paper questions.
    Returns: (best_candidate, confidence_score_0_to_1, match_diagnostics)
    """
    if not candidate_questions:
        return None, 0.0, {"reason": "No candidate questions available in bank for subject"}

    q_num_hint = extracted_fingerprint.get("question_number_hint")
    session_hint = (extracted_fingerprint.get("paper_session_hint") or "").lower()
    distinctive_phrases = extracted_fingerprint.get("distinctive_phrases") or []
    numeric_data = set(extracted_fingerprint.get("numeric_data") or [])
    stem_summary = (extracted_fingerprint.get("stem_summary") or "").lower()

    # Pre-tokenize extracted phrases into words
    phrase_words = set()
    for phrase in distinctive_phrases:
        w_set, n_set = extract_keywords_and_numbers(phrase)
        phrase_words.update(w_set)
        numeric_data.update(n_set)

    summary_words, summary_nums = extract_keywords_and_numbers(stem_summary)
    phrase_words.update(summary_words)
    numeric_data.update(summary_nums)

    best_cand = None
    best_score = 0.0
    best_diagnostics = {}

    for cand in candidate_questions:
        full_cand_text = f"{cand['stem_md']} " + " ".join(p['text_md'] for p in cand['parts'])
        cand_words, cand_nums = extract_keywords_and_numbers(full_cand_text)

        # 1. Number match score (Weight: 0.25)
        num_score = 0.0
        if q_num_hint is not None:
            if cand["question_number"] == q_num_hint:
                num_score = 0.25
            else:
                num_score = -0.10  # Mild penalty if hint explicitly contradicts
        else:
            num_score = 0.05  # Neutral slight prior

        # 2. Numerical values overlap (Weight: 0.40)
        # e.g. Table probabilities 0.3, 0.2, 0.35, 1.1275, 494.5, 27.5
        numeric_score = 0.0
        if numeric_data:
            common_nums = numeric_data.intersection(cand_nums)
            ratio = len(common_nums) / len(numeric_data)
            numeric_score = 0.40 * ratio

        # 3. Text & phrase vocabulary overlap (Weight: 0.30)
        phrase_score = 0.0
        if phrase_words:
            common_words = phrase_words.intersection(cand_words)
            ratio = len(common_words) / len(phrase_words)
            phrase_score = 0.30 * ratio

        # 4. Session / Paper hint match (Weight: 0.05)
        session_score = 0.0
        cand_sess_str = f"{cand['session']} {cand['year']}".lower()
        if session_hint and any(tok in cand_sess_str for tok in session_hint.split()):
            session_score = 0.05

        total_confidence = max(0.0, min(1.0, num_score + numeric_score + phrase_score + session_score))

        if total_confidence > best_score:
            best_score = total_confidence
            best_cand = cand
            best_diagnostics = {
                "matched_question_number": cand["question_number"],
                "paper_title": cand["paper_title"],
                "session": f"{cand['session']} {cand['year']}",
                "num_score": round(num_score, 2),
                "numeric_score": round(numeric_score, 2),
                "phrase_score": round(phrase_score, 2),
                "session_score": round(session_score, 2),
                "total_confidence": round(total_confidence, 3),
            }

    return best_cand, best_score, best_diagnostics
