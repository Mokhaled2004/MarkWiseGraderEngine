"""
MathAdapter: preserves 100% of existing S1 / IAL Mathematics grading, prompts,
rules.json, syllabus.json, and arithmetic/rubric auditing.
"""

from typing import Any, Dict, List, Optional, Tuple

from src.correction.prompt_builder import (
    build_indexer_prompt as _default_indexer_prompt,
    build_marking_messages as _default_marking_messages,
    build_transcription_prompt as _default_transcription_prompt,
)
from src.correction.subjects.assets import SubjectAssets
from src.correction.subjects.base import SubjectAdapter


class MathAdapter(SubjectAdapter):
    subject_family = "math"

    def build_indexer_prompt(self, assets: SubjectAssets) -> str:
        return _default_indexer_prompt()

    def build_transcription_prompt(self, question_data: Dict[str, Any], assets: SubjectAssets) -> str:
        return _default_transcription_prompt(question_data)

    def build_marking_messages(
        self,
        question_data: Dict[str, Any],
        assets: SubjectAssets,
        locked_transcription: Optional[List[Dict[str, Any]]] = None,
        arithmetic_warnings: Optional[List[str]] = None,
        disputed_readings: Optional[Dict[str, List[str]]] = None,
        images_attached: bool = True,
    ) -> Tuple[str, str]:
        sys_p, usr_p = _default_marking_messages(
            question_data,
            locked_transcription=locked_transcription,
            arithmetic_warnings=arithmetic_warnings,
            disputed_readings=disputed_readings,
            images_attached=images_attached,
        )
        # Inject subject-specific prompt.txt guidance if loaded from B2/DATA_DIR
        if assets.prompt_text:
            sys_p = f"{sys_p}\n\nSUBJECT-SPECIFIC EXAMINER PROMPT ({assets.unit_code}):\n{assets.prompt_text}"
        return sys_p, usr_p
