import asyncio
import base64
from typing import Any, Dict, List, Optional, Tuple, Union
import httpx
from src.config import settings
from src.correction.json_utils import extract_json_object

NVIDIA_VISION_MODELS = [
    "nvidia/nemotron-3.5-super-vl-120b-a12b",
]


def _build_page_map(data: Dict[str, Any]) -> Dict[int, List[int]]:
    q_to_pages: Dict[int, List[int]] = {q: [] for q in range(1, 8)}
    for item in data.get("pages", []):
        q = item.get("detected_question")
        p = item.get("page_number")
        if q and isinstance(q, int) and 1 <= q <= 7 and p:
            q_to_pages[q].append(p)
    return q_to_pages


async def _nvidia_index_chunk(
    client: httpx.AsyncClient,
    nv_key: str,
    nv_model: str,
    thumbs_slice: List[bytes],
    start_page_num: int,
    prompt: str,
) -> Optional[Dict[int, List[int]]]:
    nv_parts: List[Dict[str, Any]] = []
    for offset, t in enumerate(thumbs_slice):
        b64 = base64.b64encode(t).decode("utf-8")
        nv_parts.append({"type": "text", "text": f"--- PAGE {start_page_num + offset} ---"})
        nv_parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    nv_parts.append({"type": "text", "text": prompt})

    nv_resp = await client.post(
        "https://integrate.api.nvidia.com/v1/chat/completions",
        json={
            "model": nv_model,
            "messages": [{"role": "user", "content": nv_parts}],
            "temperature": 0.0,
            "top_p": 1.0,
            "seed": 42,
            "max_tokens": 2048,
            "chat_template_kwargs": {"enable_thinking": False},
        },
        headers={
            "Authorization": f"Bearer {nv_key}",
            "Content-Type": "application/json",
        },
    )
    if nv_resp.status_code != 200:
        print(f"[Visual Indexer NVIDIA] {nv_model} HTTP {nv_resp.status_code}: {nv_resp.text[:140]}")
        return None
    nv_text = (nv_resp.json().get("choices") or [{}])[0].get("message", {}).get("content")
    if not nv_text or not str(nv_text).strip():
        return None
    return _build_page_map(extract_json_object(str(nv_text)))


async def nvidia_index_pages(
    client: httpx.AsyncClient,
    thumbs: List[bytes],
    prompt: str,
) -> Optional[Dict[int, List[int]]]:
    """Indexes PDF page thumbnails using NVIDIA NIM Vision API (chunks >6 pages to avoid HTTP 422)."""
    nv_key = getattr(settings, "NVIDIA_API_KEY", "")
    if not nv_key or getattr(settings, "DISABLE_NVIDIA", False):
        return None

    chunk_size = 6
    for nv_model in NVIDIA_VISION_MODELS:
        try:
            print(f"[Visual Indexer NVIDIA] Indexing {len(thumbs)} page(s) with {nv_model}...")
            if len(thumbs) <= chunk_size:
                res = await _nvidia_index_chunk(client, nv_key, nv_model, thumbs, 1, prompt)
                if res is not None:
                    return res
                continue

            merged: Dict[int, List[int]] = {q: [] for q in range(1, 12)}
            batches = [
                (start_idx + 1, thumbs[start_idx : start_idx + chunk_size])
                for start_idx in range(0, len(thumbs), chunk_size)
            ]
            results = await asyncio.gather(
                *(
                    _nvidia_index_chunk(client, nv_key, nv_model, batch, start_p, prompt)
                    for start_p, batch in batches
                )
            )
            any_ok = False
            for chunk_res in results:
                if chunk_res is None:
                    continue
                any_ok = True
                for q, pages in chunk_res.items():
                    merged.setdefault(q, []).extend(pages)
            if any_ok:
                return {q: sorted(set(ps)) for q, ps in merged.items()}
        except Exception as ne:
            print(f"[Visual Indexer NVIDIA] {nv_model} failed: {ne}")
            continue
    return None


async def nvidia_grade_vision(
    client: httpx.AsyncClient,
    b64_imgs: Union[str, List[str]],
    prompt: str,
    mime_type: str = "image/jpeg",
    enable_thinking: bool = True,
    seed: int = 42,
    temperature: float = 0.0,
    system_prompt: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Grades a single question (one or more page images) via NVIDIA NIM Vision API."""
    nv_key = getattr(settings, "NVIDIA_API_KEY", "")
    if not nv_key or getattr(settings, "DISABLE_NVIDIA", False):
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
    for nv_model in NVIDIA_VISION_MODELS:
        for nv_attempt in range(1, 3):
            try:
                print(f"[NVIDIA Direct] {'Grading' if enable_thinking else 'Transcribing'} with {nv_model} ({len(img_list)} page(s), attempt {nv_attempt}/2)...")
                messages: List[Dict[str, Any]] = []
                if system_prompt:
                    messages.append({"role": "system", "content": system_prompt})
                messages.append({"role": "user", "content": content_parts})
                nv_payload = {
                    "model": nv_model,
                    "messages": messages,
                    "temperature": temperature,
                    "top_p": 1.0,
                    "seed": seed,
                    "max_tokens": 12288 if enable_thinking else 3500,
                    "chat_template_kwargs": {"enable_thinking": enable_thinking},
                }
                nv_resp = await client.post(
                    "https://integrate.api.nvidia.com/v1/chat/completions",
                    json=nv_payload,
                    headers={
                        "Authorization": f"Bearer {nv_key}",
                        "Content-Type": "application/json",
                    },
                )
                if nv_resp.status_code == 200:
                    nv_json = nv_resp.json()
                    msg = (nv_json.get("choices") or [{}])[0].get("message", {})
                    nv_text = msg.get("content")
                    if not nv_text or not str(nv_text).strip():
                        raise ValueError("Empty content from NVIDIA NIM")
                    parsed_nv = extract_json_object(str(nv_text))
                    nv_u = nv_json.get("usage") or {}
                    parsed_nv["_token_usage"] = {
                        "prompt_tokens": int(nv_u.get("prompt_tokens", 0) or 0),
                        "completion_tokens": int(nv_u.get("completion_tokens", 0) or 0),
                        "total_tokens": int(nv_u.get("total_tokens", 0) or 0),
                        "model": nv_model,
                    }
                    return parsed_nv, None
                last_error = f"NVIDIA HTTP {nv_resp.status_code}: {nv_resp.text[:200]}"
                print(f"[NVIDIA Direct] {nv_model} returned HTTP {nv_resp.status_code}: {nv_resp.text[:140]}")
                if nv_resp.status_code in (429, 503, 502) and nv_attempt == 1:
                    await asyncio.sleep(2.0)
                    continue
                break
            except Exception as ne:
                err_desc = str(ne) or type(ne).__name__
                last_error = f"NVIDIA error: {err_desc}"
                print(f"[NVIDIA Direct] {nv_model} failed: {err_desc}")
                if nv_attempt == 1 and not isinstance(ne, httpx.TimeoutException):
                    await asyncio.sleep(1.0)
                    continue
                break
    return None, last_error
