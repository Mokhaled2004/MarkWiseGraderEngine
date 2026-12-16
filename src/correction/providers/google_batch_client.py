"""
Google Gemini Batch API client (:batchGenerateContent) for 50%-cost,
asynchronous overnight grading (up to 24h turnaround).
"""

from typing import Any, Dict, List, Optional
import httpx

from src.config import settings
from src.correction.providers.health_router import pick_gemini_api_key


async def submit_google_batch(
    requests_list: List[Dict[str, Any]],
    model: Optional[str] = None,
    display_name: str = "markwise-batch",
) -> Dict[str, Any]:
    """
    Submits inline GenerateContentRequests to Google's Gemini Batch API.
    Each item in `requests_list` should be:
      {"request": <GenerateContentRequest>, "metadata": {"key": "<custom_id>"}}
    """
    api_key = pick_gemini_api_key(getattr(settings, "GEMINI_API_KEY", ""))
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is required for Google Batch grading.")

    target_model = model or getattr(settings, "GEMINI_GRADER_MODEL", "gemini-3.5-flash-lite")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{target_model}:batchGenerateContent?key={api_key}"

    payload = {
        "batch": {
            "display_name": display_name,
            "input_config": {
                "requests": {
                    "requests": requests_list,
                }
            },
        }
    }

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(url, json=payload, headers={"Content-Type": "application/json"})
        if resp.status_code not in (200, 201, 202):
            raise RuntimeError(f"Google Batch submit failed HTTP {resp.status_code}: {resp.text[:250]}")
        data = resp.json()

    batch_name = str(data.get("name") or "")
    meta = data.get("metadata") or {}
    state = str(meta.get("state") or data.get("state") or "JOB_STATE_PENDING")
    if not batch_name:
        raise RuntimeError("Google Batch response missing batch operation name.")
    return {
        "batch_name": batch_name,
        "state": state,
        "model": target_model,
    }


async def poll_google_batch(batch_name: str) -> Dict[str, Any]:
    """Polls an active Google Gemini Batch job by its resource name."""
    api_key = pick_gemini_api_key(getattr(settings, "GEMINI_API_KEY", ""))
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is required to poll Google Batch status.")

    clean_name = batch_name.lstrip("/")
    url = f"https://generativelanguage.googleapis.com/v1beta/{clean_name}?key={api_key}"

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(url)
        if resp.status_code != 200:
            raise RuntimeError(f"Google Batch poll failed HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()

    meta = data.get("metadata") or {}
    state = str(meta.get("state") or data.get("state") or "")
    done = bool(data.get("done", False))
    error = data.get("error")
    response_block = data.get("response") or {}
    inlined = (
        response_block.get("inlinedResponses", {}).get("inlinedResponses")
        or meta.get("output", {}).get("inlinedResponses", {}).get("inlinedResponses")
        or []
    )

    return {
        "done": done,
        "state": state,
        "error": error,
        "responses": inlined,
    }


async def cancel_google_batch(batch_name: str) -> Dict[str, Any]:
    """Cancels an active Google Gemini Batch job by resource name."""
    api_key = pick_gemini_api_key(getattr(settings, "GEMINI_API_KEY", ""))
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is required to cancel Google Batch.")

    clean_name = batch_name.lstrip("/")
    url = f"https://generativelanguage.googleapis.com/v1beta/{clean_name}:cancel?key={api_key}"

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(url, headers={"Content-Type": "application/json"})
        if resp.status_code not in (200, 202, 404, 409):
            raise RuntimeError(f"Google Batch cancel failed HTTP {resp.status_code}: {resp.text[:200]}")

    return {"cancelled": True, "batch_name": batch_name, "http_status": resp.status_code}
