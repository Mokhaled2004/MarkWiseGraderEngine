"""Subject-agnostic math parsing, LaTeX stripping, awrt, exact-target, and confusable-digit checks."""
import re
from typing import Any, Dict, List, Optional, Tuple

VISUAL_KEYWORDS = (
    "diagram", "tree", "histogram", "graph", "sketch", "draw", "plot", "box plot",
    "venn", "label", "shade", "complete the table", "scatter", "stem and leaf",
    "cumulative frequency",
)

BLANK_TOKENS = frozenset({
    "not attempted", "none", "blank", "n/a", "no work", "no work shown", "unattempted", ""
})

BLANK_PHRASE_RE = re.compile(
    r"\b(not\s+attempted|no\s+handwritten\s+work|no\s+answer\s+attempted|did\s+not\s+attempt|unattempted)\b",
    re.IGNORECASE,
)

CONFUSABLE_DIGITS: Dict[str, Tuple[str, ...]] = {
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


def strip_latex_simple(text: str) -> str:
    """Strips LaTeX math delimiters and formatting wrappers for clean comparison & display."""
    s = str(text or "").strip()
    s = s.replace("$", "")
    s = re.sub(r"\\frac\s*\{([^}]*)\}\s*\{([^}]*)\}", r"(\1/\2)", s)
    s = re.sub(r"\\(?:text|mathrm|mathbf|mathit)\s*\{([^}]*)\}", r"\1", s)
    s = re.sub(r"\\times", "×", s)
    s = re.sub(r"\\div", "÷", s)
    s = re.sub(r"\\[,;!]", " ", s)
    s = s.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", s).strip()


def normalize_quote_text(text: str) -> str:
    """Aggressively normalizes math text for deterministic transcript quote verification."""
    s = strip_latex_simple(text).lower()
    s = (
        s.replace("−", "-")
        .replace("–", "-")
        .replace("×", "*")
        .replace("÷", "/")
        .replace("≈", "=")
        .replace(" ", "")
    )
    return s


def extract_numeric_rhs(text: str) -> Optional[float]:
    """Extracts numeric value from bare number or equation RHS (e.g. '$S_{mp} = 1373.6$' -> 1373.6)."""
    clean = strip_latex_simple(text).replace(",", "")
    if "=" in clean:
        clean = clean.split("=")[-1].strip()
    m = re.fullmatch(r"[-+]?\d+(?:\.\d+)?", clean)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def matches_exact_target(student_ans: str, tgt_raw: str, accepted_forms: List[Any]) -> Tuple[bool, str]:
    """Checks exact match after stripping LaTeX & comparing numeric RHS when applicable."""
    display_tgt = strip_latex_simple(tgt_raw)
    if "=" in display_tgt:
        rhs = display_tgt.split("=")[-1].strip()
        if rhs:
            display_tgt = rhs

    stu_clean = strip_latex_simple(student_ans).lower()
    stu_num = extract_numeric_rhs(student_ans)
    candidates = [tgt_raw, *(accepted_forms or [])]

    for cand in candidates:
        cand_clean = strip_latex_simple(str(cand or "")).lower()
        if not cand_clean:
            continue
        if stu_clean == cand_clean:
            return True, display_tgt
        if "=" in cand_clean and stu_clean == cand_clean.split("=")[-1].strip():
            return True, display_tgt
        cand_num = extract_numeric_rhs(str(cand or ""))
        if stu_num is not None and cand_num is not None and abs(stu_num - cand_num) < 1e-6:
            return True, display_tgt

    return False, display_tgt


def mark_weight(code: str) -> int:
    """Extracts integer mark weight from an Edexcel code (e.g. M2 -> 2, B3 -> 3, dM1 -> 1, A1* -> 1)."""
    m = re.search(r"(\d+)", str(code or ""))
    if m:
        val = int(m.group(1))
        return max(1, val) if val > 0 else 0
    return 1


def matches_awrt(student_str: str, target_str: str) -> bool:
    """Deterministic numeric check for Edexcel `awrt` (answers which round to target)."""
    sm = re.fullmatch(r"[-+]?\d+(?:\.\d+)?", str(student_str or "").strip())
    tm = re.fullmatch(r"[-+]?\d+(?:\.\d+)?", str(target_str or "").strip())
    if not sm or not tm:
        return False
    try:
        s_val = float(student_str)
        t_val = float(target_str)
    except ValueError:
        return False
    if "." in target_str:
        dp = len(target_str.split(".", 1)[1])
        half_step = 0.5 * (10 ** (-dp))
        return abs(s_val - t_val) <= half_step + 1e-9
    return abs(s_val - t_val) <= 0.5 + 1e-9


def find_exact_digit_swap(a_str: str, op: str, b_str: str, stated: float) -> Optional[str]:
    """Tests single-digit confusable swaps (e.g. 4↔7) to see if a digit misread makes A op B = C exact."""
    def _eval(x: float, y: float) -> Optional[float]:
        if op in ("÷", "/"):
            return x / y if abs(y) >= 1e-12 else None
        if op in ("×", "*"):
            return x * y
        return x + y if op == "+" else x - y

    for side_idx, raw_num in ((0, a_str), (1, b_str)):
        for i, ch in enumerate(raw_num):
            for rep in CONFUSABLE_DIGITS.get(ch, ()):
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


def check_transcription_arithmetic(parts_transcription: List[Dict[str, Any]]) -> List[str]:
    """
    Scans blind-transcribed working lines for `A op B = C` or `\\frac{A}{B} = C`
    statements and flags discrepancies with exact confusable-digit swap hints.
    """
    warnings: List[str] = []
    expr_re = re.compile(
        r"(-?\d+(?:\.\d+)?)\s*(÷|/|×|\*|\+|-)\s*(-?\d+(?:\.\d+)?)\s*=\s*(-?\d+(?:\.\d+)?)"
    )
    frac_re = re.compile(
        r"\\frac\{(-?\d+(?:\.\d+)?)\}\{(-?\d+(?:\.\d+)?)\}\s*=\s*(-?\d+(?:\.\d+)?)"
    )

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
            swap_hit = find_exact_digit_swap(a_str, op, b_str, stated)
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
