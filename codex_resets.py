#!/usr/bin/env python3
"""Read-only client for codex-resets-mcp and the public codex-resets.com API."""
from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from usage_sources import (
    CONFIG_FILE,
    LEGACY_CONFIG_FILE,
    _iso_timestamp,
    _percent,
    notify,
)

MCP_URL = "https://codex-reset.com/mcp"
CODEX_RESETS_API_URL = "https://codex-resets.com/api/v1/status"
CODEX_RESETS_SITE_URL = "https://codex-resets.com"
DEFAULT_TIMEOUT = 5
CACHE_TTL_SECONDS = 15 * 60
STATE_DIR = Path(
    os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))
) / "usage-limit"
CACHE_FILE = STATE_DIR / "codex-resets.json"
ALERT_STATE_FILE = STATE_DIR / "codex-resets-alert.json"


@dataclass(frozen=True)
class CodexResetInfo:
    prob_24h: Optional[int]
    prob_48h: Optional[int]
    mode: str
    last_reset_at: Optional[int]
    signal_summary: Optional[str]
    signal_url: Optional[str]
    signal_event_id: Optional[str]
    signal_window: Optional[str]
    service_status: str
    service_degraded: bool
    service_description: Optional[str]
    scheduled_for: Optional[int] = None
    days_since_last: Optional[float] = None
    avg_interval_days: Optional[float] = None


def _safe_http_url(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    parsed = urlparse(stripped)
    return stripped if parsed.scheme in {"http", "https"} and parsed.netloc else None


def _non_empty_str(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _optional_float(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _dict_or_empty(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def is_codex_resets_enabled(config_paths: tuple[Path, ...] = (CONFIG_FILE, LEGACY_CONFIG_FILE)) -> bool:
    """Enabled by default; disable with {"codex_resets_mcp": false} in config.json."""
    for path in config_paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and "codex_resets_mcp" in data:
            return data["codex_resets_mcp"] is not False
    return True


def parse_reset_forecast(payload: dict[str, Any]) -> dict[str, Any]:
    probs = _dict_or_empty(payload.get("probabilities"))
    signal = _dict_or_empty(payload.get("official_signal"))
    window = _dict_or_empty(signal.get("window"))
    return {
        "prob_24h": _percent(probs.get("rounded_24h")),
        "prob_48h": _percent(probs.get("rounded_48h")),
        "mode": _non_empty_str(payload.get("mode")) or "quiet",
        "last_reset_at": _iso_timestamp(payload.get("last_reset_at")),
        "signal_summary": _non_empty_str(signal.get("summary")),
        "signal_url": _safe_http_url(signal.get("url")),
        "signal_event_id": _non_empty_str(signal.get("alert_event_id")) or _non_empty_str(signal.get("tweet_id")),
        "signal_window": _non_empty_str(window.get("label")),
    }


def parse_codex_status(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "service_status": _non_empty_str(payload.get("codex")) or "operational",
        "service_degraded": bool(payload.get("degraded")),
        "service_description": _non_empty_str(payload.get("description")),
    }


def parse_public_status(payload: dict[str, Any]) -> dict[str, Any]:
    data = _dict_or_empty(payload.get("data"))
    scheduled = _dict_or_empty(data.get("scheduled_reset"))
    source = _dict_or_empty(scheduled.get("source"))
    stats = _dict_or_empty(data.get("stats"))
    return {
        "scheduled_for": _iso_timestamp(scheduled.get("scheduled_for")),
        "last_reset_at": _iso_timestamp(stats.get("last_reset_at")),
        "days_since_last": _optional_float(stats.get("days_since_last")),
        "avg_interval_days": _optional_float(stats.get("avg_interval_days")),
        "signal_summary": _non_empty_str(scheduled.get("text")),
        "signal_url": _safe_http_url(source.get("url")),
        "signal_event_id": _non_empty_str(scheduled.get("id")),
    }


def _http_json(
    request: Request,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Optional[Callable[..., Any]] = None,
) -> Optional[dict[str, Any]]:
    try:
        with (opener or urlopen)(request, timeout=timeout) as response:
            parsed = json.loads(response.read().decode("utf-8"))
    except (OSError, URLError, ValueError, TimeoutError):
        return None
    return parsed if isinstance(parsed, dict) else None


def call_mcp_tool(
    tool_name: str,
    arguments: Optional[dict[str, Any]] = None,
    url: str = MCP_URL,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Optional[Callable[..., Any]] = None,
) -> Optional[dict[str, Any]]:
    """Invoke one read-only MCP tool over HTTP JSON-RPC; return None on any failure."""
    body = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments or {}},
    }).encode("utf-8")
    request = Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "usage-limit/1.0",
        },
        method="POST",
    )
    return _extract_tool_json(_http_json(request, timeout=timeout, opener=opener))


def fetch_public_status(
    url: str = CODEX_RESETS_API_URL,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Optional[Callable[..., Any]] = None,
) -> Optional[dict[str, Any]]:
    """Fetch public reset status from codex-resets.com; return None on any failure."""
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "usage-limit/1.0"}, method="GET")
    return _http_json(request, timeout=timeout, opener=opener)


def _extract_first_text(envelope: Any) -> Optional[str]:
    result = _dict_or_empty(_dict_or_empty(envelope).get("result"))
    content = result.get("content")
    if result.get("isError") or not isinstance(content, list) or not content:
        return None
    text = _dict_or_empty(content[0]).get("text")
    return text if isinstance(text, str) else None


def _extract_tool_json(envelope: Any) -> Optional[dict[str, Any]]:
    text = _extract_first_text(envelope)
    if text is None:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _load_cache(cache_file: Path) -> Optional[tuple[float, CodexResetInfo]]:
    try:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    updated_at = _dict_or_empty(raw).get("updated_at")
    data = _dict_or_empty(raw).get("data")
    if isinstance(updated_at, bool) or not isinstance(updated_at, (int, float)) or not data:
        return None
    try:
        return float(updated_at), CodexResetInfo(**data)
    except TypeError:
        return None


def _save_json(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass


def _is_fresh_cache(cached: Optional[tuple[float, CodexResetInfo]], now: float) -> bool:
    return cached is not None and 0 <= now - cached[0] < CACHE_TTL_SECONDS


def _merge_sources(
    forecast: Optional[dict[str, Any]],
    status: Optional[dict[str, Any]],
    public_status: Optional[dict[str, Any]],
) -> CodexResetInfo:
    merged = {**parse_reset_forecast(forecast or {}), **parse_codex_status(status or {})}
    public = parse_public_status(public_status or {})
    merged["scheduled_for"] = public["scheduled_for"]
    merged["days_since_last"] = public["days_since_last"]
    merged["avg_interval_days"] = public["avg_interval_days"]
    for fallback_key in ("last_reset_at", "signal_summary", "signal_url", "signal_event_id"):
        if merged[fallback_key] is None:
            merged[fallback_key] = public[fallback_key]
    return CodexResetInfo(**merged)


def read_codex_resets(
    force: bool = False,
    now: Optional[float] = None,
    cache_file: Path = CACHE_FILE,
    fetcher: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
    public_fetcher: Optional[Callable[[], Optional[dict[str, Any]]]] = None,
) -> Optional[CodexResetInfo]:
    """Fetch MCP forecast/status + codex-resets.com public API with TTL cache and offline fallback."""
    if not is_codex_resets_enabled():
        return None
    current_time = time.time() if now is None else now
    cached = _load_cache(cache_file)
    if not force and _is_fresh_cache(cached, current_time):
        return cached[1]
    fetch = fetcher or call_mcp_tool
    forecast = fetch("get_reset_forecast")
    status = fetch("get_codex_status")
    public_status = (public_fetcher or fetch_public_status)()
    if forecast is None and status is None and public_status is None:
        return cached[1] if cached is not None else None
    info = _merge_sources(forecast, status, public_status)
    _save_json(cache_file, {"updated_at": current_time, "data": asdict(info)})
    return info


def _read_last_alert_id(state_file: Path) -> Optional[str]:
    try:
        saved = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _non_empty_str(_dict_or_empty(saved).get("last_event_id"))


def _format_alert_body(info: CodexResetInfo) -> str:
    if info.signal_window and info.signal_summary:
        summary = info.signal_summary if len(info.signal_summary) <= 120 else f"{info.signal_summary[:117]}…"
        return f"{info.signal_window} — {summary}"
    return info.signal_window or info.signal_summary or "Novo anúncio oficial de reset do Codex."


def notify_codex_reset_signal(
    info: Optional[CodexResetInfo],
    state_file: Path = ALERT_STATE_FILE,
    notifier: Callable[[str, str], None] = notify,
) -> bool:
    """Send one desktop notification per unique official reset announcement."""
    if info is None or not info.signal_event_id:
        return False
    if _read_last_alert_id(state_file) == info.signal_event_id:
        return False
    _save_json(state_file, {"last_event_id": info.signal_event_id})
    notifier("Reset do Codex anunciado", _format_alert_body(info))
    return True


def open_url(url: Optional[str]) -> bool:
    """Open a validated http(s) URL in the user's default browser."""
    safe = _safe_http_url(url)
    if safe is None:
        return False
    try:
        subprocess.Popen(["xdg-open", safe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def _format_local_datetime(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp).astimezone().strftime("%d/%m às %H:%M")


def _announcement_line(info: CodexResetInfo) -> Optional[str]:
    if info.scheduled_for is not None:
        return f"Reset agendado: {_format_local_datetime(info.scheduled_for)}"
    if info.signal_window:
        return f"Anúncio oficial: {info.signal_window}"
    if info.signal_summary:
        summary = info.signal_summary if len(info.signal_summary) <= 60 else f"{info.signal_summary[:57]}…"
        return f"Anúncio oficial: {summary}"
    return None


def format_panel_lines(info: Optional[CodexResetInfo]) -> list[str]:
    if info is None:
        return []
    lines: list[str] = []
    if info.service_degraded:
        lines.append(f"Serviço Codex degradado · {info.service_description or 'instabilidade detectada'}")
    if info.prob_24h is not None and info.prob_48h is not None:
        lines.append(f"Reset global: 24h {info.prob_24h}% · 48h {info.prob_48h}%")
    announcement = _announcement_line(info)
    if announcement:
        lines.append(announcement)
    if info.days_since_last is not None and info.avg_interval_days is not None:
        lines.append(f"Último reset há {info.days_since_last:.1f}d · média {info.avg_interval_days:g}d")
    return lines


def format_widget_badge(info: Optional[CodexResetInfo]) -> Optional[tuple[str, str]]:
    if info is None:
        return None
    if info.service_degraded:
        return ("Serviço degradado", "warning")
    if info.scheduled_for is not None:
        when = datetime.fromtimestamp(info.scheduled_for).astimezone().strftime("%d/%m %H:%M")
        return (f"Reset {when}", "signal")
    if info.signal_event_id:
        return ("Reset anunciado", "signal")
    if info.prob_24h is not None:
        return (f"Reset 24h: {info.prob_24h}%", "info")
    return None


def format_widget_tooltip(info: Optional[CodexResetInfo]) -> Optional[str]:
    lines = format_panel_lines(info)
    return "\n".join(lines) if lines else None
