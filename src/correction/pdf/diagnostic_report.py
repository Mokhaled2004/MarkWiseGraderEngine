import html
import io
from typing import Any, Dict


def _esc(val: Any) -> str:
    """Escapes &, <, > for ReportLab XML Paragraph safety."""
    return html.escape(str(val or ""), quote=False)
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from src.correction.pdf.canvas import NumberedCanvas


def generate_diagnostic_pdf(report: Dict[str, Any]) -> bytes:
    """Generates a print-ready PDF examination diagnostic report from a submission JSON."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=36, rightMargin=36, topMargin=45, bottomMargin=45)
    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "DocTitle", parent=styles["Heading1"], fontName="Helvetica-Bold", fontSize=18, leading=22, textColor=colors.HexColor("#0f172a")
    )
    h2_style = ParagraphStyle(
        "SectionHeading", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=12, leading=16, textColor=colors.HexColor("#1e293b"), spaceBefore=10, spaceAfter=4
    )
    body_style = ParagraphStyle(
        "BodyDark", parent=styles["Normal"], fontName="Helvetica", fontSize=8.5, leading=12, textColor=colors.HexColor("#334155")
    )
    body_bold = ParagraphStyle("BodyDarkBold", parent=body_style, fontName="Helvetica-Bold")
    small_feedback = ParagraphStyle(
        "SmallFeedback", parent=styles["Normal"], fontName="Helvetica-Oblique", fontSize=8, leading=11, textColor=colors.HexColor("#475569")
    )

    elements = []

    student_name = report.get("student_name", "Student")
    cand_num = report.get("candidate_number") or "P76176A"
    paper_title = report.get("paper_title", "Pearson Edexcel IAL Statistics S1 (May 2025)")
    paper_code = report.get("paper_code", "WST01/01")
    submission_time = report.get("submission_time", "N/A")
    total_awarded = report.get("total_marks_awarded", 0)
    total_available = report.get("total_marks_available", 75)
    percentage = report.get("percentage", "0%")
    grade = report.get("grade", "U")
    grade_title = report.get("grade_title", "Official Grade")

    is_incomplete = bool(report.get("is_incomplete"))
    grade_bg = (
        colors.HexColor("#f59e0b")
        if is_incomplete
        else (
            colors.HexColor("#10b981")
            if grade in ["A*", "A"]
            else (colors.HexColor("#3b82f6") if grade == "B" else (colors.HexColor("#f59e0b") if grade in ["C", "D"] else colors.HexColor("#ef4444")))
        )
    )
    grade_display = "INCOMPLETE" if is_incomplete else _esc(grade)
    grade_font_sz = 11 if is_incomplete else 24

    banner_table = Table(
        [[
            Paragraph("<b>MarkWise Examiner Studio</b><br/><font size=7 color='#64748b'>EXAMINATION DIAGNOSTIC REPORT</font>", title_style),
            Paragraph(
                f"<font size={grade_font_sz} color='white'><b>{grade_display}</b></font><br/><font size=7 color='white'>{_esc(grade_title)}</font>",
                ParagraphStyle("GradeBox", parent=styles["Normal"], alignment=1),
            ),
        ]],
        colWidths=[420, 103],
    )
    banner_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BACKGROUND", (1, 0), (1, 0), grade_bg),
        ("ALIGN", (1, 0), (1, 0), "CENTER"),
        ("BOTTOMPADDING", (1, 0), (1, 0), 8),
        ("TOPPADDING", (1, 0), (1, 0), 8),
    ]))
    elements.extend([banner_table, Spacer(1, 8)])

    meta_table = Table(
        [
            [Paragraph("<b>Candidate Name:</b>", body_style), Paragraph(student_name, body_bold), Paragraph("<b>Total Score:</b>", body_style), Paragraph(f"<b>{total_awarded} / {total_available}</b> ({percentage})", body_bold)],
            [Paragraph("<b>Candidate No:</b>", body_style), Paragraph(cand_num, body_style), Paragraph("<b>Subject / Unit:</b>", body_style), Paragraph(f"{paper_code} • {paper_title}", body_style)],
            [Paragraph("<b>Session / Date:</b>", body_style), Paragraph("May 2025 Series", body_style), Paragraph("<b>Audited On:</b>", body_style), Paragraph(submission_time, body_style)],
        ],
        colWidths=[90, 170, 90, 173],
    )
    meta_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    elements.extend([meta_table, Spacer(1, 12), Paragraph("Executive Question Scorecard", h2_style)])

    scorecard_rows = [[
        Paragraph("<b>Q#</b>", body_bold),
        Paragraph("<b>Syllabus Chapter</b>", body_bold),
        Paragraph("<b>Score</b>", body_bold),
        Paragraph("<b>Max</b>", body_bold),
        Paragraph("<b>Yield</b>", body_bold),
        Paragraph("<b>Performance</b>", body_bold),
    ]]
    questions = report.get("questions", [])
    for q in questions:
        q_num = q.get("question_number", 1)
        chapter = q.get("chapter_title", "General")
        awarded = q.get("marks_awarded", 0)
        total = q.get("total_marks", 0)
        if q.get("is_failed", False):
            perf_text, perf_color, yield_str, score_str = "FAILED (API Spike)", "#ef4444", "—", "<font color='#ef4444'><b>FAILED</b></font>"
        else:
            yield_pct = round((awarded / max(total, 1)) * 100)
            yield_str = f"{yield_pct}%"
            perf_text = "Full Marks" if awarded == total else ("Strong" if yield_pct >= 75 else ("Satisfactory" if yield_pct >= 50 else "Needs Revision"))
            perf_color = "#10b981" if yield_pct >= 85 else ("#3b82f6" if yield_pct >= 70 else ("#f59e0b" if yield_pct >= 50 else "#ef4444"))
            score_str = f"<b>{awarded}</b>"
        scorecard_rows.append([
            Paragraph(f"Q{q_num}", body_style),
            Paragraph(chapter, body_style),
            Paragraph(score_str, body_style),
            Paragraph(f"{total}", body_style),
            Paragraph(yield_str, body_style),
            Paragraph(f"<font color='{perf_color}'><b>{perf_text}</b></font>", body_style),
        ])

    scorecard_table = Table(scorecard_rows, colWidths=[35, 238, 45, 45, 50, 110])
    scorecard_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#f1f5f9")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("ALIGN", (2, 0), (4, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    elements.extend([scorecard_table, Spacer(1, 14)])
    elements.extend(
        _build_audit_and_insights_elements(
            report,
            styles=styles,
            body_style=body_style,
            body_bold=body_bold,
            small_feedback=small_feedback,
            h2_style=h2_style,
            include_teacher_verification=True,
        )
    )

    doc.build(elements, canvasmaker=NumberedCanvas)
    return buf.getvalue()


def _build_audit_and_insights_elements(
    report: Dict[str, Any],
    *,
    styles: Any,
    body_style: ParagraphStyle,
    body_bold: ParagraphStyle,
    small_feedback: ParagraphStyle,
    h2_style: ParagraphStyle,
    include_teacher_verification: bool = True,
) -> list:
    """Builds Detailed Senior Examiner Audit & Transcriptions + Pedagogical Insights elements."""
    elements = [Paragraph("Detailed Senior Examiner Audit & Transcriptions", h2_style)]
    questions = report.get("questions", [])

    for q in questions:
        q_num = q.get("question_number", 1)
        chapter = q.get("chapter_title", "General")
        awarded = q.get("marks_awarded", 0)
        total = q.get("total_marks", 0)
        q_feedback = q.get("examiner_feedback", "")

        q_head_table = Table(
            [[Paragraph(f"<b>Question {q_num} • {chapter}</b>", body_bold), Paragraph(f"<b>{awarded} / {total} Marks</b>", ParagraphStyle("RightBold", parent=body_bold, alignment=2))]],
            colWidths=[380, 143],
        )
        q_head_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#e2e8f0")),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ]))

        parts_rows = [[
            Paragraph("<b>Part</b>", body_bold),
            Paragraph("<b>Student Transcribed Answer & Working Summary</b>", body_bold),
            Paragraph("<b>Rubric Points</b>", body_bold),
            Paragraph("<b>Marks</b>", body_bold),
        ]]
        for p in q.get("parts", []):
            code_strs = [f"{'+' if m.get('awarded') else 'x'}{_esc(m.get('code', 'M'))}" for m in p.get("mark_points_awarded", [])]
            codes_display = ", ".join(code_strs) if code_strs else "—"
            ans_text = (
                f"<b>Answer:</b> {_esc(p.get('student_answer_detected', ''))}"
                f"<br/><font color='#64748b'>{_esc(p.get('working_summary', ''))}</font>"
            )
            if p.get("examiner_feedback"):
                ans_text += f"<br/><font color='#0284c7'><i>Examiner: {_esc(p['examiner_feedback'])}</i></font>"
            if include_teacher_verification and p.get("needs_manual_review"):
                ans_text += f"<br/><font color='#b45309'><b>Manual review:</b> {_esc(p.get('review_note', 'Handwriting read inconsistently.'))}</font>"
            parts_rows.append([
                Paragraph(f"<b>{_esc(p.get('part_label', ''))}</b>", body_style),
                Paragraph(ans_text, body_style),
                Paragraph(f"<b>{codes_display}</b>", body_style),
                Paragraph(f"<b>{p.get('marks_awarded', 0)}/{p.get('marks_available', 0)}</b>", body_style),
            ])

        parts_table = Table(parts_rows, colWidths=[35, 348, 80, 60])
        parts_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("ALIGN", (3, 0), (3, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))

        q_block = [q_head_table, parts_table]
        if q_feedback:
            fb_table = Table([[Paragraph(f"<b>Question Feedback:</b> {_esc(q_feedback)}", small_feedback)]], colWidths=[523])
            fb_table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ]))
            q_block.append(fb_table)
        q_block.append(Spacer(1, 8))
        elements.append(KeepTogether(q_block))

    elements.extend([Spacer(1, 8), Paragraph("Pedagogical Insights & Targeted Revision Roadmap", h2_style)])
    strengths = report.get("strengths_summary", [])
    improvements = report.get("improvement_summary", [])
    insights_table = Table(
        [
            [Paragraph("<b>Identified Candidate Strengths</b>", body_bold), Paragraph("<b>Key Areas for Improvement & Common Pitfalls</b>", body_bold)],
            [
                Paragraph("<br/>".join([f"• {_esc(s)}" for s in strengths]) if strengths else "Strong algebraic foundation and working shown.", body_style),
                Paragraph("<br/>".join([f"• {_esc(imp)}" for imp in improvements]) if improvements else "Review exact rounding rules and precision.", body_style),
            ],
        ],
        colWidths=[260, 263],
    )
    insights_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, 0), colors.HexColor("#ecfdf5")),
        ("BACKGROUND", (1, 0), (1, 0), colors.HexColor("#fff1f2")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    elements.append(insights_table)

    if include_teacher_verification:
        review_items = report.get("manual_review_items") or []
        if review_items:
            review_table = Table(
                [[Paragraph(
                    "<b>Teacher verification required</b> — independent AI reads of the handwriting disagreed on:<br/>"
                    + "<br/>".join(f"• {_esc(n)}" for n in review_items),
                    body_style,
                )]],
                colWidths=[523],
            )
            review_table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fffbeb")),
                ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#f59e0b")),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ]))
            elements.extend([Spacer(1, 10), review_table])

    return elements


def generate_audit_appendix_pdf(report: Dict[str, Any]) -> bytes:
    """Generates only the Detailed Senior Examiner Audit & Transcriptions + Pedagogical Insights pages."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=36, rightMargin=36, topMargin=45, bottomMargin=45)
    styles = getSampleStyleSheet()

    h2_style = ParagraphStyle(
        "SectionHeading", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=12, leading=16, textColor=colors.HexColor("#1e293b"), spaceBefore=10, spaceAfter=4
    )
    body_style = ParagraphStyle(
        "BodyDark", parent=styles["Normal"], fontName="Helvetica", fontSize=8.5, leading=12, textColor=colors.HexColor("#334155")
    )
    body_bold = ParagraphStyle("BodyDarkBold", parent=body_style, fontName="Helvetica-Bold")
    small_feedback = ParagraphStyle(
        "SmallFeedback", parent=styles["Normal"], fontName="Helvetica-Oblique", fontSize=8, leading=11, textColor=colors.HexColor("#475569")
    )

    elements = _build_audit_and_insights_elements(
        report,
        styles=styles,
        body_style=body_style,
        body_bold=body_bold,
        small_feedback=small_feedback,
        h2_style=h2_style,
        include_teacher_verification=False,
    )
    doc.build(elements, canvasmaker=NumberedCanvas)
    return buf.getvalue()
