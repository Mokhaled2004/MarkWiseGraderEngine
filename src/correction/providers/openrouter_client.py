import asyncio
import base64
from typing import Any, Dict, List, Optional, Tuple, Union
import httpx
from src.config import settings
from src.correction.json_utils import extract_json_object

OPENROUTER_VISION_MODELS = [
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "particle-ai/particle-1:free",
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "inclusionai/ling-3.2-flash:free",
]


async def openrouter_index_pages(
    client: httpx.AsyncClient,
    thumbs: List[bytes],
    prompt: str,
) -> Optional[Dict[int, List[int]]]:
    """Indexes PDF page thumbnails using OpenRouter Vision models."""
    or_key = getattr(settings, "OPENROUTER_API_KEY", "")
    if not or_key:
        return None

    or_parts: List[Dict[str, Any]] = []
    for i, t in enumerate(thumbs):
        b64 = base64.b64encode(t).decode("utf-8")
        or_parts.append({"type": "text", "text": f"--- PAGE {i+1} ---"})
        or_parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    or_parts.append({"type": "text", "text": prompt})

    for or_model in OPENROUTER_VISION_MODELS:
        try:
            print(f"[Visual Indexer OpenRouter] Indexing with {or_model}...")
            or_resp = await client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                json={
                    "model": or_model,
                    "messages": [{"role": "user", "content": or_parts}],
                    "temperature": 0.0,
                    "top_p": 1.0,
                    "seed": 42,
                },
                headers={
                    "Authorization": f"Bearer {or_key}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "http://localhost:3000",
                    "X-Title": "MarkWise",
                },
            )
            if or_resp.status_code != 200:
                print(f"[Visual Indexer OpenRouter] {or_model} HTTP {or_resp.status_code}")
                continue
            or_text = (or_resp.json().get("choices") or [{}])[0].get("message", {}).get("content")
            if not or_text or not str(or_text).strip():
                continue
            data = extract_json_object(str(or_text))
            q_to_pages: Dict[int, List[int]] = {q: [] for q in range(1, 8)}
            for item in data.get("pages", []):
                q = item.get("detected_question")
                p = item.get("page_number")
                if q and isinstance(q, int) and 1 <= q <= 7 and p:
                    q_to_pages[q].append(p)
            return q_to_pages
        except Exception as oe:
            print(f"[Visual Indexer OpenRouter] {or_model} failed: {oe}")
            continue
    return None


async def openrouter_grade_vision(
    client: httpx.AsyncClient,
    b64_imgs: Union[str, List[str]],
    prompt: str,
    mime_type: str = "image/jpeg",
    system_prompt: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Grades a single question (one or more page images) via OpenRouter Vision models."""
    or_key = getattr(settings, "OPENROUTER_API_KEY", "")
    if not or_key:
        return None, None

    img_list = b64_imgs if isinstance(b64_imgs, list) else [b64_imgs]
    content_parts: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
    for idx, b64_img in enumerate(img_list):
        if len(img_list) > 1:
            content_parts.append({"type": "text", "text": f"--- STUDENT PAGE {idx + 1} ---"})
        content_parts.append(
            {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64_img}"}}
        )

    last_error: Optional[str] = None
    for or_model in OPENROUTER_VISION_MODELS:
        for or_attempt in range(1, 3):
            try:
                print(f"[OpenRouter] Grading with {or_model} ({len(img_list)} page(s), attempt {or_attempt}/2)...")
                messages: List[Dict[str, Any]] = []
                if system_prompt:
                    messages.append({"role": "system", "content": system_prompt})
                messages.append({"role": "user", "content": content_parts})
                or_payload = {
                    "model": or_model,
                    "messages": messages,
                    "temperature": 0.0,
                    "top_p": 1.0,
                    "seed": 42,
                }
                or_resp = await client.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    json=or_payload,
                    headers={
                        "Authorization": f"Bearer {or_key}",
                        "Content-Type": "application/json",
                        "HTTP-Referer": "http://localhost:3000",
                        "X-Title": "MarkWise",
                    },
                )
                if or_resp.status_code == 200:
                    or_json = or_resp.json()
                    or_text = (or_json.get("choices") or [{}])[0].get("message", {}).get("content")
                    if not or_text or not str(or_text).strip():
                        raise ValueError("Empty response content from OpenRouter")
                    parsed_or = extract_json_object(str(or_text))
                    or_u = or_json.get("usage") or {}
                    parsed_or["_token_usage"] = {
                        "prompt_tokens": int(or_u.get("prompt_tokens", 0) or 0),
                        "completion_tokens": int(or_u.get("completion_tokens", 0) or 0),
                        "total_tokens": int(or_u.get("total_tokens", 0) or 0),
                        "model": or_model,
                    }
                    return parsed_or, None
                last_error = f"OpenRouter HTTP {or_resp.status_code}: {or_resp.text[:200]}"
                print(f"[OpenRouter] {or_model} returned HTTP {or_resp.status_code}: {or_resp.text[:140]}")
                if or_resp.status_code in (429, 503, 502) and or_attempt == 1:
                    await asyncio.sleep(2.0)
                    continue
                break
            except Exception as oe:
                last_error = f"OpenRouter error: {oe}"
                print(f"[OpenRouter] {or_model} failed: {oe}")
                break
    return None, last_error
