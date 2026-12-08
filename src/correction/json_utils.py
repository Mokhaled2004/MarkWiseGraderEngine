import json
import re
from typing import Any, Dict


def _try_parse_json(candidate: str) -> Dict[str, Any]:
    parsed = json.loads(candidate, strict=False)
    if isinstance(parsed, list):
        return parsed[0] if parsed and isinstance(parsed[0], dict) else {}
    return parsed


def extract_json_object(raw_text: str) -> Dict[str, Any]:
    """Extracts a JSON object cleanly from LLM output, repairing common LaTeX escapes."""
    t = raw_text.strip()
    if "```json" in t:
        t = t.split("```json", 1)[1].split("```", 1)[0].strip()
    elif "```" in t:
        t = t.split("```", 1)[1].split("```", 1)[0].strip()

    start = t.find("{")
    end = t.rfind("}")
    sliced = t[start : end + 1] if (start != -1 and end > start) else t

    for candidate in (t, sliced):
        try:
            return _try_parse_json(candidate)
        except Exception:
            pass

        # Repair unescaped LaTeX backslashes (e.g. \frac, \sigma, \times) inside JSON strings
        repaired = re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', candidate)
        # Strip trailing commas before } or ]
        repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
        try:
            return _try_parse_json(repaired)
        except Exception:
            pass

    return _try_parse_json(sliced)
