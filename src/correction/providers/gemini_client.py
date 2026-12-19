import asyncio
from src.core.usage_logger import schedule_usage_log
import base64
import json
import random
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Tuple, Union
import httpx
from src.config import settings
from src.correction.json_utils import extract_json_object
from src.correction.providers.health_router import (
    filter_healthy_models,
    is_model_available,
    pick_gemini_api_key,
    record_model_overload,
    record_model_success,
)

GRADER_MODELS = [
    settings.GEMINI_GRADER_MODEL,
    "gemini-3-flash-preview",
    "gemini-3.5-flash",
]

ESCALATION_MODELS = [
    settings.GEMINI_ESCALATION_MODEL,
    "gemini-3-flash-preview",
    "gemini-3.5-flash",
]

INDEXER_MODELS = [
    settings.GEMINI_INDEXER_MODEL,
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3-flash-preview",
]


def _backoff_delay(attempt: int) -> float:
    """Exponential backoff with jitter for transient 503/429/network retries."""
    return min(4.0, (1.5 ** (attempt - 1)) * 0.8 + random.uniform(0.1, 0.4))


def _dedupe_models(models: List[str]) -> List[str]:
    seen = set()
    out = []
    for m in models:
        if m and m not in seen:
            seen.add(m)
            out.append(m)
    return out


def _extract_candidate_text(raw_resp: Dict[str, Any]) -> str:
    """Extracts the final non-thought text part from a Gemini generateContent response."""
    cand_parts = (
        raw_resp.get("candidates", [{}])[0]
        .get("content", {})
        .get("parts", [])
    )
    for part in reversed(cand_parts):
        if isinstance(part, dict) and "text" in part and not part.get("thought"):
            return str(part["text"])
    for part in reversed(cand_parts):
        if isinstance(part, dict) and "text" in part:
            return str(part["text"])
    return ""

# Sliding-window RPM rate limiter configured via GEMINI_MAX_RPM (0 disables client-side pacing)
GEMINI_MAX_RPM = int(getattr(settings, "GEMINI_MAX_RPM", 150))
GEMINI_WINDOW_SEC = 61.0
_GEMINI_REQ_TIMES: Deque[float] = deque()
_GEMINI_RPM_LOCK: Optional[asyncio.Lock] = None


def _get_rpm_lock() -> asyncio.Lock:
    global _GEMINI_RPM_LOCK
    if _GEMINI_RPM_LOCK is None:
        _GEMINI_RPM_LOCK = asyncio.Lock()
    return _GEMINI_RPM_LOCK


async def _acquire_gemini_rpm_slot(
    max_rpm: Optional[int] = None, window_sec: float = GEMINI_WINDOW_SEC
) -> None:
    """Paces Gemini requests to <= max_rpm per rolling minute window, waiting cleanly if full."""
    eff_rpm = GEMINI_MAX_RPM if max_rpm is None else max_rpm
    if eff_rpm <= 0:
        return
    lock = _get_rpm_lock()
    while True:
        wait_for = 0.0
        async with lock:
            now = time.monotonic()
            while _GEMINI_REQ_TIMES and (now - _GEMINI_REQ_TIMES[0]) >= window_sec:
                _GEMINI_REQ_TIMES.popleft()
            if len(_GEMINI_REQ_TIMES) < eff_rpm:
                _GEMINI_REQ_TIMES.append(now)
                return
            wait_for = window_sec - (now - _GEMINI_REQ_TIMES[0]) + 0.05
        if wait_for > 0:
            print(f"[Gemini RateLimiter] {eff_rpm} RPM reached — waiting {wait_for:.1f}s for next minute slot...")
            await asyncio.sleep(wait_for)


async def gemini_index_pages(
    client: httpx.AsyncClient,
    thumbs: List[bytes],
    prompt: str,
) -> Optional[Dict[int, List[int]]]:
    """Indexes PDF page thumbnails in 6-page batches using Google Gemini Vision API."""
    api_key = pick_gemini_api_key(getattr(settings, "GEMINI_API_KEY", ""))
    if not api_key or getattr(settings, "DISABLE_GEMINI", False):
        return None

    chunk_size = 6

    async def _index_chunk(offset: int, chunk_thumbs: List[bytes]) -> Optional[Dict[int, List[int]]]:
        parts: List[Dict[str, Any]] = []
        for i, t in enumerate(chunk_thumbs):
            b64 = base64.b64encode(t).decode("utf-8")
            parts.append({"text": f"--- PAGE {offset + i + 1} ---"})
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64}})
        parts.append({"text": prompt})

        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "response_mime_type": "application/json",
                "temperature": 0.0,
                "topP": 1.0,
                "topK": 1,
            },
        }

        idx_models = filter_healthy_models(_dedupe_models(INDEXER_MODELS))
        for model in idx_models:
            req_key = pick_gemini_api_key(api_key)
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={req_key}"
            gen_cfg = dict(payload["generationConfig"])
            if "flash-lite" in model.lower():
                gen_cfg.pop("thinkingConfig", None)
            for attempt in range(1, 4):
                try:
                    await _acquire_gemini_rpm_slot()
                    resp = await client.post(
                        url,
                        json={"contents": [{"parts": parts}], "generationConfig": gen_cfg},
                        headers={"Content-Type": "application/json"},
                    )
                    if resp.status_code == 200:
                        record_model_success(model)
                        raw_json = resp.json()
                        schedule_usage_log(model, raw_json.get("usageMetadata") or {}, call_type="visual_indexer")
                        text = _extract_candidate_text(raw_json)
                        data = extract_json_object(text)
                        chunk_map: Dict[int, List[int]] = {q: [] for q in range(1, 12)}
                        for item in data.get("pages", []):
                            q = item.get("detected_question")
                            p = item.get("page_number")
                            if q and isinstance(q, int) and 1 <= q <= 11 and p:
                                chunk_map[q].append(int(p))
                        return chunk_map

                    print(f"[Visual Indexer] {model} attempt {attempt}/4 HTTP {resp.status_code}: {resp.text[:160]}")
                    if resp.status_code == 400 and ("topK" in gen_cfg or "topP" in gen_cfg):
                        gen_cfg.pop("topK", None)
                        gen_cfg.pop("topP", None)
                        continue
                    if resp.status_code == 503:
                        record_model_overload(model)
                        if not is_model_available(model):
                            break
                        if attempt >= 2 and model != idx_models[-1]:
                            break
                    if resp.status_code in (429, 500, 502, 503) and attempt < 3:
                        await asyncio.sleep(_backoff_delay(attempt))
                        continue
                    break
                except Exception as e:
                    print(f"[Visual Indexer fallback] Model {model} attempt {attempt}/3 failed: {type(e).__name__}: {e}")
                    if attempt >= 2 and model != idx_models[-1]:
                        break
                    if attempt < 3:
                        await asyncio.sleep(_backoff_delay(attempt))
                        continue
                    break
        return None

    batches = [
        _index_chunk(off, thumbs[off : off + chunk_size])
        for off in range(0, len(thumbs), chunk_size)
    ]
    results = await asyncio.gather(*batches)
    if any(r is None for r in results):
        return None

    merged: Dict[int, List[int]] = {q: [] for q in range(1, 12)}
    for r in results:
        if not r:
            continue
        for q, pages in r.items():
            merged.setdefault(q, []).extend(pages)
    for q in merged:
        merged[q] = sorted(set(merged[q]))
    return merged


async def gemini_grade_vision(
    client: httpx.AsyncClient,
    b64_imgs: Union[str, List[str]],
    prompt: str,
    mime_type: str = "image/jpeg",
    temperature: float = 0.0,
    system_prompt: Optional[str] = None,
    seed: int = 42,
    thinking_budget: Optional[int] = None,
    models_override: Optional[List[str]] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Grades a single question (one or more page images) via Google Gemini Vision API."""
    api_key = pick_gemini_api_key(getattr(settings, "GEMINI_API_KEY", ""))
    if not api_key or getattr(settings, "DISABLE_GEMINI", False):
        return None, None

    img_list = b64_imgs if isinstance(b64_imgs, list) else [b64_imgs]
    parts: List[Dict[str, Any]] = []
    for idx, b64_img in enumerate(img_list):
        if len(img_list) > 1:
            parts.append({"text": f"--- STUDENT PAGE {idx + 1} ---"})
        parts.append({"inline_data": {"mime_type": mime_type, "data": b64_img}})
    parts.append({"text": prompt})

    gen_config: Dict[str, Any] = {
        "response_mime_type": "application/json",
        "temperature": temperature,
        "topP": 1.0,
        "seed": seed,
        "maxOutputTokens": 8192,
    }
    if temperature == 0.0:
        gen_config["topK"] = 1
    if thinking_budget is not None and thinking_budget >= 0:
        gen_config["thinkingConfig"] = {"thinkingBudget": int(thinking_budget)}

    payload: Dict[str, Any] = {
        "contents": [{"parts": parts}],
        "generationConfig": gen_config,
    }
    if system_prompt:
        payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}

    model_list = filter_healthy_models(_dedupe_models(models_override or GRADER_MODELS))
    last_error: Optional[str] = None
    for model in model_list:
        req_key = pick_gemini_api_key(api_key)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={req_key}"
        model_gen_config = dict(gen_config)
        if "flash-lite" in model.lower():
            model_gen_config.pop("thinkingConfig", None)

        for attempt in range(1, 5):
            model_payload = {**payload, "generationConfig": model_gen_config}
            try:
                await _acquire_gemini_rpm_slot()
                resp = await client.post(url, json=model_payload, headers={"Content-Type": "application/json"})
                if resp.status_code == 200:
                    record_model_success(model)
                    raw_resp = resp.json()
                    text = _extract_candidate_text(raw_resp)
                    parsed = extract_json_object(text)
                    u_meta = raw_resp.get("usageMetadata") or {}
                    schedule_usage_log(model, u_meta, call_type="vision")
                    parsed["_token_usage"] = {
                        "prompt_tokens": int(u_meta.get("promptTokenCount", 0) or 0),
                        "completion_tokens": int(u_meta.get("candidatesTokenCount", 0) or 0),
                        "thoughts_tokens": int(u_meta.get("thoughtsTokenCount", 0) or 0),
                        "total_tokens": int(u_meta.get("totalTokenCount", 0) or 0),
                        "model": model,
                    }
                    return parsed, None

                err_text = resp.text[:200]
                last_error = f"HTTP {resp.status_code}: {err_text}"
                print(f"[Gemini retry] Model {model} attempt {attempt}/4 returned HTTP {resp.status_code}: {err_text[:100]}")

                if resp.status_code == 429:
                    if attempt < 4:
                        await asyncio.sleep(_backoff_delay(attempt))
                        continue
                    print(f"[Model Cascade] Rate/quota limit on {model}. Failing over...")
                    break

                if resp.status_code == 400:
                    if "thinkingConfig" in model_gen_config:
                        model_gen_config.pop("thinkingConfig", None)
                        continue
                    if "seed" in model_gen_config or "topK" in model_gen_config:
                        model_gen_config.pop("seed", None)
                        model_gen_config.pop("topK", None)
                        continue

                if resp.status_code == 503:
                    record_model_overload(model)
                    if not is_model_available(model):
                        break
                    # Fast-failover to fallback model after 2x 503 instead of burning 4 slow retries
                    if attempt >= 2 and model != model_list[-1]:
                        break

                if resp.status_code in (503, 500, 502) and attempt < 4:
                    await asyncio.sleep(_backoff_delay(attempt))
                    continue
                break
            except (json.JSONDecodeError, ValueError) as e:
                last_error = str(e)
                print(f"[Gemini retry] Model {model} attempt {attempt}/4 returned invalid JSON: {e}.")
                if attempt < 4:
                    await asyncio.sleep(0.8 * attempt)
                    continue
                break
            except (httpx.TimeoutException, httpx.NetworkError) as e:
                last_error = str(e)
                print(f"[Gemini retry] Model {model} attempt {attempt}/4 connection issue: {e}.")
                if attempt >= 2 and model != model_list[-1]:
                    break
                if attempt < 4:
                    await asyncio.sleep(_backoff_delay(attempt))
                    continue
                break
            except Exception as e:
                last_error = str(e)
                break
    return None, last_error


async def smoke_test_gemini_model(models: Optional[List[str]] = None) -> bool:
    """
    Lightweight 1-token smoke test before resuming deferred grading jobs.
    Returns True if at least one strong Gemini model responds HTTP 200.
    """
    api_key = pick_gemini_api_key(getattr(settings, "GEMINI_API_KEY", ""))
    if not api_key or getattr(settings, "DISABLE_GEMINI", False):
        return False

    candidates = _dedupe_models(models or [settings.GEMINI_GRADER_MODEL, "gemini-3-flash-preview", "gemini-3.5-flash"])
    async with httpx.AsyncClient(timeout=10.0) as client:
        for model in candidates:
            req_key = pick_gemini_api_key(api_key)
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={req_key}"
            body = {
                "contents": [{"parts": [{"text": "Reply with OK"}]}],
                "generationConfig": {"temperature": 0.0, "maxOutputTokens": 4},
            }
            try:
                resp = await client.post(url, json=body, headers={"Content-Type": "application/json"})
                if resp.status_code == 200:
                    record_model_success(model)
                    return True
                if resp.status_code == 503:
                    record_model_overload(model)
            except Exception:
                continue
    return False
