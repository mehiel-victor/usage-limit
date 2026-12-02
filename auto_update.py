#!/usr/bin/env python3
"""Safe automatic fast-forward updates for installed Usage Limit checkouts."""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

from usage_sources import CONFIG_FILE, LEGACY_CONFIG_FILE, config_flag, notify

APP_DIR = Path(__file__).resolve().parent
UPDATE_INTERVAL_SECONDS = 6 * 3600
GIT_TIMEOUT_SECONDS = 15
STATE_DIR = Path(
    os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))
) / "usage-limit"
UPDATE_STATE_FILE = STATE_DIR / "auto-update.json"


def is_auto_update_enabled(config_paths: tuple[Path, ...] = (CONFIG_FILE, LEGACY_CONFIG_FILE)) -> bool:
    """Enabled by default; disable with {"auto_update": false} in config.json."""
    return config_flag("auto_update", default=True, config_paths=config_paths)


def _run_git(repo_dir: Path, *args: str, timeout: int = GIT_TIMEOUT_SECONDS) -> Optional[subprocess.CompletedProcess[str]]:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=repo_dir,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def current_head(repo_dir: Path = APP_DIR) -> Optional[str]:
    if not (repo_dir / ".git").exists():
        return None
    result = _run_git(repo_dir, "rev-parse", "HEAD", timeout=5)
    if result is None or result.returncode != 0:
        return None
    return result.stdout.strip() or None


def needs_restart(repo_dir: Path, startup_head: Optional[str]) -> bool:
    if not startup_head:
        return False
    now_head = current_head(repo_dir)
    return bool(now_head and now_head != startup_head)


def _is_throttled(state_file: Path, now: float) -> bool:
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    last = data.get("last_checked") if isinstance(data, dict) else None
    if isinstance(last, bool) or not isinstance(last, (int, float)):
        return False
    return 0 <= now - float(last) < UPDATE_INTERVAL_SECONDS


def _record_check(state_file: Path, now: float) -> None:
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps({"last_checked": now}), encoding="utf-8")
    except OSError:
        pass


def _can_fast_forward(repo_dir: Path) -> bool:
    status = _run_git(repo_dir, "status", "--porcelain", timeout=5)
    if status is None or status.returncode != 0 or status.stdout.strip():
        return False
    upstream = _run_git(repo_dir, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", timeout=5)
    if upstream is None or upstream.returncode != 0:
        return False
    fetched = _run_git(repo_dir, "fetch", "--quiet")
    if fetched is None or fetched.returncode != 0:
        return False
    head = current_head(repo_dir)
    remote = _run_git(repo_dir, "rev-parse", "@{u}", timeout=5)
    if not head or remote is None or remote.returncode != 0 or head == remote.stdout.strip():
        return False
    ancestor = _run_git(repo_dir, "merge-base", "--is-ancestor", "HEAD", "@{u}", timeout=5)
    return ancestor is not None and ancestor.returncode == 0


def refresh_installed_app(
    repo_dir: Path = APP_DIR,
    data_home: Optional[Path] = None,
    config_home: Optional[Path] = None,
) -> None:
    """Re-sync managed desktop/autostart entries only if already installed."""
    resolved_data = data_home or Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share")))
    resolved_config = config_home or Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    install_state = resolved_data / "usage-limit" / "install-state.json"
    install_script = repo_dir / "install.sh"
    if install_state.exists() and install_script.is_file():
        env = os.environ.copy()
        env["XDG_DATA_HOME"] = str(resolved_data)
        try:
            subprocess.run(["sh", str(install_script)], cwd=repo_dir, env=env, check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        except (OSError, subprocess.SubprocessError):
            pass
    panel_state = resolved_data / "usage-limit" / "panel-install-state.json"
    if panel_state.exists():
        try:
            import install_panel
            install_panel.install_entries(resolved_data, resolved_config)
        except (OSError, ValueError, ImportError):
            pass


def check_and_apply_update(
    repo_dir: Path = APP_DIR,
    state_file: Path = UPDATE_STATE_FILE,
    data_home: Optional[Path] = None,
    config_home: Optional[Path] = None,
    now: Optional[float] = None,
    refresh_installed_fn: Callable[[Path, Optional[Path], Optional[Path]], None] = refresh_installed_app,
    notifier: Callable[[str, str], None] = notify,
) -> bool:
    """Pull fast-forward updates on clean checkouts, refresh installed entries, and notify."""
    if not is_auto_update_enabled() or not (repo_dir / ".git").exists():
        return False
    current_time = time.time() if now is None else now
    if _is_throttled(state_file, current_time):
        return False
    _record_check(state_file, current_time)
    if not _can_fast_forward(repo_dir):
        return False
    pulled = _run_git(repo_dir, "pull", "--ff-only", "--quiet")
    if pulled is None or pulled.returncode != 0:
        return False
    refresh_installed_fn(repo_dir, data_home, config_home)
    notifier("Usage Limit atualizado", "Nova versão aplicada automaticamente.")
    return True


def exec_launcher(launcher: Path) -> None:
    """Replace the current process with the updated launcher after GTK shutdown."""
    os.execv(str(launcher), [str(launcher)])
