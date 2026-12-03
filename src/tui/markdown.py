"""OpenCode / tui_preview-faithful terminal Markdown, turn, and ephemeral card renderer."""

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
from siopechat_backend import FilePreview, MessageRecord

from .theme import PROVIDERS, RGB, Theme, rich_style, sparkline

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


_MD_RENDER_CACHE: OrderedDict[tuple[object, ...], tuple[Text, ...]] = OrderedDict()
_MD_RENDER_CACHE_LOCK = threading.Lock()
_MD_RENDER_CACHE_MAX = 256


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

        # Trim trailing padding spaces that have no background color so selection stays clean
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
    """Render full-width bg_user prompt strip with bright left bar, padding, and code blocks."""
    bg_u = theme.bg_user
    inner_w = max(8, width - 4)
    bar_color = theme.accent_bright
    bar_style = rich_style(bar_color, bg_u, bold=selected)
    sigil_style = rich_style(theme.accent_bright, bg_u, bold=True)
    cont_style = rich_style(theme.text, bg_u, bold=True)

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


_TOOL_URL_RE = re.compile(r"https?://[^\s\"'<>\\]+")
_TOOL_BOILERPLATE_RE = re.compile(r"^(?:Page:|Citation Marker:|\[L\d+\]\s*\{?\s*$)")


def format_tool_trace_line(
    tool: str, text: str = "", metadata: dict[str, object] | None = None
) -> str:
    """Format a concise one-line summary of an MCP/tool invocation for the thinking rail."""
    meta = metadata or {}
    name = str(meta.get("tool") or tool or "tool").strip() or "tool"
    target = ""

    sdk = meta.get("chatgpt_sdk")
    if isinstance(sdk, dict):
        args = sdk.get("arguments")
        if isinstance(args, dict):
            parts = [
                f"{k}={args[k]}"
                for k in ("repo", "owner", "path", "query", "q", "url")
                if args.get(k)
            ]
            if parts:
                target = " ".join(parts)
        if not target:
            for k in ("action", "query", "url", "path", "repo"):
                if sdk.get(k):
                    target = str(sdk[k])
                    break

    if not target:
        citations = meta.get("citations")
        if isinstance(citations, list) and citations:
            first = citations[0]
            if isinstance(first, dict):
                target = str(first.get("url") or first.get("title") or "")

    if not target and text:
        url_match = _TOOL_URL_RE.search(text)
        if url_match:
            target = url_match.group(0).rstrip(".,;:\"')")
        else:
            for raw in text.splitlines():
                line = raw.strip()
                if not line or _TOOL_BOILERPLATE_RE.match(line) or line in {"{", "}", "[", "]"}:
                    continue
                target = line
                break

    if target:
        if len(target) > 76:
            target = f"{target[:73]}…"
        return f"⚙ {name}: {target}"
    return f"⚙ {name}"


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

    def _emit_thinking_block(
        t_text: str,
        *,
        streaming_active: bool = False,
        dur_sec: float | None = None,
        show_sel: bool = False,
    ) -> None:
        dur = f" ({dur_sec:.1f}s)" if dur_sec is not None else ""
        hdr = Text()
        if show_sel:
            hdr.append("▸ ", style=rich_style(theme.accent_bright, bold=True))
        if streaming_active:
            hdr.append(f"  {spinner} ", style=rich_style(theme.accent))
            hdr.append(f"{thinking_label}{dur}", style=rich_style(theme.text_dim, italic=True))
        else:
            hint = collapse_hint if show_thinking else expand_hint
            hdr.append(f"  · {thinking_label}{dur}  ", style=rich_style(theme.text_dim))
            hdr.append(hint, style=rich_style(theme.text_muted))
        out.append(hdr)
        if show_thinking or streaming_active:
            t_inner = max(12, width - 6)
            for t_line in _wrap_plain(t_text, t_inner):
                rail = Text()
                rail.append("  ┊ ", style=rich_style(theme.accent_dim))
                rail.append(t_line, style=rich_style(theme.text_muted, italic=True))
                out.append(rail)

    if msg is not None:
        resolved_provider = _infer_provider(msg.model, provider)
        model = msg.model or ""
        elapsed = msg.metrics.duration_seconds if msg.metrics else None
        thinking_sec = msg.metrics.thinking_seconds if msg.metrics else None
        tok_s = msg.metrics.tokens_per_second if msg.metrics else None
        spark = msg.metrics.spark if msg.metrics else ()
        sources = msg.sources
        artifacts = msg.artifacts

        # Preserve exact interleaved sequence (e.g. text -> thinking -> tool -> text)
        segments: list[tuple[str, str]] = []
        has_text_part = any(p.kind == "text" and p.text for p in msg.parts)
        if msg.parts and has_text_part:
            for part in msg.parts:
                if part.kind == "tool":
                    summary = format_tool_trace_line(
                        str((part.metadata or {}).get("tool") or "tool"),
                        part.text,
                        part.metadata,
                    )
                    if summary:
                        if segments and segments[-1][0] == "thinking":
                            segments[-1] = ("thinking", f"{segments[-1][1]}\n{summary}")
                        else:
                            segments.append(("thinking", summary))
                    continue
                if not part.text:
                    continue
                kind = "thinking" if part.kind == "thinking" else "text"
                if segments and segments[-1][0] == kind:
                    segments[-1] = (kind, f"{segments[-1][1]}\n{part.text}")
                else:
                    segments.append((kind, part.text))
        else:
            t_parts: list[str] = []
            for p in msg.parts:
                if p.kind == "thinking" and p.text:
                    t_parts.append(p.text)
                elif p.kind == "tool":
                    summary = format_tool_trace_line(
                        str((p.metadata or {}).get("tool") or "tool"),
                        p.text,
                        p.metadata,
                    )
                    if summary:
                        t_parts.append(summary)
            t_joined = "\n".join(t_parts)
            if t_joined:
                segments.append(("thinking", t_joined))
            if msg.text:
                segments.append(("text", msg.text))

        if segments:
            first_th = True
            for idx, (kind, seg_txt) in enumerate(segments):
                if idx > 0:
                    out.append(Text(""))
                if kind == "thinking":
                    _emit_thinking_block(
                        seg_txt,
                        streaming_active=(is_streaming and idx == len(segments) - 1),
                        dur_sec=thinking_sec if first_th else None,
                        show_sel=(selected and idx == 0),
                    )
                    first_th = False
                else:
                    body_lines = render_markdown_rich(
                        seg_txt,
                        width,
                        theme,
                        use_cache=not (is_streaming and idx == len(segments) - 1),
                    )
                    if is_streaming and idx == len(segments) - 1 and body_lines:
                        last = body_lines[-1]
                        if last.cell_len + 2 <= width:
                            last.append(" ▍", style=rich_style(theme.accent))
                        else:
                            body_lines.append(Text("▍", style=rich_style(theme.accent)))
                    out.extend(body_lines)
        elif is_streaming:
            st = Text()
            st.append(f"  {spinner} ", style=rich_style(theme.accent))
            st.append(f"{thinking_label}…", style=rich_style(theme.text_dim, italic=True))
            out.append(st)
    else:
        resolved_provider = provider
        model = ""
        elapsed = None
        thinking_sec = None
        tok_s = None
        spark = ()
        sources = ()
        artifacts = ()
        if live_thinking:
            _emit_thinking_block(
                live_thinking,
                streaming_active=(is_streaming and not live_text),
                show_sel=selected,
            )
            if live_text:
                out.append(Text(""))
        if live_text:
            body_lines = render_markdown_rich(live_text, width, theme, use_cache=not is_streaming)
            if is_streaming and body_lines:
                last = body_lines[-1]
                if last.cell_len + 2 <= width:
                    last.append(" ▍", style=rich_style(theme.accent))
                else:
                    body_lines.append(Text("▍", style=rich_style(theme.accent)))
            out.extend(body_lines)
        elif is_streaming and not live_thinking:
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


def render_turn_prompt_lines(
    turn_index: int,
    user_msg: MessageRecord | None,
    width: int,
    theme: Theme,
    *,
    selected: bool,
    collapse_prompts: bool,
    followed_by_reply: bool,
) -> list[Text]:
    """Render the fixed opening of a turn, including the prompt separator."""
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
        if followed_by_reply:
            items.append(Text(""))
    return items


def render_turn_pair_lines(
    turn_index: int,
    user_msg: MessageRecord | None,
    assistant_msgs: list[MessageRecord],
    width: int,
    theme: Theme,
    *,
    include_prompt: bool = True,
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
    items = (
        render_turn_prompt_lines(
            turn_index,
            user_msg,
            width,
            theme,
            selected=selected,
            collapse_prompts=collapse_prompts,
            followed_by_reply=bool(assistant_msgs) or is_streaming,
        )
        if include_prompt
        else []
    )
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
