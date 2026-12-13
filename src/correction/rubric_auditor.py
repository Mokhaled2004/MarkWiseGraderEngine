import re
from typing import Any, Dict, List, Optional, Tuple


def check_transcription_arithmetic(parts_transcription: List[Dict[str, Any]]) -> List[str]:
    """
    Scans blind-transcribed working lines for `A op B = C` or `\\frac{A}{B} = C`
    statements (normalizing Unicode minus/approx/parentheses) and flags any
    arithmetic discrepancy so Pass 2 re-inspects the ink instead of inventing errors.
    """
    warnings: List[str] = []
    expr_re = re.compile(
        r"(-?\d+(?:\.\d+)?)\s*(÷|/|×|\*|\+|-)\s*(-?\d+(?:\.\d+)?)\s*=\s*(-?\d+(?:\.\d+)?)"
    )
    frac_re = re.compile(
        r"\\frac\{(-?\d+(?:\.\d+)?)\}\{(-?\d+(?:\.\d+)?)\}\s*=\s*(-?\d+(?:\.\d+)?)"
    )

    _CONFUSABLE_DIGITS = {
        "4": ("7", "9"),
        "7": ("4", "1", "2"),
        "1": ("7",),
        "3": ("8", "5", "2"),
        "8": ("3", "0"),
        "5": ("3", "6"),
        "6": ("5", "0"),
        "0": ("6", "8"),
        "2": ("3", "7"),
        "9": ("4", "0"),
    }

    def _find_exact_digit_swap(a_str: str, op: str, b_str: str, stated: float) -> Optional[str]:
        def _eval(x: float, y: float) -> Optional[float]:
            if op in ("÷", "/"):
                return x / y if abs(y) >= 1e-12 else None
            if op in ("×", "*"):
                return x * y
            return x + y if op == "+" else x - y

        for side_idx, raw_num in ((0, a_str), (1, b_str)):
            for i, ch in enumerate(raw_num):
                for rep in _CONFUSABLE_DIGITS.get(ch, ()):
                    cand_str = raw_num[:i] + rep + raw_num[i + 1:]
                    try:
                        cand_val = float(cand_str)
                    except ValueError:
                        continue
                    x = cand_val if side_idx == 0 else float(a_str)
                    y = float(b_str) if side_idx == 0 else cand_val
                    res = _eval(x, y)
                    if res is not None and abs(res - stated) <= max(abs(stated) * 0.0025, 0.005):
                        return f"{cand_str} {op} {b_str}" if side_idx == 0 else f"{a_str} {op} {cand_str}"
        return None

    def _check(label: str, raw: str, a_str: str, op: str, b_str: str, stated: float) -> None:
        a = float(a_str)
        b = float(b_str)
        if op in ("÷", "/"):
            if abs(b) < 1e-12:
                return
            computed = a / b
        elif op in ("×", "*"):
            computed = a * b
        elif op == "+":
            computed = a + b
        else:
            computed = a - b
        tol = max(abs(stated) * 0.0025, 0.011)
        if abs(computed - stated) > tol:
            swap_hit = _find_exact_digit_swap(a_str, op, b_str, stated)
            swap_note = (
                f" MATHEMATICAL MATCH: '{swap_hit} = {stated:g}' IS EXACT — re-inspect the ink to see if the digit was misread (e.g. crossed European '7' misread as '4')!"
                if swap_hit
                else ""
            )
            warnings.append(
                f"Part {label}: '{raw}' computes to {computed:.4g}, not {stated}.{swap_note} "
                f"Re-inspect the handwritten ink of {a_str} and {b_str} on the page image and report the ACTUAL handwritten digit in working_summary."
            )

    for part in parts_transcription:
        label = part.get("part_label", "")
        lines = part.get("working_lines") or []
        for line in lines:
            norm = (
                str(line)
                .replace("−", "-")
                .replace("–", "-")
                .replace("≈", "=")
                .replace("(", "")
                .replace(")", "")
            )
            for m in expr_re.finditer(norm):
                try:
                    _check(label, m.group(0), m.group(1), m.group(2), m.group(3), float(m.group(4)))
                except ValueError:
                    continue
            for fm in frac_re.finditer(norm):
                try:
                    _check(label, fm.group(0), fm.group(1), "/", fm.group(2), float(fm.group(3)))
                except ValueError:
                    continue
    return warnings


_VISUAL_KEYWORDS = (
    "diagram", "tree", "histogram", "graph", "sketch", "draw", "plot", "box plot",
    "venn", "label", "shade", "complete the table", "scatter", "stem and leaf", "cumulative frequency",
)

_BLANK_PHRASE_RE = re.compile(
    r"\b(not\s+attempted|no\s+handwritten\s+work|no\s+answer\s+attempted|did\s+not\s+attempt|unattempted)\b",
    re.IGNORECASE,
)


def _strip_latex_simple(text: str) -> str:
    """Strips LaTeX math delimiters and formatting wrappers for clean comparison & display."""
    s = str(text or "").strip()
    s = s.replace("$", "")
    s = re.sub(r"\\(?:text|mathrm|mathbf|mathit)\s*\{([^}]*)\}", r"\1", s)
    s = re.sub(r"\\[,;!]", " ", s)
    s = s.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", s).strip()


def _extract_numeric_rhs(text: str) -> Optional[float]:
    """Extracts numeric value from bare number or equation RHS (e.g. '$S_{mp} = 1373.6$' -> 1373.6)."""
    clean = _strip_latex_simple(text).replace(",", "")
    if "=" in clean:
        clean = clean.split("=")[-1].strip()
    m = re.fullmatch(r"[-+]?\d+(?:\.\d+)?", clean)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _matches_exact_target(student_ans: str, tgt_raw: str, accepted_forms: List[Any]) -> Tuple[bool, str]:
    """Checks exact match after stripping LaTeX & comparing numeric RHS when applicable."""
    display_tgt = _strip_latex_simple(tgt_raw)
    if "=" in display_tgt:
        rhs = display_tgt.split("=")[-1].strip()
        if rhs:
            display_tgt = rhs

    stu_clean = _strip_latex_simple(student_ans).lower()
    stu_num = _extract_numeric_rhs(student_ans)
    candidates = [tgt_raw, *(accepted_forms or [])]

    for cand in candidates:
        cand_clean = _strip_latex_simple(str(cand or "")).lower()
        if not cand_clean:
            continue
        if stu_clean == cand_clean:
            return True, display_tgt
        if "=" in cand_clean and stu_clean == cand_clean.split("=")[-1].strip():
            return True, display_tgt
        cand_num = _extract_numeric_rhs(str(cand or ""))
        if stu_num is not None and cand_num is not None and abs(stu_num - cand_num) < 1e-6:
            return True, display_tgt

    return False, display_tgt


def _mark_weight(code: str) -> int:
    """Extracts integer mark weight from an Edexcel code (e.g. M2 -> 2, B3 -> 3, dM1 -> 1, A1* -> 1)."""
    m = re.search(r"(\d+)", str(code or ""))
    if m:
        val = int(m.group(1))
        return max(1, val) if val > 0 else 0
    return 1


def _matches_awrt(student_str: str, target_str: str) -> bool:
    """Deterministic numeric check for Edexcel `awrt` (answers which round to target)."""
    sm = re.fullmatch(r"[-+]?\d+(?:\.\d+)?", student_str.strip())
    tm = re.fullmatch(r"[-+]?\d+(?:\.\d+)?", target_str.strip())
    if not sm or not tm:
        return False
    try:
        s_val = float(student_str)
        t_val = float(target_str)
    except ValueError:
        return False
    if "." in target_str:
        dp = len(target_str.split(".", 1)[1])
        # Standard half-up / Python round check within half-ULP tolerance
        half_step = 0.5 * (10 ** (-dp))
        return abs(s_val - t_val) <= half_step + 1e-9
    return abs(s_val - t_val) <= 0.5 + 1e-9


def audit_and_enforce_rubric(
    eval_result: Dict[str, Any],
    question_data: Dict[str, Any],
    locked_transcription: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Server-side deterministic validation:
    1. Aligns mark_points_awarded 1-to-1 with official mark_scheme codes in exact order.
    2. Zeroes out unattempted or blank parts programmatically (with full visual-part exemption).
    3. Enforces integer-required, Show-that, awrt rounding, dM1, M -> A, and cso/A1* rules.
    4. Sums mark weights (M2=2, B2=2, etc.) and clamps to marks_available.
    5. Scrubs mark-vs-feedback contradictions (e.g. marks > 0 with 'Not attempted' text).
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
                off_code = str(off_m.get("code") or off_m.get("mark_type") or off_m.get("mark_code") or "M1").strip()
                if idx_off < len(mark_points) and isinstance(mark_points[idx_off], dict):
                    mp_in = mark_points[idx_off]
                    aligned_points.append(
                        {
                            "code": off_code,
                            "awarded": bool(mp_in.get("awarded", False)),
                            "reason": str(mp_in.get("reason") or ("Awarded." if mp_in.get("awarded") else "Not awarded.")).strip(),
                        }
                    )
                else:
                    aligned_points.append(
                        {
                            "code": off_code,
                            "awarded": False,
                            "reason": "Not awarded.",
                        }
                    )
            mark_points = aligned_points
            part_eval["mark_points_awarded"] = mark_points

        # Programmatic Blank / Unattempted Enforcement:
        # 1) If Stage 1 blind OCR explicitly saw NO work for this part (and it isn't a non-text diagram), force 0 marks
        #    so Stage 2 can never hallucinate the mark scheme as the student's solution.
        # 2) Never zero out a part where Stage 1 transcribed real work.
        _blank_tokens = {"not attempted", "none", "blank", "n/a", "no work", "no work shown", "unattempted", ""}
        locked_part = locked_by_label.get(label)
        locked_ans = str((locked_part or {}).get("final_answer", "")).strip().lower()
        locked_lines = (locked_part or {}).get("working_lines") or []
        has_locked_work = bool(locked_part) and (
            (locked_ans not in _blank_tokens) or bool(locked_lines)
        )
        locked_says_blank = (locked_part is not None) and (not has_locked_work)
        part_text_full = f"{official_p.get('text_md', '')} {official_p.get('command_word', '')}".lower()
        is_visual_part = any(kw in part_text_full for kw in _VISUAL_KEYWORDS)

        is_unattempted = (locked_says_blank and not is_visual_part) or (
            not has_locked_work
            and (
                ans_detected in _blank_tokens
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

        # Track marks overridden by deterministic checks so feedback always stays consistent
        overridden_reasons = []

        # Universal Integer-Required Guard (from mark_scheme guidance across all papers)
        requires_integer = any(
            "must be an integer" in str(m.get("guidance", "")).lower()
            or "whole number" in str(m.get("guidance", "")).lower()
            for m in ms_items_official
        )
        if requires_integer:
            import re as _re_int
            dec_match = _re_int.search(r"\b\d+\.\d+\b", ans_detected)
            # Only forfeit if no trailing standalone integer (e.g. "45.8" without "-> 46")
            if dec_match and not _re_int.search(r"(?:^|[^\d.])\d+\s*(?:cars|students|people|items|bags)?\s*$", ans_detected):
                val_f = float(dec_match.group(0))
                if not val_f.is_integer():
                    for mp in mark_points:
                        c_up = mp.get("code", "").upper()
                        if (c_up.startswith("A") or c_up.startswith("B")) and mp.get("awarded", False):
                            mp["awarded"] = False
                            reason_msg = f"{c_up} forfeited: mark scheme requires an integer, but candidate wrote '{dec_match.group(0)}'."
                            mp["reason"] = reason_msg
                            overridden_reasons.append(reason_msg)

        # Universal "Show that" Intermediate-Steps Guard:
        # Stating the printed target value on its own without showing intermediate arithmetic/algebra scores M0.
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

        # Universal Show-That / Exact Target Guard (normalizes LaTeX & compares numeric RHS cleanly)
        if (official_p.get("command_word") == "Show that" or official_p.get("tolerance") == "exact") and official_p.get("target_answer"):
            tgt_raw = str(official_p.get("target_answer") or "").strip()
            accepted_list = official_p.get("accepted_forms") or []
            num_match = re.fullmatch(r"[-+]?\d+(?:\.\d+)?", ans_detected)
            if num_match:
                is_match, display_tgt = _matches_exact_target(ans_detected, tgt_raw, accepted_list)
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

        # Rule: Never zero an M mark solely for rounding / significant figures / decimal places.
        _round_words = ("round", "sig fig", "significant figure", "sf", "decimal place", "dp", "2sf", "3sf", "2 sf", "3 sf")
        _wrong_method_words = ("incorrect method", "wrong method", "wrong formula", "did not substitute", "no attempt", "not attempted", "no handwritten")
        for mp in mark_points:
            c_up = mp.get("code", "").upper()
            if c_up.startswith("M") and not mp.get("awarded", False):
                r_low = str(mp.get("reason", "")).lower()
                if any(k in r_low for k in _round_words) and not any(k in r_low for k in _wrong_method_words):
                    mp["awarded"] = True
                    mp["reason"] = f"Method mark {c_up} awarded: rounding/sig-fig formatting does not forfeit an M mark."

        # Deterministic awrt / rounding guard:
        # 1) Protect valid rounding (e.g. 0.14676 or 0.147 satisfies awrt 0.15; 8.985 satisfies awrt 8.99).
        # 2) HARD ENFORCE awrt failure: if guidance/reason specifies `awrt X` and student's value
        #    does NOT round to X (e.g. 2.59 is NOT awrt 2.57), forfeit that A/B mark.
        tol_mode = str(official_p.get("tolerance") or "").strip().lower()
        tgt_val_str = str(official_p.get("target_answer") or "").strip()
        is_awrt_part = tol_mode == "awrt" or any(
            "awrt" in str(m.get("guidance", "")).lower() for m in ms_items_official
        )
        ans_num_m = re.search(r"-?\d+(?:\.\d+)?", ans_detected)
        ans_num_str = ans_num_m.group(0) if ans_num_m else ans_detected
        if is_awrt_part and tgt_val_str and _matches_awrt(ans_num_str, _strip_latex_simple(tgt_val_str)):
            for idx_mp, mp in enumerate(mark_points):
                c_up = mp.get("code", "").upper()
                if (c_up.startswith("A") or c_up.startswith("B")) and not mp.get("awarded", False):
                    r_low = str(mp.get("reason", "")).lower()
                    if any(k in r_low for k in _round_words):
                        mp["awarded"] = True
                        mp["reason"] = f"Verified numerically: {ans_num_str} satisfies awrt {_strip_latex_simple(tgt_val_str)}."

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
            # Check student numeric value from:
            # (a) reason (`2.59 (awrt 2.57)`, `value for a (2.59)`, `a = 2.59`)
            # (b) pure `ans_detected` OR closest numeric coefficient inside an equation (`p = 2.59 + 0.227m`)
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
            if stu_cand is not None and not _matches_awrt(stu_cand, awrt_tgt):
                mp["awarded"] = False
                reason_msg = f"{c_up} forfeited: {stu_cand} does not round to awrt {awrt_tgt}."
                mp["reason"] = reason_msg
                overridden_reasons.append(reason_msg)

        # Enforce dM1, M -> A dependency gate, and cso / A1* rules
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

        # Count awarded mark points deterministically using real mark weights (M2=2, B2=2, etc.)
        actual_awarded = int(sum(_mark_weight(mp.get("code", "1")) for mp in mark_points if mp.get("awarded") is True))
        actual_awarded = min(actual_awarded, int(marks_avail))
        part_eval["marks_awarded"] = actual_awarded
        part_eval["is_correct"] = actual_awarded == marks_avail

        # Contradiction Scrubber: if work was attempted or marks > 0, never leave "Not attempted" text
        if has_locked_work or actual_awarded > 0:
            if ans_detected in _blank_tokens:
                restored_ans = str((locked_part or {}).get("final_answer") or "").strip()
                part_eval["student_answer_detected"] = (
                    restored_ans if restored_ans and restored_ans.lower() not in _blank_tokens else "Working shown"
                )
            if _BLANK_PHRASE_RE.search(working_sum) and locked_lines:
                part_eval["working_summary"] = " | ".join(str(ln) for ln in locked_lines)
            for mp in mark_points:
                if mp.get("awarded") is True and _BLANK_PHRASE_RE.search(str(mp.get("reason", ""))):
                    mp["reason"] = f"Credit awarded for {mp.get('code', 'mark')} based on shown working."

        # Strip any stray LaTeX `$` / braces from mark point reasons so cards always render clean text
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

    total_q_avail = int(q_info.get(
        "total_marks", sum(p.get("marks", 0) for p in q_info.get("parts", []))
    ))
    eval_result["student_marks_awarded"] = total_q_awarded
    eval_result["total_marks_available"] = total_q_avail

    # Scrub contradictory strengths/pitfalls against final audited part marks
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
    if lost_labels and isinstance(eval_result.get("strengths"), list):
        eval_result["strengths"] = [
            _strip_latex_simple(s)
            for s in eval_result["strengths"]
            if not any(lbl in str(s).lower() for lbl in lost_labels)
        ]
    if full_labels and isinstance(eval_result.get("common_pitfalls_observed"), list):
        eval_result["common_pitfalls_observed"] = [
            _strip_latex_simple(p_txt)
            for p_txt in eval_result["common_pitfalls_observed"]
            if not any(lbl in str(p_txt).lower() for lbl in full_labels)
        ]

    if any_part_overridden or (original_llm_total is not None and total_q_awarded != original_llm_total):
        eval_result["question_feedback"] = (
            f"Audited score: {total_q_awarded}/{total_q_avail} marks against the official Pearson Edexcel mark scheme."
        )
    return eval_result


def calculate_grade(marks: int, total: int = 75) -> Dict[str, str]:
    """Calculates standard IGCSE/IAL letter grade, title, badge color, and percentage."""
    pct = round((marks / max(total, 1)) * 100, 1)
    if pct >= 90:
        grade, title, badge = "A*", "Distinction / Outstanding", "emerald"
    elif pct >= 80:
        grade, title, badge = "A", "Excellent Mastery", "emerald"
    elif pct >= 70:
        grade, title, badge = "B", "Strong Performance", "blue"
    elif pct >= 60:
        grade, title, badge = "C", "Solid Competence", "blue"
    elif pct >= 50:
        grade, title, badge = "D", "Developing", "amber"
    elif pct >= 40:
        grade, title, badge = "E", "Pass / Borderline", "amber"
    else:
        grade, title, badge = "U", "Needs Focused Practice", "rose"

    return {
        "grade": grade,
        "title": title,
        "badge_color": badge,
        "percentage": f"{pct}%",
    }
