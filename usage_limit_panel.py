#!/usr/bin/env python3
"""GNOME/Ubuntu AppIndicator using the widget's existing read-only sources."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from itertools import groupby
from pathlib import Path
import signal
import subprocess
import sys
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import AyatanaAppIndicator3, Gio, GLib, Gtk

from antigravity_resets import (
    ANTIGRAVITY_RESETS_SITE_URL,
    AntigravityResetInfo,
    format_panel_lines as format_antigravity_panel_lines,
    notify_antigravity_reset,
    read_antigravity_resets,
)
from auto_update import check_and_apply_update, current_head, exec_launcher, needs_restart
from codex_resets import (
    CODEX_RESETS_SITE_URL,
    CodexResetInfo,
    format_panel_lines,
    notify_codex_reset_signal,
    open_url,
    read_codex_resets,
)
from panel_icons import status_icon
from panel_model import GROUPS, group_label, group_limits, remaining_percent
from usage_sources import (
    UsageLimit,
    configured_profiles,
    read_antigravity_limits,
    read_claude_limits,
    read_claude_usage_cache,
    read_codex_limits,
)

APP_DIR = Path(__file__).resolve().parent
WINDOW_NAMES = {"session": "Sessão", "weekly": "Semana", "5h": "5 horas", "7 dias": "7 dias", "gasto": "Limite de gasto", "usage": "Uso"}


def collect_limits() -> tuple[list[UsageLimit], set[str]]:
    """Keep provider failures independent and never expose exception payloads."""
    limits: list[UsageLimit] = []
    failed: set[str] = set()
    with ThreadPoolExecutor(max_workers=3) as pool:
        codex = [(profile, pool.submit(read_codex_limits, profile["home"]))
                 for profile in configured_profiles()]
        antigravity = pool.submit(read_antigravity_limits)
        claude = pool.submit(read_claude_limits)
        for profile, future in codex:
            try:
                for item in future.result():
                    name = f'{profile["name"]} · {item.name}' if len(codex) > 1 else item.name
                    limits.append(UsageLimit(item.provider, name, item.window, item.used_percent, item.resets_at))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                failed.add("Codex")
        try:
            limits.extend(antigravity.result())
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            failed.add("Antigravity")
        try:
            limits.extend(claude.result())
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            failed.add("Claude Code")
    return limits, failed


class UsagePanel(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id="io.github.mehiel.UsageLimit.Panel",
                         flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.indicators = {}
        self.busy = False
        self.timer = 0
        self.refresh_items = []
        self._startup_head = current_head(APP_DIR)
        self.restart_requested = False

    def do_activate(self) -> None:
        if self.indicators:
            self.refresh()
            return
        self.hold()
        for index, group in enumerate(GROUPS):
            indicator = AyatanaAppIndicator3.Indicator.new(
                f"usage-limit-{group.key}", str(status_icon(group.key, group_label(group, []), None)),
                AyatanaAppIndicator3.IndicatorCategory.APPLICATION_STATUS)
            indicator.set_title(group.title)
            indicator.set_label("", "")
            indicator.set_ordering_index(100 + index)
            self.indicators[group.key] = indicator
        self.render([], set(), loading=True)
        self.refresh()
        self.timer = GLib.timeout_add_seconds(300, self.refresh)

    def refresh(self, *_args) -> bool:
        if not self.busy:
            self.busy = True
            for item in self.refresh_items:
                item.set_label("Atualizando…")
                item.set_sensitive(False)
            threading.Thread(target=self._collect, daemon=True).start()
        return GLib.SOURCE_CONTINUE

    def _collect(self) -> None:
        if check_and_apply_update(APP_DIR) or needs_restart(APP_DIR, self._startup_head):
            self.restart_requested = True
            GLib.idle_add(self.quit)
            return
        with ThreadPoolExecutor(max_workers=3) as pool:
            limits_future = pool.submit(collect_limits)
            resets_future = pool.submit(read_codex_resets)
            ag_resets_future = pool.submit(read_antigravity_resets)
            limits, failed = limits_future.result()
            codex_resets = resets_future.result()
            antigravity_resets = ag_resets_future.result()
        notify_codex_reset_signal(codex_resets)
        notify_antigravity_reset(antigravity_resets)
        cached = None if any(w.provider == "Claude Code" for w in limits) else read_claude_usage_cache()
        GLib.idle_add(self._updated, limits, failed, cached, codex_resets, antigravity_resets)

    def _updated(
        self,
        limits: list[UsageLimit],
        failed: set[str],
        cached,
        codex_resets: CodexResetInfo | None = None,
        antigravity_resets: AntigravityResetInfo | None = None,
    ) -> bool:
        self.busy = False
        self.render(limits, failed, cached=cached, codex_resets=codex_resets, antigravity_resets=antigravity_resets)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def add_action(menu: Gtk.Menu, icon: str, description: str, callback) -> Gtk.MenuItem:
        item = Gtk.ImageMenuItem()
        item.set_label(description)
        item.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.LARGE_TOOLBAR))
        item.set_always_show_image(True)
        item.set_tooltip_text(description)
        item.get_accessible().set_name(description)
        item.connect("activate", callback)
        menu.append(item)
        return item

    @staticmethod
    def add_detail(menu: Gtk.Menu, text: str) -> None:
        item = Gtk.MenuItem.new_with_label(text)
        item.set_sensitive(False)
        menu.append(item)

    def _append_reset_section(
        self,
        menu: Gtk.Menu,
        description: list[str],
        reset_lines: list[str],
        signal_url: str | None,
        site_label: str,
        site_url: str,
    ) -> None:
        if not reset_lines and not signal_url:
            return
        menu.append(Gtk.SeparatorMenuItem())
        for line in reset_lines:
            self.add_detail(menu, line)
            description.append(line)
        if signal_url:
            self.add_action(
                menu,
                "web-browser-symbolic",
                "Abrir anúncio de reset",
                lambda *_args, url=signal_url: open_url(url),
            )
        self.add_action(
            menu,
            "web-browser-symbolic",
            site_label,
            lambda *_args, url=site_url: open_url(url),
        )

    def render(self, limits: list[UsageLimit], failed: set[str], loading: bool = False,
               cached: tuple[int, list[UsageLimit]] | None = None,
               codex_resets: CodexResetInfo | None = None,
               antigravity_resets: AntigravityResetInfo | None = None) -> None:
        groups = group_limits(limits)
        self.refresh_items = []
        for group in GROUPS:
            windows = groups[group.key]
            indicator = self.indicators[group.key]
            observation = cached if group.key == "claude-code" and not windows else None
            if observation is not None:
                windows = observation[1]
            elif not windows:
                indicator.set_status(AyatanaAppIndicator3.IndicatorStatus.PASSIVE)
                continue
            description = [group.title]
            menu = Gtk.Menu()
            self.add_detail(menu, group.title)
            if observation is not None:
                when = datetime.fromtimestamp(observation[0]).strftime("%d/%m às %H:%M")
                detail = f"Última leitura em {when}" if windows else "Aguardando nova leitura do Claude Code"
                self.add_detail(menu, detail)
                description.append(detail)
            self.add_detail(menu, "Saldo restante")
            menu.append(Gtk.SeparatorMenuItem())
            for (name, models), pool in groupby(windows, key=lambda w: (w.name, w.models)):
                pool_windows = list(pool)
                if models:
                    balances = " · ".join(
                        f"{'5h' if w.window == '5h' else WINDOW_NAMES.get(w.window, w.window)} {w.remaining_percent}%"
                        for w in sorted(pool_windows, key=lambda w: w.window != "5h"))
                    self.add_detail(menu, "Cota compartilhada entre os modelos" if len(models) > 1 else "Cota do modelo")
                    for model in models:
                        self.add_detail(menu, f"{model} · {balances}")
                for item in pool_windows:
                    window = WINDOW_NAMES.get(item.window, item.window)
                    reset = datetime.fromtimestamp(item.resets_at).strftime("%d/%m às %H:%M") if item.resets_at else "não informado"
                    description.append(f"{name} · {window}: {item.remaining_percent}% restante · renova {reset}")
                    if models:
                        self.add_detail(menu, f"{window} · renova {reset}")
                    else:
                        self.add_detail(menu, f"{window} · {item.remaining_percent}% disponível")
                        self.add_detail(menu, f"Renova {reset}")
                    if group.key == "codex" and len(configured_profiles()) > 1:
                        self.add_detail(menu, item.name)
            if group.key == "codex" and codex_resets is not None:
                self._append_reset_section(
                    menu,
                    description,
                    format_panel_lines(codex_resets),
                    codex_resets.signal_url,
                    "Dados: codex-resets.com",
                    CODEX_RESETS_SITE_URL,
                )
            elif group.key in {"gemini-4", "claude"} and antigravity_resets is not None:
                self._append_reset_section(
                    menu,
                    description,
                    format_antigravity_panel_lines(antigravity_resets),
                    antigravity_resets.latest_url,
                    "Dados: antigravityreset.app",
                    ANTIGRAVITY_RESETS_SITE_URL,
                )
            label = group_label(group, windows)
            if observation is not None and windows:
                label = f"~{label}"
            indicator.set_icon_full(str(status_icon(group.key, label, remaining_percent(windows))), "\n".join(description))
            indicator.set_label("", "")
            menu.append(Gtk.SeparatorMenuItem())
            if not loading:
                self.add_detail(menu, f"Consulta às {datetime.now():%H:%M} · a cada 5 min")
            self.refresh_items.append(self.add_action(menu, "view-refresh-symbolic", "Atualizar agora", self.refresh))
            self.add_action(menu, "window-new-symbolic", "Abrir janela Usage Limit",
                            lambda *_: subprocess.Popen([str(APP_DIR / "launch-usage-limit")]))
            self.add_action(menu, "application-exit-symbolic", "Sair do indicador", lambda *_: self.quit())
            menu.show_all()
            old_menu = indicator.get_menu()
            indicator.set_menu(menu)
            indicator.set_status(AyatanaAppIndicator3.IndicatorStatus.ACTIVE)
            if old_menu:
                old_menu.destroy()

    def do_shutdown(self) -> None:
        if self.timer:
            GLib.source_remove(self.timer)
        for indicator in self.indicators.values():
            indicator.set_status(AyatanaAppIndicator3.IndicatorStatus.PASSIVE)
        Gtk.Application.do_shutdown(self)


if __name__ == "__main__":
    if "--check" in sys.argv:
        print("GTK 3 e Ayatana AppIndicator disponíveis")
        sys.exit(0)
    app = UsagePanel()
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: app.quit())
    app.run(None)
    if app.restart_requested:
        exec_launcher(APP_DIR / "launch-usage-limit-panel")
