"""Tests for Antigravity /usage parsing, model extraction, and widget integration."""
from __future__ import annotations

import json
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import panel_model
import usage_limit_widget as widget
import usage_sources as sources


SAMPLE_ANTIGRAVITY_PAYLOAD = {
    "status": "SUCCESS",
    "command": {
        "name": "usage",
        "data": {
            "groups": [
                {
                    "name": "Gemini Models",
                    "description": (
                        "Models within this group: Gemini 4 Neon, Gemini 4 Carbon, "
                        "Gemini 4 Hydrogen, Orchestrator (Neon)"
                    ),
                    "buckets": [
                        {
                            "window": "weekly",
                            "remaining_fraction": 0.565,
                            "reset_time": "2026-12-08T11:48:18Z",
                        },
                        {
                            "window": "5h",
                            "remaining_fraction": 0.742,
                            "reset_time": "2026-12-02T16:55:25Z",
                        },
                    ],
                },
                {
                    "name": "Claude and GPT models",
                    "description": "Models within this group: Claude Opus 5.5, Claude Sonnet 5.5",
                    "buckets": [
                        {
                            "window": "weekly",
                            "remaining_fraction": 1,
                            "reset_time": "1970-01-01T00:00:00Z",
                        },
                    ],
                },
            ]
        },
    },
}


class AntigravityUsageTests(unittest.TestCase):
    def test_parses_groups_models_and_groups_into_panel_categories(self):
        limits = sources.parse_antigravity_limits(SAMPLE_ANTIGRAVITY_PAYLOAD)
        self.assertEqual(len(limits), 3)
        gemini_weekly, gemini_5h, claude_weekly = limits

        self.assertEqual(gemini_weekly.provider, "Antigravity")
        self.assertEqual(gemini_weekly.name, "Gemini Models")
        self.assertEqual(gemini_weekly.window, "weekly")
        self.assertEqual(gemini_weekly.used_percent, 44)
        self.assertEqual(gemini_weekly.remaining_percent, 56)
        self.assertIsNotNone(gemini_weekly.resets_at)
        self.assertIn("Gemini 4 Carbon", gemini_weekly.models)
        self.assertIn("Gemini 4 Hydrogen", gemini_weekly.models)

        self.assertEqual(gemini_5h.window, "5h")
        self.assertEqual(gemini_5h.remaining_percent, 74)

        self.assertEqual(claude_weekly.remaining_percent, 100)
        self.assertIsNone(claude_weekly.resets_at)
        self.assertEqual(claude_weekly.models, ("Claude Opus 5.5", "Claude Sonnet 5.5"))

        grouped = panel_model.group_limits(limits)
        self.assertEqual(len(grouped["gemini-4"]), 2)
        self.assertEqual(len(grouped["claude"]), 1)

    def test_rejects_unsuccessful_or_empty_payloads(self):
        with self.assertRaises(ValueError):
            sources.parse_antigravity_limits({"status": "ERROR"})
        with self.assertRaises(ValueError):
            sources.parse_antigravity_limits({"status": "SUCCESS", "command": {"name": "other", "data": {}}})
        with self.assertRaises(ValueError):
            sources.parse_antigravity_limits({"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": []}}})

    def test_read_antigravity_limits_runs_agy_cli(self):
        completed = subprocess.CompletedProcess([], 0, json.dumps(SAMPLE_ANTIGRAVITY_PAYLOAD), "")
        with patch.object(sources, "antigravity_executable", return_value="/usr/bin/agy"), \
             patch.object(sources.subprocess, "run", return_value=completed) as run:
            limits = sources.read_antigravity_limits()
        self.assertEqual(len(limits), 3)
        self.assertEqual(run.call_args.args[0][:4], ["/usr/bin/agy", "-p", "/usage", "--output-format"])

    def test_widget_load_limits_collects_antigravity_source(self):
        ag_limit = sources.UsageLimit("Antigravity", "Gemini Models", "5h", 26, models=("Gemini 4 Carbon",))
        window = SimpleNamespace(_finish_refresh=Mock())
        window._collect_source = lambda *args: widget.UsageLimitWidget._collect_source(window, *args)
        with patch.object(widget, "read_codex_limits", side_effect=OSError), \
             patch.object(widget, "read_antigravity_limits", return_value=[ag_limit]), \
             patch.object(widget, "read_claude_limits", return_value=[]), \
             patch.object(widget, "read_codex_resets", return_value=None), \
             patch.object(widget, "read_antigravity_resets", return_value=None), \
             patch.object(widget.GLib, "idle_add", side_effect=lambda cb, *args: cb(*args)):
            widget.UsageLimitWidget._load_limits(window, "", 1)
        args = window._finish_refresh.call_args.args
        self.assertEqual(args[0], 1)
        self.assertEqual(args[1], [ag_limit])
        self.assertFalse(args[2])


if __name__ == "__main__":
    unittest.main()
