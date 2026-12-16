"""
ScienceAdapter: handles Chemistry, Physics, and Biology papers using their
B2/local prompt.txt, rules.json (OWTTE, ORA, sig-figs, units, reject lists),
syllabus.json, and vision-first routing for diagrams & chemical structures.
"""

import json
from typing import Any, Dict, List, Optional, Tuple

from src.correction.subjects.assets import SubjectAssets
from src.correction.subjects.base import SubjectAdapter


class ScienceAdapter(SubjectAdapter):
    def __init__(self, family: str = "science") -> None:
        self.subject_family = family

    def build_indexer_prompt(self, assets: SubjectAssets) -> str:
        return f"""You are an Examination Script Page Indexer for {assets.subject_code} ({self.subject_family.title()}).
Inspect each page image and identify which Question number (1, 2, 3...) is printed or written on it, and whether it contains student handwritten work.
Return STRICT JSON:
{{"pages": [{{"page_number": 1, "detected_question": 1, "has_work": true, "summary": "Question 1 working"}}]}}
Only set detected_question to null on cover/instruction/data-sheet pages or completely blank pages."""

    def build_transcription_prompt(self, question_data: Dict[str, Any], assets: SubjectAssets) -> str:
        q_info = question_data.get("question", question_data)
        q_num = q_info.get("question_number", 1)
        stem = q_info.get("stem_md", "")
        parts = q_info.get("parts", [])
        part_prompts = [{"part_label": p["part_label"], "question_text": p.get("text_md", "")} for p in parts]
        part_labels = [p["part_label"] for p in parts]

        return f"""You are a precise {self.subject_family.title()} Handwriting Transcriber reading Question #{q_num}.
Copy ONLY the student's actual handwritten ink (equations, chemical formulas, units, prose explanations, or diagram labels). Never solve the question yourself.

QUESTION STEM:
{stem}

PARTS ({json.dumps(part_labels)}):
{json.dumps(part_prompts, indent=2)}

OUTPUT STRICT JSON ONLY:
{{
  "question_number": {q_num},
  "parts_transcription": [
    {{
      "part_label": "(a)",
      "final_answer": "exact final answer or 'Not attempted'",
      "working_lines": ["Line 1: ...", "Line 2: ..."]
    }}
  ]
}}"""

    def build_marking_messages(
        self,
        question_data: Dict[str, Any],
        assets: SubjectAssets,
        locked_transcription: Optional[List[Dict[str, Any]]] = None,
        arithmetic_warnings: Optional[List[str]] = None,
        disputed_readings: Optional[Dict[str, List[str]]] = None,
        images_attached: bool = True,
    ) -> Tuple[str, str]:
        q_info = question_data.get("question", question_data)
        q_num = q_info.get("question_number", 1)
        q_total = q_info.get("total_marks", 0)
        chapter = q_info.get("chapter_title", "General")
        stem = q_info.get("stem_md", "")
        parts = q_info.get("parts", [])

        rubric_payload = [
            {
                "part_label": p["part_label"],
                "marks_available": p["marks"],
                "command_word": p.get("command_word", ""),
                "text_md": p["text_md"],
                "target_answer": p.get("target_answer", ""),
                "accepted_forms": p.get("accepted_forms", []),
                "mark_scheme": p.get("mark_scheme", []),
            }
            for p in parts
        ]
        part_labels = [p["part_label"] for p in parts]
        rules_block = json.dumps(assets.rules, indent=2) if assets.rules else "Apply standard OWTTE, ORA, unit, and significant-figure marking rules."
        custom_prompt = f"\nSUBJECT PROMPT ({assets.unit_code}):\n{assets.prompt_text}\n" if assets.prompt_text else ""

        sys_prompt = f"""You are a Senior {self.subject_family.title()} Examiner grading Question #{q_num} ({q_total} marks, {chapter}).
Grade ONLY the candidate attempt inside <student_submission> against <mark_scheme>.
Follow OWTTE (or words to that effect), ORA (or reverse argument), reject/ignore lists, units, significant figures, and ECF rules strictly.

REQUIRED PART LABELS (IN EXACT ORDER): {json.dumps(part_labels)}

<mark_scheme>
{json.dumps(rubric_payload, indent=2)}
</mark_scheme>

<subject_rules>
{rules_block}
</subject_rules>
{custom_prompt}
OUTPUT STRICT JSON matching parts_grading (mark_points_awarded, examiner_feedback, working_summary, student_answer_detected), question_feedback, strengths, and common_pitfalls_observed."""

        user_prompt = (
            f"<question_stem>\n{stem}\n</question_stem>\n\n"
            f"<student_submission>\n{json.dumps(locked_transcription or [], indent=2, ensure_ascii=False)}\n</student_submission>"
        )
        return sys_prompt, user_prompt
