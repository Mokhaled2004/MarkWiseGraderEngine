"""Base SubjectAdapter interface for subject-specific grading strategies."""

from typing import Any, Dict, List, Optional, Tuple

from src.correction.subjects.assets import SubjectAssets, load_subject_assets


class SubjectAdapter:
    subject_family: str = "generic"

    def load_assets(self, subject_code: str, unit_code: str = "") -> SubjectAssets:
        return load_subject_assets(subject_code, unit_code)

    def requires_vision(self, question_data: Dict[str, Any]) -> bool:
        """Returns True when a question involves diagrams/graphs/sketches that need images."""
        q_info = question_data.get("question", question_data)
        if q_info.get("has_diagram") or q_info.get("requires_vision"):
            return True
        stem = str(q_info.get("stem_md", "")).lower()
        diagram_cues = ("diagram", "sketch", "graph", "histogram", "box plot", "venn", "tree diagram", "circuit", "ray", "structure")
        if any(cue in stem for cue in diagram_cues):
            return True
        for p in q_info.get("parts", []):
            txt = str(p.get("text_md", "")).lower()
            if any(cue in txt for cue in diagram_cues):
                return True
        return False

    def build_indexer_prompt(self, assets: SubjectAssets) -> str:
        raise NotImplementedError

    def build_transcription_prompt(self, question_data: Dict[str, Any], assets: SubjectAssets) -> str:
        raise NotImplementedError

    def build_marking_messages(
        self,
        question_data: Dict[str, Any],
        assets: SubjectAssets,
        locked_transcription: Optional[List[Dict[str, Any]]] = None,
        arithmetic_warnings: Optional[List[str]] = None,
        disputed_readings: Optional[Dict[str, List[str]]] = None,
        images_attached: bool = True,
    ) -> Tuple[str, str]:
        raise NotImplementedError
