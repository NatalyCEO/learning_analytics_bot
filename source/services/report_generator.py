"""Генерация аналитических PDF/PPTX отчётов.

Секции: title, lines, kpis, table, charts, schema.
PDF — fpdf2 + DejaVu; PPTX — widescreen, тёмный фон, teal/amber акценты.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
FONTS_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"


def _reports_dir() -> Path:
    path = ROOT / "data" / "reports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _safe_name(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in value)[:80]


def _font_pair() -> tuple[Path, Path]:
    regular = FONTS_DIR / "DejaVuSans.ttf"
    bold = FONTS_DIR / "DejaVuSans-Bold.ttf"
    if regular.exists() and bold.exists():
        return regular, bold
    fallbacks = [
        (FONTS_DIR / "ReportSans.ttf", FONTS_DIR / "ReportSans-Bold.ttf"),
        (Path(r"C:\Windows\Fonts\arial.ttf"), Path(r"C:\Windows\Fonts\arialbd.ttf")),
        (
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ),
    ]
    for reg, bld in fallbacks:
        if reg.exists():
            return reg, bld if bld.exists() else reg
    raise RuntimeError(
        f"Не найдены шрифты DejaVu. Положите DejaVuSans.ttf в {FONTS_DIR}"
    )


def _chart_entry(path: str | None, caption: str) -> dict[str, str] | None:
    if not path:
        return None
    return {"path": path, "caption": caption}


def _append_chart(section: dict[str, Any], path: str | None, caption: str) -> None:
    entry = _chart_entry(path, caption)
    if not entry:
        return
    section.setdefault("charts", []).append(entry)


def _trim_for_brief(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """brief: первые 2 секции, максимум 1 график на весь отчёт."""
    trimmed = []
    charts_left = 1
    for section in sections[:2]:
        copy = dict(section)
        charts = list(copy.get("charts") or [])
        if charts_left <= 0:
            copy.pop("charts", None)
        elif charts:
            copy["charts"] = charts[:charts_left]
            charts_left -= len(copy["charts"])
        trimmed.append(copy)
    return trimmed


# --- Выводы: гибрид LLM + rule-based ---

FACTOR_RU = {
    "attendance": "посещаемость",
    "grade": "оценки",
    "debt": "академические долги",
    "lms": "активность в LMS",
}


def _rule_based_conclusions(report_type: str, facts: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    high = int(facts.get("high_risk_count") or 0)
    total = int(facts.get("students_total") or 0)
    warnings = int(facts.get("warnings_count") or 0)
    quality = int(facts.get("quality_issues") or 0)
    worsening = int(facts.get("worsening_count") or 0)
    forecast = facts.get("forecast_score")
    att_trend = facts.get("attendance_trend")
    grade_trend = facts.get("grade_trend")
    main_factor = facts.get("main_factor")

    if report_type == "group_semester":
        if total and high / max(total, 1) >= 0.3:
            lines.append(
                f"Высокая доля риска: {high} из {total} студентов в категории «высокий» — нужна эскалация куратору и замдекану."
            )
        elif high:
            lines.append(f"В зоне высокого риска {high} студент(ов); приоритет — индивидуальные планы сопровождения.")
        else:
            lines.append("Студентов с высоким риском нет; сохранить регулярный мониторинг.")
        if worsening:
            lines.append(f"У {worsening} студент(ов) риск растёт за 4 недели — усилить профилактику.")
        if facts.get("avg_attendance") is not None and float(facts["avg_attendance"]) < 70:
            lines.append("Средняя посещаемость ниже 70% — фокус на контроле явки и напоминаниях.")
        if facts.get("avg_grade") is not None and float(facts["avg_grade"]) < 3.5:
            lines.append("Средний балл группы ниже 3.5 — организовать консультации по отстающим дисциплинам.")
    elif report_type == "student_support":
        score = facts.get("risk_score")
        cat = facts.get("risk_category") or "—"
        lines.append(f"Текущий риск {score} ({cat})" + (
            f", главный фактор — {FACTOR_RU.get(str(main_factor), main_factor)}."
            if main_factor else "."
        ))
        if forecast is not None:
            lines.append(f"Прогноз через 4 недели: {forecast} — "
                         + ("требуется срочный план." if float(forecast) >= 60 else "держать на контроле."))
        if att_trend == "worsening":
            lines.append("Посещаемость снижается — приоритет напоминаний и личной беседы.")
        if grade_trend == "worsening":
            lines.append("Динамика оценок ухудшается — консультации по проблемным дисциплинам.")
        plan = facts.get("top_actions") or []
        if plan:
            lines.append(f"Ближайший шаг: {plan[0]}")
    else:  # management_digest
        lines.append(f"Контингент высокого риска: {high}; предупреждений: {warnings}; проблем данных: {quality}.")
        if high >= 5:
            lines.append("Рекомендуется совещание по сопровождению и распределение ответственных по топ-риску.")
        elif high:
            lines.append("Точечно закрыть планы сопровождения для студентов высокого риска.")
        else:
            lines.append("Системных очагов высокого риска нет — мониторинг по расписанию.")
        if warnings:
            lines.append("Разбирать предупреждения watchdog по приоритету severity=high.")
        if quality:
            lines.append("Устранить проблемы качества данных — иначе аналитика будет смещена.")

    while len(lines) < 3:
        lines.append("Повторно оценить риск через 2 недели и скорректировать меры.")
    return lines[:5]


def _llm_conclusions(report_type: str, facts: dict[str, Any]) -> list[str] | None:
    try:
        from source.core.client import create_client, get_model_uri

        client = create_client()
        model = get_model_uri()
        prompt = (
            "Ты — аналитик учебной успеваемости. На основе JSON-фактов напиши 3–5 коротких тезисов-выводов "
            "на русском для раздела «Выводы» отчёта. Без воды, без приветствий, только тезисы списком "
            "(каждый тезис с новой строки, без нумерации и маркеров). Только факты из JSON.\n\n"
            f"Тип отчёта: {report_type}\n"
            f"Факты:\n{json.dumps(facts, ensure_ascii=False)}"
        )
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "Краткий аналитический вывод по данным отчёта."},
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
            max_tokens=400,
        )
        text = (resp.choices[0].message.content or "").strip()
        if not text:
            return None
        raw_lines = [ln.strip(" •-\t") for ln in text.splitlines() if ln.strip()]
        # иногда модель отдаёт одним абзацем
        if len(raw_lines) == 1 and ". " in raw_lines[0]:
            raw_lines = [p.strip() for p in re.split(r"(?<=[.!?])\s+", raw_lines[0]) if p.strip()]
        return raw_lines[:5] or None
    except Exception:
        return None


def build_conclusions(
    report_type: str,
    facts: dict[str, Any],
    *,
    use_llm: bool = True,
) -> list[str]:
    if use_llm:
        llm = _llm_conclusions(report_type, facts)
        if llm:
            return llm
    return _rule_based_conclusions(report_type, facts)


# --- Markdown (совместимость) ---

def sections_to_markdown(title: str, sections: list[dict[str, Any]], *, subtitle: str = "") -> str:
    """Собрать markdown-текст отчёта (как в практике Deep Research)."""
    lines = [f"# {title}", ""]
    if subtitle:
        lines.append(subtitle)
        lines.append("")
    lines.append(f"*Дата формирования: {date.today().isoformat()}*")
    lines.append("")
    lines.append("---")
    lines.append("")
    for section in sections:
        lines.append(f"## {section['title']}")
        lines.append("")
        for kpi in section.get("kpis") or []:
            lines.append(f"- **{kpi.get('label')}**: {kpi.get('value')}")
        for line in section.get("lines") or []:
            text = str(line).strip()
            if not text:
                continue
            if text.startswith(("- ", "* ", "• ")):
                lines.append(text.replace("• ", "- ", 1))
            else:
                lines.append(f"- {text}")
        table = section.get("table")
        if table:
            headers = table.get("headers") or []
            if headers:
                lines.append("")
                lines.append("| " + " | ".join(str(h) for h in headers) + " |")
                lines.append("| " + " | ".join("---" for _ in headers) + " |")
                for row in table.get("rows") or []:
                    lines.append("| " + " | ".join(str(c) for c in row) + " |")
        for step in (section.get("schema") or {}).get("steps") or []:
            lines.append(f"- → {step}")
        for chart in section.get("charts") or []:
            lines.append(f"- [график] {chart.get('caption') or chart.get('path')}")
        lines.append("")
        lines.append("---")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def generate_pdf_from_markdown(content: str, filename: str) -> str:
    """PDF из markdown — логика как generate_pdf в DeepResearchLab.ipynb."""
    try:
        from fpdf import FPDF
    except ImportError as exc:
        raise RuntimeError("Установите fpdf2: pip install fpdf2") from exc

    regular, bold = _font_pair()
    output = _reports_dir() / filename

    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()
    pdf.add_font("DejaVu", "", str(regular))
    pdf.add_font("DejaVu", "B", str(bold))
    pdf.set_font("DejaVu", size=11)

    for line in content.split("\n"):
        stripped = line.strip()
        if not stripped:
            pdf.ln(4)
            continue

        if stripped.startswith("### "):
            pdf.set_font("DejaVu", "B", 13)
            pdf.multi_cell(0, 7, stripped[4:])
            pdf.ln(2)
            pdf.set_font("DejaVu", "", 11)
        elif stripped.startswith("## "):
            pdf.set_font("DejaVu", "B", 15)
            pdf.multi_cell(0, 8, stripped[3:])
            pdf.ln(3)
            pdf.set_font("DejaVu", "", 11)
        elif stripped.startswith("# "):
            pdf.set_font("DejaVu", "B", 18)
            pdf.multi_cell(0, 10, stripped[2:])
            pdf.ln(4)
            pdf.set_font("DejaVu", "", 11)
        elif stripped.startswith("- ") or stripped.startswith("* "):
            text = stripped[2:]
            text = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
            pdf.cell(5)
            pdf.multi_cell(0, 6, f"• {text}")
            pdf.ln(1)
        elif stripped.startswith("---"):
            pdf.ln(3)
            y = pdf.get_y()
            pdf.set_draw_color(78, 203, 197)
            pdf.set_line_width(0.4)
            pdf.line(10, y, 200, y)
            pdf.ln(3)
        else:
            text = re.sub(r"\*\*(.*?)\*\*", r"\1", stripped)
            text = re.sub(r"\*(.*?)\*", r"\1", text)
            if text.lower().startswith("дата"):
                pdf.set_text_color(90, 90, 100)
            pdf.multi_cell(0, 6, text)
            pdf.set_text_color(0, 0, 0)
            pdf.ln(1)

    pdf.output(str(output))
    return str(output)


# --- PDF rich renderer ---

def _pdf_reset_x(pdf) -> None:
    pdf.set_x(pdf.l_margin)


def _pdf_ensure_space(pdf, need: float = 40) -> None:
    if pdf.get_y() + need > pdf.h - pdf.b_margin:
        pdf.add_page()
    _pdf_reset_x(pdf)


def _pdf_add_table(pdf, headers: list[str], rows: list[list[Any]]) -> None:
    if not headers:
        return
    usable = pdf.w - pdf.l_margin - pdf.r_margin
    col_w = usable / len(headers)
    line_h = 6
    max_chars = max(8, int(col_w / 2.2))

    def draw_row(cells: list[str], *, header: bool = False) -> None:
        _pdf_ensure_space(pdf, line_h + 2)
        pdf.set_font("DejaVu", "B" if header else "", 8 if len(headers) > 4 else 9)
        if header:
            pdf.set_fill_color(26, 26, 46)
            pdf.set_text_color(255, 255, 255)
        else:
            pdf.set_fill_color(245, 247, 250)
            pdf.set_text_color(20, 20, 30)
        x0 = pdf.l_margin
        y0 = pdf.get_y()
        clipped = [str(c)[:max_chars] for c in cells]
        for i, text in enumerate(clipped):
            pdf.set_xy(x0 + i * col_w, y0)
            pdf.cell(col_w, line_h, text, border=1, fill=True)
        pdf.set_xy(x0, y0 + line_h)
        pdf.set_text_color(0, 0, 0)

    draw_row([str(h) for h in headers], header=True)
    for row in rows:
        padded = [str(row[i]) if i < len(row) else "" for i in range(len(headers))]
        draw_row(padded, header=False)
    pdf.ln(3)
    _pdf_reset_x(pdf)
    pdf.set_font("DejaVu", "", 11)


def _pdf_add_chart(pdf, chart: dict[str, str]) -> None:
    path = chart.get("path")
    if not path or not Path(path).exists():
        return
    _pdf_ensure_space(pdf, 70)
    caption = chart.get("caption") or ""
    if caption:
        pdf.set_font("DejaVu", "B", 10)
        pdf.set_text_color(40, 40, 50)
        _pdf_reset_x(pdf)
        pdf.multi_cell(0, 6, caption)
        pdf.set_text_color(0, 0, 0)
        pdf.ln(1)
    usable = pdf.w - pdf.l_margin - pdf.r_margin
    _pdf_reset_x(pdf)
    pdf.image(path, x=pdf.l_margin, w=min(usable, 170))
    pdf.ln(4)
    _pdf_reset_x(pdf)
    pdf.set_font("DejaVu", "", 11)


def _pdf_add_schema(pdf, schema: dict[str, Any]) -> None:
    steps = schema.get("steps") or []
    if not steps:
        return
    _pdf_reset_x(pdf)
    pdf.set_font("DejaVu", "B", 11)
    pdf.multi_cell(0, 6, "Схема действий")
    pdf.ln(2)
    for i, step in enumerate(steps, 1):
        _pdf_ensure_space(pdf, 18)
        y = pdf.get_y()
        x = pdf.l_margin
        w = pdf.w - pdf.l_margin - pdf.r_margin
        pdf.set_fill_color(232, 248, 247)
        pdf.set_draw_color(78, 203, 197)
        pdf.set_font("DejaVu", "", 9)
        pdf.set_xy(x, y)
        pdf.multi_cell(w, 6, f"{i}. {step}", border=1, fill=True)
        if i < len(steps):
            pdf.set_draw_color(78, 203, 197)
            pdf.set_line_width(0.5)
            cx = x + w / 2
            y2 = pdf.get_y()
            pdf.line(cx, y2, cx, y2 + 3)
            pdf.ln(3)
    pdf.ln(2)
    _pdf_reset_x(pdf)
    pdf.set_font("DejaVu", "", 11)


def generate_pdf_report(store, *, title: str, sections: list[dict[str, Any]], filename: str) -> str:
    try:
        from fpdf import FPDF
    except ImportError as exc:
        raise RuntimeError("Установите fpdf2: pip install fpdf2") from exc

    regular, bold = _font_pair()
    output = _reports_dir() / filename
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()
    pdf.add_font("DejaVu", "", str(regular))
    pdf.add_font("DejaVu", "B", str(bold))

    _pdf_reset_x(pdf)
    pdf.set_font("DejaVu", "B", 18)
    pdf.multi_cell(0, 10, title)
    pdf.ln(2)
    _pdf_reset_x(pdf)
    pdf.set_font("DejaVu", "", 10)
    pdf.set_text_color(90, 90, 100)
    pdf.multi_cell(0, 6, "Кот-аналитик — аналитический отчёт учебной успеваемости")
    _pdf_reset_x(pdf)
    pdf.multi_cell(0, 6, f"Дата формирования: {date.today().isoformat()}")
    pdf.set_text_color(0, 0, 0)
    pdf.ln(2)
    y = pdf.get_y()
    pdf.set_draw_color(78, 203, 197)
    pdf.set_line_width(0.6)
    pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
    pdf.ln(6)

    for section in sections:
        _pdf_ensure_space(pdf, 28)
        pdf.set_font("DejaVu", "B", 15)
        pdf.multi_cell(0, 8, section["title"])
        pdf.ln(2)
        pdf.set_draw_color(78, 203, 197)
        pdf.set_line_width(0.3)
        y = pdf.get_y()
        pdf.line(pdf.l_margin, y, pdf.l_margin + 70, y)
        pdf.ln(4)

        kpis = section.get("kpis") or []
        if kpis:
            pdf.set_font("DejaVu", "", 11)
            for kpi in kpis:
                _pdf_reset_x(pdf)
                pdf.set_x(pdf.l_margin + 5)
                pdf.multi_cell(pdf.w - pdf.l_margin - pdf.r_margin - 5, 6, f"* {kpi.get('label')}: {kpi.get('value')}")
                pdf.ln(1)

        for line in section.get("lines") or []:
            text = str(line).strip()
            if not text:
                continue
            text = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
            pdf.set_font("DejaVu", "", 11)
            _pdf_reset_x(pdf)
            pdf.set_x(pdf.l_margin + 5)
            pdf.multi_cell(pdf.w - pdf.l_margin - pdf.r_margin - 5, 6, f"* {text}")
            pdf.ln(1)

        table = section.get("table")
        if table:
            pdf.ln(2)
            _pdf_add_table(pdf, table.get("headers") or [], table.get("rows") or [])

        schema = section.get("schema")
        if schema:
            _pdf_add_schema(pdf, schema)

        for chart in section.get("charts") or []:
            _pdf_add_chart(pdf, chart)

        pdf.ln(4)
        y = pdf.get_y()
        pdf.set_draw_color(200, 200, 210)
        pdf.set_line_width(0.2)
        pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
        pdf.ln(6)
        _pdf_reset_x(pdf)

    pdf.output(str(output))
    return str(output)


# --- PPTX ---

DARK_BG = (0x1A, 0x1A, 0x2E)
PRIMARY = (0x4E, 0xCB, 0xC5)
SECONDARY = (0x00, 0x98, 0xDB)
ACCENT = (0xFF, 0xD7, 0x00)
WHITE = (0xFF, 0xFF, 0xFF)
LIGHT_GRAY = (0xBB, 0xBB, 0xBB)
DARK_CARD = (0x25, 0x25, 0x45)


def _rgb(rgb: tuple[int, int, int]):
    from pptx.dml.color import RGBColor

    return RGBColor(*rgb)


def _add_bg(slide, color=DARK_BG) -> None:
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = _rgb(color)


def _add_text_box(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    text: str,
    *,
    font_size: int = 18,
    color=WHITE,
    bold: bool = False,
    align=None,
):
    from pptx.util import Inches, Pt
    from pptx.enum.text import PP_ALIGN

    if align is None:
        align = PP_ALIGN.LEFT
    box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = box.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = text
    p.font.size = Pt(font_size)
    p.font.color.rgb = _rgb(color)
    p.font.bold = bold
    p.font.name = "Arial"
    p.alignment = align
    return box


def _add_bullets(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    items: list[str],
    *,
    font_size: int = 16,
    color=LIGHT_GRAY,
) -> None:
    from pptx.util import Inches, Pt

    box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = box.text_frame
    tf.word_wrap = True
    for i, item in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = item if item.startswith(("▸", "•", "–", "-")) else f"▸ {item}"
        p.font.size = Pt(font_size)
        p.font.color.rgb = _rgb(color)
        p.font.name = "Arial"
        p.space_after = Pt(8)


def _add_accent_line(slide, left: float, top: float, width: float, color=PRIMARY) -> None:
    from pptx.util import Inches, Pt
    from pptx.enum.shapes import MSO_SHAPE

    shape = slide.shapes.add_shape(
        MSO_SHAPE.RECTANGLE,
        Inches(left),
        Inches(top),
        Inches(width),
        Pt(3),
    )
    shape.fill.solid()
    shape.fill.fore_color.rgb = _rgb(color)
    shape.line.fill.background()


def _add_kpi_card(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    *,
    label: str,
    value: str,
) -> None:
    from pptx.util import Inches, Pt
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN

    card = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE,
        Inches(left),
        Inches(top),
        Inches(width),
        Inches(height),
    )
    card.fill.solid()
    card.fill.fore_color.rgb = _rgb(DARK_CARD)
    card.line.fill.background()
    _add_text_box(
        slide, left + 0.15, top + 0.2, width - 0.3, 0.4, label,
        font_size=12, color=LIGHT_GRAY, align=PP_ALIGN.LEFT,
    )
    _add_text_box(
        slide, left + 0.15, top + 0.55, width - 0.3, 0.7, value,
        font_size=26, color=PRIMARY, bold=True, align=PP_ALIGN.LEFT,
    )


def _add_table_slide(slide, headers: list[str], rows: list[list[Any]], *, top: float = 1.3) -> None:
    from pptx.util import Inches, Pt

    if not headers:
        return
    display_rows = rows[:10]
    table_shape = slide.shapes.add_table(
        len(display_rows) + 1,
        len(headers),
        Inches(0.7),
        Inches(top),
        Inches(12),
        Inches(min(5.5, 0.45 * (len(display_rows) + 1) + 0.3)),
    ).table
    for i, h in enumerate(headers):
        cell = table_shape.cell(0, i)
        cell.text = str(h)
        for p in cell.text_frame.paragraphs:
            p.font.size = Pt(11)
            p.font.bold = True
            p.font.color.rgb = _rgb(WHITE)
            p.font.name = "Arial"
        cell.fill.solid()
        cell.fill.fore_color.rgb = _rgb(DARK_CARD)
    for r, row in enumerate(display_rows):
        for c in range(len(headers)):
            cell = table_shape.cell(r + 1, c)
            cell.text = str(row[c]) if c < len(row) else ""
            for p in cell.text_frame.paragraphs:
                p.font.size = Pt(10)
                p.font.color.rgb = _rgb(LIGHT_GRAY)
                p.font.name = "Arial"
            cell.fill.solid()
            cell.fill.fore_color.rgb = _rgb(DARK_BG)


def generate_pptx_report(
    store,
    *,
    title: str,
    sections: list[dict[str, Any]],
    filename: str,
    brief: bool = False,
) -> str:
    try:
        from pptx import Presentation
        from pptx.util import Inches
        from pptx.enum.text import PP_ALIGN
    except ImportError as exc:
        raise RuntimeError("Установите python-pptx: pip install python-pptx") from exc

    output = _reports_dir() / filename
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    display_title = title if not brief else f"{title} (кратко)"
    sections_use = sections

    # Title slide
    slide = prs.slides.add_slide(blank)
    _add_bg(slide)
    _add_text_box(
        slide, 1.2, 2.0, 10.9, 1.4, display_title,
        font_size=36 if brief else 40, color=WHITE, bold=True, align=PP_ALIGN.CENTER,
    )
    _add_accent_line(slide, 4.2, 3.5, 4.9)
    _add_text_box(
        slide, 1.5, 3.8, 10.3, 0.8,
        "Кот-аналитик · аналитика успеваемости"
        + (" · краткая версия" if brief else ""),
        font_size=18, color=LIGHT_GRAY, align=PP_ALIGN.CENTER,
    )
    _add_text_box(
        slide, 1.5, 5.6, 10.3, 0.5,
        f"Дата: {date.today().isoformat()}",
        font_size=14, color=PRIMARY, align=PP_ALIGN.CENTER,
    )

    for section in sections_use:
        kpis = section.get("kpis") or []
        lines = [str(x) for x in (section.get("lines") or []) if str(x).strip()]
        if brief:
            lines = lines[:6]
        table = section.get("table")
        charts = section.get("charts") or []
        schema = section.get("schema")
        has_rich = bool(kpis or table or charts or schema)

        # KPI / intro slide
        slide = prs.slides.add_slide(blank)
        _add_bg(slide)
        _add_text_box(
            slide, 0.7, 0.35, 12, 0.7, section["title"],
            font_size=32, color=WHITE, bold=True,
        )
        _add_accent_line(slide, 0.7, 1.05, 4.5)

        if kpis:
            cards = kpis[:4]
            positions = [(0.7, 1.5), (3.9, 1.5), (7.1, 1.5), (10.3, 1.5)]
            for (left, top), kpi in zip(positions, cards):
                _add_kpi_card(
                    slide, left, top, 2.9, 1.5,
                    label=str(kpi.get("label") or "Показатель"),
                    value=str(kpi.get("value") if kpi.get("value") is not None else "—"),
                )
            if lines:
                _add_bullets(slide, 0.7, 3.4, 11.8, 3.5, lines, font_size=15)
        elif lines and not has_rich:
            _add_bullets(slide, 0.7, 1.4, 11.8, 5.5, lines or ["Нет данных"], font_size=18)
        elif lines:
            _add_bullets(slide, 0.7, 1.3, 11.8, 2.2 if (table or charts or schema) else 5.5, lines, font_size=15)
        elif not has_rich:
            _add_bullets(slide, 0.7, 1.4, 11.8, 5.5, ["Нет данных"], font_size=18)

        # Table on same slide if room, else new slide
        if table and (table.get("rows") or table.get("headers")):
            if kpis or (lines and len(lines) > 4):
                slide = prs.slides.add_slide(blank)
                _add_bg(slide)
                _add_text_box(
                    slide, 0.7, 0.35, 12, 0.7, f"{section['title']} — таблица",
                    font_size=28, color=WHITE, bold=True,
                )
                _add_accent_line(slide, 0.7, 1.05, 4.5)
                _add_table_slide(slide, table.get("headers") or [], table.get("rows") or [], top=1.3)
            else:
                _add_table_slide(slide, table.get("headers") or [], table.get("rows") or [], top=3.5 if lines else 1.3)

        if schema and schema.get("steps"):
            slide = prs.slides.add_slide(blank)
            _add_bg(slide)
            _add_text_box(
                slide, 0.7, 0.35, 12, 0.7, f"{section['title']} — схема",
                font_size=28, color=WHITE, bold=True,
            )
            _add_accent_line(slide, 0.7, 1.05, 4.5)
            steps = [f"{i}. {s}" for i, s in enumerate(schema["steps"], 1)]
            _add_bullets(slide, 0.7, 1.4, 11.8, 5.5, steps, font_size=18)

        for chart in charts:
            path = chart.get("path")
            if not path or not Path(path).exists():
                continue
            slide = prs.slides.add_slide(blank)
            _add_bg(slide)
            _add_text_box(
                slide, 0.7, 0.3, 12, 0.55, chart.get("caption") or section["title"],
                font_size=24, color=WHITE, bold=True,
            )
            _add_accent_line(slide, 0.7, 0.9, 4.5)
            slide.shapes.add_picture(path, Inches(1.5), Inches(1.2), width=Inches(10.3))

    prs.save(str(output))
    return str(output)


# --- Content builders ---

def build_report_sections(
    store,
    report_type: str,
    *,
    use_llm: bool = True,
    **params,
) -> tuple[str, list[dict[str, Any]]]:
    today = date.today()
    if report_type == "group_semester":
        return _build_group_semester(store, use_llm=use_llm, **params)
    if report_type == "student_support":
        return _build_student_support(store, use_llm=use_llm, **params)
    if report_type == "management_digest":
        return _build_management_digest(store, today=today, use_llm=use_llm, **params)
    raise ValueError(f"Неизвестный тип отчёта: {report_type}")


def _build_group_semester(store, *, use_llm: bool = True, **params) -> tuple[str, list[dict[str, Any]]]:
    from source.services.advisor_service import build_intervention_plan
    from source.services.dynamics import build_group_dynamics
    from source.services import report_charts as charts

    group = store.find_group(params.get("group_ref"))
    if not group:
        raise ValueError("Группа не найдена")
    analytics = store.group_analytics_summary(group["id"], params.get("discipline_name"))
    profiles = analytics["profiles"]
    grades = analytics["grade_summary"]
    dynamics = build_group_dynamics(store, group["id"])
    high = [p for p in profiles if p["risk_category"] == "высокий"]
    attendance_values = [p["attendance_rate"] for p in profiles if p.get("attendance_rate") is not None]
    avg_att = round(sum(attendance_values) / len(attendance_values), 1) if attendance_values else 0
    avg_grade = grades.get("avg_grade")

    title = f"Семестровый аналитический отчёт — {group['name']}"

    # 1. Сводка
    summary: dict[str, Any] = {
        "title": "Сводка",
        "kpis": [
            {"label": "Студентов", "value": str(len(profiles))},
            {"label": "Высокий риск", "value": str(len(high))},
            {"label": "Ср. посещаемость", "value": f"{avg_att}%"},
            {"label": "Средний балл", "value": str(avg_grade if avg_grade is not None else "—")},
        ],
        "lines": [
            f"Группа {group['name']}: {len(profiles)} студентов в выборке.",
            f"Ухудшение риска (4 нед.): {len(dynamics.get('worsening') or [])}; улучшение: {len(dynamics.get('improving') or [])}.",
        ],
    }
    _append_chart(summary, charts.risk_distribution_pie(profiles), "Распределение категорий риска")

    # 2. Динамика
    dyn_section: dict[str, Any] = {
        "title": "Динамика группы",
        "lines": [
            f"Период анализа: {dynamics.get('weeks', 4)} недели.",
        ],
        "table": {
            "headers": ["ФИО", "Δ риска", "Текущий риск", "Тренд"],
            "rows": (
                [
                    [r["full_name"], f"+{r['delta']}", r["risk_score"], "ухудшение"]
                    for r in (dynamics.get("worsening") or [])[:6]
                ]
                + [
                    [r["full_name"], str(r["delta"]), r["risk_score"], "улучшение"]
                    for r in (dynamics.get("improving") or [])[:6]
                ]
            )
            or [["—", "—", "—", "Нет выраженной динамики"]],
        },
    }
    _append_chart(
        dyn_section,
        charts.group_worsening_improving(dynamics),
        "Ухудшение / улучшение риска за 4 недели",
    )

    # 3. Топ риска
    top_section: dict[str, Any] = {
        "title": "Топ риска",
        "lines": [],
        "table": {
            "headers": ["ФИО", "Риск", "Категория", "Главный фактор"],
            "rows": [
                [
                    p["full_name"],
                    p["risk_score"],
                    p["risk_category"],
                    FACTOR_RU.get(p.get("main_factor"), p.get("main_factor")),
                ]
                for p in profiles[:8]
            ]
            or [["—", "—", "—", "Нет данных"]],
        },
    }
    _append_chart(top_section, charts.risk_bar_top(profiles), "Топ студентов по риск-баллу")

    # 4. Успеваемость
    grade_section: dict[str, Any] = {
        "title": "Успеваемость",
        "lines": [
            f"Средний балл группы: {avg_grade if avg_grade is not None else '—'}.",
        ],
        "table": {
            "headers": ["ФИО", "Средний балл"],
            "rows": [
                [item["full_name"], item["avg_grade"]]
                for item in grades.get("bottom_students", [])
            ]
            or [["—", "Нет данных"]],
        },
    }

    # 5. Рекомендации
    rec_lines: list[str] = []
    schema_steps: list[str] = []
    for p in high[:3]:
        student = store.find_student(p["full_name"]) or store.find_student(p.get("student_id"))
        if not student:
            # find by id from profiles
            student = next((s for s in store.students() if s["id"] == p.get("student_id")), None)
        if not student:
            continue
        plan = build_intervention_plan(store, student)
        rec_lines.append(
            f"**{plan['student']}** ({plan['risk_score']}, {plan['risk_category']}): {plan['recommendation']}"
        )
        for action in plan.get("plan_2_weeks") or []:
            rec_lines.append(f"  — {action}")
        if not schema_steps:
            schema_steps = list(plan.get("plan_2_weeks") or [])[:4]
    if not rec_lines:
        rec_lines = ["Студентов высокого риска нет — профилактический мониторинг."]
    rec_section: dict[str, Any] = {
        "title": "Рекомендации",
        "lines": rec_lines,
    }
    if schema_steps:
        rec_section["schema"] = {"steps": schema_steps}

    facts = {
        "group": group["name"],
        "students_total": len(profiles),
        "high_risk_count": len(high),
        "avg_attendance": avg_att,
        "avg_grade": avg_grade,
        "worsening_count": len(dynamics.get("worsening") or []),
        "improving_count": len(dynamics.get("improving") or []),
        "top_risk": [
            {"name": p["full_name"], "score": p["risk_score"], "factor": p.get("main_factor")}
            for p in profiles[:5]
        ],
    }
    conclusions = {
        "title": "Выводы",
        "lines": build_conclusions("group_semester", facts, use_llm=use_llm),
    }

    return title, [summary, dyn_section, top_section, grade_section, rec_section, conclusions]


def _build_student_support(store, *, use_llm: bool = True, **params) -> tuple[str, list[dict[str, Any]]]:
    from source.services.advisor_service import build_intervention_plan
    from source.services.dynamics import build_student_dynamics
    from source.services import report_charts as charts

    student_ref = params.get("student_ref", "")
    session_id = params.get("session_id")
    if session_id:
        resolved = store.resolve_student(session_id, student_ref)
        if resolved.get("status") != "ok":
            raise ValueError(resolved.get("error") or resolved.get("message") or "Студент не найден")
        student = resolved["student"]
    else:
        student = store.find_student(student_ref)
    if not student:
        raise ValueError("Студент не найден")

    dynamics = build_student_dynamics(store, student)
    profile = store.risk_profile(student)
    plan = build_intervention_plan(store, student)
    history = [row for row in store.support_history() if row["student_id"] == student["id"]]
    risk_hist = store.risk_history()
    forecast = dynamics["forecast_4w"]

    title = f"Аналитический отчёт по сопровождению — {student['full_name']}"

    # 1. Профиль
    profile_sec: dict[str, Any] = {
        "title": "Профиль риска",
        "kpis": [
            {"label": "Риск-балл", "value": str(dynamics["current_risk"]["risk_score"])},
            {"label": "Категория", "value": str(dynamics["current_risk"]["risk_category"])},
            {
                "label": "Главный фактор",
                "value": FACTOR_RU.get(
                    dynamics["current_risk"].get("main_factor"),
                    dynamics["current_risk"].get("main_factor") or "—",
                ),
            },
            {"label": "Посещаемость", "value": f"{profile.get('attendance_rate', '—')}%"},
        ],
        "lines": [
            f"Рекомендация: {plan['recommendation']}",
        ],
    }
    _append_chart(
        profile_sec,
        charts.factor_breakdown_hbar(profile.get("contributions") or {}),
        "Вклад факторов в риск-балл",
    )

    # 2. Динамика и прогноз
    delta4 = dynamics["risk_delta"]["4w"]
    dyn_sec: dict[str, Any] = {
        "title": "Динамика и прогноз",
        "kpis": [
            {"label": "Δ риска 4 нед.", "value": str(delta4.get("delta") if delta4.get("delta") is not None else "—")},
            {"label": "Прогноз 4 нед.", "value": str(forecast.get("forecast_score") or "—")},
            {"label": "Тренд посещ.", "value": str(dynamics["attendance_trend"].get("trend") or "—")},
            {"label": "Тренд оценок", "value": str(dynamics["grade_dynamics"].get("trend") or "—")},
        ],
        "lines": [
            f"Направление прогноза: {forecast.get('direction') or '—'}; уверенность: {forecast.get('confidence') or '—'}.",
            forecast.get("note") or "",
        ],
    }
    dyn_sec["lines"] = [ln for ln in dyn_sec["lines"] if ln]
    _append_chart(
        dyn_sec,
        charts.risk_timeseries(
            risk_hist,
            student["id"],
            forecast_score=forecast.get("forecast_score"),
            weeks_ahead=int(forecast.get("weeks_ahead") or 4),
        ),
        "История риска и прогноз на 4 недели",
    )
    _append_chart(
        dyn_sec,
        charts.attendance_vs_grades(
            dynamics["attendance_trend"],
            dynamics["grade_dynamics"],
        ),
        "Посещаемость и оценки (сравнительный индекс)",
    )

    # 3. Сопровождение
    support_sec: dict[str, Any] = {
        "title": "Сопровождение",
        "lines": [
            f"Шагов в истории: {len(history)}; активных задач: {plan.get('active_tasks_count', 0)}.",
            f"Скорость реакции: {dynamics['response_speed'].get('status') or '—'}.",
        ],
        "table": {
            "headers": ["Дата", "Действие", "Следующий шаг"],
            "rows": [
                [row.get("date"), row.get("action"), row.get("next_step")]
                for row in history[-10:]
            ]
            or [["—", "Шаги не зафиксированы", "—"]],
        },
        "schema": {"steps": list(plan.get("plan_2_weeks") or [])[:5]},
    }

    # 4. План
    plan_sec: dict[str, Any] = {
        "title": "План на 2/4 недели",
        "lines": [
            "План на 2 недели:",
            *[f"— {a}" for a in (plan.get("plan_2_weeks") or [])],
            "План на 4 недели:",
            *[f"— {a}" for a in (plan.get("plan_4_weeks") or [])],
        ],
        "schema": {"steps": list(plan.get("plan_4_weeks") or [])[:6]},
    }

    facts = {
        "student": student["full_name"],
        "risk_score": dynamics["current_risk"]["risk_score"],
        "risk_category": dynamics["current_risk"]["risk_category"],
        "main_factor": dynamics["current_risk"].get("main_factor"),
        "forecast_score": forecast.get("forecast_score"),
        "attendance_trend": dynamics["attendance_trend"].get("trend"),
        "grade_trend": dynamics["grade_dynamics"].get("trend"),
        "top_actions": plan.get("plan_2_weeks") or [],
        "support_steps": len(history),
    }
    conclusions = {
        "title": "Выводы",
        "lines": build_conclusions("student_support", facts, use_llm=use_llm),
    }

    return title, [profile_sec, dyn_sec, support_sec, plan_sec, conclusions]


def _build_management_digest(store, *, today: date, use_llm: bool = True, **params) -> tuple[str, list[dict[str, Any]]]:
    from source.services.advisor_service import build_intervention_plan
    from source.services.data_quality import run_data_quality_checks
    from source.services.watchdog import run_watchdog_checks
    from source.services import report_charts as charts

    warnings = run_watchdog_checks(store)
    quality = run_data_quality_checks(store)
    profiles = store.all_risk_profiles()
    high = [p for p in profiles if p["risk_category"] == "высокий"]
    title = "Управленческий аналитический дайджест"

    # 1. KPI
    kpi_sec: dict[str, Any] = {
        "title": "Ключевые показатели",
        "kpis": [
            {"label": "Высокий риск", "value": str(len(high))},
            {"label": "Предупреждения", "value": str(len(warnings))},
            {"label": "Качество данных", "value": str(len(quality))},
            {"label": "Всего профилей", "value": str(len(profiles))},
        ],
        "lines": [
            f"Дата дайджеста: {today.isoformat()}.",
            f"Доля высокого риска: {round(100 * len(high) / len(profiles), 1) if profiles else 0}%.",
        ],
    }

    # 2. Риск
    risk_sec: dict[str, Any] = {
        "title": "Риск по контингенту",
        "lines": [
            f"Студентов с высоким риском: {len(high)}.",
        ],
        "table": {
            "headers": ["ФИО", "Риск", "Категория", "Фактор"],
            "rows": [
                [
                    p["full_name"],
                    p["risk_score"],
                    p["risk_category"],
                    FACTOR_RU.get(p.get("main_factor"), p.get("main_factor")),
                ]
                for p in high[:12]
            ]
            or [["—", "—", "—", "Нет студентов высокого риска"]],
        },
    }
    _append_chart(risk_sec, charts.risk_distribution_pie(profiles), "Распределение риска по контингенту")
    _append_chart(risk_sec, charts.risk_bar_top(profiles, n=10), "Топ-10 по риск-баллу")

    # 3. Предупреждения
    warn_sec: dict[str, Any] = {
        "title": "Предупреждения",
        "lines": [f"Всего сигналов: {len(warnings)}."],
        "table": {
            "headers": ["Приоритет", "Студент", "Сообщение"],
            "rows": [
                [
                    item.get("severity"),
                    item.get("full_name") or "—",
                    item.get("message"),
                ]
                for item in warnings[:12]
            ]
            or [["—", "—", "Нет предупреждений"]],
        },
    }

    # 4. Качество данных
    quality_sec: dict[str, Any] = {
        "title": "Качество данных",
        "lines": [f"Обнаружено проблем: {len(quality)}."],
        "table": {
            "headers": ["Приоритет", "Сущность", "Проблема"],
            "rows": [
                [q.get("severity"), q.get("entity"), q.get("message")]
                for q in quality[:12]
            ]
            or [["—", "—", "Проблем не обнаружено"]],
        },
    }

    # 5. Приоритетные действия
    action_lines: list[str] = []
    schema_steps: list[str] = []
    for p in high[:5]:
        student = next((s for s in store.students() if s["id"] == p.get("student_id")), None)
        if not student:
            student = store.find_student(p["full_name"])
        if not student:
            action_lines.append(f"**{p['full_name']}**: инициировать сопровождение (риск {p['risk_score']}).")
            continue
        plan = build_intervention_plan(store, student)
        action_lines.append(
            f"**{plan['student']}** ({plan['risk_score']}): {plan['recommendation']}"
        )
        for a in (plan.get("plan_2_weeks") or [])[:2]:
            action_lines.append(f"  — {a}")
        if not schema_steps:
            schema_steps = [
                "Назначить ответственных по топ-риску",
                "Закрыть high-severity предупреждения watchdog",
                "Устранить критичные проблемы качества данных",
                "Повторный разбор через 2 недели",
            ]
    if not action_lines:
        action_lines = ["Критичных приоритетов нет — плановый мониторинг."]
    actions_sec: dict[str, Any] = {
        "title": "Приоритетные действия",
        "lines": action_lines,
    }
    if schema_steps:
        actions_sec["schema"] = {"steps": schema_steps}

    facts = {
        "high_risk_count": len(high),
        "students_total": len(profiles),
        "warnings_count": len(warnings),
        "quality_issues": len(quality),
        "top_risk": [
            {"name": p["full_name"], "score": p["risk_score"]} for p in high[:5]
        ],
        "top_warnings": [w.get("message") for w in warnings[:5]],
    }
    conclusions = {
        "title": "Выводы",
        "lines": build_conclusions("management_digest", facts, use_llm=use_llm),
    }

    return title, [kpi_sec, risk_sec, warn_sec, quality_sec, actions_sec, conclusions]


def generate_report(
    store,
    *,
    report_type: str,
    output_format: str = "pdf",
    brief: bool = False,
    use_llm: bool | None = None,
    **params,
) -> dict[str, Any]:
    # brief и явный use_llm=False — без LLM
    llm_flag = (not brief) if use_llm is None else use_llm
    title, sections = build_report_sections(
        store, report_type, use_llm=llm_flag and not brief, **params
    )
    if brief:
        sections = _trim_for_brief(sections)
        title = f"{title} (кратко)"
    stamp = date.today().isoformat()
    suffix = "_brief" if brief else ""
    base = _safe_name(f"{report_type}{suffix}_{stamp}")
    if output_format == "pptx":
        path = generate_pptx_report(
            store,
            title=title,
            sections=sections,
            filename=f"{base}.pptx",
            brief=brief,
        )
    else:
        path = generate_pdf_report(store, title=title, sections=sections, filename=f"{base}.pdf")
    return {
        "report_type": report_type,
        "format": output_format,
        "brief": brief,
        "title": title,
        "file_path": path,
        "sections_count": len(sections),
        "delivery": "file_will_be_sent_to_chat",
    }


def try_handle_report_followup(store, session_id: str, user_text: str) -> str | None:
    """«Да, сделай краткую версию» — сразу пересобрать отчёт без ожидания LLM."""
    import re as _re

    from source.services.draft_confirm import is_dialog_followup

    text = (user_text or "").strip()
    if not text or len(text) > 120:
        return None
    session = store.get_session(session_id)
    last = session.get("last_report")
    if not last:
        return None

    lowered = text.lower()
    wants_brief = bool(_re.search(r"кратк|коротк|сжат|для\s+совещани", lowered))
    agrees = bool(
        is_dialog_followup(text)
        or _re.match(r"^\s*да[,.]?\s*(сделай|хочу|давай|пожалуйста)", lowered)
        or _re.search(r"сделай\s+кратк|кратк\w*\s+вер", lowered)
    )
    if not agrees and not wants_brief:
        return None
    if not wants_brief and not is_dialog_followup(text) and not _re.match(
        r"^\s*да[,.]?\s*сделай", lowered
    ):
        return None

    brief = wants_brief or bool(_re.match(r"^\s*да[,.]?\s*сделай", lowered))
    prev = str(session.get("last_bot_reply") or "").lower()
    if not wants_brief and ("кратк" in prev or "совещани" in prev):
        brief = True

    try:
        result = generate_report(
            store,
            report_type=last.get("report_type") or "management_digest",
            output_format=last.get("format") or "pptx",
            brief=brief,
            group_ref=last.get("group_ref"),
            student_ref=last.get("student_ref"),
            discipline_name=last.get("discipline_name"),
            session_id=session_id,
        )
    except Exception as exc:
        return f"Не удалось пересобрать отчёт: {exc}"

    store.queue_outbound_file(
        session_id,
        result["file_path"],
        caption=result.get("title") or "Отчёт",
    )
    session["last_report"] = {
        **last,
        "report_type": result["report_type"],
        "format": result["format"],
        "brief": brief,
        "file_path": result["file_path"],
        "title": result["title"],
    }
    kind = "Краткая презентация" if brief and result["format"] == "pptx" else (
        "Краткий PDF" if brief else "Отчёт"
    )
    return f"{kind} готова — файл отправлю в чат."
