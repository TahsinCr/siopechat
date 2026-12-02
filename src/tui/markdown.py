"""OpenCode / tui_preview-faithful terminal Markdown, turn, and ephemeral card renderer."""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass

from rich.cells import cell_len
from rich.style import Style
from rich.text import Text
from siopechat_backend import FilePreview, MessageRecord

from .theme import PROVIDERS, RGB, Theme, rich_style, sparkline

# Inline markdown tokenizer: links (including [`code`](url)), code spans, bold+italic, bold, strike, italic
_INLINE_RE = re.compile(
    r"\[([^\]]+)\]\(([^)\s]+)\)"
    r"|``([^`\n]+?)``"
    r"|`([^`\n]+)`"
    r"|\*\*\*([^*\n]+?)\*\*\*"
    r"|___([^_\n]+?)___"
    r"|\*\*((?:[^*\n]|\*(?!\*))+?)\*\*"
    r"|__((?:[^_\n]|_(?!_))+?)__"
    r"|~~([^~\n]+?)~~"
    r"|\*([^*\n]+?)\*"
    r"|(?<!\w)_([^_\n]+?)_(?!\w)"
)

# Lightweight syntax highlighting for fenced code blocks (matches tui_preview)
_CODE_TOKEN_RE = re.compile(
    r"(?P<comment>#[^\n]*|//[^\n]*)"
    r"|(?P<string>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)"
    r"|(?P<number>\b\d+(?:\.\d+)?\b)"
    r"|(?P<keyword>\b(?:def|class|return|import|from|as|if|elif|else|for|while"
    r"|try|except|finally|with|async|await|yield|lambda|pass|break|continue|raise"
    r"|in|not|and|or|is|None|True|False|self|super|const|let|var|function|export"
    r"|default|interface|type|struct|fn|pub|mut|match|impl|use|new|this|enum"
    r"|switch|case|package|go|defer|select|chan|true|false|null|undefined)\b)"
)

_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+(.*?)\s*#*\s*$")
_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_TASK_RE = re.compile(r"^(\s*)[-*+]\s+\[([ xX])\]\s+(.*)$")
_BULLET_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_NUMBERED_RE = re.compile(r"^(\s*)(\d+[.)])\s+(.*)$")
_QUOTE_RE = re.compile(r"^\s*(>+)\s?(.*)$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_TABLE_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")
_BULLET_GLYPHS = ("•", "◦", "▪")


@dataclass(frozen=True, slots=True)
class _SpanStyle:
    fg_rgb: RGB | None = None
    bg_rgb: RGB | None = None
    bold: bool = False
    italic: bool = False
    dim: bool = False
    underline: bool = False
    strike: bool = False

    def to_rich(self) -> Style:
        return rich_style(
            self.fg_rgb,
            self.bg_rgb,
            bold=self.bold,
            italic=self.italic,
            dim=self.dim,
            underline=self.underline,
            strike=self.strike,
        )


def _pad_rich_line(line: Text, width: int, bg_rgb: RGB | None = None) -> Text:
    pad = max(0, width - line.cell_len)
    if pad > 0:
        line.append(" " * pad, style=rich_style(bg_rgb=bg_rgb) if bg_rgb is not None else None)
    return line


def indent_lines(lines: list[Text], left_pad: int) -> list[Text]:
    """Shift a column of Rich Text lines right by `left_pad` spaces."""
    if left_pad <= 0:
        return lines
    pad = " " * left_pad
    out: list[Text] = []
    for ln in lines:
        if ln.plain:
            row = Text(pad)
            row.append_text(ln)
            out.append(row)
        else:
            out.append(Text(""))
    return out


def _wrap_plain(text: str, width: int) -> list[str]:
    if width <= 1:
        return [text]
    lines: list[str] = []
    for para in text.splitlines() or [""]:
        wrapped = textwrap.wrap(para, width=width, replace_whitespace=False, drop_whitespace=False)
        lines.extend(wrapped or [""])
    return lines


def _tokenize_inline(
    text: str,
    theme: Theme,
    base: _SpanStyle,
    *,
    compact_links: bool = False,
) -> list[tuple[str, _SpanStyle]]:
    runs: list[tuple[str, _SpanStyle]] = []
    pos = 0
    for m in _INLINE_RE.finditer(text):
        if m.start() > pos:
            runs.append((text[pos : m.start()], base))
        if m.group(1) is not None:
            # Link [label](url), including [`code`](url)
            label = m.group(1)
            url = m.group(2)
            if len(label) >= 2 and label.startswith("`") and label.endswith("`"):
                runs.append(
                    (
                        f" {label[1:-1]} ",
                        _SpanStyle(
                            fg_rgb=theme.accent_bright,
                            bg_rgb=theme.bg_code,
                            underline=True,
                        ),
                    )
                )
            else:
                runs.append(
                    (
                        label,
                        _SpanStyle(
                            fg_rgb=theme.accent_bright,
                            bg_rgb=base.bg_rgb,
                            bold=base.bold,
                            underline=True,
                        ),
                    )
                )
            if not compact_links and url:
                runs.append((f" ({url})", _SpanStyle(fg_rgb=theme.text_muted, bg_rgb=base.bg_rgb)))
        elif m.group(3) is not None or m.group(4) is not None:
            # Inline code ``...`` or `...`
            code_txt = m.group(3) if m.group(3) is not None else m.group(4)
            runs.append(
                (f" {code_txt} ", _SpanStyle(fg_rgb=theme.accent_bright, bg_rgb=theme.bg_code))
            )
        elif m.group(5) is not None or m.group(6) is not None:
            # Bold + italic ***...*** or ___...___
            content = m.group(5) if m.group(5) is not None else m.group(6)
            runs.append(
                (
                    content,
                    _SpanStyle(
                        fg_rgb=base.fg_rgb or theme.text,
                        bg_rgb=base.bg_rgb,
                        bold=True,
                        italic=True,
                        strike=base.strike,
                    ),
                )
            )
        elif m.group(7) is not None or m.group(8) is not None:
            # Bold **...** or __...__ (allow nested inline code / links / italic)
            content = m.group(7) if m.group(7) is not None else m.group(8)
            bold_base = _SpanStyle(
                fg_rgb=base.fg_rgb or theme.text,
                bg_rgb=base.bg_rgb,
                bold=True,
                italic=base.italic,
                strike=base.strike,
            )
            if "`" in content or "[" in content or "~" in content or "*" in content:
                runs.extend(
                    _tokenize_inline(content, theme, bold_base, compact_links=compact_links)
                )
            else:
                runs.append((content, bold_base))
        elif m.group(9) is not None:
            # Strikethrough ~~...~~
            runs.append(
                (
                    m.group(9),
                    _SpanStyle(
                        fg_rgb=theme.text_muted,
                        bg_rgb=base.bg_rgb,
                        bold=base.bold,
                        italic=base.italic,
                        strike=True,
                    ),
                )
            )
        elif m.group(10) is not None or m.group(11) is not None:
            # Italic *...* or _..._
            content = m.group(10) if m.group(10) is not None else m.group(11)
            runs.append(
                (
                    content,
                    _SpanStyle(
                        fg_rgb=base.fg_rgb or theme.text,
                        bg_rgb=base.bg_rgb,
                        bold=base.bold,
                        italic=True,
                        strike=base.strike,
                    ),
                )
            )
        pos = m.end()
    if pos < len(text):
        runs.append((text[pos:], base))
    return runs


def _chunk_by_width(text: str, max_w: int) -> list[str]:
    if max_w <= 0:
        return []
    chunks: list[str] = []
    buf: list[str] = []
    used = 0
    for ch in text:
        w = cell_len(ch)
        if w > max_w:
            continue
        if used + w > max_w and buf:
            chunks.append("".join(buf))
            buf = [ch]
            used = w
        else:
            buf.append(ch)
            used += w
    if buf:
        chunks.append("".join(buf))
    return chunks


_TOKEN_RE = re.compile(r"\s+|\S+")


def _wrap_styled_runs(runs: list[tuple[str, _SpanStyle]], width: int) -> list[Text]:
    w = max(1, width)
    tokens: list[tuple[str, _SpanStyle, bool]] = []
    for txt, spec in runs:
        for part in _TOKEN_RE.findall(txt):
            tokens.append((part, spec, part.isspace()))
    if not tokens:
        return [Text("")]

    lines: list[Text] = []
    cur_parts: list[tuple[str, Style]] = []
    cur_w = 0

    def flush() -> None:
        nonlocal cur_parts, cur_w
        if not cur_parts:
            lines.append(Text(""))
            cur_w = 0
            return
        line = Text()
        # Coalesce adjacent tokens that share identical Style to cut Rich/Textual span overhead ~10-20x
        run_style = cur_parts[0][1]
        run_buf: list[str] = [cur_parts[0][0]]
        for txt_part, st in cur_parts[1:]:
            if st == run_style:
                run_buf.append(txt_part)
            else:
                line.append("".join(run_buf), style=run_style)
                run_style = st
                run_buf = [txt_part]
        line.append("".join(run_buf), style=run_style)
        lines.append(line)
        cur_parts = []
        cur_w = 0

    for tok, spec, is_space in tokens:
        rich_sp = spec.to_rich()
        if is_space:
            if not cur_parts:
                continue
            sp_w = cell_len(tok)
            if cur_w + sp_w <= w:
                cur_parts.append((tok, rich_sp))
                cur_w += sp_w
            else:
                flush()
            continue

        tok_w = cell_len(tok)
        if tok_w <= w:
            if cur_w + tok_w > w and cur_parts:
                flush()
            cur_parts.append((tok, rich_sp))
            cur_w += tok_w
        else:
            if cur_parts:
                flush()
            for idx, chunk in enumerate(_chunk_by_width(tok, w)):
                if idx > 0:
                    flush()
                cur_parts.append((chunk, rich_sp))
                cur_w += cell_len(chunk)

    if cur_parts or not lines:
        flush()
    return lines


def _highlight_code_line_rich(line: str, theme: Theme) -> Text:
    bg_code = theme.bg_code
    out = Text()
    if not line:
        return out
    pos = 0
    for m in _CODE_TOKEN_RE.finditer(line):
        if m.start() > pos:
            out.append(line[pos : m.start()], style=rich_style(theme.text, bg_code))
        kind = m.lastgroup
        tok = m.group(0)
        if kind == "comment":
            out.append(tok, style=rich_style(theme.text_muted, bg_code, italic=True))
        elif kind == "string":
            out.append(tok, style=rich_style(theme.ok, bg_code))
        elif kind == "number":
            out.append(tok, style=rich_style(theme.warn, bg_code))
        elif kind == "keyword":
            out.append(tok, style=rich_style(theme.accent, bg_code, bold=True))
        else:
            out.append(tok, style=rich_style(theme.text, bg_code))
        pos = m.end()
    if pos < len(line):
        out.append(line[pos:], style=rich_style(theme.text, bg_code))
    return out


def _render_code_block_rich(
    code_lines: list[str],
    lang: str,
    width: int,
    theme: Theme,
) -> list[Text]:
    """Render tui_preview-style fenced code block with `▎` accent bar and bg_code fill."""
    out: list[Text] = []
    bg_c = theme.bg_code
    bar_style = rich_style(theme.accent_dim, bg_c)
    sp_style = rich_style(bg_rgb=bg_c)
    inner_w = max(1, width - 2)

    def _prefixed(body: Text) -> Text:
        row = Text()
        if width >= 2:
            row.append("▎", style=bar_style)
            row.append(" ", style=sp_style)
        row.append_text(body)
        return _pad_rich_line(row, width, bg_rgb=bg_c)

    if lang:
        lbl = Text(lang.strip()[:inner_w], style=rich_style(theme.text_muted, bg_c, italic=True))
        out.append(_prefixed(lbl))

    if not code_lines:
        out.append(_prefixed(Text("")))
        return out

    for raw in code_lines:
        expanded = raw.replace("\t", "    ")
        if not expanded:
            out.append(_prefixed(Text("")))
            continue
        for chunk in _chunk_by_width(expanded, inner_w):
            out.append(_prefixed(_highlight_code_line_rich(chunk, theme)))
    return out


def _split_table_row(raw: str) -> list[str] | None:
    """Split a Markdown GFM table row into trimmed cell strings, respecting `...` and \\|."""
    s = raw.strip()
    if "|" not in s:
        return None
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith(r"\|"):
        s = s[:-1]
    cells: list[str] = []
    buf: list[str] = []
    in_code = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "`":
            in_code = not in_code
            buf.append(ch)
            i += 1
            continue
        if ch == "|" and not in_code:
            cells.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells if len(cells) >= 2 else None


def _parse_table_alignments(raw: str) -> list[str] | None:
    """Parse a GFM table separator line (`|---|:---:|---:|`) into alignments or None."""
    cells = _split_table_row(raw)
    if not cells:
        return None
    aligns: list[str] = []
    for c in cells:
        token = c.replace(" ", "")
        if not _TABLE_SEP_CELL_RE.match(token):
            return None
        if token.startswith(":") and token.endswith(":"):
            aligns.append("center")
        elif token.endswith(":"):
            aligns.append("right")
        else:
            aligns.append("left")
    return aligns


def _align_cell_line(line: Text, col_w: int, align: str) -> Text:
    used = line.cell_len
    if used >= col_w:
        return line
    rem = col_w - used
    if align == "right":
        out = Text(" " * rem)
        out.append_text(line)
        return out
    if align == "center":
        left = rem // 2
        right = rem - left
        out = Text(" " * left)
        out.append_text(line)
        if right > 0:
            out.append(" " * right)
        return out
    out = line.copy()
    out.append(" " * rem)
    return out


def _render_table_rich(
    headers: list[str],
    alignments: list[str],
    body_rows: list[list[str]],
    width: int,
    theme: Theme,
) -> list[Text]:
    """Render a GFM table with crisp Unicode box borders, wrapped cells, and column alignment."""
    ncols = max(len(headers), len(alignments), max((len(r) for r in body_rows), default=0))
    if ncols <= 0:
        return []

    def _norm(row: list[str]) -> list[str]:
        return row[:ncols] + [""] * max(0, ncols - len(row))

    hdr_cells = _norm(headers)
    aligns = alignments[:ncols] + ["left"] * max(0, ncols - len(alignments))
    norm_rows = [_norm(r) for r in body_rows]

    hdr_base = _SpanStyle(fg_rgb=theme.accent_bright, bold=True)
    cell_base = _SpanStyle(fg_rgb=theme.text)
    hdr_runs = [_tokenize_inline(c, theme, hdr_base, compact_links=True) for c in hdr_cells]
    body_runs = [
        [_tokenize_inline(c, theme, cell_base, compact_links=True) for c in row]
        for row in norm_rows
    ]

    def _runs_width(runs: list[tuple[str, _SpanStyle]]) -> int:
        return sum(cell_len(t) for t, _ in runs)

    # Minimum overhead: left border + right border + (ncols - 1) dividers + 2 spaces padding per col
    # = 1 + 1 + (ncols - 1) + 2*ncols = 3*ncols + 1
    overhead = 3 * ncols + 1
    avail = max(ncols * 3, width - overhead)

    natural = [max(3, _runs_width(hdr_runs[c])) for c in range(ncols)]
    for r_runs in body_runs:
        for c in range(ncols):
            w_c = _runs_width(r_runs[c])
            if w_c > natural[c]:
                natural[c] = w_c

    total_nat = sum(natural)
    if total_nat <= avail:
        col_widths = natural
    else:
        min_w = max(3, min(6, avail // ncols))
        col_widths = [max(min_w, int(avail * (w / total_nat))) for w in natural]
        # Adjust rounding delta so sum(col_widths) == avail
        diff = avail - sum(col_widths)
        order = sorted(range(ncols), key=lambda idx: natural[idx], reverse=(diff > 0))
        k = 0
        while diff != 0 and k < ncols * 4:
            ci = order[k % ncols]
            if diff > 0:
                col_widths[ci] += 1
                diff -= 1
            elif col_widths[ci] > 3:
                col_widths[ci] -= 1
                diff += 1
            k += 1

    b_style = rich_style(theme.border)
    out: list[Text] = []

    def _rule(left: str, mid: str, right: str) -> Text:
        segs = [left]
        for ci, cw in enumerate(col_widths):
            if ci > 0:
                segs.append(mid)
            segs.append("─" * (cw + 2))
        segs.append(right)
        return Text("".join(segs), style=b_style)

    def _emit_row(row_runs: list[list[tuple[str, _SpanStyle]]]) -> None:
        wrapped_cols = [_wrap_styled_runs(row_runs[c], col_widths[c]) for c in range(ncols)]
        row_h = max(len(col) for col in wrapped_cols)
        for line_i in range(row_h):
            row_txt = Text()
            row_txt.append("│", style=b_style)
            for c in range(ncols):
                col_lines = wrapped_cols[c]
                cell_line = col_lines[line_i] if line_i < len(col_lines) else Text("")
                row_txt.append(" ")
                row_txt.append_text(_align_cell_line(cell_line, col_widths[c], aligns[c]))
                row_txt.append(" ")
                row_txt.append("│", style=b_style)
            out.append(row_txt)

    out.append(_rule("┌", "┬", "┐"))
    _emit_row(hdr_runs)
    out.append(_rule("├", "┼", "┤"))
    for r_runs in body_runs:
        _emit_row(r_runs)
    out.append(_rule("└", "┴", "┘"))
    return out


def render_markdown_rich(text: str, width: int, theme: Theme) -> list[Text]:
    """Render clean GFM Markdown lines (tables, nested/task lists, headings, quotes, code)."""
    if width <= 0 or not text:
        return []

    raw_lines = text.splitlines()
    out: list[Text] = []
    in_code = False
    fence_char = "`"
    fence_len = 3
    code_lang = ""
    code_buf: list[str] = []
    prev_blank = True

    def emit_blank() -> None:
        nonlocal prev_blank
        if out and not prev_blank:
            out.append(Text(""))
            prev_blank = True

    i = 0
    total = len(raw_lines)
    while i < total:
        raw = raw_lines[i]
        fence = _FENCE_RE.match(raw)
        if fence:
            marker = fence.group(1)
            rest = fence.group(2).strip()
            if not in_code:
                in_code = True
                fence_char = marker[0]
                fence_len = len(marker)
                code_lang = rest
                code_buf = []
                i += 1
                continue
            if marker[0] == fence_char and len(marker) >= fence_len and not rest:
                out.extend(_render_code_block_rich(code_buf, code_lang, width, theme))
                in_code = False
                code_lang = ""
                code_buf = []
                prev_blank = False
                i += 1
                continue

        if in_code:
            code_buf.append(raw)
            i += 1
            continue

        if not raw.strip():
            emit_blank()
            i += 1
            continue

        # GFM Table: header row + separator row (`|---|---|`) + consecutive data rows
        if i + 1 < total and "|" in raw and "|" in raw_lines[i + 1]:
            hdr_cells = _split_table_row(raw)
            aligns = _parse_table_alignments(raw_lines[i + 1]) if hdr_cells else None
            if hdr_cells and aligns and len(aligns) >= 2:
                body_rows: list[list[str]] = []
                j = i + 2
                while j < total and raw_lines[j].strip():
                    if _FENCE_RE.match(raw_lines[j]):
                        break
                    r_cells = _split_table_row(raw_lines[j])
                    if r_cells is None:
                        break
                    body_rows.append(r_cells)
                    j += 1
                out.extend(_render_table_rich(hdr_cells, aligns, body_rows, width, theme))
                prev_blank = False
                i = j
                continue

        if _HR_RE.match(raw):
            out.append(Text("─" * width, style=rich_style(theme.border)))
            prev_blank = False
            i += 1
            continue

        h_match = _HEADING_RE.match(raw)
        if h_match:
            level = len(h_match.group(1))
            content = h_match.group(2).strip()
            if level == 1:
                h_color = theme.accent_bright
            elif level == 2:
                h_color = theme.accent_bright
            elif level == 3:
                h_color = theme.accent
            else:
                h_color = theme.text_dim
            runs = _tokenize_inline(content, theme, _SpanStyle(fg_rgb=h_color, bold=True))
            out.extend(_wrap_styled_runs(runs, width))
            if level == 1:
                rule_w = min(width, max(8, cell_len(content)))
                out.append(Text("─" * rule_w, style=rich_style(theme.accent_dim)))
            prev_blank = False
            i += 1
            continue

        q_match = _QUOTE_RE.match(raw)
        if q_match:
            depth = min(len(q_match.group(1)), max(1, (width - 4) // 2))
            content = q_match.group(2)
            bar_w = depth * 2
            inner_w = max(1, width - bar_w)
            runs = _tokenize_inline(content, theme, _SpanStyle(fg_rgb=theme.text_dim, italic=True))
            bar_str = "▎ " * depth
            for wl in _wrap_styled_runs(runs, inner_w):
                row = Text()
                if width > bar_w:
                    row.append(bar_str, style=rich_style(theme.accent_dim))
                row.append_text(wl)
                out.append(row)
            prev_blank = False
            i += 1
            continue

        t_match = _TASK_RE.match(raw)
        if t_match:
            raw_indent = len(t_match.group(1).expandtabs(4))
            indent_spaces = min(raw_indent, max(0, width - 6))
            checked = t_match.group(2).lower() == "x"
            content = t_match.group(3)
            avail = max(1, width - (indent_spaces + 2))
            base_sp = _SpanStyle(
                fg_rgb=theme.text_dim if checked else theme.text,
                strike=checked,
            )
            runs = _tokenize_inline(content, theme, base_sp)
            for idx, wl in enumerate(_wrap_styled_runs(runs, avail)):
                row = Text(" " * indent_spaces)
                if idx == 0:
                    row.append(
                        "☑" if checked else "☐",
                        style=rich_style(theme.ok if checked else theme.text_muted),
                    )
                    row.append(" ")
                else:
                    row.append("  ")
                row.append_text(wl)
                out.append(row)
            prev_blank = False
            i += 1
            continue

        b_match = _BULLET_RE.match(raw)
        if b_match:
            raw_indent = len(b_match.group(1).expandtabs(4))
            depth = raw_indent // 2
            indent_spaces = min(raw_indent, max(0, width - 6))
            glyph = _BULLET_GLYPHS[min(depth, len(_BULLET_GLYPHS) - 1)]
            content = b_match.group(2)
            avail = max(1, width - (indent_spaces + 2))
            runs = _tokenize_inline(content, theme, _SpanStyle(fg_rgb=theme.text))
            for idx, wl in enumerate(_wrap_styled_runs(runs, avail)):
                row = Text(" " * indent_spaces)
                if idx == 0:
                    row.append(
                        glyph,
                        style=rich_style(theme.accent if depth == 0 else theme.accent_dim),
                    )
                    row.append(" ")
                else:
                    row.append("  ")
                row.append_text(wl)
                out.append(row)
            prev_blank = False
            i += 1
            continue

        n_match = _NUMBERED_RE.match(raw)
        if n_match:
            raw_indent = len(n_match.group(1).expandtabs(4))
            indent_spaces = min(raw_indent, max(0, width - 6))
            num_tok = n_match.group(2)
            content = n_match.group(3)
            prefix_w = min(max(0, width - 1), indent_spaces + len(num_tok) + 1)
            avail = max(1, width - prefix_w)
            runs = _tokenize_inline(content, theme, _SpanStyle(fg_rgb=theme.text))
            for idx, wl in enumerate(_wrap_styled_runs(runs, avail)):
                row = Text(" " * indent_spaces)
                if idx == 0:
                    row.append(num_tok, style=rich_style(theme.accent))
                    row.append(" ")
                else:
                    row.append(" " * (len(num_tok) + 1))
                row.append_text(wl)
                out.append(row)
            prev_blank = False
            i += 1
            continue

        runs = _tokenize_inline(raw, theme, _SpanStyle(fg_rgb=theme.text))
        out.extend(_wrap_styled_runs(runs, width))
        prev_blank = False
        i += 1

    if in_code:
        out.extend(_render_code_block_rich(code_buf, code_lang, width, theme))

    return out


_INLINE_CODE_ONLY_RE = re.compile(r"`([^`\n]+)`")


def _wrap_user_text_with_inline_code(line: str, width: int, theme: Theme) -> list[Text]:
    """Wrap literal user text while styling inline `` `...` `` spans without other Markdown."""
    bg_u = theme.bg_user
    base_sp = _SpanStyle(fg_rgb=theme.text, bg_rgb=bg_u)
    code_sp = _SpanStyle(fg_rgb=theme.accent_bright, bg_rgb=theme.bg_code)
    runs: list[tuple[str, _SpanStyle]] = []
    pos = 0
    for m in _INLINE_CODE_ONLY_RE.finditer(line):
        if m.start() > pos:
            runs.append((line[pos : m.start()], base_sp))
        runs.append((m.group(1), code_sp))
        pos = m.end()
    if pos < len(line):
        runs.append((line[pos:], base_sp))
    if not runs:
        return [Text("")]
    return _wrap_styled_runs(runs, width)


def render_user_turn_lines(
    msg: MessageRecord,
    width: int,
    theme: Theme,
    *,
    collapse_long: bool = False,
    selected: bool = False,
) -> list[Text]:
    """Render full-width bg_user prompt strip with left accent bar, code blocks, and optional folding."""
    bg_u = theme.bg_user
    inner_w = max(8, width - 4)
    bar_color = theme.accent_bright if selected else theme.accent
    bar_style = rich_style(bar_color, bg_u)
    sigil_style = rich_style(theme.accent_bright, bg_u, bold=True)
    cont_style = rich_style(theme.text, bg_u)

    if collapse_long:
        raw_lines = msg.text.splitlines() or [msg.text]
        first = raw_lines[0]
        display_text = (
            first[: max(8, inner_w - 3)].rstrip() + "…"
            if len(first) > max(12, inner_w - 3) or len(raw_lines) > 1
            else msg.text
        )
        rows: list[Text] = []
        for idx, seg in enumerate(_wrap_plain(display_text, inner_w)):
            line = Text()
            line.append("▎", style=bar_style)
            line.append(" › " if idx == 0 else "   ", style=sigil_style if idx == 0 else cont_style)
            line.append(seg, style=cont_style)
            rows.append(_pad_rich_line(line, width, bg_rgb=bg_u))
    else:
        rows = []
        row_idx = 0

        def _append_user_row(content: Text) -> None:
            nonlocal row_idx
            line = Text()
            line.append("▎", style=bar_style)
            line.append(
                " › " if row_idx == 0 else "   ",
                style=sigil_style if row_idx == 0 else cont_style,
            )
            line.append_text(content)
            rows.append(_pad_rich_line(line, width, bg_rgb=bg_u))
            row_idx += 1

        in_code = False
        code_lang = ""
        code_buf: list[str] = []
        for raw in msg.text.splitlines() or [""]:
            fence = _FENCE_RE.match(raw)
            if fence:
                if not in_code:
                    in_code = True
                    code_lang = fence.group(2).strip()
                    code_buf = []
                else:
                    for cb_line in _render_code_block_rich(code_buf, code_lang, inner_w, theme):
                        _append_user_row(cb_line)
                    in_code = False
                    code_lang = ""
                    code_buf = []
                continue
            if in_code:
                code_buf.append(raw)
                continue
            if not raw:
                _append_user_row(Text(""))
                continue
            for seg_line in _wrap_user_text_with_inline_code(raw, inner_w, theme):
                _append_user_row(seg_line)

        if in_code:
            for cb_line in _render_code_block_rich(code_buf, code_lang, inner_w, theme):
                _append_user_row(cb_line)

    if msg.attachments:
        names = " · ".join(att.name for att in msg.attachments)
        att_line = Text()
        att_line.append("▎   ", style=bar_style)
        att_line.append(f"▤ {names}", style=rich_style(theme.text_dim, bg_u))
        rows.append(_pad_rich_line(att_line, width, bg_rgb=bg_u))

    return rows


def _infer_provider(model: str | None, fallback_provider: str = "") -> str:
    """Resolve provider icon key from model id prefixes when metadata has no prefix."""
    m = (model or "").strip().lower()
    if m.startswith(("gpt", "o1", "o3", "o4", "chatgpt")):
        return "chatgpt"
    if m.startswith("claude"):
        return "claude"
    if m.startswith("gemini"):
        return "gemini"
    if m.startswith("grok"):
        return "grok"
    return fallback_provider


def _render_footer(
    *,
    provider: str,
    model: str,
    elapsed: float | None,
    tok_s: float | None,
    spark: tuple[float, ...] | list[float],
    sources_count: int,
    artifact_names: list[str],
    theme: Theme,
) -> Text | None:
    chunks: list[Text] = []
    if model or provider:
        chunk = Text()
        p_info = PROVIDERS.get(provider)
        if p_info is not None:
            icon, p_rgb = p_info
            chunk.append(f"{icon} ", style=rich_style(p_rgb))
        chunk.append(model or provider, style=rich_style(theme.text_muted))
        chunks.append(chunk)

    if elapsed is not None and elapsed > 0:
        chunks.append(Text(f"{elapsed:.1f}s", style=rich_style(theme.text_muted)))

    if tok_s is not None and tok_s > 0:
        tok_label = f"{tok_s:.1f}" if tok_s < 1.0 else f"{tok_s:.0f}"
        t = Text(f"{tok_label} tok/s", style=rich_style(theme.text_muted))
        if spark:
            sp = sparkline(spark, width=8)
            if sp:
                t.append(f"  {sp}", style=rich_style(theme.accent_dim))
        chunks.append(t)

    if sources_count > 0:
        chunks.append(Text(f"◈ {sources_count} sources", style=rich_style(theme.accent_dim)))

    if artifact_names:
        joined = ", ".join(artifact_names)
        chunks.append(Text(f"▤ {joined}", style=rich_style(theme.accent)))

    if not chunks:
        return None
    line = Text()
    for idx, ch in enumerate(chunks):
        if idx > 0:
            line.append(" · ", style=rich_style(theme.text_muted))
        line.append_text(ch)
    return line


def render_assistant_turn_lines(
    msg: MessageRecord | None,
    width: int,
    theme: Theme,
    *,
    provider: str = "",
    show_thinking: bool = False,
    is_streaming: bool = False,
    live_text: str = "",
    live_thinking: str = "",
    spinner: str = "⠋",
    thinking_label: str = "Thinking",
    expand_hint: str = "ctrl+o to expand",
    collapse_hint: str = "ctrl+o to collapse",
    selected: bool = False,
) -> list[Text]:
    """Render thinking + Markdown body + muted throughput footer as aligned Text lines."""
    out: list[Text] = []

    if msg is not None:
        thinking = "\n".join(p.text for p in msg.parts if p.kind == "thinking" and p.text)
        body = msg.text
        resolved_provider = _infer_provider(msg.model, provider)
        model = msg.model or ""
        elapsed = msg.metrics.duration_seconds if msg.metrics else None
        thinking_sec = msg.metrics.thinking_seconds if msg.metrics else None
        tok_s = msg.metrics.tokens_per_second if msg.metrics else None
        spark = msg.metrics.spark if msg.metrics else ()
        sources = msg.sources
        artifacts = msg.artifacts
    else:
        thinking = live_thinking
        body = live_text
        resolved_provider = provider
        model = ""
        elapsed = None
        thinking_sec = None
        tok_s = None
        spark = ()
        sources = ()
        artifacts = ()

    if thinking:
        dur = f" ({thinking_sec:.1f}s)" if thinking_sec is not None else ""
        hdr = Text()
        if selected:
            hdr.append("▸ ", style=rich_style(theme.accent_bright, bold=True))
        if is_streaming and not body:
            hdr.append(f"  {spinner} ", style=rich_style(theme.accent))
            hdr.append(f"{thinking_label}{dur}", style=rich_style(theme.text_dim, italic=True))
        else:
            hint = collapse_hint if show_thinking else expand_hint
            hdr.append(f"  · {thinking_label}{dur}  ", style=rich_style(theme.text_dim))
            hdr.append(hint, style=rich_style(theme.text_muted))
        out.append(hdr)

        if show_thinking or (is_streaming and not body):
            t_inner = max(12, width - 6)
            for t_line in _wrap_plain(thinking, t_inner):
                rail = Text()
                rail.append("  ┊ ", style=rich_style(theme.accent_dim))
                rail.append(t_line, style=rich_style(theme.text_muted, italic=True))
                out.append(rail)
            if body:
                out.append(Text(""))

    if body:
        if thinking and not (show_thinking or (is_streaming and not body)):
            out.append(Text(""))
        body_lines = render_markdown_rich(body, width, theme)
        if is_streaming and body_lines:
            last = body_lines[-1]
            if last.cell_len + 2 <= width:
                last.append(" ▍", style=rich_style(theme.accent))
            else:
                body_lines.append(Text("▍", style=rich_style(theme.accent)))
        out.extend(body_lines)
    elif is_streaming and not thinking:
        st = Text()
        st.append(f"  {spinner} ", style=rich_style(theme.accent))
        st.append(f"{thinking_label}…", style=rich_style(theme.text_dim, italic=True))
        out.append(st)

    if not is_streaming:
        footer = _render_footer(
            provider=resolved_provider,
            model=model,
            elapsed=elapsed,
            tok_s=tok_s,
            spark=spark,
            sources_count=len(sources),
            artifact_names=[a.name for a in artifacts],
            theme=theme,
        )
        if footer is not None:
            if out:
                out.append(Text(""))
            out.append(footer)

    return out


def render_turn_pair_lines(
    turn_index: int,
    user_msg: MessageRecord | None,
    assistant_msgs: list[MessageRecord],
    width: int,
    theme: Theme,
    *,
    provider: str = "",
    selected: bool = False,
    collapse_prompts: bool = False,
    show_thinking: bool = False,
    is_streaming: bool = False,
    live_text: str = "",
    live_thinking: str = "",
    spinner: str = "⠋",
    thinking_label: str = "Thinking",
    expand_hint: str = "ctrl+o to expand",
    collapse_hint: str = "ctrl+o to collapse",
) -> list[Text]:
    """Render one selectable `(User, AI...)` turn block as centered-ready Rich Text lines."""
    items: list[Text] = []
    if selected:
        items.append(
            Text(f"▸ Turn #{turn_index}", style=rich_style(theme.accent_bright, bold=True))
        )
    if user_msg is not None:
        items.extend(
            render_user_turn_lines(
                user_msg,
                width,
                theme,
                collapse_long=collapse_prompts,
                selected=selected,
            )
        )
        if assistant_msgs or is_streaming:
            items.append(Text(""))
    for ai_idx, ai in enumerate(assistant_msgs):
        last_here = is_streaming and ai_idx == len(assistant_msgs) - 1
        items.extend(
            render_assistant_turn_lines(
                ai,
                width,
                theme,
                provider=provider,
                show_thinking=show_thinking,
                is_streaming=last_here,
                live_text=live_text,
                live_thinking=live_thinking,
                spinner=spinner,
                thinking_label=thinking_label,
                expand_hint=expand_hint,
                collapse_hint=collapse_hint,
                selected=selected and user_msg is None,
            )
        )
    if is_streaming and not assistant_msgs:
        items.extend(
            render_assistant_turn_lines(
                None,
                width,
                theme,
                provider=provider,
                show_thinking=show_thinking,
                is_streaming=True,
                live_text=live_text,
                live_thinking=live_thinking,
                spinner=spinner,
                thinking_label=thinking_label,
                expand_hint=expand_hint,
                collapse_hint=collapse_hint,
            )
        )
    return items


def render_ephemeral_card_lines(
    title: str,
    body: str,
    width: int,
    theme: Theme,
    *,
    kind: str = "info",
    language: str | None = None,
    hint: str = "",
) -> list[Text]:
    """Render clean borderless temporary card for `/help`, lists, and artifact previews."""
    w = max(24, width)
    out: list[Text] = []

    hdr = Text()
    hdr.append("── ", style=rich_style(theme.accent_dim))
    hdr.append(title, style=rich_style(theme.accent_bright, bold=True))
    hdr.append(" ", style=rich_style(theme.border))
    rem = w - hdr.cell_len - (cell_len(hint) + 1 if hint else 0)
    if rem > 0:
        hdr.append("─" * rem, style=rich_style(theme.border))
    if hint:
        hdr.append(f" {hint}", style=rich_style(theme.text_muted))
    out.append(hdr)
    out.append(Text(""))

    if kind == "preview" and language:
        if language == "markdown":
            out.extend(render_markdown_rich(body, w, theme))
        else:
            out.extend(_render_code_block_rich(body.splitlines(), language, w, theme))
    elif kind == "help":
        out.extend(render_markdown_rich(body, w, theme))
    else:
        for ln in _wrap_plain(body, w):
            out.append(Text(ln, style=rich_style(theme.text)))

    out.append(Text(""))
    out.append(Text("─" * w, style=rich_style(theme.border)))
    return out


def format_preview_card_body(preview: FilePreview) -> tuple[str, str, str | None]:
    """Build title, body, and syntax language from a siopechat-backend FilePreview."""
    if preview.is_binary:
        return (
            f"Artifact: {preview.name}",
            f"[Binary file: {preview.mime_type}, {preview.size_bytes} bytes — use /artifact-download {preview.name}]",
            None,
        )
    note = "\n\n… (truncated at 512 KiB preview limit)" if preview.truncated else ""
    return f"Artifact: {preview.name}", preview.text + note, preview.language
