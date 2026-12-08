import io
from typing import Any, Dict, List
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def generate_parent_report_pdf(report: Dict[str, Any], teacher_feedback: str = "") -> bytes:
    """Generates a 1-page Parent Report Card PDF styled to match the MarkWise Marked Paper aesthetic."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=38, rightMargin=38, topMargin=38, bottomMargin=38)
    styles = getSampleStyleSheet()

    ink_dark = colors.HexColor("#3f1215")
    ink_red = colors.HexColor("#cc1622")
    rose_bg = colors.HexColor("#fff5f5")
    rose_edge = colors.HexColor("#f0b4b4")
    cream_bg = colors.HexColor("#fbf9f5")
    cream_edge = colors.HexColor("#e8dfd2")
    muted = colors.HexColor("#6b5b65")
    green_ink = colors.HexColor("#166534")
    green_bg = colors.HexColor("#dcfce7")
    amber_ink = colors.HexColor("#b45309")
    amber_bg = colors.HexColor("#fef3c7")
    red_bg = colors.HexColor("#fee2e2")

    title_style = ParagraphStyle(
        "ParentTitle", parent=styles["Heading1"], fontName="Helvetica-Bold", fontSize=18, leading=22, textColor=ink_dark
    )
    h2_style = ParagraphStyle(
        "ParentH2", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=ink_dark, spaceBefore=11, spaceAfter=5
    )
    body = ParagraphStyle(
        "ParentBody", parent=styles["Normal"], fontName="Helvetica", fontSize=9.3, leading=13.5, textColor=colors.HexColor("#33292c")
    )
    body_bold = ParagraphStyle("ParentBold", parent=body, fontName="Helvetica-Bold", textColor=ink_dark)

    student_name = report.get("student_name", "Student")
    cand_num = report.get("candidate_number") or "—"
    paper_title = report.get("paper_title", "Assessment")
    paper_code = report.get("paper_code") or report.get("subject_code") or ""
    submission_time = report.get("submission_time", "")
    total_awarded = report.get("total_marks_awarded", 0)
    total_available = report.get("total_marks_available", 75)
    percentage = report.get("percentage", "0%")
    grade = report.get("grade", "U")

    # Clean full-width Marked-Paper style header (leaves top-right clear for teacher rubber stamp)
    banner = Table(
        [[
            Paragraph(
                f"<font size=8 color='#cc1622'><b>MARKWISE · PARENT PROGRESS SUMMARY</b></font><br/>"
                f"<b>{student_name}</b><br/>"
                f"<font size=9 color='#6b5b65'>{paper_code + ' · ' if paper_code else ''}{paper_title}</font>",
                title_style,
            ),
        ]],
        colWidths=[519],
    )
    banner.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BACKGROUND", (0, 0), (-1, -1), rose_bg),
        ("LINEBEFORE", (0, 0), (0, 0), 4, ink_red),
        ("BOX", (0, 0), (-1, -1), 0.7, rose_edge),
        ("TOPPADDING", (0, 0), (-1, -1), 11),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 11),
        ("LEFTPADDING", (0, 0), (-1, -1), 12),
        ("RIGHTPADDING", (0, 0), (-1, -1), 12),
    ]))
    elements = [banner, Spacer(1, 9)]

    standing = (
        "Strong Progress"
        if grade in ["A*", "A", "B"]
        else ("Developing Steadily" if grade in ["C", "D"] else "Needs Extra Practice")
    )
    meta = Table(
        [[
            Paragraph(f"<b>Score:</b> <font color='#cc1622'><b>{total_awarded}/{total_available} ({percentage}) · Grade {grade}</b></font>", body),
            Paragraph(f"<b>Candidate ID:</b> {cand_num}", body),
            Paragraph(f"<b>Graded:</b> {submission_time or 'Recent'}", body),
            Paragraph(f"<b>Standing:</b> <b>{standing}</b>", body),
        ]],
        colWidths=[165, 110, 120, 124],
    )
    meta.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), cream_bg),
        ("BOX", (0, 0), (-1, -1), 0.6, cream_edge),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, cream_edge),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
    ]))
    elements.extend([meta, Paragraph("Topic Performance Breakdown", h2_style)])

    topic_map: Dict[str, List[int]] = {}
    for q in report.get("questions", []):
        if q.get("is_failed"):
            continue
        ch = q.get("chapter_title") or "General Topic"
        topic_map.setdefault(ch, [0, 0])
        topic_map[ch][0] += int(q.get("marks_awarded", 0) or 0)
        topic_map[ch][1] += int(q.get("total_marks", 0) or 0)

    topic_rows = [[
        Paragraph("<b>Topic Covered</b>", body_bold),
        Paragraph("<b>Marks</b>", body_bold),
        Paragraph("<b>Mastery</b>", body_bold),
        Paragraph("<b>Examiner Note for Parents</b>", body_bold),
    ]]
    row_styles: List[Any] = [
        ("BACKGROUND", (0, 0), (-1, 0), rose_bg),
        ("LINEBELOW", (0, 0), (-1, 0), 1.0, rose_edge),
        ("BOX", (0, 0), (-1, -1), 0.6, rose_edge),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, cream_edge),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]

    for idx, (ch, (aw, tot)) in enumerate(topic_map.items(), start=1):
        pct = round((aw / max(1, tot)) * 100)
        if pct >= 80:
            status_lbl = "<font color='#166534'><b>★ Confident &amp; Accurate</b></font>"
            badge_bg = green_bg
        elif pct >= 55:
            status_lbl = "<font color='#b45309'><b>● Good Foundation — Minor Slips</b></font>"
            badge_bg = amber_bg
        else:
            status_lbl = "<font color='#cc1622'><b>▲ Priority Topic to Revise</b></font>"
            badge_bg = red_bg
        topic_rows.append([
            Paragraph(ch, body_bold),
            Paragraph(f"<b>{aw} / {tot}</b>", body),
            Paragraph(f"<b>{pct}%</b>", body),
            Paragraph(status_lbl, body),
        ])
        row_styles.append(("BACKGROUND", (3, idx), (3, idx), badge_bg))

    if len(topic_rows) > 1:
        t_table = Table(topic_rows, colWidths=[215, 62, 58, 184])
        t_table.setStyle(TableStyle(row_styles))
        elements.append(t_table)

    elements.append(Paragraph("Key Takeaways &amp; How to Support Next Steps", h2_style))
    strengths = (report.get("strengths_summary") or [])[:3]
    improvements = (report.get("improvement_summary") or [])[:3]
    s_html = "<br/>".join([f"✓ {s}" for s in strengths]) if strengths else "✓ Completed the assessment and demonstrated clear effort."
    i_html = "<br/>".join([f"→ {i}" for i in improvements]) if improvements else "→ Practice writing full step-by-step working and reviewing missed topic questions."

    takeaways = Table(
        [
            [Paragraph("<font color='#166534'><b>What Went Well</b></font>", body_bold), Paragraph("<font color='#cc1622'><b>Focus Before Next Exam</b></font>", body_bold)],
            [Paragraph(s_html, body), Paragraph(i_html, body)],
        ],
        colWidths=[256, 263],
    )
    takeaways.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, 0), green_bg),
        ("BACKGROUND", (1, 0), (1, 0), rose_bg),
        ("BACKGROUND", (0, 1), (-1, 1), colors.white),
        ("BOX", (0, 0), (-1, -1), 0.6, rose_edge),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, cream_edge),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    elements.append(takeaways)

    if teacher_feedback and teacher_feedback.strip():
        elements.append(Spacer(1, 10))
        note = Table(
            [[Paragraph(f"<font color='#cc1622'><b>Teacher's Note:</b></font><br/>{teacher_feedback.strip()}", body)]],
            colWidths=[519],
        )
        note.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), rose_bg),
            ("LINEBEFORE", (0, 0), (0, 0), 3.5, ink_red),
            ("BOX", (0, 0), (-1, -1), 0.6, rose_edge),
            ("TOPPADDING", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ]))
        elements.append(note)

    doc.build(elements)
    return buf.getvalue()
