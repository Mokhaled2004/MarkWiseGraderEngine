"""Deterministic regression suite locking down Jan 2020 WST01 marking rules and invariants."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.correction.rubric_auditor import (
    audit_and_enforce_rubric,
    check_transcription_arithmetic,
    compute_grade_from_boundaries,
    validate_paper_totals,
)


def test_q1_blocks_invented_evidence():
    q = {
        "question": {
            "question_number": 1,
            "total_marks": 5,
            "parts": [
                {
                    "part_label": "(a)",
                    "marks": 3,
                    "mark_scheme": [
                        {"mark_type": "M1", "marks": 1, "guidance": "correct method"},
                        {"mark_type": "A1", "marks": 1, "guidance": "a = 0.33"},
                        {"mark_type": "A1", "marks": 1, "guidance": "c = 0.22"},
                    ],
                }
            ],
        }
    }
    locked = [{"part_label": "(a)", "final_answer": "a = 0.33, b = 0.15", "working_lines": ["a = 0.33", "b = 0.15"]}]
    ev = {
        "student_marks_awarded": 3,
        "parts_grading": [
            {
                "part_label": "(a)",
                "student_answer_detected": "a = 0.33, b = 0.15, c = 0.22",
                "working_summary": "a = 0.33, b = 0.15",
                "mark_points_awarded": [
                    {"code": "M1", "awarded": True, "evidence_quote": "a = 0.33", "reason": "ok"},
                    {"code": "A1", "awarded": True, "evidence_quote": "a = 0.33", "reason": "ok"},
                    {"code": "A1", "awarded": True, "evidence_quote": "c = 0.22", "reason": "ok"},
                ],
            }
        ],
    }
    out = audit_and_enforce_rubric(ev, q, locked_transcription=locked)
    assert out["parts_grading"][0]["marks_awarded"] == 2, f"Expected 2, got {out}"


def test_q2e_confusable_digit_swap():
    warnings = check_transcription_arithmetic([{"part_label": "(e)", "working_lines": ["4/14 = 0.5"]}])
    assert warnings and "7 / 14 = 0.5" in warnings[0], warnings


def test_q3_exact_target_and_awrt():
    q3a = {
        "question": {
            "question_number": 3,
            "total_marks": 1,
            "parts": [
                {
                    "part_label": "(a)",
                    "marks": 1,
                    "command_word": "Show that",
                    "target_answer": "$S_{mp} = 1373.6$",
                    "mark_scheme": [{"mark_type": "B1cso", "marks": 1, "guidance": "correct expression"}],
                }
            ],
        }
    }
    ev3a = {
        "student_marks_awarded": 1,
        "parts_grading": [
            {
                "part_label": "(a)",
                "student_answer_detected": "1373.6",
                "working_summary": "32958 - (1124*281)/10 = 1373.6",
                "mark_points_awarded": [{"code": "B1cso", "awarded": True, "reason": "correct"}],
            }
        ],
    }
    assert audit_and_enforce_rubric(ev3a, q3a)["student_marks_awarded"] == 1

    q3e = {
        "question": {
            "question_number": 3,
            "total_marks": 1,
            "parts": [
                {
                    "part_label": "(e)",
                    "marks": 1,
                    "target_answer": "2.57",
                    "tolerance": "awrt",
                    "mark_scheme": [{"mark_type": "A1", "marks": 1, "guidance": "awrt 2.57"}],
                }
            ],
        }
    }
    ev3e = {
        "student_marks_awarded": 1,
        "strengths": ["Q3(e): Correct derivation of regression equation", "Q3(b): Great PMCC"],
        "parts_grading": [
            {
                "part_label": "(e)",
                "student_answer_detected": "p = 2.59 + 0.227m",
                "working_summary": "a = 2.5852",
                "mark_points_awarded": [
                    {"code": "A1", "awarded": True, "reason": "Your value for a (2.59) is accepted here"}
                ],
            }
        ],
    }
    out3e = audit_and_enforce_rubric(ev3e, q3e)
    assert out3e["student_marks_awarded"] == 0, out3e
    assert out3e["strengths"] == ["Q3(b): Great PMCC"], out3e["strengths"]


def test_q4e_never_zero_m_for_rounding_and_valid_awrt():
    q4e = {
        "question": {
            "question_number": 4,
            "total_marks": 2,
            "parts": [
                {
                    "part_label": "(e)",
                    "marks": 2,
                    "target_answer": "0.15",
                    "tolerance": "awrt",
                    "mark_scheme": [
                        {"mark_type": "M1", "marks": 1, "guidance": "correct sub"},
                        {"mark_type": "A1", "marks": 1, "guidance": "awrt 0.15"},
                    ],
                }
            ],
        }
    }
    ev4e = {
        "student_marks_awarded": 0,
        "parts_grading": [
            {
                "part_label": "(e)",
                "student_answer_detected": "0.147",
                "working_summary": "3*(3.1786-3.14)/0.789 = 0.14676",
                "mark_points_awarded": [
                    {"code": "M1", "awarded": False, "reason": "failed to round to 2 sf"},
                    {"code": "A1", "awarded": False, "reason": "0.147 instead of 2 sf 0.15"},
                ],
            }
        ],
    }
    out4e = audit_and_enforce_rubric(ev4e, q4e)
    assert out4e["student_marks_awarded"] == 2, out4e


def test_q5c_blocks_diagram_only_evidence():
    q5c = {
        "question": {
            "question_number": 5,
            "total_marks": 1,
            "parts": [
                {
                    "part_label": "(c)",
                    "marks": 1,
                    "text_md": "Find the value of k.",
                    "mark_scheme": [{"mark_type": "M1", "marks": 1, "guidance": "area expression X(X-3)"}],
                }
            ],
        }
    }
    locked = [{"part_label": "(c)", "final_answer": "0.2", "working_lines": ["P(X) = 0.2"]}]
    ev5c = {
        "student_marks_awarded": 1,
        "parts_grading": [
            {
                "part_label": "(c)",
                "student_answer_detected": "0.2",
                "working_summary": "P(X) = 0.2",
                "mark_points_awarded": [
                    {"code": "M1", "awarded": True, "evidence_quote": "X(X-3) = 10", "reason": "area implied"}
                ],
            }
        ],
    }
    out5c = audit_and_enforce_rubric(ev5c, q5c, locked_transcription=locked)
    assert out5c["student_marks_awarded"] == 0, out5c


def test_paper_totals_and_jan2020_boundary():
    questions = [
        {"question_number": 1, "total_marks": 5, "marks_awarded": 99, "parts": [{"marks_awarded": 2, "marks_available": 5}]},
        {"question_number": 2, "total_marks": 12, "marks_awarded": 8, "parts": [{"marks_awarded": 8, "marks_available": 12}]},
        {"question_number": 3, "total_marks": 13, "marks_awarded": 10, "parts": [{"marks_awarded": 10, "marks_available": 13}]},
        {"question_number": 4, "total_marks": 14, "marks_awarded": 12, "parts": [{"marks_awarded": 12, "marks_available": 14}]},
        {"question_number": 5, "total_marks": 14, "marks_awarded": 6, "parts": [{"marks_awarded": 6, "marks_available": 14}]},
        {"question_number": 6, "total_marks": 17, "marks_awarded": 5, "parts": [{"marks_awarded": 5, "marks_available": 17}]},
    ]
    totals = validate_paper_totals(questions)
    assert totals == {"total_marks_awarded": 43, "total_marks_available": 75}, totals
    jan2020 = {"A": 52, "B": 45, "C": 38, "D": 31, "E": 25}
    assert compute_grade_from_boundaries(43, 75, jan2020) == "C"
    assert compute_grade_from_boundaries(45, 75, jan2020) == "B"
    assert compute_grade_from_boundaries(24, 75, jan2020) == "U"


if __name__ == "__main__":
    test_q1_blocks_invented_evidence()
    test_q2e_confusable_digit_swap()
    test_q3_exact_target_and_awrt()
    test_q4e_never_zero_m_for_rounding_and_valid_awrt()
    test_q5c_blocks_diagram_only_evidence()
    test_paper_totals_and_jan2020_boundary()
    print("ALL JAN 2020 REGRESSION TESTS PASSED (43/75 -> Grade C)!")
