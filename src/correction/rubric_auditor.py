"""Thin orchestrator for deterministic Pearson Edexcel rubric auditing (delegates to auditor/*)."""
from typing import Any, Dict, List, Optional

from src.config import settings
from src.correction.auditor.mark_gates import (
    enforce_confusable_arithmetic_gate,
    enforce_dependency_gates,
    enforce_evidence_quotes,
    enforce_integer_guard,
    enforce_rounding_and_awrt,
    enforce_show_that_and_exact_target,
)
from src.correction.auditor.math_checks import (
    BLANK_PHRASE_RE as _BLANK_PHRASE_RE,
    BLANK_TOKENS as _BLANK_TOKENS,
    VISUAL_KEYWORDS as _VISUAL_KEYWORDS,
    check_transcription_arithmetic,
    extract_numeric_rhs as _extract_numeric_rhs,
    mark_weight as _mark_weight,
    matches_awrt as _matches_awrt,
    matches_exact_target as _matches_exact_target,
    strip_latex_simple as _strip_latex_simple,
)
from src.correction.auditor.validator import (
    calculate_grade,
    compute_grade_from_boundaries,
    scrub_contradictory_feedback,
    validate_paper_totals,
)


def audit_and_enforce_rubric(
    eval_result: Dict[str, Any],
    question_data: Dict[str, Any],
    locked_transcription: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Server-side deterministic validation:
    1. Aligns mark_points_awarded 1-to-1 with official mark_scheme codes in exact order.
    2. Zeroes out unattempted/blank parts (with full visual-part exemption).
    3. Verifies cited `evidence_quote` against the locked transcript (when present).
    4. Enforces integer, Show-that, exact-target (LaTeX-safe), M-rounding protection, awrt, and dM1/M->A/cso rules.
    5. Sums mark weights, strips stray LaTeX, and scrubs contradictory feedback/strengths/pitfalls.
    """
    parts_grading = eval_result.get("parts_grading", [])
    q_info = question_data.get("question", question_data)
    official_parts = {p.get("part_label"): p for p in q_info.get("parts", [])}
    locked_by_label = {
        str(t.get("part_label", "")): t
        for t in (locked_transcription or [])
        if isinstance(t, dict)
    }
    original_llm_total = eval_result.get("student_marks_awarded")
    require_quote = bool(getattr(settings, "REQUIRE_EVIDENCE_QUOTE", True))

    total_q_awarded = 0
    any_part_overridden = False

    for part_eval in parts_grading:
        label = part_eval.get("part_label", "")
        official_p = official_parts.get(label, {})
        marks_avail = official_p.get("marks", part_eval.get("marks_available", 1))
        part_eval["marks_available"] = marks_avail

        ans_detected = str(part_eval.get("student_answer_detected", "")).strip().lower()
        working_sum = str(part_eval.get("working_summary", "")).strip().lower()
        mark_points = part_eval.get("mark_points_awarded") or []
        ms_items_official = official_p.get("mark_scheme") or []

        # 1-to-1 alignment with official mark_scheme so codes are never dropped or renamed
        if ms_items_official:
            aligned_points: List[Dict[str, Any]] = []
            for idx_off, off_m in enumerate(ms_items_official):
                off_code = str(
                    off_m.get("code") or off_m.get("mark_type") or off_m.get("mark_code") or "M1"
                ).strip()
                if idx_off < len(mark_points) and isinstance(mark_points[idx_off], dict):
                    mp_in = mark_points[idx_off]
                    aligned_points.append({
                        "code": off_code,
                        "awarded": bool(mp_in.get("awarded", False)),
                        "reason": str(mp_in.get("reason") or ("Awarded." if mp_in.get("awarded") else "Not awarded.")).strip(),
                        **({"evidence_quote": str(mp_in["evidence_quote"]).strip()} if mp_in.get("evidence_quote") is not None else {}),
                    })
                else:
                    aligned_points.append({
                        "code": off_code,
                        "awarded": False,
                        "reason": "Not awarded.",
                    })
            mark_points = aligned_points
            part_eval["mark_points_awarded"] = mark_points

        # Blank / unattempted enforcement (with visual-part exemption)
        locked_part = locked_by_label.get(label)
        locked_ans = str((locked_part or {}).get("final_answer", "")).strip().lower()
        locked_lines = (locked_part or {}).get("working_lines") or []
        has_locked_work = bool(locked_part) and (
            (locked_ans not in _BLANK_TOKENS) or bool(locked_lines)
        )
        locked_says_blank = (locked_part is not None) and (not has_locked_work)
        part_text_full = f"{official_p.get('text_md', '')} {official_p.get('command_word', '')}".lower()
        is_visual_part = any(kw in part_text_full for kw in _VISUAL_KEYWORDS)

        is_unattempted = (locked_says_blank and not is_visual_part) or (
            not has_locked_work
            and (
                ans_detected in _BLANK_TOKENS
                or "not attempted" in working_sum
                or "no handwritten work shown" in working_sum
            )
        )
        if is_unattempted:
            for mp in mark_points:
                mp["awarded"] = False
                mp["reason"] = "No handwritten work shown by student for this part."
            part_eval["student_answer_detected"] = "Not attempted"
            part_eval["working_summary"] = "No handwritten work shown."
            part_eval["marks_awarded"] = 0
            part_eval["is_correct"] = False
            part_eval["examiner_feedback"] = "Not attempted — no handwritten work shown."
            continue

        overridden_reasons: List[str] = []
        enforce_evidence_quotes(mark_points, locked_part, is_visual_part, overridden_reasons, require_quote)
        enforce_confusable_arithmetic_gate(mark_points, official_p, locked_part, working_sum, overridden_reasons, eval_result)
        enforce_integer_guard(mark_points, ms_items_official, ans_detected, overridden_reasons)
        enforce_show_that_and_exact_target(mark_points, official_p, ms_items_official, ans_detected, working_sum, overridden_reasons)
        enforce_rounding_and_awrt(mark_points, official_p, ms_items_official, ans_detected, overridden_reasons)
        enforce_dependency_gates(mark_points, official_p, overridden_reasons)

        actual_awarded = int(sum(_mark_weight(mp.get("code", "1")) for mp in mark_points if mp.get("awarded") is True))
        actual_awarded = min(actual_awarded, int(marks_avail))
        part_eval["marks_awarded"] = actual_awarded
        part_eval["is_correct"] = actual_awarded == marks_avail

        if has_locked_work or actual_awarded > 0:
            if ans_detected in _BLANK_TOKENS:
                restored_ans = str((locked_part or {}).get("final_answer") or "").strip()
                part_eval["student_answer_detected"] = (
                    restored_ans if restored_ans and restored_ans.lower() not in _BLANK_TOKENS else "Working shown"
                )
            if _BLANK_PHRASE_RE.search(working_sum) and locked_lines:
                part_eval["working_summary"] = " | ".join(str(ln) for ln in locked_lines)
            for mp in mark_points:
                if mp.get("awarded") is True and _BLANK_PHRASE_RE.search(str(mp.get("reason", ""))):
                    mp["reason"] = f"Credit awarded for {mp.get('code', 'mark')} based on shown working."

        for mp in mark_points:
            if isinstance(mp.get("reason"), str):
                mp["reason"] = _strip_latex_simple(mp["reason"])

        if overridden_reasons:
            any_part_overridden = True
            part_eval["examiner_feedback"] = " ".join(_strip_latex_simple(r) for r in overridden_reasons)
        elif (actual_awarded > 0 or has_locked_work) and _BLANK_PHRASE_RE.search(str(part_eval.get("examiner_feedback", ""))):
            earned_codes = [mp.get("code", "M1") for mp in mark_points if mp.get("awarded")]
            lost_reasons = [f"{mp.get('code', 'M1')}: {mp.get('reason', '')}" for mp in mark_points if not mp.get("awarded")]
            if actual_awarded == marks_avail:
                part_eval["examiner_feedback"] = f"Full marks ({actual_awarded}/{marks_avail}) awarded ({', '.join(earned_codes)})."
            elif lost_reasons:
                part_eval["examiner_feedback"] = " ".join(lost_reasons[:2])
            else:
                part_eval["examiner_feedback"] = f"Awarded {actual_awarded}/{marks_avail} marks against the official mark scheme."
        total_q_awarded += actual_awarded

    total_q_avail = int(q_info.get("total_marks", sum(p.get("marks", 0) for p in q_info.get("parts", []))))
    eval_result["student_marks_awarded"] = total_q_awarded
    eval_result["total_marks_available"] = total_q_avail
    scrub_contradictory_feedback(eval_result, parts_grading)

    if any_part_overridden or (original_llm_total is not None and total_q_awarded != original_llm_total):
        eval_result["question_feedback"] = (
            f"Audited score: {total_q_awarded}/{total_q_avail} marks against the official Pearson Edexcel mark scheme."
        )
    return eval_result


__all__ = [
    "audit_and_enforce_rubric",
    "calculate_grade",
    "check_transcription_arithmetic",
    "compute_grade_from_boundaries",
    "validate_paper_totals",
    "_strip_latex_simple",
    "_extract_numeric_rhs",
    "_matches_exact_target",
    "_matches_awrt",
    "_mark_weight",
]
