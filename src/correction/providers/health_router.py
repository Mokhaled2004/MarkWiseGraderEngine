"""
Model health router & circuit breaker for handling transient 503/429 spikes
(especially on preview models) without stalling 6-question grading papers.
"""

import os
import threading
import time
from typing import Dict, List

_FAILURE_THRESHOLD = 3
_COOLDOWN_SECONDS = 60.0

_LOCK = threading.Lock()
_CONSECUTIVE_503: Dict[str, int] = {}
_COOLDOWN_UNTIL: Dict[str, float] = {}
_KEY_INDEX = 0


def is_model_available(model: str) -> bool:
    """Returns False if model is currently in 503 cooldown; allows 1 probe after cooldown expires."""
    now = time.monotonic()
    with _LOCK:
        until = _COOLDOWN_UNTIL.get(model, 0.0)
        if until <= 0.0:
            return True
        if now >= until:
            # Half-open: clear cooldown so this single probe can test recovery
            _COOLDOWN_UNTIL[model] = 0.0
            _CONSECUTIVE_503[model] = 0
            print(f"[CircuitBreaker] Probing recovered model: {model}")
            return True
        return False


def record_model_success(model: str) -> None:
    with _LOCK:
        _CONSECUTIVE_503[model] = 0
        _COOLDOWN_UNTIL[model] = 0.0


def record_model_overload(model: str) -> None:
    """Increments 503 count; opens circuit for _COOLDOWN_SECONDS after threshold."""
    now = time.monotonic()
    with _LOCK:
        count = _CONSECUTIVE_503.get(model, 0) + 1
        _CONSECUTIVE_503[model] = count
        if count >= _FAILURE_THRESHOLD:
            _COOLDOWN_UNTIL[model] = now + _COOLDOWN_SECONDS
            print(
                f"[CircuitBreaker] {model} hit {count}x 503 — skipping for {int(_COOLDOWN_SECONDS)}s to avoid queue stall."
            )


def filter_healthy_models(models: List[str]) -> List[str]:
    """Keeps healthy models first; falls back to full list if all circuits are open."""
    healthy = [m for m in models if is_model_available(m)]
    return healthy if healthy else models


def pick_gemini_api_key(default_key: str) -> str:
    """Round-robins across comma-separated GEMINI_API_KEYS if configured, else returns default_key."""
    global _KEY_INDEX
    multi = os.getenv("GEMINI_API_KEYS", "").strip()
    if not multi:
        return default_key
    keys = [k.strip() for k in multi.split(",") if k.strip()]
    if not keys:
        return default_key
    with _LOCK:
        key = keys[_KEY_INDEX % len(keys)]
        _KEY_INDEX += 1
        return key
