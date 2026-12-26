"""Inline wrapping, code highlighting, and CommonMark + GFM Rich renderer."""

from __future__ import annotations

import re
import textwrap
import threading
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from typing import ClassVar

from markdown_it import MarkdownIt
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound
from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, JustifyMethod, RenderResult
from rich.markdown import CodeBlock, Heading, Markdown
from rich.segment import Segment
from rich.style import Style
from rich.syntax import PygmentsSyntaxTheme, Syntax
from rich.text import Span, Text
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
_OPEN_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_CLOSE_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
_BLOCK_CONT_RE = re.compile(r"^(?:[-*+][ \t]|\d+[.)][ \t]|>|\|)")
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
    pad = width - line.cell_len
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
        plain = ln.plain
        if not plain:
            out.append(Text(""))
            continue
        spans: list[Span] = []
        if ln.style:
            spans.append(Span(left_pad, left_pad + len(plain), ln.style))
        if ln._spans:
            spans.extend(
                Span(s.start + left_pad, s.end + left_pad, s.style) for s in ln._spans
            )
        out.append(Text(pad + plain, spans=spans))
    return out


def _truncate_to_cells(text: str, max_w: int) -> str:
    """Truncate `text` cleanly so its terminal cell width does not exceed `max_w`."""
    if max_w <= 0 or not text:
        return ""
    if text.isascii() and text.isprintable():
        return text[:max_w]
    if cell_len(text) <= max_w:
        return text
    out: list[str] = []
    used = 0
    for ch in text:
        w = cell_len(ch)
        if used + w > max_w:
            break
        out.append(ch)
        used += w
    return "".join(out)


def _chunk_by_width(text: str, max_w: int) -> list[str]:
    if max_w <= 0 or not text:
        return []
    if text.isascii() and text.isprintable():
        if len(text) <= max_w:
            return [text]
        return [text[i : i + max_w] for i in range(0, len(text), max_w)]
    if cell_len(text) <= max_w:
        return [text]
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


def _wrap_cell_aware(para: str, width: int) -> list[str]:
    """Wrap a non-ASCII paragraph strictly within `width` terminal cells."""
    lines: list[str] = []
    cur: list[str] = []
    cur_w = 0

    for tok in _TOKEN_RE.findall(para):
        if tok.isspace():
            if not cur:
                continue
            sp_w = cell_len(tok)
            if cur_w + sp_w <= width:
                cur.append(tok)
                cur_w += sp_w
            else:
                lines.append("".join(cur))
                cur.clear()
                cur_w = 0
            continue
        tok_w = cell_len(tok)
        if tok_w <= width:
            if cur_w + tok_w > width and cur:
                lines.append("".join(cur))
                cur.clear()
                cur_w = 0
            cur.append(tok)
            cur_w += tok_w
        else:
            if cur:
                lines.append("".join(cur))
                cur.clear()
                cur_w = 0
            for idx, chunk in enumerate(_chunk_by_width(tok, width)):
                if idx > 0:
                    lines.append("".join(cur))
                    cur.clear()
                    cur_w = 0
                cur.append(chunk)
                cur_w += cell_len(chunk)

    if cur or not lines:
        lines.append("".join(cur))
    return lines


def _wrap_plain(text: str, width: int) -> list[str]:
    if width <= 1:
        return [text]
    lines: list[str] = []
    for para in text.splitlines() or [""]:
        if not para:
            lines.append("")
            continue
        if para.isascii():
            if len(para) <= width and para.isprintable():
                lines.append(para)
            else:
                wrapped = textwrap.wrap(
                    para, width=width, replace_whitespace=False, drop_whitespace=False
                )
                lines.extend(wrapped or [""])
            continue
        if cell_len(para) <= width:
            lines.append(para)
            continue
        lines.extend(_wrap_cell_aware(para, width))
    return lines


def _wrap_styled_runs(runs: list[tuple[str, _SpanStyle]], width: int) -> list[Text]:
    w = max(1, width)
    tokens: list[tuple[str, Style, bool]] = []
    for txt, spec in runs:
        rich_sp = spec.to_rich()
        for part in _TOKEN_RE.findall(txt):
            tokens.append((part, rich_sp, part.isspace()))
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
        chunks: list[str] = []
        spans: list[Span] = []
        pos = 0
        run_style = cur_parts[0][1]
        run_start = 0
        for txt_part, st in cur_parts:
            if st != run_style:
                if pos > run_start:
                    spans.append(Span(run_start, pos, run_style))
                run_style = st
                run_start = pos
            chunks.append(txt_part)
            pos += len(txt_part)
        if pos > run_start:
            spans.append(Span(run_start, pos, run_style))
        lines.append(Text("".join(chunks), spans=spans))
        cur_parts = []
        cur_w = 0

    for tok, rich_sp, is_space in tokens:
        if is_space:
            if not cur_parts:
                continue
            sp_w = len(tok) if tok.isascii() and tok.isprintable() else cell_len(tok)
            if cur_w + sp_w <= w:
                cur_parts.append((tok, rich_sp))
                cur_w += sp_w
            else:
                flush()
            continue

        tok_w = len(tok) if tok.isascii() and tok.isprintable() else cell_len(tok)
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
                cur_w += len(chunk) if chunk.isascii() and chunk.isprintable() else cell_len(chunk)

    if cur_parts or not lines:
        flush()
    return lines


def _wrap_user_text_with_inline_code(line: str, width: int, theme: Theme) -> list[Text]:
    """Wrap literal user text while styling inline `` `...` `` spans without other Markdown."""
    bg_u = theme.bg_user
    base_sp = _SpanStyle(fg_rgb=theme.text, bg_rgb=bg_u)
    if "`" not in line:
        return _wrap_styled_runs([(line, base_sp)], width)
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
    if not line:
        return Text()
    bg_code = theme.bg_code
    st_text = rich_style(theme.text, bg_code)
    st_comment = rich_style(theme.text_muted, bg_code, italic=True)
    st_string = rich_style(theme.ok, bg_code)
    st_number = rich_style(theme.warn, bg_code)
    st_keyword = rich_style(theme.accent, bg_code, bold=True)
    spans: list[Span] = []
    pos = 0
    for m in _CODE_TOKEN_RE.finditer(line):
        m_start, m_end = m.start(), m.end()
        if m_start > pos:
            spans.append(Span(pos, m_start, st_text))
        kind = m.lastgroup
        if kind == "comment":
            spans.append(Span(m_start, m_end, st_comment))
        elif kind == "string":
            spans.append(Span(m_start, m_end, st_string))
        elif kind == "number":
            spans.append(Span(m_start, m_end, st_number))
        elif kind == "keyword":
            spans.append(Span(m_start, m_end, st_keyword))
        else:
            spans.append(Span(m_start, m_end, st_text))
        pos = m_end
    if pos < len(line):
        spans.append(Span(pos, len(line), st_text))
    return Text(line, spans=spans)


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
        lbl = Text(
            _truncate_to_cells(lang.strip(), inner_w),
            style=rich_style(theme.text_muted, bg_c, italic=True),
        )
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


@lru_cache(maxsize=8)
def _cached_syntax_theme(theme_name: str) -> PygmentsSyntaxTheme:
    return PygmentsSyntaxTheme(theme_name)


def _thread_lexer(lexer_name: str) -> object:
    cache: dict[str, object] | None = getattr(_MD_CONSOLE, "lexers", None)
    if cache is None:
        cache = {}
        _MD_CONSOLE.lexers = cache
    cached = cache.get(lexer_name)
    if cached is not None:
        return cached
    try:
        lexer: object = get_lexer_by_name(lexer_name, stripnl=False, ensurenl=True, tabsize=4)
    except ClassNotFound:
        lexer = lexer_name
    if len(cache) >= 64:
        cache.clear()
    cache[lexer_name] = lexer
    return lexer


def _thread_markdown_parser() -> MarkdownIt:
    parser: MarkdownIt | None = getattr(_MD_CONSOLE, "parser", None)
    if parser is None:
        parser = MarkdownIt().enable("strikethrough").enable("table")
        _MD_CONSOLE.parser = parser
    return parser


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
            lang_txt = _truncate_to_cells(self.lexer_name, inner_w)
            pad = max(0, inner_w - cell_len(lang_txt))
            yield Segment("▎", bar_style)
            yield Segment(" ", sp_style)
            yield Segment(lang_txt, lbl_style)
            if pad:
                yield Segment(" " * pad, sp_style)
            yield Segment.line()

        if not code:
            yield Segment("▎", bar_style)
            yield Segment(" " * (inner_w + 1), sp_style)
            yield Segment.line()
            return

        syntax_theme = (
            _cached_syntax_theme(self.theme) if isinstance(self.theme, str) else self.theme
        )
        syntax = Syntax(
            code,
            _thread_lexer(self.lexer_name),  # type: ignore[arg-type]
            theme=syntax_theme,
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

    def __init__(
        self,
        markup: str,
        code_theme: str = "monokai",
        justify: JustifyMethod | None = None,
        style: str | Style = "none",
        hyperlinks: bool = True,
        inline_code_lexer: str | None = None,
        inline_code_theme: str | None = None,
    ) -> None:
        self.markup = markup
        self.parsed = _thread_markdown_parser().parse(markup)
        self.code_theme = code_theme
        self.justify = justify
        self.style = style
        self.hyperlinks = hyperlinks
        self.inline_code_lexer = inline_code_lexer
        self.inline_code_theme = inline_code_theme or code_theme


_MD_CONSOLE = threading.local()
_MD_RENDER_CACHE: OrderedDict[tuple[object, ...], tuple[Text, ...]] = OrderedDict()
_MD_BLOCK_CACHE: OrderedDict[tuple[object, ...], tuple[Text, ...]] = OrderedDict()
_MD_RENDER_CACHE_LOCK = threading.Lock()
_MD_RENDER_CACHE_MAX = 256
_MD_BLOCK_CACHE_MAX = 512


@lru_cache(maxsize=16)
def _rich_markdown_theme(palette: tuple[RGB, ...]) -> RichTheme:
    text, dim, muted, accent, bright, accent_dim, code_bg, border = palette
    return RichTheme(
        {
            "markdown.paragraph": rich_style(text),
            "markdown.text": rich_style(text),
            "markdown.em": rich_style(text, italic=True),
            "markdown.emph": rich_style(text, italic=True),
            "markdown.strong": rich_style(text, bold=True),
            "markdown.code": rich_style(bright, code_bg),
            "markdown.code_block": rich_style(text, code_bg),
            "markdown.block_quote": rich_style(dim, italic=True),
            "markdown.list": rich_style(accent_dim),
            "markdown.item": rich_style(text),
            "markdown.item.bullet": rich_style(accent, bold=True),
            "markdown.item.number": rich_style(accent),
            "markdown.hr": rich_style(border),
            "markdown.h1": rich_style(bright, bold=True),
            "markdown.h2": rich_style(bright, bold=True),
            "markdown.h3": rich_style(accent, bold=True),
            "markdown.h4": rich_style(dim, bold=True),
            "markdown.h5": rich_style(dim, italic=True),
            "markdown.h6": rich_style(muted, italic=True),
            "markdown.link": rich_style(bright, underline=True),
            "markdown.link_url": rich_style(muted),
            "markdown.s": rich_style(muted, strike=True),
            "markdown.table.border": rich_style(border),
            "markdown.table.header": rich_style(bright, bold=True),
            "markdown.kbd": rich_style(bright, code_bg, bold=True),
        }
    )


def _theme_md_palette(theme: Theme) -> tuple[RGB, ...]:
    return (
        theme.text,
        theme.text_dim,
        theme.text_muted,
        theme.accent,
        theme.accent_bright,
        theme.accent_dim,
        theme.bg_code,
        theme.border,
    )


def _render_markdown_uncached(
    text: str,
    width: int,
    palette: tuple[RGB, ...],
    code_theme: str,
) -> list[Text]:
    console = getattr(_MD_CONSOLE, "console", None)
    if console is None or _MD_CONSOLE.palette != palette:
        console = Console(
            width=width,
            force_terminal=True,
            color_system="truecolor",
            theme=_rich_markdown_theme(palette),
            legacy_windows=False,
        )
        _MD_CONSOLE.console = console
        _MD_CONSOLE.palette = palette
    else:
        console.width = width
    md = _SiopeMarkdown(text, code_theme=code_theme, hyperlinks=False)
    rendered_lines = console.render_lines(
        md,
        console.options.update_width(width),
        pad=False,
        new_lines=False,
    )

    out: list[Text] = []
    for line_segs in rendered_lines:
        parts: list[tuple[list[str], Style | None]] = []
        for seg in line_segs:
            if seg.control or not seg.text:
                continue
            if parts and parts[-1][1] == seg.style:
                parts[-1][0].append(seg.text)
            else:
                parts.append(([seg.text], seg.style))

        joined_parts: list[tuple[str, Style | None]] = [
            ("".join(chunks), st) for chunks, st in parts
        ]
        while joined_parts:
            txt_p, st_p = joined_parts[-1]
            if st_p is None or st_p.bgcolor is None:
                trimmed = txt_p.rstrip(" ")
                if not trimmed:
                    joined_parts.pop()
                    continue
                if len(trimmed) != len(txt_p):
                    joined_parts[-1] = (trimmed, st_p)
            break

        if not joined_parts:
            out.append(Text(""))
            continue
        plain_chunks: list[str] = []
        spans: list[Span] = []
        pos = 0
        for txt_p, st_p in joined_parts:
            end = pos + len(txt_p)
            plain_chunks.append(txt_p)
            if st_p is not None:
                spans.append(Span(pos, end, st_p))
            pos = end
        out.append(Text("".join(plain_chunks), spans=spans))

    while out and not out[-1].plain:
        out.pop()
    return out


def _split_markdown_blocks(text: str) -> tuple[list[str], str]:
    """Split CommonMark+GFM text into safely independent committed prefix blocks and a live tail.

    Falls back to ``([], text)`` whenever reference link definitions might exist or no safe
    top-level blank-line boundary is present.
    """
    if ("\n\n" not in text and "\r\n\r\n" not in text) or "]:" in text:
        return [], text

    blocks: list[str] = []
    cur_lines: list[str] = []
    pending_blanks: list[str] = []
    last_non_blank = ""
    fence_char: str | None = None
    fence_len = 0

    for ln in text.splitlines():
        if fence_char is not None:
            cur_lines.append(ln)
            last_non_blank = ln
            cm = _CLOSE_FENCE_RE.match(ln)
            if cm and cm.group(1)[0] == fence_char and len(cm.group(1)) >= fence_len:
                fence_char = None
                fence_len = 0
            continue

        if not ln.strip():
            if cur_lines:
                pending_blanks.append(ln)
            continue

        if pending_blanks and cur_lines:
            can_split = (
                ln[0] not in (" ", "\t")
                and not _BLOCK_CONT_RE.match(ln)
                and "|" not in last_non_blank
            )
            if can_split:
                blocks.append("\n".join(cur_lines))
                cur_lines = []
                pending_blanks.clear()
            else:
                cur_lines.extend(pending_blanks)
                pending_blanks.clear()

        om = _OPEN_FENCE_RE.match(ln)
        if om:
            marker, info = om.group(1), om.group(2)
            if marker[0] == "~" or "`" not in info:
                fence_char = marker[0]
                fence_len = len(marker)

        cur_lines.append(ln)
        last_non_blank = ln

    return blocks, "\n".join(cur_lines)


def _render_block_cached(
    block_text: str,
    width: int,
    palette: tuple[RGB, ...],
    code_theme: str,
) -> tuple[Text, ...]:
    key = (block_text, width, palette)
    with _MD_RENDER_CACHE_LOCK:
        cached = _MD_BLOCK_CACHE.get(key)
        if cached is not None:
            _MD_BLOCK_CACHE.move_to_end(key)
            return cached
    rendered = tuple(_render_markdown_uncached(block_text, width, palette, code_theme))
    with _MD_RENDER_CACHE_LOCK:
        _MD_BLOCK_CACHE[key] = rendered
        _MD_BLOCK_CACHE.move_to_end(key)
        while len(_MD_BLOCK_CACHE) > _MD_BLOCK_CACHE_MAX:
            _MD_BLOCK_CACHE.popitem(last=False)
    return rendered


def render_markdown_streaming_rich(
    text: str, width: int, theme: Theme
) -> tuple[list[Text], int]:
    """Incrementally render streaming Markdown, caching completed prefix blocks.

    Returns ``(lines, committed_line_count)`` where ``lines[:committed_line_count]`` come from
    completed prefix blocks that will remain stable across subsequent append deltas.
    """
    if width <= 0 or not text:
        return [], 0

    palette = _theme_md_palette(theme)
    code_theme = "monokai" if sum(theme.text) >= 384 else "xcode"
    prefix_blocks, tail = _split_markdown_blocks(text)
    if not prefix_blocks:
        return _render_markdown_uncached(text, width, palette, code_theme), 0

    out: list[Text] = []
    for blk in prefix_blocks:
        blk_lines = _render_block_cached(blk, width, palette, code_theme)
        if not blk_lines:
            continue
        if out:
            out.append(Text(""))
        out.extend(blk_lines)

    committed_count = len(out)
    if tail:
        tail_lines = _render_markdown_uncached(tail, width, palette, code_theme)
        if tail_lines:
            if out:
                out.append(Text(""))
            out.extend(tail_lines)
    return out, committed_count


def render_markdown_rich(
    text: str,
    width: int,
    theme: Theme,
    *,
    use_cache: bool = True,
    copy: bool = True,
) -> list[Text]:
    """Render full CommonMark + GFM Markdown via rich.markdown.Markdown into Rich Text lines."""
    if width <= 0 or not text:
        return []

    if not use_cache:
        lines, _ = render_markdown_streaming_rich(text, width, theme)
        return [ln.copy() for ln in lines] if copy else lines

    palette = _theme_md_palette(theme)
    cache_key = (text, width, palette)
    with _MD_RENDER_CACHE_LOCK:
        cached = _MD_RENDER_CACHE.get(cache_key)
        if cached is not None:
            _MD_RENDER_CACHE.move_to_end(cache_key)
            return [ln.copy() for ln in cached] if copy else list(cached)

    code_theme = "monokai" if sum(theme.text) >= 384 else "xcode"
    out = _render_markdown_uncached(text, width, palette, code_theme)
    frozen = tuple(out)
    with _MD_RENDER_CACHE_LOCK:
        _MD_RENDER_CACHE[cache_key] = frozen
        _MD_RENDER_CACHE.move_to_end(cache_key)
        while len(_MD_RENDER_CACHE) > _MD_RENDER_CACHE_MAX:
            _MD_RENDER_CACHE.popitem(last=False)
    return [ln.copy() for ln in frozen] if copy else list(frozen)
