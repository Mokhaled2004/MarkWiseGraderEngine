from typing import TypedDict, Any
from src.ingestion.qp_parser import ExtractedQuestion
from src.ingestion.ms_parser import ParsedMarkSchemeRow

class ValidationReport(TypedDict):
    valid: bool
    status: str  # VALIDATED, NEEDS_REVIEW
    advertised_total_marks: int
    qp_total_marks: int
    ms_total_marks: int
    total_questions: int
    total_parts: int
    discrepancies: list[str]
    unmatched_qp_parts: list[str]
    unmatched_ms_rows: list[str]

class IngestionValidator:
    """Verifies mark parity, question-to-markscheme linkages, and mathematical integrity."""

    @classmethod
    def validate(
        cls, 
        advertised_total: int, 
        questions: list[ExtractedQuestion], 
        ms_rows: list[ParsedMarkSchemeRow]
    ) -> ValidationReport:
        discrepancies: list[str] = []
        
        # 1. Calculate QP Part Marks Sum
        qp_total = sum(q["total_marks"] for q in questions)
        total_parts = sum(len(q["parts"]) for q in questions)

        # 2. Calculate MS Marks Sum
        ms_total = sum(r["marks"] for r in ms_rows)

        # 3. Build Part and MS ID sets for linkage check
        qp_part_ids = set()
        for q in questions:
            for p in q["parts"]:
                qp_part_ids.add(p["full_identifier"])

        ms_ids = set(r["question_identifier"] for r in ms_rows)

        unmatched_qp = sorted(list(qp_part_ids - ms_ids))
        unmatched_ms = sorted(list(ms_ids - qp_part_ids))

        # Check Total Mark Parity
        if qp_total != advertised_total:
            discrepancies.append(
                f"Question Paper marks sum ({qp_total}) does not match advertised paper total ({advertised_total})."
            )

        if ms_total != advertised_total:
            discrepancies.append(
                f"Mark Scheme marks sum ({ms_total}) does not match advertised paper total ({advertised_total})."
            )

        if qp_total != ms_total:
            discrepancies.append(
                f"QP mark sum ({qp_total}) diverges from MS mark sum ({ms_total})."
            )

        # Check Unmatched parts
        if unmatched_qp:
            discrepancies.append(
                f"{len(unmatched_qp)} question parts have no matching mark scheme entry: {', '.join(unmatched_qp[:8])}"
            )

        if unmatched_ms:
            discrepancies.append(
                f"{len(unmatched_ms)} mark scheme entries have no matching question part: {', '.join(unmatched_ms[:8])}"
            )

        is_valid = len(discrepancies) == 0

        return {
            "valid": is_valid,
            "status": "VALIDATED" if is_valid else "NEEDS_REVIEW",
            "advertised_total_marks": advertised_total,
            "qp_total_marks": qp_total,
            "ms_total_marks": ms_total,
            "total_questions": len(questions),
            "total_parts": total_parts,
            "discrepancies": discrepancies,
            "unmatched_qp_parts": unmatched_qp,
            "unmatched_ms_rows": unmatched_ms
        }
