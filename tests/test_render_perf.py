"""Regression and performance budget tests for UI rendering, markdown, mascot, theme, and widgets."""

from __future__ import annotations

import contextlib
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from rich.cells import cell_len
from rich.console import Console
from rich.text import Text
from siopechat_backend import (
    ArtifactRecord,
    MessageMetrics,
    MessageRecord,
    PartRecord,
    ResearchRecord,
    SourceRecord,
)

from tui.datetime_fmt import format_timestamp
from tui.lang import load_language
from tui.markdown import (
    format_tool_trace_line,
    render_ephemeral_card_lines,
    render_markdown_streaming_rich,
    render_user_turn_lines,
)
from tui.markdown.inline import (
    _MD_BLOCK_CACHE,
    _MD_RENDER_CACHE,
    _render_markdown_uncached,
    _theme_md_palette,
)
from tui.mascot import MascotRenderer, _render_mascot_frame, _render_mini_badge
from tui.state import PaneState
from tui.theme import (
    DEFAULT_THEME,
    _build_tcss_cached,
    build_tcss,
    load_theme,
    sparkline,
    theme_label,
)
from tui.widgets.chat_pane import ChatBodyView, ChatPaneView, TurnMinimap
from tui.widgets.chat_renderer import precompute_turns_for_pane
from tui.widgets.composer import ComposerWidget
from tui.widgets.picker import InlinePicker, PickerModel, PickerOption
from tui.widgets.sidebar import RightSidebar
from tui.widgets.status_bar import StatusBarWidget, StreamingBarWidget


def _make_sample_markdown(sections: int = 10) -> str:
    parts: list[str] = ["# Streaming Performance Report\n"]
    for i in range(sections):
        parts.append(
            f"## Section {i + 1}: Architecture & Optimization\n\n"
            f"This paragraph explains **bold concepts**, *italic details*, and `inline_code_{i}` "
            f"with a [reference link](https://example.com/section/{i}) and bullet points:\n\n"
            f"- First item with **strong emphasis** and `token_{i}`\n"
            f"- Second item covering virtualization and frame budgets\n\n"
            f"```python\n"
            f"def compute_metric_{i}(values: list[float]) -> float:\n"
            f"    # Accumulate weighted throughput across frames\n"
            f"    total = sum(v * 1.25 for v in values if v > 0)\n"
            f"    return total / max(1, len(values))\n"
            f"```\n"
        )
    return "\n".join(parts)


def _make_v2_history(num_turns: int = 500) -> list[MessageRecord]:
    msgs: list[MessageRecord] = []
    for t in range(num_turns):
        msgs.append(
            MessageRecord(
                id=f"u_{t}",
                chat_id="chat_500",
                ordinal=t * 2,
                role="user",
                text=f"Turn {t}: explain `feature_{t}` cleanly.",
            )
        )
        msgs.append(
            MessageRecord(
                id=f"a_{t}",
                chat_id="chat_500",
                ordinal=t * 2 + 1,
                role="assistant",
                text=f"### Answer {t}\n\nDetails for `feature_{t}` with **summary**.",
                parts=(
                    PartRecord(id=f"th_{t}", kind="thinking", text=f"Thinking about turn {t}."),
                    PartRecord(
                        id=f"tx_{t}",
                        kind="text",
                        text=f"### Answer {t}\n\nDetails for `feature_{t}` with **summary**.",
                    ),
                ),
                sources=(
                    SourceRecord(id=f"s_{t}", url=f"https://example.com/{t}", title=f"Doc {t}"),
                ),
                artifacts=(
                    (ArtifactRecord(id=f"art_{t}", kind="file", name=f"out_{t}.py"),)
                    if t % 10 == 0
                    else ()
                ),
                research=(
                    ResearchRecord(status="completed", plan_title=f"Plan {t}")
                    if t % 50 == 0
                    else None
                ),
                metrics=MessageMetrics(
                    duration_seconds=1.5,
                    thinking_seconds=0.3,
                    token_count=90,
                    tokens_per_second=60.0,
                    spark=(45.0, 58.0, 62.0, 60.0),
                ),
                model="gpt-5",
            )
        )
    return msgs


class _StandaloneApp:
    def __init__(self) -> None:
        self.console = Console(width=100, force_terminal=True, color_system="truecolor")
        self.size = type("Size", (), {"width": 120, "height": 40})()

    def batch_update(self):
        return contextlib.nullcontext()


class _StandaloneBody(ChatBodyView):
    def __init__(self, app_obj: _StandaloneApp) -> None:
        super().__init__()
        self._standalone_app = app_obj

    @property
    def app(self):  # type: ignore[override]
        return self._standalone_app

    @property
    def text_selection(self):  # type: ignore[override]
        return None


class RenderPerfAndRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.theme, _ = load_theme(DEFAULT_THEME)
        self.lang = load_language("en")
        self.mascot = MascotRenderer()

    def test_streaming_markdown_matches_full_render_across_gfm_constructs(self) -> None:
        palette = _theme_md_palette(self.theme)
        code_theme = "monokai" if sum(self.theme.text) >= 384 else "xcode"
        docs = [
            "# H1\n\nParagraph 1\n\n## H2\n\nParagraph 2 with **bold** and `code`.",
            "Intro\n\n```python\ndef f():\n    return 1\n```\n\nAfter code\n\n```js\nconst x = 2;\n```\n\nTail",
            "Unclosed fence:\n\n```python\ndef g():\n    x = 1\n\n    return x",
            "List:\n\n- a\n- b\n\n- c\n- d\n\nParagraph after list",
            "Ordered:\n\n1. one\n2. two\n\n3. three\n\nParagraph",
            "Nested list:\n\n- outer\n\n  continuation paragraph\n\nAfter",
            "Quote:\n\n> line 1\n\n> line 2\n\nAfter quote",
            "Table:\n\nIntro\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\nAfter table\n\nSecond para",
            "Ref link [foo] here.\n\nMiddle para.\n\n[foo]: https://example.com",
            "Setext\n======\n\nPara\n\nSub\n---\n\nEnd",
            "HR:\n\nPara 1\n\n---\n\nPara 2",
            "Empty fence:\n\n```python\n\n```\n\nNext",
            "CJK 你好世界\n\n第二段 **加粗** 和 `代码`\n\n第三段 🚀",
            "Tilde fence:\n\n~~~\nhello\n\nworld\n~~~\n\nAfter tilde",
        ]
        for doc in docs:
            for cut in (len(doc) // 3, (2 * len(doc)) // 3, len(doc)):
                sub = doc[:cut]
                inc, _ = render_markdown_streaming_rich(sub, 80, self.theme)
                full = _render_markdown_uncached(sub, 80, palette, code_theme)
                inc_cmp = [
                    (t.plain, [(s.start, s.end, str(s.style)) for s in t._spans]) for t in inc
                ]
                full_cmp = [
                    (t.plain, [(s.start, s.end, str(s.style)) for s in t._spans]) for t in full
                ]
                self.assertEqual(inc_cmp, full_cmp, msg=f"Mismatch for prefix {sub!r}")

    def test_streaming_markdown_incremental_budget_and_committed_prefix(self) -> None:
        full_md = _make_sample_markdown(10)
        step = max(1, len(full_md) // 120)
        deltas = [full_md[:i] for i in range(step, len(full_md) + 1, step)]
        _MD_BLOCK_CACHE.clear()
        _MD_RENDER_CACHE.clear()

        t0 = time.perf_counter()
        last_committed = 0
        for chunk in deltas:
            lines, committed = render_markdown_streaming_rich(chunk, 88, self.theme)
            self.assertGreaterEqual(committed, last_committed)
            self.assertLessEqual(committed, len(lines))
            last_committed = committed
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        self.assertGreater(last_committed, 40)
        # Baseline O(n^2) took >1200ms; incremental streaming must comfortably stay < 600ms
        self.assertLess(elapsed_ms, 600.0, msg=f"Streaming markdown took {elapsed_ms:.1f}ms")

    def test_schedule_ephemeral_card_renders_markdown_instead_of_raw_syntax(self) -> None:
        body = (
            "# Scheduled Jobs\n\n"
            "## Morning Digest (`active`)\n"
            "- **ID:** `sch_1`\n"
            "- **Schedule:** `cron` · `0 9 * * *`\n"
        )
        lines = render_ephemeral_card_lines(
            "Schedules", body, 72, self.theme, kind="schedule", hint="Esc to close"
        )
        rendered_plain = "\n".join(ln.plain for ln in lines)
        self.assertIn("Scheduled Jobs", rendered_plain)
        self.assertIn("Morning Digest (active)", rendered_plain)
        self.assertNotIn("## Morning Digest", rendered_plain)
        self.assertNotIn("**ID:**", rendered_plain)

    def test_format_tool_trace_line_handles_v2_and_defensive_dict_arg(self) -> None:
        line_normal = format_tool_trace_line(
            "web_search",
            "",
            {"tool": "web_search", "chatgpt_sdk": {"arguments": {"query": "siopechat v2"}}},
        )
        self.assertEqual(line_normal, "⚙ web_search: query=siopechat v2")
        # Defensive guard when metadata dict is accidentally passed as first positional arg
        line_dict = format_tool_trace_line(
            {"tool": "github", "chatgpt_sdk": {"arguments": {"repo": "siopechat"}}},
            "ignored body",
        )
        self.assertEqual(line_dict, "⚙ github: repo=siopechat")

    def test_cjk_user_prompt_collapse_and_card_stay_within_width(self) -> None:
        cjk_prompt = "你好世界" * 20 + "\n第二行内容测试"
        msg = MessageRecord("u1", "c1", 0, "user", cjk_prompt)
        width = 40
        collapsed = render_user_turn_lines(
            msg, width, self.theme, collapse_long=True, expand_hint="ctrl+r"
        )
        self.assertEqual(len(collapsed), 2)  # 1 collapsed prompt line + 1 hint line
        for ln in collapsed:
            self.assertLessEqual(ln.cell_len, width)

        expanded = render_user_turn_lines(
            msg, width, self.theme, collapse_long=False, collapse_hint="ctrl+r"
        )
        for ln in expanded:
            self.assertLessEqual(ln.cell_len, width)

        card = render_ephemeral_card_lines(
            "Info", "中文测试文本" * 15, width, self.theme, kind="info"
        )
        for ln in card:
            self.assertLessEqual(ln.cell_len, width)

    def test_chat_body_strip_cache_style_invalidation_and_streaming_prefix_preservation(
        self,
    ) -> None:
        app_obj = _StandaloneApp()
        body = _StandaloneBody(app_obj)
        body.refresh = lambda *a, **kw: None  # type: ignore[method-assign]

        lines_v1 = [Text(f"line {i}") for i in range(60)]
        body.set_lines(lines_v1, width=60)
        for y in range(60):
            body.render_line(y)
        self.assertEqual(len(body._strip_cache), 60)

        # Updating only last 5 lines with keep_prefix=10 should advance keep_prefix to 55
        lines_v2 = [*lines_v1[:55], *(Text(f"updated {i}") for i in range(55, 62))]
        body.set_lines(lines_v2, width=60, keep_prefix=10)
        self.assertEqual(len(body._strip_cache), 55)
        self.assertIn((54, 60), body._strip_cache)
        self.assertNotIn((55, 60), body._strip_cache)

        # Style update must clear strip cache and cached base style
        body.notify_style_update()
        self.assertEqual(len(body._strip_cache), 0)
        self.assertIsNone(body._base_style)

        # Warm render_line performance budget: 40 visible rows x 500 frames
        for y in range(40):
            body.render_line(y)
        t0 = time.perf_counter()
        for _ in range(500):
            for y in range(40):
                body.render_line(y)
        warm_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(warm_ms, 80.0, msg=f"Warm ChatBodyView.render_line took {warm_ms:.1f}ms")

    def test_turn_minimap_defensive_offsets_cache_invalidation_and_perf_budget(self) -> None:
        mm = TurnMinimap()
        mm.refresh = lambda *a, **kw: None  # type: ignore[method-assign]
        offsets = [0, 12, 25, 40]
        mm.configure(offsets, viewport_h=24, active_turn_idx=None, theme=self.theme)
        offsets.append(999)
        self.assertEqual(len(mm._turn_offsets), 4)

        mm.update_active_turn_for_scroll(26.0, selected_turn_index=None)
        self.assertEqual(mm._active_turn_idx, 2)

        # Updating offsets with active_turn_idx=None preserves clamped active turn
        mm.configure([0, 12, 25, 40, 55], viewport_h=24, active_turn_idx=None, theme=self.theme)
        self.assertEqual(mm._active_turn_idx, 2)

        # Style update invalidates precomputed strips
        mm.render_line(10)
        self.assertIsNotNone(mm._strip_base_style)
        mm.notify_style_update()
        self.assertIsNone(mm._strip_base_style)

        # Paint performance budget: 30 rows x 500 frames
        t0 = time.perf_counter()
        for _ in range(500):
            for y in range(30):
                mm.render_line(y)
        paint_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(paint_ms, 50.0, msg=f"TurnMinimap paint took {paint_ms:.1f}ms")

    def test_chat_pane_500_turns_fifo_cache_streaming_empty_turns_and_budget(self) -> None:
        msgs_500 = _make_v2_history(500)
        pane = PaneState(
            pane_id="pane_0",
            created_seq=0,
            account_key="chatgpt:work",
            provider="chatgpt",
            chat_id="chat_500",
            chat_title="Long History",
            model="gpt-5",
            messages=msgs_500,
        )
        view = ChatPaneView("pane_0", theme=self.theme, lang=self.lang, mascot=self.mascot)
        view._target_size = (100, 36)
        view._header.update = lambda *a, **kw: None  # type: ignore[method-assign]
        view._minimap.refresh = lambda *a, **kw: None  # type: ignore[method-assign]
        view._body.refresh = lambda *a, **kw: None  # type: ignore[method-assign]
        view._scroller.scroll_end = lambda *a, **kw: None  # type: ignore[method-assign]
        view._scroller.scroll_to = lambda *a, **kw: None  # type: ignore[method-assign]
        view.call_after_refresh = lambda *a, **kw: None  # type: ignore[method-assign]

        # Test streaming with empty turns (no user message yet) renders live text
        orphan_stream = PaneState(
            pane_id="pane_0",
            created_seq=0,
            account_key="chatgpt:work",
            provider="chatgpt",
            chat_id="orphan_stream",
            streaming=True,
            live_text="Hello **world**",
        )
        view.sync_view(orphan_stream, is_focused=True, multi_pane=False, has_accounts=True)
        orphan_plain = "\n".join(ln.plain for ln in view._body._lines)
        self.assertIn("Hello world", orphan_plain)

        # Pre-warm stale entries first, then 500 current-width turns; FIFO eviction must keep current turns
        turns_500 = pane.turns()
        view.clear_chat_caches(chat_id="chat_500")
        for extra in range(520):
            view._turn_cache[("stale", extra)] = (None, [], [Text("stale")])
        view._turn_cache.update(
            precompute_turns_for_pane(
                turns_500,
                col_width=94,
                left_pad=2,
                theme=self.theme,
                provider="chatgpt",
                collapse_prompts=False,
                show_thinking=False,
                thinking_label="Thinking",
                expand_hint="ctrl+x r to expand",
                collapse_hint="ctrl+x r to collapse",
                prompt_expand_hint="ctrl+r to expand",
                prompt_collapse_hint="ctrl+r to collapse",
            )
        )
        view.sync_view(pane, is_focused=True, multi_pane=False, has_accounts=True)
        # Must NOT wipe the entire cache; stale entries evicted FIFO while all 500 valid entries stay cached
        self.assertEqual(len(view._turn_cache), 1000)
        self.assertNotIn(("stale", 0), view._turn_cache)
        self.assertIn(("stale", 519), view._turn_cache)

        # 500 no-op sync_view calls must stay well under budget
        t0 = time.perf_counter()
        for _ in range(500):
            view.sync_view(pane, is_focused=True, multi_pane=False, has_accounts=True)
        noop_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(noop_ms, 50.0, msg=f"500 noop sync_view calls took {noop_ms:.1f}ms")

        # Streaming 60 deltas atop 500-turn history must stay fast
        full_md = _make_sample_markdown(6)
        step = max(1, len(full_md) // 60)
        deltas = [full_md[:i] for i in range(step, len(full_md) + 1, step)][:60]
        pane.messages.append(
            MessageRecord("u_500", "chat_500", 1000, "user", "Summarize everything.")
        )
        pane.streaming = True
        view.sync_view(pane, is_focused=True, multi_pane=False, has_accounts=True)
        t1 = time.perf_counter()
        for i, chunk in enumerate(deltas):
            pane.live_text = chunk
            view.sync_view(pane, is_focused=True, multi_pane=False, has_accounts=True, frame_idx=i)
        stream_ms = (time.perf_counter() - t1) * 1000.0
        self.assertLess(
            stream_ms, 350.0, msg=f"60 streaming deltas on 500 turns took {stream_ms:.1f}ms"
        )

    def test_composer_highlight_dedup_history_cap_and_multiline_offsets(self) -> None:
        comp = ComposerWidget(
            theme=self.theme,
            capabilities_fn=lambda: ("stream", "temporary"),
            picker_open_fn=lambda: False,
            on_picker_key=lambda _k: False,
            on_copy_key=lambda: None,
            on_tab_fallback=lambda _f: False,
        )
        refresh_count = 0

        def _count_refresh(*_a, **_kw) -> None:
            nonlocal refresh_count
            refresh_count += 1

        comp.refresh = _count_refresh  # type: ignore[method-assign]
        multiline = (
            "Check @chat:`demo` and https://example.com\n```python\ndef f(): return 1\n```\n`ok`"
        )
        comp.accepted_tag_raws.add("@chat:`demo`")
        comp.load_text(multiline)
        # load_text already triggered _build_highlight_map; duplicate rebuilds must be no-ops
        refresh_count = 0
        comp._rebuild_highlights()
        comp._rebuild_highlights()
        self.assertEqual(refresh_count, 0)
        # Changing accepted tags invalidates highlight sig and refreshes once
        comp.accepted_tag_raws.add("@other:`tag`")
        comp._rebuild_highlights()
        comp._rebuild_highlights()
        self.assertEqual(refresh_count, 1)

        # Verify highlights on row 0 (tag + link), row 1-3 (code fence + syntax), row 4 (inline code)
        self.assertTrue(any(name == "tag" for _, _, name in comp._highlights[0]))
        self.assertTrue(any(name == "link" for _, _, name in comp._highlights[0]))
        self.assertTrue(any(name == "code_kw" for _, _, name in comp._highlights[2]))
        self.assertTrue(any(name == "code" for _, _, name in comp._highlights[4]))

        # Cursor flat offset round-trip on multiline document
        for offset in (
            0,
            10,
            len("Check @chat:`demo` and https://example.com") + 1,
            len(multiline),
        ):
            comp.set_cursor_from_offset(offset)
            self.assertEqual(comp.cursor_offset_index(), offset)

        # History is bounded at 500 entries
        for i in range(600):
            comp.record_history(f"prompt {i}")
        self.assertEqual(len(comp._history), 500)
        self.assertEqual(comp._history[0], "prompt 100")
        self.assertEqual(comp._history[-1], "prompt 599")

    def test_inline_picker_noop_hide_and_redundant_render_guards(self) -> None:
        picker = InlinePicker(theme=self.theme)
        update_calls = 0

        def _spy_update(*_a, **_kw) -> None:
            nonlocal update_calls
            update_calls += 1

        picker.update = _spy_update  # type: ignore[method-assign]
        # Closing while already closed must not call update()
        picker.show_model(None)
        picker.show_model(None)
        self.assertEqual(update_calls, 0)

        single = PickerModel(
            mode="ac_cmd",
            title="Commands",
            items=[PickerOption(id="help", label="/help", detail="Show help")],
        )
        picker.show_model(single)
        self.assertEqual(update_calls, 1)
        # Moving on a 1-item list keeps selected=0 and skips redraw
        picker.move(1)
        self.assertEqual(update_calls, 1)
        # Same width skips redraw
        picker.set_width(80)
        self.assertEqual(update_calls, 1)
        # Closing once updates once, second close is a no-op
        picker.show_model(None)
        picker.show_model(None)
        self.assertEqual(update_calls, 2)

    def test_sidebar_detects_same_length_message_changes_and_truncates_cjk(self) -> None:
        sb = RightSidebar(theme=self.theme, lang=self.lang)
        updates: list[str] = []
        sb._content.update = lambda txt: updates.append(txt.plain)  # type: ignore[method-assign]

        msg1 = MessageRecord(
            id="m1",
            chat_id="c1",
            ordinal=0,
            role="assistant",
            text="Done",
            model="gpt-5",
            sources=(SourceRecord(id="s1", url="https://example.com", title="中文长标题测试" * 8),),
            artifacts=(ArtifactRecord(id="a1", kind="file", name="数据报告文件名称" * 6),),
        )
        pane = PaneState(
            pane_id="p0",
            created_seq=0,
            account_key="chatgpt:work",
            provider="chatgpt",
            chat_id="c1",
            messages=[msg1],
            selected_turn_index=0,
        )
        sb.sync_state(pane)
        self.assertEqual(len(updates), 1)
        for line in updates[-1].splitlines():
            self.assertLessEqual(cell_len(line), 38)

        # Replacing msg1 with same id/lengths but different model & actions must trigger refresh
        pane.messages = [replace(msg1, model="gpt-5.2", actions=("retry", "branch"))]
        sb.sync_state(pane)
        self.assertEqual(len(updates), 2)
        self.assertIn("gpt-5.2", updates[-1])
        self.assertIn("retry, branch", updates[-1])

    def test_theme_hot_reload_partial_base_invalidation_tcss_cache_and_sparkline(self) -> None:
        # Sparkline handles non-finite inputs cleanly (10/40 * 7 = 1.75 -> index 2 = '▃')
        self.assertEqual(sparkline([float("nan"), float("inf"), float("-inf")]), "")
        self.assertEqual(sparkline([10.0, float("nan"), 40.0, float("inf")]), "▃▁█▁")

        # build_tcss caches result
        _build_tcss_cached.cache_clear()
        css1 = build_tcss(self.theme)
        css2 = build_tcss(self.theme)
        self.assertIs(css1, css2)
        self.assertGreaterEqual(_build_tcss_cached.cache_info().hits, 1)

        # Theme label hot-reloads on edit and partial themes re-inherit updated base
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            custom = tdir / "custom_hot.json"
            custom.write_text(
                '{"label": "Version One", "colors": {"accent": "#112233"}}', encoding="utf-8"
            )
            self.assertEqual(theme_label("custom_hot", extra_dirs=(tdir,)), "Version One")

            custom.write_text(
                '{"label": "Version Two", "colors": {"accent": "#112233"}}', encoding="utf-8"
            )
            st = custom.stat()
            os.utime(custom, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
            self.assertEqual(theme_label("custom_hot", extra_dirs=(tdir,)), "Version Two")

            base_override = tdir / f"{DEFAULT_THEME}.json"
            base_override.write_text('{"colors": {"text": "#abcdef"}}', encoding="utf-8")
            t_a, err_a = load_theme("custom_hot", extra_dirs=(tdir,))
            self.assertIsNone(err_a)
            self.assertEqual(t_a.text, (0xAB, 0xCD, 0xEF))

            base_override.write_text('{"colors": {"text": "#123456"}}', encoding="utf-8")
            st_b = base_override.stat()
            os.utime(base_override, ns=(st_b.st_atime_ns, st_b.st_mtime_ns + 1_000_000_000))
            t_b, err_b = load_theme("custom_hot", extra_dirs=(tdir,))
            self.assertIsNone(err_b)
            self.assertEqual(t_b.text, (0x12, 0x34, 0x56))

    def test_datetime_fmt_handles_non_finite_and_overflow(self) -> None:
        for bad in (None, 0, -10.0, float("nan"), float("inf"), float("-inf"), 1e20):
            self.assertEqual(format_timestamp(bad, "iso"), "—")
            self.assertEqual(format_timestamp(bad, "24h"), "—")

    def test_mascot_caches_mini_badge_safely_and_holds_hero_and_compact(self) -> None:
        _render_mini_badge.cache_clear()
        b1 = self.mascot.mini_badge(0, self.theme.mascot)
        b1.append("MUTATED")
        b2 = self.mascot.mini_badge(0, self.theme.mascot)
        self.assertNotIn("MUTATED", b2.plain)
        self.assertGreaterEqual(_render_mini_badge.cache_info().hits, 1)

        # Hero + compact frames across 2 themes fit without thrashing (204 <= 256)
        _render_mascot_frame.cache_clear()
        cyber, _ = load_theme("cyber")
        for th in (self.theme, cyber):
            for sz in ("hero", "compact"):
                for f in range(self.mascot.frame_count):
                    self.mascot.render_rich(f, th.mascot, size=sz)
        info_before = _render_mascot_frame.cache_info()
        self.mascot.render_rich(0, self.theme.mascot, size="hero")
        self.assertEqual(_render_mascot_frame.cache_info().hits, info_before.hits + 1)

    def test_status_bar_expired_toast_and_streaming_bar_spark_length_update(self) -> None:
        sbar = StatusBarWidget(theme=self.theme, lang=self.lang)
        sbar.update = lambda *_a, **_kw: None  # type: ignore[method-assign]
        pane = PaneState(
            pane_id="p0", created_seq=0, account_key="chatgpt:work", provider="chatgpt"
        )
        sbar.set_toast("hello", ttl=1.0)
        with patch("tui.widgets.status_bar.time.monotonic", return_value=sbar._toast_until + 1.0):
            sbar.sync_status(pane, pane_count=1, focused_idx=0, width=80)
        self.assertEqual(sbar._toast, "")

        # Streaming bar must update when live_spark grows even if tail 8 values repeat
        stbar = StreamingBarWidget(theme=self.theme, lang=self.lang, mascot=self.mascot)
        rendered: list[str] = []
        stbar.update = lambda txt: rendered.append(txt.plain)  # type: ignore[method-assign]
        pane.streaming = True
        pane.live_text = "streaming"
        pane.live_tok_s = 50.0
        pane.live_spark = [10.0] * 12 + [80.0] * 8
        stbar.sync_stream(pane, frame_idx=0, spinner="⠋", width=80)
        self.assertEqual(len(rendered), 1)
        pane.live_spark.extend([80.0] * 12)
        stbar.sync_stream(pane, frame_idx=0, spinner="⠋", width=80)
        self.assertEqual(len(rendered), 2)
        self.assertNotEqual(rendered[0], rendered[1])


if __name__ == "__main__":
    unittest.main()
