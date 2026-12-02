#!/usr/bin/env python3
"""Read-only client for the public antigravityreset.app JSON API."""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.request import Request

from codex_resets import (
    CACHE_TTL_SECONDS,
    DEFAULT_TIMEOUT,
    STATE_DIR,
    _dict_or_empty,
    _format_local_datetime,
    _http_json,
    _is_fresh_cache,
    _non_empty_str,
    _optional_float,
    _read_last_alert_id,
    _safe_http_url,
    _save_json,
)
from usage_sources import CONFIG_FILE, LEGACY_CONFIG_FILE, _iso_timestamp, config_flag, notify

ANTIGRAVITY_RESETS_API_URL = "https://antigravityreset.app/api/resets?locale=en"
ANTIGRAVITY_RESETS_SITE_URL = "https://antigravityreset.app"
CACHE_FILE = STATE_DIR / "antigravity-resets.json"
ALERT_STATE_FILE = STATE_DIR / "antigravity-resets-alert.json"


@dataclass(frozen=True)
class AntigravityResetInfo:
    last_reset_at: Optional[int]
    avg_interval_days: Optional[float]
    latest_id: Optional[str]
    latest_summary: Optional[str]
    latest_url: Optional[str]
    latest_models: tuple[str, ...] = ()


def is_antigravity_resets_enabled(
    config_paths: tuple[Path, ...] = (CONFIG_FILE, LEGACY_CONFIG_FILE),
) -> bool:
    """Enabled by default; disable with {"antigravity_resets": false} in config.json."""
    return config_flag("antigravity_resets", default=True, config_paths=config_paths)


def _first_line(value: Any) -> Optional[str]:
    text = _non_empty_str(value)
    if text is None:
        return None
    for line in text.splitlines():
        cleaned = line.strip()
        if cleaned:
            return cleaned
    return None


def _clean_models(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item.strip() for item in value if isinstance(item, str) and item.strip())


def parse_antigravity_resets(payload: dict[str, Any]) -> AntigravityResetInfo:
    stats = _dict_or_empty(payload.get("stats"))
    events = payload.get("events")
    latest = _dict_or_empty(events[0]) if isinstance(events, list) and events else {}
    last_reset_at = _iso_timestamp(stats.get("last_reset_at")) or _iso_timestamp(latest.get("announced_at"))
    summary = _first_line(latest.get("display_text")) or _first_line(latest.get("text"))
    return AntigravityResetInfo(
        last_reset_at=last_reset_at,
        avg_interval_days=_optional_float(stats.get("avg_interval_days")),
        latest_id=_non_empty_str(latest.get("id")),
        latest_summary=summary,
        latest_url=_safe_http_url(latest.get("source_url")),
        latest_models=_clean_models(latest.get("models")),
    )


def fetch_antigravity_resets(
    url: str = ANTIGRAVITY_RESETS_API_URL,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Optional[Callable[..., Any]] = None,
) -> Optional[dict[str, Any]]:
    """Fetch public reset history and stats from antigravityreset.app; return None on failure."""
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "usage-limit/1.0"}, method="GET")
    return _http_json(request, timeout=timeout, opener=opener)


def _load_cache(cache_file: Path) -> Optional[tuple[float, AntigravityResetInfo]]:
    try:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    updated_at = _dict_or_empty(raw).get("updated_at")
    data = _dict_or_empty(raw).get("data")
    if isinstance(updated_at, bool) or not isinstance(updated_at, (int, float)) or not data:
        return None
    if isinstance(data.get("latest_models"), list):
        data = {**data, "latest_models": tuple(data["latest_models"])}
    try:
        return float(updated_at), AntigravityResetInfo(**data)
    except TypeError:
        return None


def read_antigravity_resets(
    force: bool = False,
    now: Optional[float] = None,
    cache_file: Path = CACHE_FILE,
    fetcher: Optional[Callable[[], Optional[dict[str, Any]]]] = None,
) -> Optional[AntigravityResetInfo]:
    """Fetch antigravityreset.app JSON with 15m TTL cache and offline fallback."""
    if not is_antigravity_resets_enabled():
        return None
    current_time = time.time() if now is None else now
    cached = _load_cache(cache_file)
    if not force and _is_fresh_cache(cached, current_time):
        return cached[1]
    payload = (fetcher or fetch_antigravity_resets)()
    if payload is None:
        return cached[1] if cached is not None else None
    info = parse_antigravity_resets(payload)
    _save_json(cache_file, {"updated_at": current_time, "data": asdict(info)})
    return info


def notify_antigravity_reset(
    info: Optional[AntigravityResetInfo],
    state_file: Path = ALERT_STATE_FILE,
    notifier: Callable[[str, str], None] = notify,
) -> bool:
    """Send one desktop notification per unique official Antigravity reset announcement."""
    if info is None or not info.latest_id:
        return False
    if _read_last_alert_id(state_file) == info.latest_id:
        return False
    _save_json(state_file, {"last_event_id": info.latest_id})
    body = info.latest_summary or "Novo anúncio oficial de reset do Antigravity."
    if len(body) > 120:
        body = f"{body[:117]}…"
    notifier("Reset do Antigravity anunciado", body)
    return True


def _days_since(timestamp: int, now: Optional[float]) -> float:
    current_time = time.time() if now is None else now
    return max(0.0, (current_time - timestamp) / 86_400)


def format_panel_lines(
    info: Optional[AntigravityResetInfo],
    now: Optional[float] = None,
) -> list[str]:
    if info is None:
        return []
    lines: list[str] = []
    if info.last_reset_at is not None:
        days = _days_since(info.last_reset_at, now)
        if info.avg_interval_days is not None:
            lines.append(f"Último reset há {days:.1f}d · média {info.avg_interval_days:g}d")
        else:
            lines.append(f"Último reset global: {_format_local_datetime(info.last_reset_at)}")
    if info.latest_summary:
        summary = info.latest_summary if len(info.latest_summary) <= 60 else f"{info.latest_summary[:57]}…"
        lines.append(f"Anúncio oficial: {summary}")
    return lines


def format_widget_badge(
    info: Optional[AntigravityResetInfo],
    now: Optional[float] = None,
) -> Optional[tuple[str, str]]:
    if info is None or info.last_reset_at is None:
        return None
    days = _days_since(info.last_reset_at, now)
    if days < 1.0:
        return ("Reset global hoje", "signal")
    if info.avg_interval_days is not None:
        return (f"Reset há {days:.1f}d · ~{info.avg_interval_days:g}d", "info")
    return (f"Reset há {days:.1f}d", "info")


def format_widget_tooltip(
    info: Optional[AntigravityResetInfo],
    now: Optional[float] = None,
) -> Optional[str]:
    lines = format_panel_lines(info, now=now)
    return "\n".join(lines) if lines else None
