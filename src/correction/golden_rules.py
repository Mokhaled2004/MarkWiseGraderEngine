"""Post-grading lightweight Golden Rule generator (text-only, cheapest model)."""

import asyncio
import json
import time
from typing import Any, Dict, List, Tuple

from src.config import settings
from src.correction.grader import call_vision_async

_SYSTEM_PROMPT = (
    "You are a concise Edexcel IAL Mathematics/Statistics examiner coach. "
    "For each lost-mark question part in the JSON input, write ONE specific, actionable "
    "'Golden Rule' (max 28 words) telling the student the exact habit, formula check, "
    "or method rule that would prevent losing those marks next time. "
    "Return valid JSON only: {\"golden_rules\": {\"<key>\": \"<golden rule>\"}}."
)


async def enrich_report_with_golden_rules(report: Dict[str, Any]) -> None:
    """
    Runs a single cheap text-only LLM pass after grading finishes to attach a
    tailored `golden_rule` to each lost-mark part (or omitted question).
    Non-fatal: any error or timeout leaves the graded report untouched.
    """
    questions = report.get("questions") or []
    targets: List[Tuple[str, Dict[str, Any], Dict[str, Any]]] = []

    for q in questions:
        if not isinstance(q, dict) or q.get("is_failed"):
            continue
        q_num = q.get("question_number", "?")
        topic = str(q.get("chapter_title") or "").strip()
        parts = q.get("parts") or []

        if parts:
            for idx, pt in enumerate(parts):
                if not isinstance(pt, dict):
                    continue
                avail = float(pt.get("marks_available") or pt.get("marks") or 0)
                awarded = float(pt.get("marks_awarded") or 0)
                if avail - awarded <= 0:
                    continue
                label = str(pt.get("part_label") or chr(97 + idx)).strip()
                key = f"Q{q_num}({label})"
                targets.append((
                    key,
                    pt,
                    {
                        "key": key,
                        "topic": topic,
                        "lost": round(avail - awarded, 2),
                        "feedback": str(pt.get("feedback") or pt.get("comment") or "")[:240],
                        "student_answer": str(pt.get("student_answer_detected") or "")[:120],
                        "working": str(pt.get("working_summary") or "")[:180],
                    },
                ))
        else:
            avail = float(q.get("total_marks") or 0)
            awarded = float(q.get("marks_awarded") or 0)
            if avail - awarded <= 0:
                continue
            key = f"Q{q_num}"
            targets.append((
                key,
                q,
                {
                    "key": key,
                    "topic": topic,
                    "lost": round(avail - awarded, 2),
                    "feedback": str(q.get("examiner_feedback") or "")[:240],
                },
            ))

    if not targets:
        return

    payload_items = [item for _, _, item in targets]
    prompt = (
        f"Paper: {report.get('paper_code', '')} — {report.get('paper_title', '')}\n"
        f"Lost-mark items:\n{json.dumps(payload_items, ensure_ascii=False)}\n\n"
        "Return JSON with key \"golden_rules\" mapping each item \"key\" to its 1-sentence Golden Rule."
    )

    t0 = time.perf_counter()
    try:
        gemini_disabled = bool(getattr(settings, "DISABLE_GEMINI", False))
        cheapest_models = [settings.GEMINI_GRADER_MODEL, "gemini-3-flash-preview"]
        result = await asyncio.wait_for(
            call_vision_async(
                images=[],
                prompt=prompt,
                enable_thinking=False,
                thinking_budget=0,
                temperature=0.2,
                prefer_gemini=not gemini_disabled,
                system_prompt=_SYSTEM_PROMPT,
                models_override=cheapest_models,
            ),
            timeout=60.0 if gemini_disabled else 25.0,
        )
        rules_map = result.get("golden_rules") if isinstance(result, dict) else None
        if not isinstance(rules_map, dict):
            return

        attached = 0
        for key, target_obj, _ in targets:
            rule = str(rules_map.get(key) or "").strip()
            if rule:
                target_obj["golden_rule"] = rule
                attached += 1

        usage = result.get("_token_usage") or {}
        if usage and isinstance(report.get("token_usage"), dict):
            tu = report["token_usage"]
            tu["prompt_tokens"] = int(tu.get("prompt_tokens", 0)) + int(usage.get("prompt_tokens", 0))
            tu["completion_tokens"] = int(tu.get("completion_tokens", 0)) + int(usage.get("completion_tokens", 0))
            tu["total_tokens"] = int(tu.get("total_tokens", 0)) + int(usage.get("total_tokens", 0))

        print(
            f"[Golden Rules] Attached {attached}/{len(targets)} tailored rule(s) "
            f"via {usage.get('model', 'text-model')} in {round(time.perf_counter() - t0, 2)}s"
        )
    except Exception as e:
        print(f"[Golden Rules] Skipped (non-fatal): {e}")
