"""Deterministic mark-level gates: evidence quote check, integer, Show-that, M-rounding, awrt, and M->A/dM1/cso."""
import re
from typing import Any, Dict, List, Optional

from src.correction.auditor.math_checks import (
    matches_awrt,
    matches_exact_target,
    normalize_quote_text,
    strip_latex_simple,
)

ROUND_WORDS = (
    "round", "sig fig", "significant figure", "sf", "decimal place", "dp",
    "2sf", "3sf", "2 sf", "3 sf",
)
WRONG_METHOD_WORDS = (
    "incorrect method", "wrong method", "wrong formula", "did not substitute",
    "no attempt", "not attempted", "no handwritten",
)


def enforce_evidence_quotes(
    mark_points: List[Dict[str, Any]],
    locked_part: Optional[Dict[str, Any]],
    is_visual_part: bool,
    overridden_reasons: List[str],
    require_quote: bool = True,
) -> None:
    """
    If a locked transcript exists for a non-visual part and the model supplied an `evidence_quote`
    (or `require_quote=True` with non-empty quote), verify it actually appears in the transcript.
    Prevents hallucinated answers (e.g. invented Q1 values) and diagram-only M1 credits (e.g. Q5(c)).
    """
    if is_visual_part or not locked_part or not require_quote:
        return

    lines = locked_part.get("working_lines") or []
    ans = str(locked_part.get("final_answer") or "")
    transcript_blob = normalize_quote_text(" ".join([str(ln) for ln in lines] + [ans]))
    if not transcript_blob:
        return

    for mp in mark_points:
        if not mp.get("awarded", False):
            continue
        raw_quote = str(mp.get("evidence_quote") or "").strip()
        if not raw_quote:
            continue
        q_norm = normalize_quote_text(raw_quote)
        # Strip leading "Line N:" prefix from evidence quotes if present
        q_norm = re.sub(r"^line\d+:", "", q_norm)
        if q_norm and q_norm not in transcript_blob:
            # Check substring token overlap fallback (reject invented numbers strictly)
            q_nums = set(re.findall(r"\d+(?:\.\d+)?", q_norm))
            t_nums = set(re.findall(r"\d+(?:\.\d+)?", transcript_blob))
            if q_nums and not q_nums.issubset(t_nums):
                c_up = str(mp.get("code") or "M1").upper()
                mp["awarded"] = False
                reason_msg = (
                    f"{c_up} forfeited: cited evidence '{strip_latex_simple(raw_quote)}' "
                    f"contains values not found in the student's transcript."
                )
                mp["reason"] = reason_msg
                overridden_reasons.append(reason_msg)


def enforce_integer_guard(
    mark_points: List[Dict[str, Any]],
    ms_items_official: List[Dict[str, Any]],
    ans_detected: str,
    overridden_reasons: List[str],
) -> None:
    requires_integer = any(
        "must be an integer" in str(m.get("guidance", "")).lower()
        or "whole number" in str(m.get("guidance", "")).lower()
        for m in ms_items_official
    )
    if not requires_integer:
        return
    dec_match = re.search(r"\b\d+\.\d+\b", ans_detected)
    if dec_match and not re.search(r"(?:^|[^\d.])\d+\s*(?:cars|students|people|items|bags)?\s*$", ans_detected):
        try:
            val_f = float(dec_match.group(0))
        except ValueError:
            return
        if not val_f.is_integer():
            for mp in mark_points:
                c_up = mp.get("code", "").upper()
                if (c_up.startswith("A") or c_up.startswith("B")) and mp.get("awarded", False):
                    mp["awarded"] = False
                    reason_msg = f"{c_up} forfeited: mark scheme requires an integer, but candidate wrote '{dec_match.group(0)}'."
                    mp["reason"] = reason_msg
                    overridden_reasons.append(reason_msg)


def enforce_show_that_and_exact_target(
    mark_points: List[Dict[str, Any]],
    official_p: Dict[str, Any],
    ms_items_official: List[Dict[str, Any]],
    ans_detected: str,
    working_sum: str,
    overridden_reasons: List[str],
) -> None:
    is_show_that = (official_p.get("command_word") == "Show that") or any(
        "*" in str(m.get("code") or m.get("mark_type") or m.get("mark_code") or "")
        for m in ms_items_official
    )
    if is_show_that:
        op_count = len(re.findall(r"[+\-*×÷/^²]|\\frac", working_sum))
        if op_count < 2 and len(re.sub(r"\s+", "", working_sum)) < 25:
            for mp in mark_points:
                c_up = mp.get("code", "").upper()
                if c_up.startswith("M") and mp.get("awarded", False):
                    mp["awarded"] = False
                    reason_msg = f"{c_up} forfeited: 'Show that' requires intermediate working steps, not just stating the value."
                    mp["reason"] = reason_msg
                    overridden_reasons.append(reason_msg)
                    break

    if (official_p.get("command_word") == "Show that" or official_p.get("tolerance") == "exact") and official_p.get("target_answer"):
        tgt_raw = str(official_p.get("target_answer") or "").strip()
        accepted_list = official_p.get("accepted_forms") or []
        if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", ans_detected):
            is_match, display_tgt = matches_exact_target(ans_detected, tgt_raw, accepted_list)
            if not is_match:
                for idx_mp, mp in enumerate(mark_points):
                    c_up = mp.get("code", "").upper()
                    off_mp = ms_items_official[idx_mp] if idx_mp < len(ms_items_official) else {}
                    is_ft = "FT" in c_up or bool(off_mp.get("is_follow_through"))
                    if (c_up.startswith("A") or c_up.startswith("B")) and not is_ft and mp.get("awarded", False):
                        mp["awarded"] = False
                        reason_msg = f"{c_up} forfeited: transcribed answer '{ans_detected}' does not match exact target '{display_tgt}'."
                        mp["reason"] = reason_msg
                        overridden_reasons.append(reason_msg)


def enforce_rounding_and_awrt(
    mark_points: List[Dict[str, Any]],
    official_p: Dict[str, Any],
    ms_items_official: List[Dict[str, Any]],
    ans_detected: str,
    overridden_reasons: List[str],
) -> None:
    # 1. Never zero an M mark solely for rounding / sig figs / dp.
    for mp in mark_points:
        c_up = mp.get("code", "").upper()
        if c_up.startswith("M") and not mp.get("awarded", False):
            r_low = str(mp.get("reason", "")).lower()
            if any(k in r_low for k in ROUND_WORDS) and not any(k in r_low for k in WRONG_METHOD_WORDS):
                mp["awarded"] = True
                mp["reason"] = f"Method mark {c_up} awarded: rounding/sig-fig formatting does not forfeit an M mark."

    # 2. Protect valid awrt rounding on A/B marks (e.g. 0.147 satisfies awrt 0.15).
    tol_mode = str(official_p.get("tolerance") or "").strip().lower()
    tgt_val_str = str(official_p.get("target_answer") or "").strip()
    is_awrt_part = tol_mode == "awrt" or any(
        "awrt" in str(m.get("guidance", "")).lower() for m in ms_items_official
    )
    ans_num_m = re.search(r"-?\d+(?:\.\d+)?", ans_detected)
    ans_num_str = ans_num_m.group(0) if ans_num_m else ans_detected
    if is_awrt_part and tgt_val_str and matches_awrt(ans_num_str, strip_latex_simple(tgt_val_str)):
        for mp in mark_points:
            c_up = mp.get("code", "").upper()
            if (c_up.startswith("A") or c_up.startswith("B")) and not mp.get("awarded", False):
                r_low = str(mp.get("reason", "")).lower()
                if any(k in r_low for k in ROUND_WORDS):
                    mp["awarded"] = True
                    mp["reason"] = f"Verified numerically: {ans_num_str} satisfies awrt {strip_latex_simple(tgt_val_str)}."

    # 3. Hard forfeit any non-ft A/B mark whose value does NOT round to `awrt X`.
    for idx_mp, mp in enumerate(mark_points):
        c_up = mp.get("code", "").upper()
        if not (c_up.startswith("A") or c_up.startswith("B")) or not mp.get("awarded", False):
            continue
        off_mp = ms_items_official[idx_mp] if idx_mp < len(ms_items_official) else {}
        is_ft = "FT" in c_up or bool(off_mp.get("is_follow_through"))
        if is_ft:
            continue
        g_text = str(off_mp.get("guidance", "")) + " " + str(off_mp.get("scheme_md", ""))
        r_text = str(mp.get("reason", ""))
        awrt_m = re.search(r"awrt\s+(-?\d+(?:\.\d+)?)", g_text, re.IGNORECASE)
        if not awrt_m:
            awrt_m = re.search(r"awrt\s+(-?\d+(?:\.\d+)?)", r_text, re.IGNORECASE)
        if not awrt_m:
            continue
        awrt_tgt = awrt_m.group(1)
        stu_cand = None
        r_paren_m = re.search(r"(-?\d+(?:\.\d+)?)\s*\(\s*awrt\s+", r_text, re.IGNORECASE)
        r_for_paren_m = re.search(r"for\s+[a-z]\s*\(\s*(-?\d+(?:\.\d+)?)\s*\)", r_text, re.IGNORECASE)
        r_val_m = re.search(
            r"(?:[a-z]\s*=\s*|value\s*(?:of\s*)?|answer\s*(?:of\s*)?|calculated\s+[a-z]\s+as\s+)(-?\d+(?:\.\d+)?)",
            r_text,
            re.IGNORECASE,
        )
        if r_paren_m and r_paren_m.group(1) != awrt_tgt:
            stu_cand = r_paren_m.group(1)
        elif r_for_paren_m and r_for_paren_m.group(1) != awrt_tgt:
            stu_cand = r_for_paren_m.group(1)
        elif r_val_m and r_val_m.group(1) != awrt_tgt:
            stu_cand = r_val_m.group(1)
        elif re.fullmatch(r"[-+]?\d+(?:\.\d+)?", ans_detected):
            stu_cand = ans_detected
        elif "=" in ans_detected:
            try:
                tgt_f = float(awrt_tgt)
                eq_nums = [
                    n for n in re.findall(r"-?\d+(?:\.\d+)?", ans_detected.split("=")[-1])
                    if abs(float(n) - tgt_f) <= max(abs(tgt_f) * 0.25, 0.2)
                ]
                if eq_nums:
                    closest = min(eq_nums, key=lambda n: abs(float(n) - tgt_f))
                    if closest != awrt_tgt:
                        stu_cand = closest
            except ValueError:
                pass
        if stu_cand is not None and not matches_awrt(stu_cand, awrt_tgt):
            mp["awarded"] = False
            reason_msg = f"{c_up} forfeited: {stu_cand} does not round to awrt {awrt_tgt}."
            mp["reason"] = reason_msg
            overridden_reasons.append(reason_msg)


def enforce_dependency_gates(
    mark_points: List[Dict[str, Any]],
    official_p: Dict[str, Any],
    overridden_reasons: List[str],
) -> None:
    """Enforces Pearson Edexcel dM1, M -> A dependency, and cso / A1* rules."""
    last_m_awarded = True
    all_m_awarded = True
    seen_any_m = False

    for mp in mark_points:
        code = mp.get("code", "").upper()
        is_dep_m = code.startswith("DM") or code.startswith("DDM")
        if is_dep_m:
            if seen_any_m and not all_m_awarded and mp.get("awarded", False):
                mp["awarded"] = False
                reason_msg = f"Dependent method mark {code} forfeited: preceding method mark was not earned."
                mp["reason"] = reason_msg
                overridden_reasons.append(reason_msg)
            m_status = mp.get("awarded", False)
            last_m_awarded = m_status
            seen_any_m = True
            if not m_status:
                all_m_awarded = False
        elif code.startswith("M"):
            m_status = mp.get("awarded", False)
            last_m_awarded = m_status
            seen_any_m = True
            if not m_status:
                all_m_awarded = False
        elif code.startswith("A"):
            if seen_any_m and not last_m_awarded and mp.get("awarded", False):
                mp["awarded"] = False
                reason_msg = f"Accuracy mark {code} forfeited: preceding method mark was not earned."
                mp["reason"] = reason_msg
                overridden_reasons.append(reason_msg)
            elif (
                ("*" in code or "CSO" in code or official_p.get("command_word") == "Show that")
                and seen_any_m
                and not all_m_awarded
                and mp.get("awarded", False)
            ):
                mp["awarded"] = False
                reason_msg = f"Accuracy mark {code} forfeited: cso / 'Show that' requires all preceding method marks to be earned."
                mp["reason"] = reason_msg
                overridden_reasons.append(reason_msg)
