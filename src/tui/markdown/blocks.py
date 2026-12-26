"""Turn block formatting: user/assistant turns, thinking rails, footers, and ephemeral cards."""

from __future__ import annotations

import re

from rich.cells import cell_len
from rich.text import Text
from siopechat_backend import FilePreview, MessageRecord

from ..theme import PROVIDERS, Theme, rich_style, sparkline
from .inline import (
    _FENCE_RE,
    _pad_rich_line,
    _render_code_block_rich,
    _truncate_to_cells,
    _wrap_plain,
    _wrap_user_text_with_inline_code,
    render_markdown_rich,
    render_markdown_streaming_rich,
)

_TOOL_URL_RE = re.compile(r"https?://[^\s\"'<>\\]+")
_TOOL_BOILERPLATE_RE = re.compile(r"^(?:Page:|Citation Marker:|\[L\d+\]\s*\{?\s*$)")


def render_user_turn_lines(
    msg: MessageRecord,
    width: int,
    theme: Theme,
    *,
    collapse_long: bool = False,
    selected: bool = False,
    expand_hint: str = "",
    collapse_hint: str = "",
) -> list[Text]:
    """Render full-width bg_user prompt strip with bright left bar, padding, and code blocks."""
    bg_u = theme.bg_user
    inner_w = max(8, width - 4)
    bar_color = theme.accent_bright
    bar_style = rich_style(bar_color, bg_u, bold=selected)
    sigil_style = rich_style(theme.accent_bright, bg_u, bold=True)
    cont_style = rich_style(theme.text, bg_u, bold=True)

    raw_lines = msg.text.splitlines() or [msg.text]
    first = raw_lines[0]
    first_limit = max(12, inner_w - 3)
    is_long = cell_len(first) > first_limit or len(raw_lines) > 1

    if collapse_long:
        display_text = (
            _truncate_to_cells(first, max(8, inner_w - 3)).rstrip() + "…"
            if is_long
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

    if is_long:
        prompt_hint = expand_hint if collapse_long else collapse_hint
        if prompt_hint:
            pad = max(0, width - cell_len(prompt_hint))
            hint_line = Text(" " * pad)
            hint_line.append(prompt_hint, style=rich_style(theme.text_dim, italic=True))
            rows.append(hint_line)

    return rows


def format_tool_trace_line(
    tool: str | dict[str, object], text: str = "", metadata: dict[str, object] | None = None
) -> str:
    """Format a concise one-line summary of an MCP/tool invocation for the thinking rail."""
    if isinstance(tool, dict) and metadata is None:
        metadata = tool
        tool = str(tool.get("tool") or "tool")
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

        segments: list[tuple[str, list[str]]] = []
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
                            segments[-1][1].append(summary)
                        else:
                            segments.append(("thinking", [summary]))
                    continue
                if not part.text:
                    continue
                kind = "thinking" if part.kind == "thinking" else "text"
                if segments and segments[-1][0] == kind:
                    segments[-1][1].append(part.text)
                else:
                    segments.append((kind, [part.text]))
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
            if t_parts:
                segments.append(("thinking", t_parts))
            if msg.text:
                segments.append(("text", [msg.text]))

        if segments:
            first_th = True
            last_seg_idx = len(segments) - 1
            for idx, (kind, seg_parts) in enumerate(segments):
                seg_txt = seg_parts[0] if len(seg_parts) == 1 else "\n".join(seg_parts)
                if idx > 0:
                    out.append(Text(""))
                if kind == "thinking":
                    _emit_thinking_block(
                        seg_txt,
                        streaming_active=(is_streaming and idx == last_seg_idx),
                        dur_sec=thinking_sec if first_th else None,
                        show_sel=(selected and idx == 0),
                    )
                    first_th = False
                else:
                    is_live_tail = is_streaming and idx == last_seg_idx
                    if is_live_tail:
                        body_lines, _ = render_markdown_streaming_rich(seg_txt, width, theme)
                    else:
                        body_lines = render_markdown_rich(
                            seg_txt, width, theme, use_cache=True, copy=False
                        )
                    if is_live_tail and body_lines:
                        last = body_lines[-1].copy()
                        if last.cell_len + 2 <= width:
                            last.append(" ▍", style=rich_style(theme.accent))
                            body_lines[-1] = last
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
            if is_streaming:
                body_lines, _ = render_markdown_streaming_rich(live_text, width, theme)
            else:
                body_lines = render_markdown_rich(
                    live_text, width, theme, use_cache=True, copy=False
                )
            if is_streaming and body_lines:
                last = body_lines[-1].copy()
                if last.cell_len + 2 <= width:
                    last.append(" ▍", style=rich_style(theme.accent))
                    body_lines[-1] = last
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
    prompt_expand_hint: str = "",
    prompt_collapse_hint: str = "",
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
                expand_hint=prompt_expand_hint,
                collapse_hint=prompt_collapse_hint,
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
    expand_hint: str = "ctrl+x r to expand",
    collapse_hint: str = "ctrl+x r to collapse",
    prompt_expand_hint: str = "",
    prompt_collapse_hint: str = "",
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
            prompt_expand_hint=prompt_expand_hint,
            prompt_collapse_hint=prompt_collapse_hint,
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
            out.extend(render_markdown_rich(body, w, theme, copy=False))
        else:
            out.extend(_render_code_block_rich(body.splitlines(), language, w, theme))
    elif kind in {"help", "schedule"}:
        out.extend(render_markdown_rich(body, w, theme, copy=False))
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
