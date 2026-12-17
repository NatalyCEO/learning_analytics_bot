"""Форматирование ответов агента для Telegram (HTML parse_mode).

Преобразует типичный Markdown от LLM в читаемый Telegram-HTML:
- **жирный**, заголовки # → <b>
- списки сохраняются
- pipe-таблицы → карточки по строкам (на телефоне не «плывут»)
  или компактный <pre>, если колонок мало
"""

from __future__ import annotations

import html
import re
from typing import Iterable


def format_for_telegram(text: str) -> str:
    """Markdown-подобный текст → безопасный HTML для Telegram."""
    raw = (text or "").replace("\r\n", "\n").strip()
    if not raw:
        return "Пустой ответ."

    blocks = _split_blocks(raw)
    parts: list[str] = []
    for block in blocks:
        if _is_pipe_table(block):
            parts.append(_format_table_block(block))
        else:
            parts.append(_format_text_block(block))
    # убрать лишние пустые абзацы
    out = "\n\n".join(p for p in parts if p.strip())
    return out or "Пустой ответ."


def _split_blocks(text: str) -> list[str]:
    """Разбить на блоки: таблицы (подряд строки с |) и обычный текст."""
    lines = text.split("\n")
    blocks: list[str] = []
    buf: list[str] = []
    table_buf: list[str] = []

    def flush_text() -> None:
        nonlocal buf
        if buf:
            blocks.append("\n".join(buf).strip("\n"))
            buf = []

    def flush_table() -> None:
        nonlocal table_buf
        if table_buf:
            blocks.append("\n".join(table_buf))
            table_buf = []

    for line in lines:
        if "|" in line and line.strip():
            # separator ---|--- тоже таблица
            flush_text()
            table_buf.append(line)
        else:
            if table_buf:
                # пустая строка после таблицы — конец таблицы
                if not line.strip():
                    flush_table()
                    buf.append(line)
                elif _is_separator_only(table_buf[-1]) or _row_cells(table_buf[0]):
                    flush_table()
                    buf.append(line)
                else:
                    flush_table()
                    buf.append(line)
            else:
                buf.append(line)
    flush_table()
    flush_text()
    return [b for b in blocks if b.strip()]


def _is_separator_only(line: str) -> bool:
    return bool(re.fullmatch(r"[\s|:\-]+", line or ""))


def _is_pipe_table(block: str) -> bool:
    rows = [ln for ln in block.split("\n") if ln.strip()]
    if len(rows) < 2:
        return False
    pipe_rows = [ln for ln in rows if "|" in ln]
    return len(pipe_rows) >= 2 and all("|" in ln for ln in rows[:2])


def _row_cells(line: str) -> list[str]:
    raw = line.strip().strip("|")
    if not raw:
        return []
    return [c.strip() for c in raw.split("|")]


def _parse_table(block: str) -> tuple[list[str], list[list[str]]]:
    rows_raw = [ln for ln in block.split("\n") if ln.strip()]
    parsed: list[list[str]] = []
    for ln in rows_raw:
        if _is_separator_only(ln):
            continue
        cells = _row_cells(ln)
        if cells:
            parsed.append(cells)
    if not parsed:
        return [], []
    headers = parsed[0]
    body = parsed[1:]
    width = len(headers)
    body = [r + [""] * (width - len(r)) if len(r) < width else r[:width] for r in body]
    return headers, body


def _format_table_block(block: str) -> str:
    headers, body = _parse_table(block)
    if not headers:
        return _format_text_block(block)

    # Мало колонок и короткое содержимое — моноширинная таблица в <pre>
    if len(headers) <= 3 and all(len(h) <= 18 for h in headers):
        return _format_table_pre(headers, body)

    # Широкие таблицы (шаги сопровождения и т.п.) — карточки
    return _format_table_cards(headers, body)


def _format_table_pre(headers: list[str], body: list[list[str]]) -> str:
    cols = list(headers)
    widths = [max(len(cols[i]), *(len(str(r[i])) for r in body)) for i in range(len(cols))]
    widths = [min(w, 28) for w in widths]

    def fmt_row(cells: Iterable[str]) -> str:
        parts = []
        for i, cell in enumerate(cells):
            text = _truncate(str(cell), widths[i])
            parts.append(text.ljust(widths[i]))
        return "  ".join(parts)

    lines = [fmt_row(cols), "  ".join("-" * w for w in widths)]
    for row in body:
        lines.append(fmt_row(row))
    return "<pre>" + html.escape("\n".join(lines)) + "</pre>"


def _format_table_cards(headers: list[str], body: list[list[str]]) -> str:
    cards: list[str] = []
    for idx, row in enumerate(body, start=1):
        lines = [f"<b>{idx}. {html.escape(str(row[0]) if row else '—')}</b>"]
        for hi, header in enumerate(headers):
            if hi == 0:
                continue
            value = row[hi] if hi < len(row) else ""
            if not str(value).strip():
                continue
            lines.append(
                f"• <b>{html.escape(header)}:</b> {html.escape(str(value))}"
            )
        cards.append("\n".join(lines))
    return "\n\n".join(cards)


def _truncate(value: str, width: int) -> str:
    if len(value) <= width:
        return value
    if width <= 1:
        return value[:width]
    return value[: width - 1] + "…"


def _format_text_block(block: str) -> str:
    lines_out: list[str] = []
    for line in block.split("\n"):
        stripped = line.strip()
        if not stripped:
            lines_out.append("")
            continue

        # Заголовки markdown
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            title = heading.group(2)
            # убрать markdown-жирный внутри заголовка, чтобы не было <b><b>…
            title = re.sub(r"\*\*(.+?)\*\*", r"\1", title)
            title = re.sub(r"`([^`]+)`", r"\1", title)
            lines_out.append(f"<b>{html.escape(title.strip())}</b>")
            continue

        # Нумерация вида «1. **Заголовок**» без решёток
        numbered_heading = re.match(r"^(\d+)[.)]\s+\*\*(.+?)\*\*\s*$", stripped)
        if numbered_heading:
            lines_out.append(
                f"<b>{numbered_heading.group(1)}. "
                f"{html.escape(numbered_heading.group(2).strip())}</b>"
            )
            continue

        # Маркер секции оркестратора **Аналитика**
        section = re.match(r"^\*\*(.+?)\*\*\s*$", stripped)
        if section:
            lines_out.append(f"<b>{html.escape(section.group(1).strip())}</b>")
            continue

        # Списки
        bullet = re.match(r"^([-*•])\s+(.*)$", stripped)
        if bullet:
            lines_out.append(f"• {_inline_md_to_html(bullet.group(2))}")
            continue

        numbered = re.match(r"^(\d+)[.)]\s+(.*)$", stripped)
        if numbered:
            lines_out.append(
                f"{numbered.group(1)}. {_inline_md_to_html(numbered.group(2))}"
            )
            continue

        lines_out.append(_inline_md_to_html(stripped))

    # схлопнуть >2 пустых строк
    cleaned: list[str] = []
    empty = 0
    for ln in lines_out:
        if not ln.strip():
            empty += 1
            if empty <= 1:
                cleaned.append("")
        else:
            empty = 0
            cleaned.append(ln)
    return "\n".join(cleaned).strip()


def _inline_md_to_html(text: str) -> str:
    """Экранировать и заменить **bold**, *italic*, `code`."""
    s = text
    parts: list[tuple[str, str]] = []

    def stash(kind: str, inner: str) -> str:
        token = f"@@TG{len(parts)}@@"
        parts.append((kind, inner))
        return token

    s = re.sub(r"`([^`]+)`", lambda m: stash("code", m.group(1)), s)
    s = re.sub(r"\*\*(.+?)\*\*", lambda m: stash("b", m.group(1)), s)
    s = re.sub(
        r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)",
        lambda m: stash("i", m.group(1)),
        s,
    )
    s = html.escape(s)
    for idx, (kind, inner) in enumerate(parts):
        token = f"@@TG{idx}@@"
        safe = html.escape(inner)
        if kind == "b":
            repl = f"<b>{safe}</b>"
        elif kind == "i":
            repl = f"<i>{safe}</i>"
        else:
            repl = f"<code>{safe}</code>"
        s = s.replace(token, repl)
    return s
