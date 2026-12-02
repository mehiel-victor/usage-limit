"""Summaries of real quota windows for the GNOME panel."""
from __future__ import annotations

from dataclasses import dataclass

from usage_sources import UsageLimit


@dataclass(frozen=True)
class PanelGroup:
    key: str
    label: str
    title: str


GEMINI_MODELS = ("Carbon", "Hydrogen", "Argon")

GROUPS = (
    PanelGroup("codex", "Codex", "ChatGPT · Codex"),
    PanelGroup("claude", "Claude", "Google Antigravity · Claude e GPT (cota compartilhada)"),
    PanelGroup("gemini-4", "Gemini 4", "Antigravity · Carbon, Hydrogen e Argon"),
    PanelGroup("claude-code", "Claude Code", "Anthropic · Claude Code"),
)


def group_limits(limits: list[UsageLimit]) -> dict[str, list[UsageLimit]]:
    groups: dict[str, list[UsageLimit]] = {group.key: [] for group in GROUPS}
    for limit in limits:
        name = limit.name.casefold()
        if limit.provider == "Codex":
            key = "codex"
        elif limit.provider == "Claude Code":
            key = "claude-code"
        elif limit.provider != "Antigravity":
            continue
        elif any(m.lower() in name.split() for m in GEMINI_MODELS):
            key = "gemini-4"
        elif "claude" in name or "gpt" in name:
            key = "claude"
        elif "gemini" in name:
            members = {model.casefold() for model in limit.models}
            if not any(f"gemini 4 {model.casefold()}" in members for model in GEMINI_MODELS):
                continue
            key = "gemini-4"
        else:
            continue
        groups[key].append(limit)
    return groups


def remaining_percent(windows: list[UsageLimit]) -> int | None:
    return min((item.remaining_percent for item in windows), default=None)


def group_label(_group: PanelGroup, windows: list[UsageLimit]) -> str:
    remaining = remaining_percent(windows)
    return f"{remaining}%" if remaining is not None else "—"
