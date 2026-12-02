"""Tests for codex-resets-mcp integration (client, cache, notifications, and UI)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import URLError

import cairo

import codex_resets
import usage_limit_view as view
import usage_limit_widget as widget
from usage_sources import UsageLimit


SAMPLE_FORECAST = {
    "mode": "announced",
    "probabilities": {"rounded_24h": 13, "rounded_48h": 24},
    "last_reset_at": "2026-12-02T04:46:02.000Z",
    "official_signal": {
        "summary": "Tomorrow, we reset again by EOD.",
        "url": "https://x.com/thsottiaux/status/2127987172976529572",
        "alert_event_id": "signal:2127987172976529572:likely",
        "window": {"label": "end of Wednesday"},
    },
}

SAMPLE_STATUS_OK = {
    "codex": "operational",
    "degraded": False,
    "description": "All Systems Operational",
}

SAMPLE_STATUS_DEGRADED = {
    "codex": "degraded_performance",
    "degraded": True,
    "description": "Elevated error rates on Codex",
}

SAMPLE_PUBLIC_API = {
    "data": {
        "latest_reset": {
            "id": "2127987172976529572",
            "reset_type": "regular",
            "announced_at": "2026-12-02T04:44:12.000Z",
            "text": "Tomorrow, we reset again by EOD.",
            "source": {"type": "x_post", "author": "thsottiaux", "url": "https://x.com/thsottiaux/status/2127987172976529572"},
        },
        "scheduled_reset": {
            "id": "2127987172976529572",
            "status": "scheduled",
            "reset_type": "regular",
            "announced_at": "2026-12-02T04:44:12.000Z",
            "scheduled_for": "2026-12-03T08:00:00.000Z",
            "text": "Tomorrow, we reset again by EOD.",
            "source": {"type": "x_post", "author": "thsottiaux", "url": "https://x.com/thsottiaux/status/2127987172976529572"},
        },
        "active_watch": None,
        "stats": {
            "total": 75,
            "last_reset_at": "2026-12-02T04:44:12.000Z",
            "days_since_last": 0.3,
            "avg_interval_days": 6,
        },
    }
}


class CodexResetsConfigTests(unittest.TestCase):
    def test_enabled_by_default_when_config_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "config.json"
            self.assertTrue(codex_resets.is_codex_resets_enabled((missing,)))

    def test_disabled_only_when_explicitly_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            cfg.write_text(json.dumps({"codex_resets_mcp": False}), encoding="utf-8")
            self.assertFalse(codex_resets.is_codex_resets_enabled((cfg,)))

            cfg.write_text(json.dumps({"codex_resets_mcp": True}), encoding="utf-8")
            self.assertTrue(codex_resets.is_codex_resets_enabled((cfg,)))

            cfg.write_text("{broken json", encoding="utf-8")
            self.assertTrue(codex_resets.is_codex_resets_enabled((cfg,)))


class CodexResetsParsingTests(unittest.TestCase):
    def test_parses_forecast_with_official_signal(self):
        parsed = codex_resets.parse_reset_forecast(SAMPLE_FORECAST)
        self.assertEqual(parsed["prob_24h"], 13)
        self.assertEqual(parsed["prob_48h"], 24)
        self.assertEqual(parsed["mode"], "announced")
        self.assertIsInstance(parsed["last_reset_at"], int)
        self.assertEqual(parsed["signal_summary"], "Tomorrow, we reset again by EOD.")
        self.assertEqual(parsed["signal_url"], "https://x.com/thsottiaux/status/2127987172976529572")
        self.assertEqual(parsed["signal_event_id"], "signal:2127987172976529572:likely")
        self.assertEqual(parsed["signal_window"], "end of Wednesday")

    def test_rejects_unsafe_signal_url_schemes(self):
        payload = {
            "probabilities": {"rounded_24h": 5, "rounded_48h": 10},
            "official_signal": {
                "summary": "Reset soon",
                "url": "javascript:alert(1)",
                "tweet_id": "123",
            },
        }
        parsed = codex_resets.parse_reset_forecast(payload)
        self.assertIsNone(parsed["signal_url"])
        self.assertEqual(parsed["signal_event_id"], "123")

    def test_parses_service_status(self):
        ok = codex_resets.parse_codex_status(SAMPLE_STATUS_OK)
        self.assertFalse(ok["service_degraded"])
        self.assertEqual(ok["service_status"], "operational")

        bad = codex_resets.parse_codex_status(SAMPLE_STATUS_DEGRADED)
        self.assertTrue(bad["service_degraded"])
        self.assertEqual(bad["service_description"], "Elevated error rates on Codex")

    def test_parses_public_status_complement(self):
        parsed = codex_resets.parse_public_status(SAMPLE_PUBLIC_API)
        self.assertIsInstance(parsed["scheduled_for"], int)
        self.assertEqual(parsed["days_since_last"], 0.3)
        self.assertEqual(parsed["avg_interval_days"], 6.0)
        self.assertEqual(parsed["signal_url"], "https://x.com/thsottiaux/status/2127987172976529572")
        self.assertEqual(parsed["signal_event_id"], "2127987172976529572")


class CodexResetsClientAndCacheTests(unittest.TestCase):
    def test_call_mcp_tool_extracts_json_text_content(self):
        envelope = {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "content": [{"type": "text", "text": json.dumps(SAMPLE_STATUS_OK)}],
                "isError": False,
            },
        }

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps(envelope).encode("utf-8")

        captured = {}

        def fake_opener(request, timeout):
            captured["url"] = request.full_url
            captured["body"] = json.loads(request.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeResponse()

        result = codex_resets.call_mcp_tool("get_codex_status", opener=fake_opener)
        self.assertEqual(result, SAMPLE_STATUS_OK)
        self.assertEqual(captured["url"], codex_resets.MCP_URL)
        self.assertEqual(captured["body"]["method"], "tools/call")
        self.assertEqual(captured["body"]["params"]["name"], "get_codex_status")

    def test_call_mcp_tool_returns_none_on_network_or_mcp_error(self):
        def failing_opener(_request, timeout):
            raise URLError("offline")

        self.assertIsNone(codex_resets.call_mcp_tool("get_codex_status", opener=failing_opener))

        class ErrorResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"isError": True, "content": []}}).encode()

        self.assertIsNone(codex_resets.call_mcp_tool("get_codex_status", opener=lambda _r, timeout: ErrorResponse()))

    def test_read_codex_resets_caches_and_falls_back_when_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "cache.json"
            calls = []

            def fetcher(tool_name):
                calls.append(tool_name)
                return SAMPLE_FORECAST if tool_name == "get_reset_forecast" else SAMPLE_STATUS_OK

            with patch.object(codex_resets, "is_codex_resets_enabled", return_value=True):
                first = codex_resets.read_codex_resets(
                    now=1000.0, cache_file=cache_file, fetcher=fetcher, public_fetcher=lambda: SAMPLE_PUBLIC_API
                )
                self.assertIsNotNone(first)
                self.assertEqual(first.prob_24h, 13)
                self.assertEqual(first.prob_48h, 24)
                self.assertEqual(first.avg_interval_days, 6.0)
                self.assertIsInstance(first.scheduled_for, int)
                self.assertEqual(len(calls), 2)

                # Within TTL: uses cache without calling fetcher
                second = codex_resets.read_codex_resets(
                    now=1100.0, cache_file=cache_file, fetcher=fetcher, public_fetcher=lambda: SAMPLE_PUBLIC_API
                )
                self.assertEqual(second, first)
                self.assertEqual(len(calls), 2)

                # Expired TTL + offline fetchers: falls back to stale cache
                stale = codex_resets.read_codex_resets(
                    now=1000.0 + codex_resets.CACHE_TTL_SECONDS + 10,
                    cache_file=cache_file,
                    fetcher=lambda _tool: None,
                    public_fetcher=lambda: None,
                )
                self.assertEqual(stale, first)

    def test_public_api_works_as_fallback_when_mcp_is_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "cache.json"
            with patch.object(codex_resets, "is_codex_resets_enabled", return_value=True):
                info = codex_resets.read_codex_resets(
                    now=1000.0,
                    cache_file=cache_file,
                    fetcher=lambda _tool: None,
                    public_fetcher=lambda: SAMPLE_PUBLIC_API,
                )
            self.assertIsNotNone(info)
            self.assertIsNone(info.prob_24h)
            self.assertIsInstance(info.scheduled_for, int)
            self.assertEqual(info.signal_event_id, "2127987172976529572")
            self.assertEqual(info.avg_interval_days, 6.0)

    def test_fetch_public_status_handles_success_and_error(self):
        class OkResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps(SAMPLE_PUBLIC_API).encode("utf-8")

        self.assertEqual(
            codex_resets.fetch_public_status(opener=lambda _req, timeout: OkResponse()),
            SAMPLE_PUBLIC_API,
        )
        self.assertIsNone(
            codex_resets.fetch_public_status(opener=lambda _req, timeout: (_ for _ in ()).throw(URLError("down")))
        )

    def test_read_codex_resets_skips_when_disabled(self):
        fetcher = Mock()
        with patch.object(codex_resets, "is_codex_resets_enabled", return_value=False):
            self.assertIsNone(codex_resets.read_codex_resets(fetcher=fetcher))
        fetcher.assert_not_called()


class CodexResetsNotificationTests(unittest.TestCase):
    def test_notifies_once_per_alert_event_id(self):
        info = codex_resets.CodexResetInfo(
            prob_24h=13,
            prob_48h=24,
            mode="announced",
            last_reset_at=None,
            signal_summary="Reset tomorrow by EOD.",
            signal_url="https://x.com/thsottiaux/status/1",
            signal_event_id="signal:1:likely",
            signal_window="end of Wednesday",
            service_status="operational",
            service_degraded=False,
            service_description=None,
        )
        notifier = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "alert.json"
            self.assertTrue(codex_resets.notify_codex_reset_signal(info, state_file=state_file, notifier=notifier))
            notifier.assert_called_once()

            # Same event id: must not notify again
            self.assertFalse(codex_resets.notify_codex_reset_signal(info, state_file=state_file, notifier=notifier))
            notifier.assert_called_once()

            # New event id: notifies again
            newer = codex_resets.CodexResetInfo(**{**info.__dict__, "signal_event_id": "signal:2:likely"})
            self.assertTrue(codex_resets.notify_codex_reset_signal(newer, state_file=state_file, notifier=notifier))
            self.assertEqual(notifier.call_count, 2)


class CodexResetsFormattingAndUiTests(unittest.TestCase):
    def test_formats_panel_lines_and_widget_badge_priority(self):
        degraded = codex_resets.CodexResetInfo(
            prob_24h=13,
            prob_48h=24,
            mode="announced",
            last_reset_at=None,
            signal_summary="Reset soon",
            signal_url="https://x.com/thsottiaux/status/1",
            signal_event_id="signal:1",
            signal_window="end of Wednesday",
            service_status="degraded_performance",
            service_degraded=True,
            service_description="Elevated errors",
        )
        lines = codex_resets.format_panel_lines(degraded)
        self.assertTrue(any("24h 13%" in line and "48h 24%" in line for line in lines))
        self.assertTrue(any("degradado" in line.lower() for line in lines))
        self.assertTrue(any("end of Wednesday" in line for line in lines))
        self.assertEqual(codex_resets.format_widget_badge(degraded), ("Serviço degradado", "warning"))

        announced = codex_resets.CodexResetInfo(**{**degraded.__dict__, "service_degraded": False})
        self.assertEqual(codex_resets.format_widget_badge(announced), ("Reset anunciado", "signal"))

        quiet = codex_resets.CodexResetInfo(**{**announced.__dict__, "signal_event_id": None, "signal_window": None})
        self.assertEqual(codex_resets.format_widget_badge(quiet), ("Reset 24h: 13%", "info"))

        scheduled = codex_resets.CodexResetInfo(
            **{
                **announced.__dict__,
                "scheduled_for": 1796284800,
                "days_since_last": 0.3,
                "avg_interval_days": 6.0,
            }
        )
        sched_lines = codex_resets.format_panel_lines(scheduled)
        self.assertTrue(any(line.startswith("Reset agendado:") for line in sched_lines))
        self.assertTrue(any("0.3d" in line and "6d" in line for line in sched_lines))
        badge_text, badge_level = codex_resets.format_widget_badge(scheduled)
        self.assertEqual(badge_level, "signal")
        self.assertTrue(badge_text.startswith("Reset "))

    def test_draw_widget_renders_codex_notice_when_provided(self):
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 240, 328)
        limits = [UsageLimit("Codex", "Codex", "session", 20)]
        with patch.object(view, "_draw_text") as draw_text:
            view.draw_widget(
                cairo.Context(surface),
                limits,
                0,
                active_provider="Codex",
                available_providers={"Codex"},
                codex_notice=("Reset anunciado", "signal"),
            )
            texts = [call.args[1] for call in draw_text.call_args_list]
        self.assertIn("Reset anunciado", texts)

    def test_finish_refresh_updates_codex_resets_and_menu_visibility(self):
        info = codex_resets.CodexResetInfo(
            prob_24h=13,
            prob_48h=24,
            mode="announced",
            last_reset_at=None,
            signal_summary="Reset tomorrow",
            signal_url="https://x.com/thsottiaux/status/1",
            signal_event_id="signal:1",
            signal_window="end of Wednesday",
            service_status="operational",
            service_degraded=False,
            service_description=None,
        )
        window = SimpleNamespace(
            _all_limits=[],
            _active_provider="Codex",
            _selected_limit=0,
            _collapsed=False,
            _codex_resets=None,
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
        widget.UsageLimitWidget._finish_refresh(window, 1, [UsageLimit("Codex", "Codex", "session", 10)], False, info)
        self.assertEqual(window._codex_resets, info)
        window._reset_announcement_item.set_visible.assert_called_once_with(True)


if __name__ == "__main__":
    unittest.main()
