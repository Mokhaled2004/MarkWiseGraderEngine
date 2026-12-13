"""Report-level validation: mark sum invariants, feedback contradiction scrubber, and boundary-table grading."""
from typing import Any, Dict, List, Optional

from src.correction.auditor.math_checks import strip_latex_simple


def scrub_contradictory_feedback(
    eval_result: Dict[str, Any],
    parts_grading: List[Dict[str, Any]],
) -> None:
    """Ensures strengths/pitfalls never contradict the final audited part marks and strips raw LaTeX."""
    lost_labels = {
        str(p.get("part_label", "")).strip().lower()
        for p in parts_grading
        if not p.get("is_correct") and p.get("part_label")
    }
    full_labels = {
        str(p.get("part_label", "")).strip().lower()
        for p in parts_grading
        if p.get("is_correct") and p.get("part_label")
    }
    if isinstance(eval_result.get("strengths"), list):
        eval_result["strengths"] = [
            strip_latex_simple(s)
            for s in eval_result["strengths"]
            if not (lost_labels and any(lbl in str(s).lower() for lbl in lost_labels))
        ]
    if isinstance(eval_result.get("common_pitfalls_observed"), list):
        eval_result["common_pitfalls_observed"] = [
            strip_latex_simple(p_txt)
            for p_txt in eval_result["common_pitfalls_observed"]
            if not (full_labels and any(lbl in str(p_txt).lower() for lbl in full_labels))
        ]


def compute_grade_from_boundaries(
    awarded: float,
    total_available: float,
    boundaries: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Computes exact letter grade using official raw-mark boundaries (e.g. {"A": 52, "B": 45, "C": 38, "D": 31, "E": 25})
    when available; falls back cleanly to percentage thresholds otherwise.
    """
    if isinstance(boundaries, dict) and boundaries:
        order = ("A*", "A", "B", "C", "D", "E")
        valid = []
        for g in order:
            if g in boundaries and boundaries[g] is not None:
                try:
                    valid.append((g, float(boundaries[g])))
                except (TypeError, ValueError):
                    continue
        if valid:
            for g, thresh in valid:
                if awarded >= thresh:
                    return g
            return "U"

    pct = (awarded / max(1.0, float(total_available or 75))) * 100.0
    if pct >= 90:
        return "A*"
    if pct >= 80:
        return "A"
    if pct >= 70:
        return "B"
    if pct >= 60:
        return "C"
    if pct >= 50:
        return "D"
    if pct >= 40:
        return "E"
    return "U"


def calculate_grade(
    awarded: float,
    total_available: float,
    boundaries: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Calculates grade dict compatible with submission_grader & reports."""
    avail = max(1.0, float(total_available or 75))
    pct_val = round((float(awarded) / avail) * 100.0, 1)
    grade = compute_grade_from_boundaries(awarded, avail, boundaries)
    meta = {
        "A*": ("Outstanding", "emerald"),
        "A": ("Distinction", "emerald"),
        "B": ("Merit", "blue"),
        "C": ("Solid Pass", "blue"),
        "D": ("Developing", "amber"),
        "E": ("Threshold Pass", "amber"),
        "U": ("Needs Support", "rose"),
    }
    title, color = meta.get(grade, ("Needs Support", "rose"))
    return {
        "grade": grade,
        "title": title,
        "grade_title": title,
        "badge_color": color,
        "percentage": f"{pct_val}%",
    }


def validate_paper_totals(graded_questions: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Recomputes and enforces part -> question -> paper mark sum invariants before report export."""
    total_awarded = 0
    total_available = 0
    for q in graded_questions:
        parts = q.get("parts") or []
        if parts:
            q_sum = sum(int(p.get("marks_awarded") or 0) for p in parts)
            q_max = int(q.get("total_marks") or sum(int(p.get("marks_available") or 0) for p in parts))
            q["marks_awarded"] = min(q_sum, q_max)
            q["total_marks"] = q_max
        total_awarded += int(q.get("marks_awarded") or 0)
        total_available += int(q.get("total_marks") or 0)
    return {
        "total_marks_awarded": total_awarded,
        "total_marks_available": total_available,
    }
