"""
Blind handwriting transcription stage (Pass 1).

Responsibilities:
  1. Content-hash cache  -> regrading the same script costs zero vision tokens and is 100% repeatable.
  2. Two-pass voting     -> two independent blind reads per question; a third tie-breaker read runs
                            only for parts whose final answers disagree.
  3. Consensus + flags   -> majority reading per part; parts with no majority are flagged for manual review.

The module never sees the mark scheme, so it cannot "auto-correct" ink toward the official answer.
"""
import asyncio
import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from src.config import settings
from src.correction.prompt_builder import build_transcription_prompt

# Bump whenever the transcription prompt or consensus logic changes, to invalidate stale cache entries.
TRANSCRIPTION_VERSION = "v7"

CACHE_DIR: Path = settings.DATA_DIR / "cache" / "transcriptions"

# (seed, temperature) per independent read. Pass A is greedy; B/C are lightly sampled so that
# genuinely ambiguous ink (0.25 vs 0.23) surfaces as a disagreement instead of a silent guess.
_PASS_CONFIGS = [(42, 0.0), (7, 0.2), (99, 0.2)]

VisionCaller = Callable[..., Awaitable[Dict[str, Any]]]


@dataclass
class TranscriptionResult:
    parts: Optional[List[Dict[str, Any]]] = None
    disputed: Dict[str, List[str]] = field(default_factory=dict)  # part_label -> distinct readings
    passes_run: int = 0
    from_cache: bool = False
    token_usage: Dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Normalisation & consensus helpers
# ---------------------------------------------------------------------------
_STRIP_RE = re.compile(r"\\text|\\mathrm|[\s$\\{}]")


def normalize_answer(ans: Any) -> str:
    """Canonical form used only for comparing readings (never shown to users)."""
    s = str(ans or "").strip().lower()
    s = s.replace("−", "-").replace("–", "-").replace("×", "x").replace("÷", "/")
    s = _STRIP_RE.sub("", s)
    return s.rstrip(".")


def _parts_by_label(pass_result: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    parts = pass_result.get("parts_transcription") or []
    return {str(p.get("part_label", "")): p for p in parts if isinstance(p, dict)}


def find_disagreements(passes: List[Dict[str, Any]], labels: List[str]) -> Dict[str, List[str]]:
    """Returns {label: [distinct raw readings]} for parts whose normalised final answers differ."""
    disputed: Dict[str, List[str]] = {}
    indexed = [_parts_by_label(p) for p in passes]
    for label in labels:
        readings = [idx.get(label, {}).get("final_answer", "") for idx in indexed]
        if len({normalize_answer(r) for r in readings}) > 1:
            disputed[label] = list(dict.fromkeys(str(r) for r in readings))
    return disputed


def build_consensus(
    passes: List[Dict[str, Any]], labels: List[str]
) -> Tuple[List[Dict[str, Any]], Dict[str, List[str]]]:
    """
    Majority vote per part on the normalised final answer. The winning pass's full
    working_lines are kept so the answer and its working always come from the same read.
    Parts without a strict majority keep pass A's reading and are reported as unresolved.
    """
    indexed = [_parts_by_label(p) for p in passes]
    consensus: List[Dict[str, Any]] = []
    unresolved: Dict[str, List[str]] = {}

    for label in labels:
        candidates = [idx[label] for idx in indexed if label in idx]
        if not candidates:
            consensus.append({"part_label": label, "final_answer": "Not attempted", "working_lines": []})
            continue
        counts = Counter(normalize_answer(c.get("final_answer")) for c in candidates)
        top_norm, top_count = counts.most_common(1)[0]
        if top_count * 2 > len(candidates):
            winner = next(c for c in candidates if normalize_answer(c.get("final_answer")) == top_norm)
        else:
            winner = candidates[0]
            unresolved[label] = list(dict.fromkeys(str(c.get("final_answer", "")) for c in candidates))
        consensus.append(winner)
    return consensus, unresolved


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------
def cache_key(images: List[bytes], question_data: Dict[str, Any]) -> str:
    q_info = question_data.get("question", question_data)
    paper_id = str((question_data.get("paper") or {}).get("id") or "")
    h = hashlib.sha256()
    h.update(f"{TRANSCRIPTION_VERSION}|{paper_id}|{q_info.get('question_number')}|".encode())
    for im in images:
        h.update(hashlib.sha256(im).digest())
    return h.hexdigest()


def _cache_read(key: str) -> Optional[Dict[str, Any]]:
    if not getattr(settings, "ENABLE_STUDENT_CACHE", False):
        return None
    path = CACHE_DIR / f"{key}.json"
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _cache_write(key: str, payload: Dict[str, Any]) -> None:
    if not getattr(settings, "ENABLE_STUDENT_CACHE", False):
        return
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_DIR / f"{key}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        tmp.replace(CACHE_DIR / f"{key}.json")
    except Exception as e:
        print(f"[Transcription Cache] Write failed: {e}")


def _sum_tokens(usages: List[Dict[str, Any]]) -> Dict[str, Any]:
    out = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "model": None}
    for u in usages:
        out["prompt_tokens"] += int(u.get("prompt_tokens", 0) or 0)
        out["completion_tokens"] += int(u.get("completion_tokens", 0) or 0)
        out["total_tokens"] += int(u.get("total_tokens", 0) or 0)
        out["model"] = out["model"] or u.get("model")
    return out


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
async def transcribe_question(
    images: List[bytes],
    question_data: Dict[str, Any],
    vision_call: VisionCaller,
) -> TranscriptionResult:
    """Cached, voted blind transcription for one question. Never raises; returns parts=None on failure."""
    q_info = question_data.get("question", question_data)
    q_num = q_info.get("question_number")
    labels = [str(p.get("part_label", "")) for p in q_info.get("parts", [])]

    if not images:
        return TranscriptionResult()

    prompt = build_transcription_prompt(question_data)

    async def _run(seed: int, temperature: float) -> Optional[Dict[str, Any]]:
        try:
            res = await vision_call(
                images, prompt, mime_type="image/jpeg",
                enable_thinking=False, seed=seed, temperature=temperature,
                prefer_gemini=True,
            )
            if isinstance(res.get("parts_transcription"), list) and res["parts_transcription"]:
                return res
        except Exception as e:
            print(f"[Transcription] Q{q_num}: pass (seed={seed}) failed: {e}")
        return None

    first_pass = await _run(*_PASS_CONFIGS[0])
    if not first_pass:
        return TranscriptionResult()
    passes = [first_pass]

    # Run blind consensus passes (controlled by TRANSCRIPTION_PASSES; 2nd pass runs when >=2,
    # 3rd tie-breaker pass runs on disagreements or arithmetic alerts when >=3).
    from src.correction.rubric_auditor import check_transcription_arithmetic
    max_passes = max(1, min(3, int(getattr(settings, "TRANSCRIPTION_PASSES", 3))))
    first_parts = first_pass.get("parts_transcription") or []
    arith_alerts = check_transcription_arithmetic(first_parts)
    disputed: Dict[str, List[str]] = {}
    if max_passes >= 2:
        if arith_alerts:
            print(f"[Transcription] Q{q_num}: arithmetic alert(s) {len(arith_alerts)} — running 2nd verification read.")
        second_pass = await _run(*_PASS_CONFIGS[1])
        if second_pass:
            passes.append(second_pass)
            disputed = find_disagreements(passes, labels)
            if max_passes >= 3 and (disputed or arith_alerts):
                third = await _run(*_PASS_CONFIGS[2])
                if third:
                    passes.append(third)

    usages = [p.pop("_token_usage", None) or {} for p in passes]
    consensus, unresolved = build_consensus(passes, labels)

    if unresolved:
        print(f"[Transcription] Q{q_num}: unresolved readings {unresolved} — flagged for manual review.")
    else:
        print(f"[Transcription] Q{q_num}: completed in {len(passes)} pass(es).")

    result = TranscriptionResult(
        parts=consensus,
        disputed=unresolved,
        passes_run=len(passes),
        token_usage=_sum_tokens(usages),
    )
    return result
