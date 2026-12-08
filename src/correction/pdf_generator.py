"""Backward-compatible re-export of PDF report generators."""

from src.correction.pdf import (  # noqa: F401
    NumberedCanvas,
    generate_diagnostic_pdf,
    generate_parent_report_pdf,
    generate_student_progress_pdf,
)
