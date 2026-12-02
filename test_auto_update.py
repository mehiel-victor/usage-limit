"""Tests for automatic git fast-forward updates and installed-entry refresh."""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import auto_update


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _make_remote_and_clone(root: Path) -> tuple[Path, Path]:
    remote = root / "origin.git"
    work = root / "work"
    _git(root, "init", "--bare", str(remote))
    _git(root, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "Test")
    (work / "version.txt").write_text("v1\n", encoding="utf-8")
    _git(work, "add", "version.txt")
    _git(work, "commit", "-m", "initial")
    _git(work, "push", "-u", "origin", "HEAD")

    # Push a second commit from another clone so `work` is behind origin.
    pusher = root / "pusher"
    _git(root, "clone", str(remote), str(pusher))
    _git(pusher, "config", "user.email", "test@example.com")
    _git(pusher, "config", "user.name", "Test")
    (pusher / "version.txt").write_text("v2\n", encoding="utf-8")
    _git(pusher, "add", "version.txt")
    _git(pusher, "commit", "-m", "update to v2")
    _git(pusher, "push")
    return remote, work


class AutoUpdateConfigTests(unittest.TestCase):
    def test_enabled_by_default_and_disabled_when_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            self.assertTrue(auto_update.is_auto_update_enabled((cfg,)))
            cfg.write_text(json.dumps({"auto_update": False}), encoding="utf-8")
            self.assertFalse(auto_update.is_auto_update_enabled((cfg,)))
            cfg.write_text(json.dumps({"auto_update": True}), encoding="utf-8")
            self.assertTrue(auto_update.is_auto_update_enabled((cfg,)))


class AutoUpdateBehaviorTests(unittest.TestCase):
    def test_fast_forwards_clean_checkout_and_refreshes_installed_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, work = _make_remote_and_clone(root)
            state_file = root / "state.json"
            data_home = root / "data"
            config_home = root / "config"
            (data_home / "usage-limit").mkdir(parents=True)
            (data_home / "usage-limit" / "install-state.json").write_text('{"files":{}}', encoding="utf-8")
            (data_home / "usage-limit" / "panel-install-state.json").write_text('{"files":{}}', encoding="utf-8")

            refresh_installed = Mock()
            notifier = Mock()
            before_head = auto_update.current_head(work)

            with patch.object(auto_update, "is_auto_update_enabled", return_value=True):
                updated = auto_update.check_and_apply_update(
                    repo_dir=work,
                    state_file=state_file,
                    data_home=data_home,
                    config_home=config_home,
                    now=10_000.0,
                    refresh_installed_fn=refresh_installed,
                    notifier=notifier,
                )

            self.assertTrue(updated)
            self.assertEqual((work / "version.txt").read_text(encoding="utf-8"), "v2\n")
            refresh_installed.assert_called_once_with(work, data_home, config_home)
            notifier.assert_called_once()
            self.assertTrue(auto_update.needs_restart(work, before_head))
            self.assertFalse(auto_update.needs_restart(work, auto_update.current_head(work)))

            # Subsequent check within interval is throttled.
            second = auto_update.check_and_apply_update(
                repo_dir=work,
                state_file=state_file,
                data_home=data_home,
                config_home=config_home,
                now=10_060.0,
                refresh_installed_fn=refresh_installed,
                notifier=notifier,
            )
            self.assertFalse(second)

    def test_skips_dirty_checkout_without_losing_local_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, work = _make_remote_and_clone(root)
            (work / "version.txt").write_text("local-edit\n", encoding="utf-8")
            state_file = root / "state.json"

            with patch.object(auto_update, "is_auto_update_enabled", return_value=True):
                updated = auto_update.check_and_apply_update(
                    repo_dir=work,
                    state_file=state_file,
                    now=10_000.0,
                    notifier=Mock(),
                )

            self.assertFalse(updated)
            self.assertEqual((work / "version.txt").read_text(encoding="utf-8"), "local-edit\n")

    def test_refresh_installed_only_updates_already_installed_components(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_home = root / "data"
            config_home = root / "config"
            with patch.object(auto_update.subprocess, "run") as run_cmd, \
                 patch("install_panel.install_entries") as install_panel_entries:
                auto_update.refresh_installed_app(root, data_home, config_home)
                run_cmd.assert_not_called()
                install_panel_entries.assert_not_called()

                (data_home / "usage-limit").mkdir(parents=True)
                (data_home / "usage-limit" / "install-state.json").write_text("{}", encoding="utf-8")
                (data_home / "usage-limit" / "panel-install-state.json").write_text("{}", encoding="utf-8")
                (root / "install.sh").write_text("#!/bin/sh\n", encoding="utf-8")

                auto_update.refresh_installed_app(root, data_home, config_home)
                run_cmd.assert_called_once()
                install_panel_entries.assert_called_once_with(data_home, config_home)


if __name__ == "__main__":
    unittest.main()
