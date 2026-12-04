"""Inline wrapping, code highlighting, and CommonMark + GFM Rich renderer."""

from __future__ import annotations

import re
import textwrap
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import ClassVar

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, JustifyMethod, RenderResult
from rich.markdown import CodeBlock, Heading, Markdown
from rich.segment import Segment
from rich.style import Style
from rich.syntax import Syntax
from rich.text import Text
from rich.theme import Theme as RichTheme

from ..theme import RGB, Theme, rich_style

# Lightweight syntax highlighting for user/card fenced code blocks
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

_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_TOKEN_RE = re.compile(r"\s+|\S+")
_INLINE_CODE_ONLY_RE = re.compile(r"`([^`\n]+)`")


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


class _SiopeHeading(Heading):
    """Left-aligned Markdown headings without Rich's centered H1."""

    LEVEL_ALIGN: ClassVar[dict[str, JustifyMethod]] = {f"h{i}": "left" for i in range(1, 7)}


class _SiopeCodeBlock(CodeBlock):
    """Fenced code block with `▎` accent bar, language header, and Pygments highlighting."""

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        code = str(self.text).rstrip()
        bg_color = console.get_style("markdown.code_block").bgcolor
        bg_arg = bg_color.name if bg_color is not None else None
        bar_color = console.get_style("markdown.list").color
        lbl_color = console.get_style("markdown.link_url").color
        sp_style = Style(bgcolor=bg_color)
        bar_style = Style(color=bar_color, bgcolor=bg_color)
        lbl_style = Style(color=lbl_color, bgcolor=bg_color, italic=True)

        max_w = max(4, options.max_width)
        inner_w = max(1, max_w - 2)

        if self.lexer_name and self.lexer_name.lower() not in {"text", "none"}:
            lang_txt = self.lexer_name[:inner_w]
            pad = max(0, inner_w - cell_len(lang_txt))
            yield Segment("▎", bar_style)
            yield Segment(" ", sp_style)
            yield Segment(lang_txt, lbl_style)
            if pad:
                yield Segment(" " * pad, sp_style)
            yield Segment.line()

        syntax = Syntax(
            code,
            self.lexer_name,
            theme=self.theme,
            word_wrap=True,
            padding=0,
            background_color=bg_arg,
        )
        rendered = console.render_lines(
            syntax,
            options.update_width(inner_w),
            style=sp_style,
            pad=True,
            new_lines=False,
        )
        for line_segs in rendered:
            yield Segment("▎", bar_style)
            yield Segment(" ", sp_style)
            yield from line_segs
            yield Segment.line()


class _SiopeMarkdown(Markdown):
    """CommonMark + GFM Markdown renderer tuned for SiopeChat's virtualized viewport."""

    elements = {
        **Markdown.elements,
        "heading_open": _SiopeHeading,
        "fence": _SiopeCodeBlock,
        "code_block": _SiopeCodeBlock,
    }


_RICH_MD_THEME_CACHE: dict[tuple[str, RGB, RGB, RGB, RGB, RGB, RGB, RGB], RichTheme] = {}
_MD_RENDER_CACHE: OrderedDict[tuple[object, ...], tuple[Text, ...]] = OrderedDict()
_MD_RENDER_CACHE_LOCK = threading.Lock()
_MD_RENDER_CACHE_MAX = 256


def _rich_markdown_theme(theme: Theme) -> RichTheme:
    key = (
        theme.name,
        theme.text,
        theme.text_dim,
        theme.text_muted,
        theme.accent,
        theme.accent_bright,
        theme.accent_dim,
        theme.bg_code,
    )
    cached = _RICH_MD_THEME_CACHE.get(key)
    if cached is not None:
        return cached
    built = RichTheme(
        {
            "markdown.paragraph": rich_style(theme.text),
            "markdown.text": rich_style(theme.text),
            "markdown.em": rich_style(theme.text, italic=True),
            "markdown.emph": rich_style(theme.text, italic=True),
            "markdown.strong": rich_style(theme.text, bold=True),
            "markdown.code": rich_style(theme.accent_bright, theme.bg_code),
            "markdown.code_block": rich_style(theme.text, theme.bg_code),
            "markdown.block_quote": rich_style(theme.text_dim, italic=True),
            "markdown.list": rich_style(theme.accent_dim),
            "markdown.item": rich_style(theme.text),
            "markdown.item.bullet": rich_style(theme.accent, bold=True),
            "markdown.item.number": rich_style(theme.accent),
            "markdown.hr": rich_style(theme.border),
            "markdown.h1": rich_style(theme.accent_bright, bold=True),
            "markdown.h2": rich_style(theme.accent_bright, bold=True),
            "markdown.h3": rich_style(theme.accent, bold=True),
            "markdown.h4": rich_style(theme.text_dim, bold=True),
            "markdown.h5": rich_style(theme.text_dim, italic=True),
            "markdown.h6": rich_style(theme.text_muted, italic=True),
            "markdown.link": rich_style(theme.accent_bright, underline=True),
            "markdown.link_url": rich_style(theme.text_muted),
            "markdown.s": rich_style(theme.text_muted, strike=True),
            "markdown.table.border": rich_style(theme.border),
            "markdown.table.header": rich_style(theme.accent_bright, bold=True),
            "markdown.kbd": rich_style(theme.accent_bright, theme.bg_code, bold=True),
        }
    )
    _RICH_MD_THEME_CACHE[key] = built
    return built


def render_markdown_rich(
    text: str, width: int, theme: Theme, *, use_cache: bool = True
) -> list[Text]:
    """Render full CommonMark + GFM Markdown via rich.markdown.Markdown into Rich Text lines."""
    if width <= 0 or not text:
        return []

    cache_key: tuple[object, ...] | None = None
    if use_cache:
        cache_key = (text, width, theme.name, theme.text, theme.bg_code, theme.accent)
        with _MD_RENDER_CACHE_LOCK:
            cached = _MD_RENDER_CACHE.get(cache_key)
            if cached is not None:
                _MD_RENDER_CACHE.move_to_end(cache_key)
                return [ln.copy() for ln in cached]

    code_theme = "monokai" if sum(theme.text) >= 384 else "xcode"
    console = Console(
        width=width,
        force_terminal=True,
        color_system="truecolor",
        theme=_rich_markdown_theme(theme),
        legacy_windows=False,
    )
    md = _SiopeMarkdown(text, code_theme=code_theme, hyperlinks=False)
    rendered_lines = console.render_lines(
        md,
        console.options.update_width(width),
        pad=False,
        new_lines=False,
    )

    out: list[Text] = []
    for line_segs in rendered_lines:
        parts: list[tuple[str, Style | None]] = []
        for seg in line_segs:
            if seg.control or not seg.text:
                continue
            if parts and parts[-1][1] == seg.style:
                parts[-1] = (parts[-1][0] + seg.text, seg.style)
            else:
                parts.append((seg.text, seg.style))

        while parts:
            txt_p, st_p = parts[-1]
            if st_p is None or st_p.bgcolor is None:
                trimmed = txt_p.rstrip(" ")
                if not trimmed:
                    parts.pop()
                    continue
                if len(trimmed) != len(txt_p):
                    parts[-1] = (trimmed, st_p)
            break

        line = Text()
        for txt_p, st_p in parts:
            line.append(txt_p, style=st_p)
        out.append(line)

    while out and not out[-1].plain:
        out.pop()
    if cache_key is not None:
        frozen = tuple(ln.copy() for ln in out)
        with _MD_RENDER_CACHE_LOCK:
            _MD_RENDER_CACHE[cache_key] = frozen
            _MD_RENDER_CACHE.move_to_end(cache_key)
            while len(_MD_RENDER_CACHE) > _MD_RENDER_CACHE_MAX:
                _MD_RENDER_CACHE.popitem(last=False)
    return out
