import asyncio
import base64
import hashlib
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
import fitz  # PyMuPDF
import httpx

from src.config import settings
from src.correction.json_utils import extract_json_object as _extract_json_object
from src.correction.pdf_slicer import (
    render_page_thumbnails,
    slice_pages_as_list,
    slice_pages_for_question,
)
from src.correction.prompt_builder import (
    build_indexer_prompt,
    build_marking_messages,
    build_marking_prompt,
)
from src.correction.subjects import get_subject_adapter
from src.correction.rubric_auditor import (
    audit_and_enforce_rubric,
    calculate_grade,
    check_transcription_arithmetic,
)
from src.correction.transcription import transcribe_question
from src.correction.providers.nvidia_client import (
    NVIDIA_VISION_MODELS,
    nvidia_grade_vision,
    nvidia_index_pages,
)
from src.correction.providers.gemini_client import (
    ESCALATION_MODELS,
    GRADER_MODELS,
    INDEXER_MODELS,
    gemini_grade_vision,
    gemini_index_pages,
)
from src.correction.providers.openrouter_client import (
    OPENROUTER_VISION_MODELS,
    openrouter_grade_vision,
    openrouter_index_pages,
)
from src.correction.providers.groq_client import (
    GROQ_VISION_MODELS,
    groq_grade_vision,
    groq_index_pages,
)

# Bump whenever prompts, models, or rubric auditor logic changes to invalidate cached grades
GRADER_VERSION = "v2"
INDEXER_VERSION = "v2"
_GRADING_CACHE_DIR: Path = settings.DATA_DIR / "cache" / "grading"
_INDEXER_CACHE_DIR: Path = settings.DATA_DIR / "cache" / "indexer"

# Limit concurrent vision calls to avoid 503/429 burst spikes when grading 7+ questions
_VISION_SEMAPHORE: Optional[asyncio.Semaphore] = None


def _get_vision_semaphore() -> asyncio.Semaphore:
    global _VISION_SEMAPHORE
    if _VISION_SEMAPHORE is None:
        _VISION_SEMAPHORE = asyncio.Semaphore(max(1, int(getattr(settings, "VISION_MAX_CONCURRENCY", 15))))
    return _VISION_SEMAPHORE


def _indexer_cache_key(doc: fitz.Document, dpi: int) -> str:
    h = hashlib.sha256()
    h.update(f"{INDEXER_VERSION}|{dpi}|{len(doc)}|".encode())
    try:
        h.update(doc.tobytes(garbage=0, deflate=False))
    except Exception:
        for i in range(len(doc)):
            h.update(f"{i}:{doc[i].rect}".encode())
    return h.hexdigest()


def _grading_cache_key(
    img_list: List[bytes],
    question_data: Dict[str, Any],
    blank_parts: Optional[List[str]] = None,
) -> str:
    q_info = question_data.get("question", question_data)
    paper_id = str((question_data.get("paper") or {}).get("id") or "")
    q_num = q_info.get("question_number")
    h = hashlib.sha256()
    h.update(
        f"{GRADER_VERSION}|{settings.GEMINI_GRADER_MODEL}|{settings.GEMINI_ESCALATION_MODEL}|"
        f"{paper_id}|{q_num}|{sorted(blank_parts or [])}|".encode()
    )
    for im in img_list:
        h.update(hashlib.sha256(im).digest())
    return h.hexdigest()


def _read_json_cache(cache_dir: Path, key: str) -> Optional[Dict[str, Any]]:
    if not getattr(settings, "ENABLE_STUDENT_CACHE", False):
        return None
    p = cache_dir / f"{key}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write_json_cache(cache_dir: Path, key: str, payload: Dict[str, Any]) -> None:
    if not getattr(settings, "ENABLE_STUDENT_CACHE", False):
        return
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / f"{key}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
    except Exception:
        pass


async def index_pdf_pages_visually(
    doc: fitz.Document,
    dpi: int = 95,
    subject_code: str = "WST01",
    unit_code: str = "",
) -> Dict[int, List[int]]:
    """
    AI Visual Indexer orchestrator: renders page thumbnails (cached by PDF hash) and
    routes across Gemini (pinned when STRICT_GEMINI_ONLY=true) or fallback providers.
    """
    ikey = _indexer_cache_key(doc, dpi)
    cached_map = _read_json_cache(_INDEXER_CACHE_DIR, ikey)
    if cached_map:
        return {int(k): list(v) for k, v in cached_map.items()}

    thumbs = await asyncio.to_thread(render_page_thumbnails, doc, dpi=dpi, max_width=560)
    adapter = get_subject_adapter(subject_code, unit_code)
    assets = adapter.load_assets(subject_code, unit_code)
    prompt = adapter.build_indexer_prompt(assets)

    indexers = (
        (gemini_index_pages,)
        if (settings.STRICT_GEMINI_ONLY and settings.GEMINI_API_KEY and not settings.DISABLE_GEMINI)
        else (gemini_index_pages, nvidia_index_pages, openrouter_index_pages, groq_index_pages)
    )

    async with httpx.AsyncClient(timeout=90.0) as client:
        for indexer in indexers:
            q_to_pages = await indexer(client, thumbs, prompt)
            if q_to_pages is not None:
                _write_json_cache(_INDEXER_CACHE_DIR, ikey, {str(k): v for k, v in q_to_pages.items()})
                return q_to_pages

    raise RuntimeError(
        f"Visual Page Indexer failed on {len(doc)}-page PDF; cannot safely map questions."
    )


async def call_vision_async(
    images: Union[bytes, List[bytes]],
    prompt: str,
    mime_type: str = "image/jpeg",
    enable_thinking: bool = True,
    seed: int = 42,
    temperature: float = 0.0,
    prefer_gemini: bool = True,
    system_prompt: Optional[str] = None,
    thinking_budget: Optional[int] = None,
    models_override: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Main model orchestrator: uses pinned Gemini models when STRICT_GEMINI_ONLY=true
    (eliminating cross-provider score drift), or cascades through fallback providers.
    """
    img_list = images if isinstance(images, list) else [images]
    b64_imgs = [base64.b64encode(im).decode("utf-8") for im in img_list]
    last_error: Optional[str] = None
    sem = _get_vision_semaphore()

    if settings.STRICT_GEMINI_ONLY and settings.GEMINI_API_KEY and not settings.DISABLE_GEMINI:
        providers = (gemini_grade_vision,)
    else:
        providers = (
            (gemini_grade_vision, nvidia_grade_vision, openrouter_grade_vision, groq_grade_vision)
            if prefer_gemini
            else (nvidia_grade_vision, gemini_grade_vision, openrouter_grade_vision, groq_grade_vision)
        )

    eff_thinking = thinking_budget if thinking_budget is not None else (settings.GEMINI_THINKING_BUDGET if enable_thinking else 0)
    req_timeout = 90.0 if (enable_thinking or (eff_thinking and eff_thinking > 0)) else 55.0
    async with sem:
        for provider in providers:
            p_timeout = 35.0 if provider is openrouter_grade_vision else req_timeout
            async with httpx.AsyncClient(timeout=p_timeout) as client:
                t_prov = time.perf_counter()
                if provider is nvidia_grade_vision:
                    result, err = await provider(
                        client,
                        b64_imgs,
                        prompt,
                        mime_type,
                        enable_thinking=enable_thinking,
                        seed=seed,
                        temperature=temperature,
                        system_prompt=system_prompt,
                    )
                elif provider is gemini_grade_vision:
                    result, err = await provider(
                        client,
                        b64_imgs,
                        prompt,
                        mime_type,
                        temperature=temperature,
                        system_prompt=system_prompt,
                        seed=seed,
                        thinking_budget=eff_thinking,
                        models_override=models_override,
                    )
                else:
                    result, err = await provider(
                        client, b64_imgs, prompt, mime_type, system_prompt=system_prompt
                    )
                elapsed_s = round(time.perf_counter() - t_prov, 2)
                if result is not None:
                    used_model = (result.get("_token_usage") or {}).get("model") or provider.__name__
                    print(f"[Timer] {provider.__name__} ({used_model}) succeeded in {elapsed_s}s")
                    return result
                print(f"[Timer] {provider.__name__} failed in {elapsed_s}s: {str(err)[:90]}")
                if err:
                    last_error = err

    raise RuntimeError(f"All vision models failed. Last error: {last_error}")


# Backward-compatible aliases
call_gemini_vision_async = call_vision_async


def call_gemini_vision(images: Union[bytes, List[bytes]], prompt: str, schema_description: str = "") -> Dict[str, Any]:
    """Synchronous wrapper for call_vision_async."""
    return asyncio.run(call_vision_async(images, prompt))


_VISUAL_KEYWORDS = (
    "diagram", "tree", "histogram", "graph", "sketch", "draw", "plot", "box plot",
    "venn", "label", "shade", "complete the table", "scatter", "stem and leaf", "cumulative frequency",
)


def question_requires_visual(question_data: Dict[str, Any]) -> bool:
    """True if any part asks the candidate to draw/complete something that text cannot capture."""
    q_info = question_data.get("question", question_data)
    for p in q_info.get("parts", []):
        text = f"{p.get('text_md', '')} {p.get('command_word', '')}".lower()
        if any(k in text for k in _VISUAL_KEYWORDS):
            return True
    return False


def _merge_tokens(*usages: Dict[str, Any]) -> Dict[str, Any]:
    out = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "model": None}
    for u in usages:
        if not u:
            continue
        out["prompt_tokens"] += int(u.get("prompt_tokens", 0) or 0)
        out["completion_tokens"] += int(u.get("completion_tokens", 0) or 0)
        out["total_tokens"] += int(u.get("total_tokens", 0) or 0)
        out["model"] = out["model"] or u.get("model")
    return out


def _needs_pro_escalation(
    question_data: Dict[str, Any],
    disputed: Dict[str, List[str]],
    arithmetic_warnings: List[str],
) -> bool:
    """Escalate Stage 2 to gemini-2.5-pro only for disputed ink, arithmetic alerts, or high-mark Show-that parts."""
    if disputed or arithmetic_warnings:
        return True
    q_info = question_data.get("question", question_data)
    for p in q_info.get("parts", []):
        is_st = p.get("command_word") == "Show that" or any(
            "*" in str(m.get("code", "")) for m in (p.get("mark_scheme") or [])
        )
        if is_st and int(p.get("marks", 0) or 0) >= 4:
            return True
    return False


async def grade_question_from_image_async(
    images: Union[bytes, List[bytes]],
    question_data: Dict[str, Any],
    blank_parts: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Grading pipeline for one question:
      Stage 0  Full audited-question content-hash cache (100% repeatable same-PDF grading).
      Stage 1  Blind transcription (cached by content hash, 2-pass vote, tie-breaker on disagreement).
      Stage 2  Deterministic arithmetic consistency check on the transcription.
      Stage 3  Examiner marking with Thinking ON (gemini-2.5-flash, escalating to gemini-2.5-pro on hard/disputed parts).
      Stage 4  Deterministic rubric audit + manual-review flags.
    """
    img_list = images if isinstance(images, list) else [images]
    q_num = question_data.get("question", question_data).get("question_number")

    # Stage 0: Full audited-question cache for 100% same-PDF repeatability
    gkey = _grading_cache_key(img_list, question_data, blank_parts)
    cached_grade = _read_json_cache(_GRADING_CACHE_DIR, gkey)
    if cached_grade is not None:
        print(f"[MarkWise Grader] Q{q_num}: exact cache hit ({gkey[:10]}) — 0 tokens used.")
        cached_grade["_pipeline"] = {
            **(cached_grade.get("_pipeline") or {}),
            "grading_cached": True,
        }
        return cached_grade

    t_q_start = time.perf_counter()

    t_s1 = time.perf_counter()
    t = await transcribe_question(img_list, question_data, call_vision_async)
    stage1_s = round(time.perf_counter() - t_s1, 2)
    locked = t.parts
    if blank_parts:
        blank_set = set(blank_parts)
        if locked:
            for lp in locked:
                if lp.get("part_label") in blank_set:
                    lp["final_answer"] = "Not attempted"
                    lp["working_lines"] = []
        else:
            q_info_b = question_data.get("question", question_data)
            locked = [
                {
                    "part_label": p.get("part_label", ""),
                    "final_answer": "Not attempted",
                    "working_lines": [],
                }
                for p in q_info_b.get("parts", [])
                if p.get("part_label") in blank_set
            ]
    arithmetic_warnings = check_transcription_arithmetic(locked) if locked else []

    attach_images = (
        locked is None
        or bool(arithmetic_warnings)
        or bool(t.disputed)
        or question_requires_visual(question_data)
    )
    q_num = question_data.get("question", question_data).get("question_number")

    # If Stage 1 blind OCR confirmed EVERY part is completely blank (and no diagram needs visual check),
    # skip Stage 2 LLM so it can never hallucinate the mark scheme as the student's work.
    _blank_tokens = {"not attempted", "none", "blank", "n/a", "no work", "no work shown", "unattempted", ""}
    if locked and not question_requires_visual(question_data):
        all_blank = all(
            str(p.get("final_answer", "")).strip().lower() in _blank_tokens and not p.get("working_lines")
            for p in locked
        )
        if all_blank:
            print(f"[MarkWise Grader] Q{q_num}: all parts blank in Stage 1 — skipping Stage 2 (0 marks).")
            q_info = question_data.get("question", question_data)
            parts_zero = [
                {
                    "part_label": p.get("part_label", ""),
                    "marks_awarded": 0,
                    "marks_available": int(p.get("marks", 0)),
                    "student_answer_detected": "Not attempted",
                    "working_summary": "No handwritten work shown.",
                    "mark_points_awarded": [
                        {"code": str(m.get("code") or m.get("mark_type") or m.get("mark_code") or "M1"), "awarded": False, "reason": "No handwritten work shown."}
                        for m in (p.get("mark_scheme") or [])
                    ],
                    "examiner_feedback": "Not attempted — no handwritten work shown.",
                    "is_correct": False,
                }
                for p in q_info.get("parts", [])
            ]
            return {
                "question_number": q_num,
                "detected_work": False,
                "student_marks_awarded": 0,
                "total_marks_available": int(q_info.get("total_marks", sum(p.get("marks", 0) for p in q_info.get("parts", [])))),
                "parts_grading": parts_zero,
                "question_feedback": "Question not attempted — no handwritten work shown.",
                "strengths": [],
                "common_pitfalls_observed": [],
                "needs_manual_review": False,
                "review_notes": [],
                "_token_usage": t.token_usage,
                "_pipeline": {
                    "transcription_cached": t.from_cache,
                    "transcription_passes": t.passes_run,
                    "marking_mode": "skipped_blank",
                },
            }

    paper_meta = question_data.get("paper", {}) if isinstance(question_data, dict) else {}
    sub_code = str(paper_meta.get("subject_code") or "WST01")
    unit_code = str(paper_meta.get("unit_code") or sub_code)
    adapter = get_subject_adapter(sub_code, unit_code)
    assets = adapter.load_assets(sub_code, unit_code)
    if adapter.requires_vision(question_data):
        attach_images = True

    escalate_pro = _needs_pro_escalation(question_data, t.disputed, arithmetic_warnings)
    stage2_models = ESCALATION_MODELS if escalate_pro else GRADER_MODELS
    print(
        f"[MarkWise Grader] Q{q_num} [{adapter.subject_family}]: marking "
        f"{'WITH page images' if attach_images else 'TEXT-ONLY'} "
        f"[{'PRO-ESCALATED' if escalate_pro else 'FLASH-THINKING'}] "
        f"(transcription {'cached' if t.from_cache else f'{t.passes_run} pass(es)'}"
        f"{', disputed ' + str(list(t.disputed)) if t.disputed else ''}"
        f"{', arithmetic alerts ' + str(len(arithmetic_warnings)) if arithmetic_warnings else ''})."
    )

    sys_prompt, usr_prompt = adapter.build_marking_messages(
        question_data,
        assets,
        locked_transcription=locked,
        arithmetic_warnings=arithmetic_warnings,
        disputed_readings=t.disputed,
        images_attached=attach_images,
    )
    t_s2 = time.perf_counter()
    raw_eval = await call_vision_async(
        img_list if attach_images else [],
        usr_prompt,
        mime_type="image/jpeg",
        enable_thinking=True,
        thinking_budget=settings.GEMINI_THINKING_BUDGET,
        models_override=stage2_models,
        system_prompt=sys_prompt,
    )
    stage2_s = round(time.perf_counter() - t_s2, 2)

    # Normalize alternate list keys & retry with escalation model if Gemini omitted parts_grading
    def _normalize_parts_key(ev: Dict[str, Any]) -> None:
        if not ev.get("parts_grading"):
            alt = ev.get("parts") or ev.get("part_evaluations") or ev.get("evaluations")
            if isinstance(alt, list) and alt:
                ev["parts_grading"] = alt

    _normalize_parts_key(raw_eval)
    official_parts_q = (question_data.get("question", question_data) or {}).get("parts") or []
    if official_parts_q and not raw_eval.get("parts_grading"):
        expected_labels = [p.get("part_label") for p in official_parts_q]
        print(f"[MarkWise Grader] Q{q_num}: empty parts_grading (keys={list(raw_eval.keys())}) — targeted retry with escalation model.")
        empty_retry_prompt = (
            f"{usr_prompt}\n\n"
            f"<CORRECTION_NOTICE>\n"
            f"Your previous response omitted 'parts_grading'. You MUST return a JSON object containing "
            f"'parts_grading' with ALL {len(expected_labels)} parts: {expected_labels}.\n"
            f"</CORRECTION_NOTICE>"
        )
        retry_eval = await call_vision_async(
            img_list,
            empty_retry_prompt,
            mime_type="image/jpeg",
            enable_thinking=True,
            thinking_budget=settings.GEMINI_THINKING_BUDGET,
            models_override=ESCALATION_MODELS,
            system_prompt=sys_prompt,
        )
        _normalize_parts_key(retry_eval)
        retry_eval["_token_usage"] = _merge_tokens(
            raw_eval.get("_token_usage") or {}, retry_eval.get("_token_usage") or {}
        )
        raw_eval = retry_eval

    # Guard against Stage 2 falsely returning "Not attempted" on a part that Stage 1 transcribed:
    if locked:
        _blank = {"not attempted", "none", "blank", "n/a", "no work", "no work shown", "unattempted", ""}
        locked_by_lbl = {str(p.get("part_label", "")): p for p in locked if isinstance(p, dict)}
        attempted_labels = {
            lbl
            for lbl, p in locked_by_lbl.items()
            if str(p.get("final_answer", "")).strip().lower() not in _blank or p.get("working_lines")
        }
        false_blanks = [
            str(pe.get("part_label", ""))
            for pe in raw_eval.get("parts_grading", [])
            if str(pe.get("part_label", "")) in attempted_labels
            and str(pe.get("student_answer_detected", "")).strip().lower() in _blank
        ]
        if false_blanks:
            print(f"[MarkWise Grader] Q{q_num}: Stage 2 falsely returned blank for {false_blanks} — targeted retry with images.")
            correction_lines = "\n".join(
                f"- Part {lbl}: final_answer={locked_by_lbl[lbl].get('final_answer')!r}, working_lines={locked_by_lbl[lbl].get('working_lines')!r}"
                for lbl in false_blanks
                if lbl in locked_by_lbl
            )
            retry_prompt = (
                f"{usr_prompt}\n\n"
                f"<CORRECTION_NOTICE>\n"
                f"Your previous response falsely marked {false_blanks} as 'Not attempted', but Stage 1 OCR confirmed handwritten work:\n"
                f"{correction_lines}\n"
                f"You MUST grade these parts using the transcribed lines and attached page images. Do NOT output 'Not attempted' for them.\n"
                f"</CORRECTION_NOTICE>"
            )
            retry_eval = await call_vision_async(
                img_list,
                retry_prompt,
                mime_type="image/jpeg",
                enable_thinking=True,
                thinking_budget=settings.GEMINI_THINKING_BUDGET,
                models_override=ESCALATION_MODELS,
                system_prompt=sys_prompt,
            )
            retry_eval["_token_usage"] = _merge_tokens(
                raw_eval.get("_token_usage") or {}, retry_eval.get("_token_usage") or {}
            )
            raw_eval = retry_eval

    raw_eval["_token_usage"] = _merge_tokens(raw_eval.get("_token_usage") or {}, t.token_usage)

    t_aud = time.perf_counter()
    audited = audit_and_enforce_rubric(raw_eval, question_data, locked_transcription=locked)
    audit_s = round(time.perf_counter() - t_aud, 2)
    total_s = round(time.perf_counter() - t_q_start, 2)
    print(f"[Timer] Q{q_num}: stage1={stage1_s}s ({'cache' if t.from_cache else f'{t.passes_run}p'}) | stage2={stage2_s}s ({'vision' if attach_images else 'text'}) | audit={audit_s}s | total={total_s}s")

    # Manual-review flags: unresolved transcription disagreements are never silently trusted.
    review_notes: List[str] = []
    for part_eval in audited.get("parts_grading", []):
        label = str(part_eval.get("part_label", ""))
        if label in t.disputed:
            readings = " vs ".join(f"'{r}'" for r in t.disputed[label])
            note = f"Q{q_num}{label}: handwriting read inconsistently ({readings}) — verify ink manually."
            part_eval["needs_manual_review"] = True
            part_eval["review_note"] = note
            review_notes.append(note)
    audited["needs_manual_review"] = bool(review_notes)
    audited["review_notes"] = review_notes
    audited["_pipeline"] = {
        "transcription_cached": t.from_cache,
        "transcription_passes": t.passes_run,
        "grading_cached": False,
        "escalated_pro": escalate_pro,
        "marking_mode": "vision" if attach_images else "text",
        "timings_s": {"stage1": stage1_s, "stage2": stage2_s, "audit": audit_s, "total": total_s},
    }
    _write_json_cache(_GRADING_CACHE_DIR, gkey, audited)
    return audited


def grade_question_from_image(image_bytes: bytes, question_data: Dict[str, Any]) -> Dict[str, Any]:
    """Grades a student's handwritten response and audits mark consistency."""
    prompt = build_marking_prompt(question_data)
    raw_eval = call_gemini_vision(image_bytes, prompt)
    return audit_and_enforce_rubric(raw_eval, question_data)


__all__ = [
    "NVIDIA_VISION_MODELS",
    "GRADER_MODELS",
    "INDEXER_MODELS",
    "OPENROUTER_VISION_MODELS",
    "GROQ_VISION_MODELS",
    "slice_pages_for_question",
    "slice_pages_as_list",
    "index_pdf_pages_visually",
    "call_vision_async",
    "call_gemini_vision_async",
    "call_gemini_vision",
    "build_marking_prompt",
    "audit_and_enforce_rubric",
    "grade_question_from_image_async",
    "grade_question_from_image",
    "calculate_grade",
    "_extract_json_object",
]
