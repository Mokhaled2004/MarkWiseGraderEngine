"""Per-model Gemini pricing & async Neon DB telemetry logger (ai_usage_logs)."""
import asyncio
from typing import Tuple

from sqlalchemy import text

from src.db.connection import async_session_factory


def get_gemini_rates_per_1m(model: str) -> Tuple[float, float]:
    """Returns (input_usd_per_1m, output_usd_per_1m) for a Gemini model name."""
    low = (model or "").lower()
    if "flash-lite" in low or "lite" in low:
        return (0.25, 1.50)
    if "pro" in low:
        return (1.25, 10.00)
    # gemini-3-flash-preview, gemini-3.8-flash, gemini-2.5-flash, etc.
    return (0.50, 3.00)


def estimate_gemini_cost_usd(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    thoughts_tokens: int = 0,
    is_batch: bool = False,
) -> float:
    """Computes estimated USD cost using per-model input/output rates (0.5x for batch)."""
    in_rate, out_rate = get_gemini_rates_per_1m(model)
    billed_out = int(completion_tokens or 0) + int(thoughts_tokens or 0)
    cost = (int(prompt_tokens or 0) / 1_000_000.0) * in_rate + (billed_out / 1_000_000.0) * out_rate
    if is_batch:
        cost *= 0.5
    return round(cost, 6)


async def _insert_usage_row(
    model: str,
    call_type: str,
    prompt_tokens: int,
    completion_tokens: int,
    thoughts_tokens: int,
    total_tokens: int,
    cost_usd: float,
    is_batch: bool,
) -> None:
    try:
        async with async_session_factory() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO ai_usage_logs
                      (model, call_type, prompt_tokens, completion_tokens, thoughts_tokens, total_tokens, cost_usd, is_batch)
                    VALUES
                      (:model, :call_type, :prompt_tokens, :completion_tokens, :thoughts_tokens, :total_tokens, :cost_usd, :is_batch)
                    """
                ),
                {
                    "model": (model or "unknown")[:80],
                    "call_type": (call_type or "vision")[:50],
                    "prompt_tokens": int(prompt_tokens or 0),
                    "completion_tokens": int(completion_tokens or 0),
                    "thoughts_tokens": int(thoughts_tokens or 0),
                    "total_tokens": int(total_tokens or (int(prompt_tokens or 0) + int(completion_tokens or 0))),
                    "cost_usd": float(cost_usd or 0.0),
                    "is_batch": bool(is_batch),
                },
            )
            await session.commit()
    except Exception:
        # Telemetry must never fail or block grading.
        pass


def schedule_usage_log(
    model: str,
    usage_meta: dict,
    call_type: str = "vision",
    is_batch: bool = False,
) -> None:
    """Fire-and-forget DB insert from usageMetadata so grading adds zero latency."""
    p_tok = int(usage_meta.get("promptTokenCount", 0) or 0)
    c_tok = int(usage_meta.get("candidatesTokenCount", 0) or 0)
    th_tok = int(usage_meta.get("thoughtsTokenCount", 0) or 0)
    t_tok = int(usage_meta.get("totalTokenCount", 0) or 0) or (p_tok + c_tok + th_tok)
    if t_tok <= 0:
        return
    cost = estimate_gemini_cost_usd(model, p_tok, c_tok, th_tok, is_batch=is_batch)
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(
            _insert_usage_row(model, call_type, p_tok, c_tok, th_tok, t_tok, cost, is_batch)
        )
    except RuntimeError:
        pass
