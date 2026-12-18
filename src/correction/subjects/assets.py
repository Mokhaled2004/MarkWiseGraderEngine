"""
Loads per-subject/unit variable assets (prompt.txt, rules.json, syllabus.json)
from Backblaze B2 data bucket with local DATA_DIR fallback and memory cache.
"""

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from src.config import settings
from src.correction.prompt_builder import _sign_s3_get_headers

_ASSETS_CACHE: Dict[str, "SubjectAssets"] = {}

# Known subject/unit folder mappings in B2 & DATA_DIR
_KNOWN_UNIT_FOLDERS: Dict[str, str] = {
    "WST01": "IAL_Mathematics_YMA01/WST01_S1",
    "S1": "IAL_Mathematics_YMA01/WST01_S1",
    "WMA13": "IAL_Mathematics_YMA01/WMA13_P3",
    "P3": "IAL_Mathematics_YMA01/WMA13_P3",
    "WMA14": "IAL_Mathematics_YMA01/WMA14_P4",
    "YMA01": "IAL_Mathematics_YMA01/WST01_S1",
}

_SUBJECT_UNIT_FOLDERS: Dict[Tuple[str, str], str] = {
    ("0620", "P2"): "IGCSE_Chemistry_0620/P2",
    ("0620", "2"): "IGCSE_Chemistry_0620/P2",
    ("0620", "P4"): "IGCSE_Chemistry_0620/P4",
    ("0620", "4"): "IGCSE_Chemistry_0620/P4",
    ("0620", "P6"): "IGCSE_Chemistry_0620/P6",
    ("0620", "6"): "IGCSE_Chemistry_0620/P6",
    ("0971", "P2"): "IGCSE_Chemistry_0620/P2",
    ("0971", "2"): "IGCSE_Chemistry_0620/P2",
    ("0971", "P4"): "IGCSE_Chemistry_0620/P4",
    ("0971", "4"): "IGCSE_Chemistry_0620/P4",
    ("0971", "P6"): "IGCSE_Chemistry_0620/P6",
    ("0971", "6"): "IGCSE_Chemistry_0620/P6",
    ("YMA01", "P4"): "IAL_Mathematics_YMA01/WMA14_P4",
    ("YMA01", "WMA14"): "IAL_Mathematics_YMA01/WMA14_P4",
}


@dataclass
class SubjectAssets:
    subject_code: str
    unit_code: str
    folder_key: str
    prompt_text: str = ""
    rules: Dict[str, Any] = field(default_factory=dict)
    syllabus: Dict[str, Any] = field(default_factory=dict)


def _candidate_folders(subject_code: str, unit_code: str) -> List[str]:
    candidates: List[str] = []
    sub_clean = (subject_code or "").upper().strip()
    unit_clean = (unit_code or "").upper().strip()
    if (sub_clean, unit_clean) in _SUBJECT_UNIT_FOLDERS:
        candidates.append(_SUBJECT_UNIT_FOLDERS[(sub_clean, unit_clean)])
    if sub_clean in ("0620", "0971"):
        for chem_folder in (
            "IGCSE_Chemistry_0620/P4",
            "IGCSE_Chemistry_0620/P2",
            "IGCSE_Chemistry_0620/P6",
        ):
            if chem_folder not in candidates:
                candidates.append(chem_folder)
    for code in (unit_code, subject_code):
        clean = (code or "").upper().strip()
        if not clean:
            continue
        if clean in _KNOWN_UNIT_FOLDERS and _KNOWN_UNIT_FOLDERS[clean] not in candidates:
            candidates.append(_KNOWN_UNIT_FOLDERS[clean])
        if clean not in candidates:
            candidates.append(clean)
    if subject_code and unit_code:
        combo = f"{subject_code.strip()}/{unit_code.strip()}"
        if combo not in candidates:
            candidates.append(combo)
    return candidates


def _fetch_b2_text(client: httpx.Client, endpoint: str, region: str, bucket: str, key_id: str, app_key: str, object_key: str) -> Optional[str]:
    try:
        url, headers = _sign_s3_get_headers(endpoint, region, bucket, key_id, app_key, object_key)
        resp = client.get(url, headers=headers)
        if resp.status_code == 200:
            return resp.text
    except Exception as e:
        print(f"[SubjectAssets] B2 fetch error for {object_key}: {e}")
    return None


def _load_local_file(folder: str, filename: str) -> Optional[str]:
    local_path: Path = settings.DATA_DIR / folder / filename
    if local_path.exists() and local_path.is_file():
        try:
            return local_path.read_text(encoding="utf-8")
        except Exception:
            return None
    return None


def load_subject_assets(subject_code: str, unit_code: str = "") -> SubjectAssets:
    """
    Loads prompt.txt, rules.json, and syllabus.json for a given subject/unit.
    Cached in memory per (subject_code, unit_code) so grading incurs zero repeat I/O.
    """
    sub = (subject_code or "WST01").upper().strip()
    unit = (unit_code or sub).upper().strip()
    cache_key = f"{sub}::{unit}"
    if cache_key in _ASSETS_CACHE:
        return _ASSETS_CACHE[cache_key]

    folders = _candidate_folders(sub, unit)
    endpoint = os.getenv("B2_DATA_ENDPOINT", "").strip()
    region = os.getenv("B2_DATA_REGION", "eu-central-003").strip()
    bucket = os.getenv("B2_DATA_BUCKET", "").strip()
    key_id = os.getenv("B2_DATA_KEY_ID", "").strip()
    app_key = os.getenv("B2_DATA_APP_KEY", "").strip()
    b2_enabled = bool(endpoint and bucket and key_id and app_key)

    matched_folder = folders[0] if folders else sub
    prompt_text = ""
    rules_dict: Dict[str, Any] = {}
    syllabus_dict: Dict[str, Any] = {}

    if b2_enabled:
        with httpx.Client(timeout=8.0) as client:
            for folder in folders:
                r_raw = _fetch_b2_text(client, endpoint, region, bucket, key_id, app_key, f"{folder}/rules.json")
                p_raw = _fetch_b2_text(client, endpoint, region, bucket, key_id, app_key, f"{folder}/prompt.txt")
                s_raw = _fetch_b2_text(client, endpoint, region, bucket, key_id, app_key, f"{folder}/syllabus.json")
                if r_raw or p_raw or s_raw:
                    matched_folder = folder
                    if p_raw:
                        prompt_text = p_raw.strip()
                    if r_raw:
                        try:
                            parsed_r = json.loads(r_raw)
                            if isinstance(parsed_r, dict):
                                rules_dict = parsed_r
                        except Exception:
                            pass
                    if s_raw:
                        try:
                            parsed_s = json.loads(s_raw)
                            if isinstance(parsed_s, dict):
                                syllabus_dict = parsed_s
                        except Exception:
                            pass
                    print(f"[SubjectAssets] Loaded assets from B2 folder '{folder}' (prompt={bool(prompt_text)}, rules={bool(rules_dict)}, syllabus={bool(syllabus_dict)})")
                    break

    # Local DATA_DIR fallback for any asset not fetched from B2
    for folder in folders:
        if not prompt_text:
            p_local = _load_local_file(folder, "prompt.txt")
            if p_local:
                prompt_text = p_local.strip()
                matched_folder = folder
        if not rules_dict:
            r_local = _load_local_file(folder, "rules.json")
            if r_local:
                try:
                    parsed_r = json.loads(r_local)
                    if isinstance(parsed_r, dict):
                        rules_dict = parsed_r
                        matched_folder = folder
                except Exception:
                    pass
        if not syllabus_dict:
            s_local = _load_local_file(folder, "syllabus.json")
            if s_local:
                try:
                    parsed_s = json.loads(s_local)
                    if isinstance(parsed_s, dict):
                        syllabus_dict = parsed_s
                        matched_folder = folder
                except Exception:
                    pass

    assets = SubjectAssets(
        subject_code=sub,
        unit_code=unit,
        folder_key=matched_folder,
        prompt_text=prompt_text,
        rules=rules_dict,
        syllabus=syllabus_dict,
    )
    _ASSETS_CACHE[cache_key] = assets
    return assets
