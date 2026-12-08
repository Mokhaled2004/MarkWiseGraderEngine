import base64
from typing import Any, Dict, List, Optional, Tuple, Union
import httpx
from src.config import settings
from src.correction.json_utils import extract_json_object

GROQ_VISION_MODELS = [
    "meta-llama/llama-4-scout-17b-16e-instruct",
    "meta-llama/llama-4-maverick-17b-128e-instruct",
]


async def groq_index_pages(
    client: httpx.AsyncClient,
    thumbs: List[bytes],
    prompt: str,
) -> Optional[Dict[int, List[int]]]:
    """Indexes PDF page thumbnails using Groq Vision API."""
    groq_key = getattr(settings, "GROQ_API_KEY", "")
    if not groq_key:
        return None

    content_parts: List[Dict[str, Any]] = []
    for i, t in enumerate(thumbs):
        b64 = base64.b64encode(t).decode("utf-8")
        content_parts.append({"type": "text", "text": f"--- PAGE {i+1} ---"})
        content_parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    content_parts.append({"type": "text", "text": prompt})

    for groq_model in GROQ_VISION_MODELS:
        try:
            g_resp = await client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                json={
                    "model": groq_model,
                    "messages": [{"role": "user", "content": content_parts}],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.0,
                "top_p": 1.0,
                "seed": 42,
                },
                headers={"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"},
            )
            if g_resp.status_code != 200:
                continue
            g_text = (g_resp.json().get("choices") or [{}])[0].get("message", {}).get("content")
            if not g_text or not str(g_text).strip():
                continue
            data = extract_json_object(str(g_text))
            q_to_pages: Dict[int, List[int]] = {q: [] for q in range(1, 8)}
            for item in data.get("pages", []):
                q = item.get("detected_question")
                p = item.get("page_number")
                if q and isinstance(q, int) and 1 <= q <= 7 and p:
                    q_to_pages[q].append(p)
            return q_to_pages
        except Exception as ge:
            print(f"[Visual Indexer Groq] {groq_model} failed: {ge}")
            continue
    return None


async def groq_grade_vision(
    client: httpx.AsyncClient,
    b64_imgs: Union[str, List[str]],
    prompt: str,
    mime_type: str = "image/jpeg",
    system_prompt: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Grades a single question (one or more page images) via Groq Vision API."""
    groq_key = getattr(settings, "GROQ_API_KEY", "")
    if not groq_key:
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
    for groq_model in GROQ_VISION_MODELS:
        try:
            print(f"[Groq Fallback] Grading with {groq_model} ({len(img_list)} page(s))...")
            messages: List[Dict[str, Any]] = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "user", "content": content_parts})
            groq_payload = {
                "model": groq_model,
                "messages": messages,
                "response_format": {"type": "json_object"},
                "temperature": 0.0,
                "top_p": 1.0,
                "seed": 42,
            }
            g_resp = await client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                json=groq_payload,
                headers={
                    "Authorization": f"Bearer {groq_key}",
                    "Content-Type": "application/json",
                },
            )
            if g_resp.status_code == 200:
                g_json = g_resp.json()
                g_text = (g_json.get("choices") or [{}])[0].get("message", {}).get("content")
                if not g_text or not str(g_text).strip():
                    raise ValueError("Empty response content from Groq")
                parsed = extract_json_object(str(g_text))
                g_u = g_json.get("usage") or {}
                parsed["_token_usage"] = {
                    "prompt_tokens": int(g_u.get("prompt_tokens", 0) or 0),
                    "completion_tokens": int(g_u.get("completion_tokens", 0) or 0),
                    "total_tokens": int(g_u.get("total_tokens", 0) or 0),
                    "model": groq_model,
                }
                return parsed, None
            last_error = f"Groq HTTP {g_resp.status_code}: {g_resp.text[:200]}"
            print(f"[Groq Fallback] {groq_model} returned HTTP {g_resp.status_code}: {g_resp.text[:120]}")
        except Exception as ge:
            last_error = f"Groq error: {ge}"
            print(f"[Groq Fallback] {groq_model} failed: {ge}")
    return None, last_error
