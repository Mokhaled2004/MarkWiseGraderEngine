"""
Backward-compatible shim. All grading orchestration now lives in src.correction.grader
and provider-specific clients under src.correction.providers.
"""

from src.correction.grader import (  # noqa: F401
    GRADER_MODELS,
    GROQ_VISION_MODELS,
    INDEXER_MODELS,
    NVIDIA_VISION_MODELS,
    OPENROUTER_VISION_MODELS,
    STANDARD_24_PAGE_MAP,
    _extract_json_object,
    audit_and_enforce_rubric,
    build_marking_prompt,
    calculate_grade,
    call_gemini_vision,
    call_gemini_vision_async,
    call_vision_async,
    grade_question_from_image,
    grade_question_from_image_async,
    index_pdf_pages_visually,
    slice_pages_for_question,
)
