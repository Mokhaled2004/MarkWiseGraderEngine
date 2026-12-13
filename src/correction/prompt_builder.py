import datetime
import hashlib
import hmac
import json
import os
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import httpx

from src.config import settings


def build_indexer_prompt() -> str:
    """Prompt for AI Visual Indexer to map PDF pages to question numbers."""
    return """You are an Examination Script Page Indexer for Pearson Edexcel IAL Statistics S1.
Carefully inspect each page image and identify:
1. Which Question number (e.g. 1, 2, 3, 4, 5, 6, 7...) is printed or written on this page.
   - IMPORTANT: Look closely at the TOP-LEFT of lined answer pages for "Question N continued" (e.g. "Question 2 continued", "Question 6 continued"). A continuation page MUST be tagged with that same question number N — NEVER set detected_question to null on a "Question N continued" page!
2. Whether this page has student handwritten work.

Return STRICT JSON adhering to this schema:
{
  "pages": [
    {
      "page_number": 1,
      "detected_question": 1,
      "has_work": true,
      "summary": "Question 1 working"
    }
  ]
}
Only set detected_question to null on cover/instruction pages, formula sheets, or completely blank/unrelated pages with no question header.
"""


_DEFAULT_EDEXCEL_RULES = (
    "- General Marking Guidance: Positive marking — reward valid work shown; award full marks if deserved, 0 if not worthy of credit.\n"
    "- Mark Types: M = Method (knowing and attempting a valid method); A = Accuracy (ONLY awarded if relevant M marks are earned: M0 -> A0); "
    "B = Unconditional accuracy (independent of M marks). Never subdivide marks (integers only).\n"
    "- Abbreviations: ft (√) = follow through; cao = correct answer only (ALL A marks are cao unless marked A1 ft / is_follow_through=true); "
    "cso = correct solution only (NO errors anywhere in that part); isw = ignore subsequent wrong working after a correct answer; "
    "awrt = answers which round to (3sf unless stated); oe = or equivalent; dep = dependent on preceding mark; indep = independent; "
    "* = printed answer ('Show that': every intermediate step must be explicitly shown).\n"
    "- Multiple Attempts & Crossing Out: If all but one attempt is crossed out, mark the attempt NOT crossed out. "
    "If all attempts are crossed out or none are crossed out, mark all attempts and score the HIGHEST single attempt. "
    "Crossed-out work should be marked UNLESS replaced by an alternative response.\n"
    "- Misreads: For a misread that does not alter the character of the question or materially simplify it, deduct 2 from any A or B marks gained in that part (affecting subsequent A marks as A ft, never awarding A marks for manifestly absurd answers)."
)


_RULES_CACHE: Dict[str, str] = {}


def _sign_s3_get_headers(
    endpoint: str, region: str, bucket: str, key_id: str, app_key: str, object_key: str
) -> Tuple[str, Dict[str, str]]:
    """Minimal AWS SigV4 signer for Backblaze B2 / S3 GET requests (zero extra deps)."""
    ep = endpoint.rstrip("/")
    parsed = urllib.parse.urlparse(ep)
    host = parsed.netloc
    encoded_key = "/".join(urllib.parse.quote(seg, safe="-_.~") for seg in object_key.lstrip("/").split("/"))
    canonical_uri = f"/{urllib.parse.quote(bucket, safe='-_.~')}/{encoded_key}"
    url = f"{ep}{canonical_uri}"

    now = datetime.datetime.now(datetime.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    empty_hash = hashlib.sha256(b"").hexdigest()

    canonical_headers = f"host:{host}\nx-amz-content-sha256:{empty_hash}\nx-amz-date:{amz_date}\n"
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical_request = "\n".join(
        ["GET", canonical_uri, "", canonical_headers, signed_headers, empty_hash]
    )

    credential_scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    def _hmac(k: bytes, msg: str) -> bytes:
        return hmac.new(k, msg.encode("utf-8"), hashlib.sha256).digest()

    k_date = _hmac(f"AWS4{app_key}".encode("utf-8"), date_stamp)
    k_region = _hmac(k_date, region)
    k_service = _hmac(k_region, "s3")
    k_signing = _hmac(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    headers = {
        "Host": host,
        "x-amz-content-sha256": empty_hash,
        "x-amz-date": amz_date,
        "Authorization": f"AWS4-HMAC-SHA256 Credential={key_id}/{credential_scope}, SignedHeaders={signed_headers}, Signature={signature}",
    }
    return url, headers


def _fetch_rules_from_b2(sub_code: str) -> Optional[Dict[str, Any]]:
    """Fetches rules.json once from the Backblaze B2 data bucket."""
    endpoint = os.getenv("B2_DATA_ENDPOINT", "").strip()
    region = os.getenv("B2_DATA_REGION", "eu-central-003").strip()
    bucket = os.getenv("B2_DATA_BUCKET", "").strip()
    key_id = os.getenv("B2_DATA_KEY_ID", "").strip()
    app_key = os.getenv("B2_DATA_APP_KEY", "").strip()
    if not (endpoint and bucket and key_id and app_key):
        return None

    clean_sub = sub_code.upper().strip()
    candidates = [
        "IAL_Mathematics_YMA01/WST01_S1/rules.json" if clean_sub in ("WST01", "S1", "YMA01") else "",
    ]
    with httpx.Client(timeout=8.0) as client:
        for key in [c for c in candidates if c]:
            try:
                url, headers = _sign_s3_get_headers(endpoint, region, bucket, key_id, app_key, key)
                resp = client.get(url, headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict):
                        print(f"[Rules] Loaded official marking rules from B2 data bucket: {key}")
                        return data
            except Exception as e:
                print(f"[Rules] B2 fetch failed for {key}: {e}")
    return None


def _format_rules_block(sub_code: str, r_data: Dict[str, Any]) -> str:
    """Formats rules.json concisely (~500 tokens) while keeping every dependency/naming rule."""
    att_rules = " | ".join(r_data.get("attempt_and_crossing_rules", []))
    mis_rules = " | ".join(r_data.get("misread_rules", []))
    isw_rule = r_data.get("isw_rule", "")
    gen_guidance = " ".join(r_data.get("general_guidance", []))
    mt = r_data.get("mark_types") or {}
    m_rule = (mt.get("M") or {}).get("rule", "")
    a_rule = (mt.get("A") or {}).get("rule", "")
    b_rule = (mt.get("B") or {}).get("rule", "")
    sub_rule = mt.get("subdivision_rule", "No half marks allowed.")
    abbrs = r_data.get("abbreviations") or {}
    abbr_str = "; ".join(f"{k}={v}" for k, v in abbrs.items())
    return (
        f"\nPEARSON EDEXCEL OFFICIAL MARKING RULES ({sub_code} — follow strictly for mark dependencies & exact mark codes M1/A1/B1/dM1/A1cso/A1ft):\n"
        f"- General Guidance: {gen_guidance}\n"
        f"- Mark Types: M ({m_rule}); A ({a_rule}); B ({b_rule}). {sub_rule}\n"
        f"- Abbreviations: {abbr_str}\n"
        f"- Attempts & crossing-out: {att_rules}\n"
        f"- Misreads: {mis_rules}\n"
        f"- ISW: {isw_rule}\n"
    )


def _load_concise_rules(sub_code: str) -> str:
    """Loads official Edexcel rules once per subject from Backblaze B2 data bucket (cached in memory)."""
    cache_key = (sub_code or "WST01").upper().strip()
    if cache_key in _RULES_CACHE:
        return _RULES_CACHE[cache_key]

    b2_data = _fetch_rules_from_b2(cache_key)
    if b2_data:
        formatted = _format_rules_block(cache_key, b2_data)
        _RULES_CACHE[cache_key] = formatted
        return formatted

    local_path = settings.DATA_DIR / "IAL_Mathematics_YMA01" / "WST01_S1" / "rules.json"
    if cache_key in ("WST01", "S1", "YMA01") and local_path.exists():
        try:
            with open(local_path, "r", encoding="utf-8") as rf:
                r_data = json.load(rf)
            formatted = _format_rules_block(cache_key, r_data)
            _RULES_CACHE[cache_key] = formatted
            return formatted
        except Exception:
            pass

    fallback = f"\nPEARSON EDEXCEL OFFICIAL MARKING RULES ({cache_key}):\n{_DEFAULT_EDEXCEL_RULES}\n"
    _RULES_CACHE[cache_key] = fallback
    return fallback


def build_transcription_prompt(question_data: Dict[str, Any]) -> str:
    """
    Pass 1 (Blind Ink Reader): Transcribes ONLY what is literally written in ink,
    with ZERO access to the mark scheme or target answers to prevent auto-correction bias.
    """
    q_info = question_data.get("question", question_data)
    q_num = q_info.get("question_number", 1)
    stem = q_info.get("stem_md", "")
    parts = q_info.get("parts", [])
    part_prompts = [
        {"part_label": p["part_label"], "question_text": p.get("text_md", "")}
        for p in parts
    ]
    part_labels = [p["part_label"] for p in parts]

    return f"""You are a precise Mathematical Handwriting Transcriber reading Question #{q_num}.
DO NOT grade or solve the problem. Your ONLY job is to copy the student's handwritten ink character-by-character.

QUESTION STEM:
{stem}

PARTS ({json.dumps(part_labels)}):
{json.dumps(part_prompts, indent=2)}

STRICT TRANSCRIPTION RULES:
0. NEVER SOLVE THE PRINTED QUESTION YOURSELF: Only transcribe handwritten pen/pencil strokes actually written by the student. If the space for a part contains ONLY printed exam text and NO handwritten work, you MUST output `"final_answer": "Not attempted"` and `"working_lines": []`.
0b. IGNORE TEACHER ANNOTATIONS (RED / PINK / GREEN INK): Faint red, pink, or green ticks, crosses, scores, or written corrections are TEACHER annotations — NEVER student work and NEVER crossed-out student attempts. Do NOT transcribe or mention them as student working.
1. Read EVERY handwritten line from TOP TO BOTTOM without skipping any line. In particular, if a line with stacked fractions (e.g. `(1/2 n)/n × (1/2 n - 1)/(n-1) ...`) appears directly above a simplified line, you MUST transcribe BOTH lines — never skip the first equation line even if it has cancellations or small `x2` / `x8` annotations.
2. VERBATIM MATH ONLY — NO ENGLISH SUMMARIES: Write the ACTUAL mathematical symbols/equations on EVERY line (e.g. `Line 1: (1/2 n)/n * (1/2 n - 1)/(n-1) * (3/8 n)/(n-2) * (1/8 n)/(n-3) = 3/235`). NEVER paraphrase or collapse lines with prose like `"Setup product of probabilities..."` or `"Line 2-5: Algebraic simplification..."`.
3. DO NOT DO MENTAL MATH — VISUAL GLYPH SHAPE ONLY: Never compute the previous line's arithmetic to guess the next number (e.g., if `0.59 - 0.36` appears above an S-shaped `0.25`, read the ink shape literally as `0.25` and NEVER "fix" it to `0.23`; if `91.55 / 11.55 = 7.93` appears, read `11.55` literally and NEVER "fix" it to `11.5`).
   - Watch closely for crossed European '7' (horizontal bar, often misread as '4', e.g. 7/14 = 0.5 vs 4/14 = 0.5), S-shaped '5' vs '3' (0.25 vs 0.23), '11.55' vs '11.5', '455.57' vs '445.57', '1280n' vs '128n', and leading zeros ('0.00297' vs '0.000297').
   - Copy handwritten words/numbers literally as written.
4. If a part has no handwritten work, set "final_answer": "Not attempted" and "working_lines": [].
5. If work is crossed out, note "[CROSSED OUT: ...]" separately from non-crossed-out work.

OUTPUT STRICT JSON ONLY:
{{
  "question_number": {q_num},
  "parts_transcription": [
    {{
      "part_label": "(a)",
      "final_answer": "exact final answer written in ink, or 'Not attempted'",
      "working_lines": ["Line 1: ...", "Line 2: ..."]
    }}
  ]
}}
"""


def build_marking_messages(
    question_data: Dict[str, Any],
    locked_transcription: Optional[List[Dict[str, Any]]] = None,
    arithmetic_warnings: Optional[List[str]] = None,
    disputed_readings: Optional[Dict[str, List[str]]] = None,
    images_attached: bool = True,
) -> Tuple[str, str]:
    """
    Returns (system_prompt, user_prompt) with strict XML boundaries:
    - system_prompt holds the Examiner role, <mark_scheme>, Edexcel rules, and JSON schema.
    - user_prompt holds <question_stem>, <student_submission>, and alerts/disputes.
    This prevents the model from mistaking the mark scheme for the student's work.
    """
    q_info = question_data.get("question", question_data)
    q_num = q_info.get("question_number", 1)
    q_total = q_info.get("total_marks", 0)
    chapter = q_info.get("chapter_title", "General")
    stem = q_info.get("stem_md", "")
    parts = q_info.get("parts", [])

    sub_code = (question_data.get("paper", {}).get("subject_code") or "WST01").upper()
    concise_rules = _load_concise_rules(sub_code)

    rubric_payload = [
        {
            "part_label": p["part_label"],
            "marks_available": p["marks"],
            "command_word": p.get("command_word", ""),
            "text_md": p["text_md"],
            "target_answer": p.get("target_answer", ""),
            "accepted_forms": p.get("accepted_forms", []),
            "tolerance": p.get("tolerance", "exact"),
            "mark_scheme": p.get("mark_scheme", []),
        }
        for p in parts
    ]
    part_labels = [p["part_label"] for p in parts]

    system_prompt = f"""You are a Senior Pearson Edexcel Mathematics Examiner grading Question #{q_num} ({q_total} marks, {chapter}).

AUTHORITY BOUNDARY (CRITICAL — NEVER VIOLATE):
- Everything inside <mark_scheme> is the OFFICIAL ANSWER KEY you grade against — it is NEVER the student's work.
- Everything inside <student_submission> (and any attached student page images) is the CANDIDATE'S ATTEMPT.
- NEVER copy `target_answer` or mark scheme steps into `student_answer_detected` or `working_summary`.
- If a part in <student_submission> is `"Not attempted"` or has no handwritten work, you MUST award 0 marks (`"awarded": false` for all mark points) and set `"student_answer_detected": "Not attempted"`.

REQUIRED PART LABELS (OUTPUT ONE ENTRY PER LABEL IN THIS EXACT ORDER — NEVER MERGE OR RENAME SUB-PARTS):
{json.dumps(part_labels)}

<mark_scheme>
{json.dumps(rubric_payload, indent=2)}
</mark_scheme>
{concise_rules}
CRITICAL RULES (READ CAREFULLY):
1. VERBATIM INK FIRST — NEVER AUTO-CORRECT THE STUDENT:
   - Read EVERY handwritten digit, fraction, and line from TOP TO BOTTOM without skipping any line (especially the FIRST equation line, even if it has cancellations, small superscripts, or multiplier annotations like x2 / x8 written beside terms).
   - ARITHMETIC CONSISTENCY CHECK ON INK: Whenever you transcribe a calculation like `A ÷ B = C` (or `×`, `+`, `-`), mentally recompute `A ÷ B`. If your transcribed numbers do not match `C` (e.g. `91.55 ÷ 11.5 = 7.96 != 7.93`), RE-READ the ink of the divisor/numerator carefully (e.g. `11.55` vs `11.5`, `455.57` vs `445.57`, `0.25` vs `0.23`) instead of auto-correcting to the mark-scheme number.
   - Watch closely for S-shaped handwritten '5' vs '3' (e.g. 0.25 vs 0.23), single-digit slips (455.57 vs 445.57), and divisors (11.5 vs 11.55).
   - Transcribe ONLY what is literally written in ink (including margins/continuation pages) using clean mathematical notation (never output OCR noise like "0.2S/5"). NEVER invent intermediate equations or proportions (e.g. `30/144 = x/112.5`) from diagram labels if those equations do not appear in `working_lines` or literally on the page. Never invent conclusions (e.g. do NOT write "therefore 46 cars" if only "45.8" is written) and never copy target_answer if the student wrote a different number.
   - If a part is blank, set "student_answer_detected": "Not attempted", "working_summary": "No handwritten work shown.", "examiner_feedback": "Not attempted — no handwritten work shown.", and all mark points "awarded": false.

2. STRICT RUBRIC & GUIDANCE ENFORCEMENT:
   - Follow every mark point's "guidance" note literally.
   - "Show that": final answer is printed on the paper; all intermediate steps/products must be shown and the derived final value must match exactly (455.57 != 445.57 scores 0).
   - "must be an integer": if guidance requires an integer (e.g. 45 or 46) and the student stopped at a decimal like 45.8, award earned M marks ONLY and set A1 "awarded": false.
   - Multiple M1 marks & step blame (CRITICAL): First transcribe the student's working LINE BY LINE in `working_summary` (e.g., `Line 1: ... | Line 2: ...`). For multi-line algebra, find the FIRST line that differs algebraically from the line immediately above it, and name THAT exact line and transformation error (e.g., `Line 2 simplified (1/2 n - 1)*2 as (n - 1) instead of (n - 2)`). If your own feedback/reason states that the initial equation/setup is correct, you MUST set ALL setup M1 marks to `awarded: true` before marking later `dM1`/`A1` as `false`. FORBID claiming the student wrote or expanded an expression (such as `(n-1)(n-3)`) that does NOT appear in their actual lines, and NEVER blame later consistent lines for an earlier line's slip. NEVER let a Line 2+ slip retroactively forfeit an M1/B1 earned on Line 1.
   - Dependency & Tolerance: M0 -> A0; cso/A* requires all preceding M marks; match 'accepted_forms' when tolerance is 'awrt' or 'oe'.
   - Explicit Expression Required (NO Diagram Implication): NEVER award an M1 mark solely because coordinates/lengths are printed or copied onto a diagram — the specific mathematical expression/equation named in the mark scheme (e.g. X(X-3)) MUST appear explicitly in the student's handwritten working.
   - Feedback Consistency: Your strengths, weaknesses, and examiner_feedback MUST strictly match the marks actually awarded — never praise a part that lost marks, and never claim a student lost a mark for rounding/sig-figs on an M mark.
   - Strict ISW Rule: ISW ONLY ignores wrong working written AFTER a fully correct final answer. It NEVER rescues an incorrect value on the main equation line (e.g. '4/14 = 0.5' when 4/14 != 0.5).
   - No Premature-Rounding Forgiveness on A Marks: If an A mark requires `awrt X` and has NO `ft` note, NEVER write 'accepted here from rounded intermediate value' — it MUST round to `X` or score A0.
   - Specific, concise examiner_feedback (1–2 sentences, addressed to the student as "you"): MUST match the awarded marks and pinpoint (a) what you literally wrote, (b) the EXACT mistake/omission on that line (NEVER vague phrases like "algebraic error in simplification" or "likely slip", and NEVER write "Not attempted" if ANY handwritten line exists), and (c) the exact expected value/step from the mark scheme.
   - Detailed per-mark `reason` (CRITICAL): For EVERY entry in `mark_points_awarded`, output ONE entry per official `mark_scheme` item in exact order. Address the student ("you"), cite the exact `Line N` from `working_summary`, state what valid method/value was shown (if earned) OR the exact missing/wrong step AND the expected value/formula from `<mark_scheme>` (if lost). For `ft` marks state which earlier result was followed through; for `cso`/`A1*` state that complete correct working was required.

OUTPUT STRICT JSON ONLY:
{{
  "question_number": {q_num},
  "detected_work": true,
  "student_marks_awarded": number,
  "total_marks_available": {q_total},
  "parts_grading": [
    {{
      "part_label": "(a)",
      "marks_awarded": number,
      "marks_available": number,
      "student_answer_detected": "exact final answer seen in ink, or 'Not attempted'",
      "working_summary": "Line-by-line factual transcription of handwritten steps shown (e.g. 'Line 1: ... | Line 2: ...'), or 'No handwritten work shown.'",
      "mark_points_awarded": [
        {{
          "code": "B1",
          "awarded": true,
          "evidence_quote": "EXACT verbatim substring from <student_submission> proving this mark (empty string '' if not awarded)",
          "reason": "Exact reason for this mark citing 'Line N' and student vs expected value (e.g. 'You standardised using (508 - 502)/3 on Line 1.' or 'Expected 1 - 2 x 0.0228 = 0.9544; you subtracted P(Z < -2) giving 0.')"
        }}
      ],
      "examiner_feedback": "1-2 concise sentences strictly consistent with the awarded marks, using student vs expected values.",
      "is_correct": true
    }}
  ],
  "question_feedback": "Senior examiner diagnostic remark citing specific part(s) and exact slip(s).",
  "strengths": ["Q{q_num}(part): concise strength"],
  "common_pitfalls_observed": ["Q{q_num}(part): exact slip where marks were lost (empty [] if full marks)"]
}}"""

    user_sections = [
        f"Grade ONLY the candidate's attempt inside <student_submission> for Question #{q_num}.\n",
        f"<question_stem>\n{stem}\n</question_stem>",
    ]
    if locked_transcription:
        if images_attached:
            source_rule = (
                "Trust the transcribed DIGITS as the candidate's literal ink — NEVER silently alter a number "
                "(e.g. do NOT change 0.25 to 0.23 or 11.55 to 11.5) to match target_answer. "
                "Use the attached page images ONLY to resolve alerts/disputes, assess drawn work (diagrams/graphs/tables), "
                "and restore any skipped equation line."
            )
        else:
            source_rule = (
                "NO PAGE IMAGES ARE ATTACHED. Grade strictly from <student_submission>: never assume work that is not listed, "
                "never alter any transcribed number, and award 0 for any part marked 'Not attempted'."
            )
        user_sections.append(
            f"<student_submission>\n{json.dumps(locked_transcription, indent=2, ensure_ascii=False)}\n</student_submission>\n"
            f"INSTRUCTIONS FOR THIS SUBMISSION: {source_rule}"
        )
    else:
        user_sections.append(
            "<student_submission>\nRead the attached student page image(s) directly. If a part is blank, mark it 'Not attempted' with 0 marks.\n</student_submission>"
        )

    if arithmetic_warnings:
        user_sections.append(
            "ARITHMETIC CONSISTENCY ALERTS (RE-CHECK INK ON IMAGE FOR THESE LINES ONLY):\n"
            + "\n".join(f"- {w}" for w in arithmetic_warnings)
        )
    if disputed_readings:
        user_sections.append(
            "DISPUTED HANDWRITING (independent reads disagreed — inspect the image and use the reading the ink supports; "
            "if still ambiguous, apply benefit of doubt per Edexcel 'bod' and say so in examiner_feedback):\n"
            + "\n".join(f"- Part {lbl}: readings {json.dumps(vals, ensure_ascii=False)}" for lbl, vals in disputed_readings.items())
        )

    return system_prompt, "\n\n".join(user_sections)


def build_marking_prompt(
    question_data: Dict[str, Any],
    locked_transcription: Optional[List[Dict[str, Any]]] = None,
    arithmetic_warnings: Optional[List[str]] = None,
    disputed_readings: Optional[Dict[str, List[str]]] = None,
    images_attached: bool = True,
) -> str:
    """Single-string wrapper around build_marking_messages for legacy callers."""
    sys_p, usr_p = build_marking_messages(
        question_data,
        locked_transcription=locked_transcription,
        arithmetic_warnings=arithmetic_warnings,
        disputed_readings=disputed_readings,
        images_attached=images_attached,
    )
    return f"{sys_p}\n\n{usr_p}"
