"""Tests for antigravityreset.app integration (client, cache, notifications, and UI)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import URLError

import cairo

import antigravity_resets
import usage_limit_view as view
import usage_limit_widget as widget
from usage_sources import UsageLimit


SAMPLE_API_PAYLOAD = {
    "events": [
        {
            "id": "2127648858826223888",
            "announced_at": "2026-12-01T06:19:52.000Z",
            "source_url": "https://x.com/_mohansolo/status/2127648858826223888",
            "text": "Resetting Gemini quota on AGY for all users\n\nKeep swarming with Neon",
            "display_text": "Resetting Gemini quota on AGY for all users\n\nKeep swarming with Neon",
            "product": "Antigravity",
            "author": "_mohansolo",
            "models": ["Gemini"],
            "verified": True,
            "reset_type": "regular",
        }
    ],
    "stats": {
        "total": 8,
        "last_reset_at": "2026-12-01T06:19:52.000Z",
        "avg_interval_days": 6.5,
        "longest_wait_days": 21.1,
    },
    "updated_at": "2026-12-02T17:44:36.087Z",
}


class AntigravityResetsConfigTests(unittest.TestCase):
    def test_enabled_by_default_and_disabled_only_when_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            self.assertTrue(antigravity_resets.is_antigravity_resets_enabled((cfg,)))

            cfg.write_text(json.dumps({"antigravity_resets": False}), encoding="utf-8")
            self.assertFalse(antigravity_resets.is_antigravity_resets_enabled((cfg,)))

            cfg.write_text(json.dumps({"antigravity_resets": True}), encoding="utf-8")
            self.assertTrue(antigravity_resets.is_antigravity_resets_enabled((cfg,)))


class AntigravityResetsParsingTests(unittest.TestCase):
    def test_parses_stats_and_latest_event(self):
        info = antigravity_resets.parse_antigravity_resets(SAMPLE_API_PAYLOAD)
        self.assertIsInstance(info.last_reset_at, int)
        self.assertEqual(info.avg_interval_days, 6.5)
        self.assertEqual(info.latest_id, "2127648858826223888")
        self.assertEqual(info.latest_summary, "Resetting Gemini quota on AGY for all users")
        self.assertEqual(info.latest_url, "https://x.com/_mohansolo/status/2127648858826223888")
        self.assertEqual(info.latest_models, ("Gemini",))

    def test_rejects_unsafe_urls_and_falls_back_to_event_timestamp(self):
        payload = {
            "events": [
                {
                    "id": "42",
                    "announced_at": "2026-12-01T06:19:52.000Z",
                    "source_url": "javascript:alert(1)",
                    "text": "Resetting all models",
                    "models": ["Gemini", " ", 123],
                }
            ],
            "stats": {},
        }
        info = antigravity_resets.parse_antigravity_resets(payload)
        self.assertIsInstance(info.last_reset_at, int)
        self.assertIsNone(info.avg_interval_days)
        self.assertIsNone(info.latest_url)
        self.assertEqual(info.latest_id, "42")
        self.assertEqual(info.latest_models, ("Gemini",))


class AntigravityResetsClientAndCacheTests(unittest.TestCase):
    def test_fetch_handles_success_and_network_error(self):
        class OkResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps(SAMPLE_API_PAYLOAD).encode("utf-8")

        self.assertEqual(
            antigravity_resets.fetch_antigravity_resets(opener=lambda _req, timeout: OkResponse()),
            SAMPLE_API_PAYLOAD,
        )
        self.assertIsNone(
            antigravity_resets.fetch_antigravity_resets(
                opener=lambda _req, timeout: (_ for _ in ()).throw(URLError("offline"))
            )
        )

    def test_read_caches_within_ttl_and_falls_back_when_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "ag-cache.json"
            calls = 0

            def fetcher():
                nonlocal calls
                calls += 1
                return SAMPLE_API_PAYLOAD

            with patch.object(antigravity_resets, "is_antigravity_resets_enabled", return_value=True):
                first = antigravity_resets.read_antigravity_resets(now=1000.0, cache_file=cache_file, fetcher=fetcher)
                self.assertIsNotNone(first)
                self.assertEqual(first.avg_interval_days, 6.5)
                self.assertEqual(first.latest_models, ("Gemini",))
                self.assertEqual(calls, 1)

                second = antigravity_resets.read_antigravity_resets(now=1100.0, cache_file=cache_file, fetcher=fetcher)
                self.assertEqual(second, first)
                self.assertEqual(calls, 1)

                stale = antigravity_resets.read_antigravity_resets(
                    now=1000.0 + antigravity_resets.CACHE_TTL_SECONDS + 10,
                    cache_file=cache_file,
                    fetcher=lambda: None,
                )
                self.assertEqual(stale, first)

    def test_read_skips_when_disabled(self):
        fetcher = Mock()
        with patch.object(antigravity_resets, "is_antigravity_resets_enabled", return_value=False):
            self.assertIsNone(antigravity_resets.read_antigravity_resets(fetcher=fetcher))
        fetcher.assert_not_called()


class AntigravityResetsNotificationTests(unittest.TestCase):
    def test_notifies_once_per_event_id(self):
        info = antigravity_resets.parse_antigravity_resets(SAMPLE_API_PAYLOAD)
        notifier = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "ag-alert.json"
            self.assertTrue(antigravity_resets.notify_antigravity_reset(info, state_file=state_file, notifier=notifier))
            notifier.assert_called_once()

            self.assertFalse(antigravity_resets.notify_antigravity_reset(info, state_file=state_file, notifier=notifier))
            notifier.assert_called_once()

            newer = antigravity_resets.AntigravityResetInfo(**{**info.__dict__, "latest_id": "999"})
            self.assertTrue(antigravity_resets.notify_antigravity_reset(newer, state_file=state_file, notifier=notifier))
            self.assertEqual(notifier.call_count, 2)


class AntigravityResetsFormattingAndUiTests(unittest.TestCase):
    def test_formats_panel_lines_tooltip_and_widget_badge(self):
        info = antigravity_resets.parse_antigravity_resets(SAMPLE_API_PAYLOAD)
        assert info.last_reset_at is not None

        recent_now = info.last_reset_at + 6 * 3600
        self.assertEqual(antigravity_resets.format_widget_badge(info, now=recent_now), ("Reset global hoje", "signal"))

        later_now = info.last_reset_at + 36 * 3600
        self.assertEqual(antigravity_resets.format_widget_badge(info, now=later_now), ("Reset há 1.5d · ~6.5d", "info"))

        lines = antigravity_resets.format_panel_lines(info, now=later_now)
        self.assertTrue(any("1.5d" in line and "6.5d" in line for line in lines))
        self.assertTrue(any("Resetting Gemini quota" in line for line in lines))
        self.assertEqual(antigravity_resets.format_widget_tooltip(info, now=later_now), "\n".join(lines))
        self.assertEqual(antigravity_resets.format_panel_lines(None), [])
        self.assertIsNone(antigravity_resets.format_widget_badge(None))

    def test_draw_widget_renders_antigravity_notice(self):
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 240, 328)
        limits = [UsageLimit("Antigravity", "Gemini Models", "5h", 20)]
        with patch.object(view, "_draw_text") as draw_text:
            view.draw_widget(
                cairo.Context(surface),
                limits,
                0,
                active_provider="Antigravity",
                available_providers={"Antigravity"},
                codex_notice=("Reset há 1.5d · ~6.5d", "info"),
            )
            texts = [call.args[1] for call in draw_text.call_args_list]
        self.assertIn("Reset há 1.5d · ~6.5d", texts)

    def test_finish_refresh_updates_antigravity_resets_and_menu_visibility(self):
        info = antigravity_resets.parse_antigravity_resets(SAMPLE_API_PAYLOAD)
        window = SimpleNamespace(
            _all_limits=[],
            _active_provider="Antigravity",
            _selected_limit=0,
            _collapsed=False,
            _codex_resets=None,
            _antigravity_resets=None,
            _reset_announcement_item=Mock(),
            area=Mock(),
            _provider_menu_item=Mock(),
            _apply_collapsed_geometry=Mock(),
            get_position=Mock(return_value=(0, 800)),
            get_size=Mock(return_value=(240, 328)),
            _expand_from_provider=Mock(),
            _refresh_generation=1,
            _render_limits=Mock(),
        )
        widget.UsageLimitWidget._finish_refresh(
            window, 1, [UsageLimit("Antigravity", "Gemini Models", "5h", 10)], False, None, info
        )
        self.assertEqual(window._antigravity_resets, info)
        window._reset_announcement_item.set_visible.assert_called_once_with(True)


if __name__ == "__main__":
    unittest.main()
