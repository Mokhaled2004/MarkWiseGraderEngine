import io
from typing import Any, Dict
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from src.correction.pdf.canvas import NumberedCanvas


def generate_student_progress_pdf(payload: Dict[str, Any]) -> bytes:
    """Generates a holistic Student Progress & Mistake Bank summary PDF across assessments."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=40, rightMargin=40, topMargin=42, bottomMargin=42)
    styles = getSampleStyleSheet()
    plum = colors.HexColor("#26192e")
    body = ParagraphStyle("SPBody", parent=styles["Normal"], fontName="Helvetica", fontSize=9.5, leading=13.5, textColor=colors.HexColor("#334155"))
    body_bold = ParagraphStyle("SPBold", parent=body, fontName="Helvetica-Bold", textColor=plum)
    h2 = ParagraphStyle("SPH2", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=12, leading=16, textColor=plum, spaceBefore=12, spaceAfter=5)

    name = payload.get("student_name", "Student")
    cand = payload.get("candidate_number") or "—"
    cohort = payload.get("cohort_name") or "General Cohort"
    avg_pct = payload.get("average_pct", 0)
    trend = payload.get("trend_label", "Steady")
    reports = payload.get("reports", [])
    mistakes = payload.get("top_mistakes", [])

    elements = []
    header = Table(
        [[
            Paragraph(f"<b>{name} — Overall Progress &amp; Mistake Analysis</b><br/><font size=8 color='#716578'>Cohort: {cohort} • Candidate #{cand}</font>", ParagraphStyle("T", parent=styles["Heading1"], fontName="Helvetica-Bold", fontSize=16, leading=20, textColor=plum)),
            Paragraph(f"<font size=18 color='white'><b>{avg_pct}%</b></font><br/><font size=7 color='white'>AVG SCORE</font>", ParagraphStyle("G", parent=styles["Normal"], alignment=1)),
        ]],
        colWidths=[415, 100],
    )
    header.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BACKGROUND", (1, 0), (1, 0), plum),
        ("TOPPADDING", (1, 0), (1, 0), 8),
        ("BOTTOMPADDING", (1, 0), (1, 0), 8),
    ]))
    elements.extend([header, Spacer(1, 8)])

    kpi = Table(
        [[
            Paragraph(f"<b>Assessments Completed:</b> {len(reports)}", body),
            Paragraph(f"<b>Progress Trend:</b> {trend}", body_bold),
            Paragraph(f"<b>Repeated Pitfalls:</b> {payload.get('repeated_count', 0)}", body),
            Paragraph(f"<b>Conquered Pitfalls:</b> {payload.get('conquered_count', 0)}", body),
        ]],
        colWidths=[135, 130, 125, 125],
    )
    kpi.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fbf9f5")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#ebe3d7")),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#ebe3d7")),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
    ]))
    elements.extend([kpi, Paragraph("Assessment History", h2)])

    r_rows = [[Paragraph("<b>Assessment</b>", body_bold), Paragraph("<b>Type</b>", body_bold), Paragraph("<b>Score</b>", body_bold), Paragraph("<b>Grade</b>", body_bold), Paragraph("<b>Date</b>", body_bold)]]
    for r in reports[:12]:
        r_rows.append([
            Paragraph(str(r.get("title", "")), body),
            Paragraph(str(r.get("type", "")).capitalize(), body),
            Paragraph(f"{r.get('awarded', 0)} / {r.get('available', 0)} ({r.get('percentage', '0%')})", body),
            Paragraph(f"<b>{r.get('grade', '—')}</b>", body),
            Paragraph(str(r.get("date", "")), body),
        ])
    if len(r_rows) > 1:
        rt = Table(r_rows, colWidths=[205, 75, 105, 50, 80])
        rt.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), plum),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#ebe3d7")),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#f1f5f9")),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ]))
        elements.append(rt)

    elements.append(Paragraph("Mistake Bank Focus Areas &amp; Golden Rules", h2))
    if mistakes:
        m_rows = [[Paragraph("<b>Recurring Pattern</b>", body_bold), Paragraph("<b>Marks Lost</b>", body_bold), Paragraph("<b>Golden Rule to Fix It</b>", body_bold)]]
        for m in mistakes[:6]:
            m_rows.append([
                Paragraph(f"<b>{m.get('label', '')}</b> ({m.get('count', 1)}x)", body),
                Paragraph(f"-{m.get('marks_lost', 0)} pts", body),
                Paragraph(str(m.get("golden_rule", "")), body),
            ])
        mt = Table(m_rows, colWidths=[150, 70, 295])
        mt.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#fff7ed")),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#ebe3d7")),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#ebe3d7")),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        elements.append(mt)
    else:
        elements.append(Paragraph("No recurring mistake patterns recorded yet.", body))

    doc.build(elements, canvasmaker=NumberedCanvas)
    return buf.getvalue()
