# Usage & configuration

[Back to README](../README.md) · [Português (Brasil)](README.pt-BR.md)

## Providers

Configure at least one provider before launching: Codex or the Claude Code bridge below. The widget refreshes usage every five minutes; right-click and choose `Atualizar agora` to refresh manually. Click the donut to cycle through usage windows. The provider controls and context menu switch between available providers.

### Codex

Usage comes from the local Codex app server's `account/rateLimits/read` method. The executable is discovered in the desktop installation, `~/.local/bin/codex`, or `PATH`. Task views use `thread/list` and local rollout metadata. Opening a task requires Codex Desktop and a registered `codex://` handler.

The quota belongs to the authenticated Codex account. It is not a measure of remaining ChatGPT conversation messages.

By default, the widget and panel also query the public, keyless `codex-resets-mcp` endpoint (`https://codex-reset.com/mcp`) complemented by the [Codex Resets](https://codex-resets.com) public API (`https://codex-resets.com/api/v1/status`), cached locally for 15 minutes, to show global Codex reset forecasts (24h/48h), scheduled reset times, cadence stats, official announcements, service status, and a one-time desktop notification per announcement. To disable it, set `"codex_resets_mcp": false` in `${XDG_CONFIG_HOME:-~/.config}/usage-limit/config.json`.

### Claude Code

The optional bridge uses Claude Code's [official status-line contract](https://code.claude.com/docs/en/statusline): JSON arrives on stdin, and quota windows live in `rate_limits`, separate from context-window usage. Quotas appear only for eligible claude.ai subscription or gateway sessions, after an API response. Five-hour and seven-day windows are independent; gateways can also supply a spend limit.

Merge this into `~/.claude/settings.json`, replacing the absolute path. It replaces an existing status-line command; adapt or preserve that command separately if needed. The installer does not edit Claude settings.

```json
{
  "statusLine": {
    "type": "command",
    "command": "python3 '/absolute/path/to/usage-limit/claude_usage_statusline.py'"
  }
}
```

Keep the path quoted if it contains spaces. The bridge prints remaining quota to Claude's status line and atomically stores only normalized quota fields plus an update timestamp at `${XDG_STATE_HOME:-~/.local/state}/usage-limit/claude.json`, with file permissions `0600`. It does not save transcripts, account details, or credentials.

The widget and panel read that snapshot. When it is unavailable, the panel also checks Claude Code’s local .claude.json for the current account’s cached /usage observation. It compares account identifiers locally. A ~ prefix and the observation time in the menu identify cached percentages. Expired windows are omitted. A known account with no remaining valid windows displays a dash. Missing fields stay unknown; snapshots older than 15 minutes and windows whose reset time has passed become unavailable, never assumed 100% remaining. Gateway spend above its limit displays 0% remaining. Continue using an eligible Claude session to supply fresh data, then refresh Usage Limit.

Automated tests use synthetic payloads, including the bridge-to-widget/panel path with other providers unavailable. **A real authenticated Claude Code session has not been validated.**

## GNOME/Ubuntu panel

The optional panel requires GTK 3, PyGObject, Ayatana AppIndicator, and active Ubuntu AppIndicators support in your desktop session. Install and launch from the repository root:

```bash
sudo apt install gir1.2-ayatanaappindicator3-0.1
./launch-usage-limit-panel --check
python3 install_panel.py
./launch-usage-limit-panel
```

`--check` validates imports; it does not test whether your desktop displays indicators. The installer creates a user application shortcut and an autostart entry for the next login. It preserves identical files and refuses to overwrite manual edits. Keep the checkout in place. Choose `Sair do indicador` before running `./uninstall.sh`; that removes managed widget and panel entries when their checksums still match.

| Group | Source |
| --- | --- |
| Codex | Codex quota windows across configured profiles. |
| Claude Code | Direct status-line snapshot. |

Each indicator shows its logo and the **lowest remaining percentage** across its group's windows. Except for a known Claude Code account awaiting a new observation, groups without a valid quota response stay hidden, including at startup and after a source becomes unavailable. This does not infer subscriptions from installed CLIs. A known 0% remaining quota stays visible. Text is green at 60% or more, amber at 30–59%, and red below 30%. The menu provides names, individual windows, reset times, and refresh/open-widget/quit actions. The panel refreshes every five minutes.

Logos and percentages are rendered together in 20-pixel-high images for Ubuntu AppIndicators. The launcher also searches `${XDG_DATA_HOME:-~/.local/share}/usage-limit/typelibs/` for typelibs when the native library is already installed. A typelib alone does not install that library.

## Multiple Codex accounts

Create `${XDG_CONFIG_HOME:-~/.config}/usage-limit/config.json` with profiles for Codex homes you already configured and authenticated:

```json
{
  "profiles": [
    {"name": "Work", "home": "~/.codex-work"},
    {"name": "Personal", "home": "~/.codex-personal"}
  ]
}
```

Use `Alternar conta do Codex` in the widget's context menu to cycle profiles. The panel aggregates configured Codex profiles. Without configuration, the current Codex account is used. The former `codex-token-window/config.json` remains a read-only fallback.

## Desktop controls and tasks

The `Limites | Tarefas` control selects the view. Right-click to refresh, switch provider/account, move to another monitor, collapse, minimize, close, or enable lockscreen notices. Small controls above it toggle click-through and pinning, resize by dragging, and collapse the widget.

Drag across monitors or use `Mover para outro monitor` to cycle displays while preserving relative position. Resizing follows the current monitor's usable area and the view's aspect ratio. In click-through mode, the donut passes clicks to the desktop while the floating controls remain interactive.

`Recolher na borda` shows **one black capsule per available provider at the monitor's left edge**. Each has a flat left side, rounded right end, vertical quota bar on the left, and a gray-backed circular provider mark on the right. Percentages remain in tooltips and the accessible description. Missing quotas have no capsule; zero quota remains visible with an empty track. Transparent gaps and corners pass clicks through to the desktop.

The dock scales with the monitor's logical usable area, normally about 56–66 logical pixels wide, and grows only for providers that have data. It recomputes size when available providers or monitors change and also fits unusually small workareas. Without any quota data, the widget stays or returns expanded so you can refresh; it does not leave an invisible dock. Expanded provider controls also omit unavailable providers.

Click a capsule to expand directly into that provider's usage view, even from the task view. Position and collapsed state persist; explicitly opening the app expands/restores and presents the existing GTK instance. The collapsed material stays black in both themes, while the expanded widget follows the system theme. `Esc` closes the widget.

![Collapsed interface rendered with fictitious provider quotas](../assets/collapsed-preview.png)

The task view polls up to ten unarchived Codex tasks every three seconds through one persistent local app server. Unchanged rollout snapshots are cached. Native active, approval, user-input, and system-error states take precedence; inferred running/completed states are identified in tooltips.

Click a task segment, or select with arrow keys and press `Enter`, to open it in Codex Desktop. The attention indicator or `A` opens the active task queue: running, queued, waiting, blocked, and failed tasks. Completed tasks stay out.

## Notifications

Desktop notifications require `notify-send` (`libnotify-bin` on Debian/Ubuntu) and a notification service.

- **Low limits:** the ring shows the remaining percentage with a steady color. Routine quota refreshes are silent.
- **Approval:** a task entering a native Codex approval breakpoint sends one notification. Refreshes do not repeat it while the task remains there; leaving and re-entering can notify again.
- **Lockscreen, opt-in:** enable `Exibir no lockscreen` in the widget's context menu. After the initial task snapshot, new transitions into completed, waiting, blocked, or failed states publish a resident notification containing usage limits and affected task titles/activity. A periodic refresh alone does not republish it.

GNOME/KDE privacy settings may hide notification content while locked. Enable lockscreen content only if you want those task details visible there. The preference is saved in `${XDG_STATE_HOME:-~/.local/state}/usage-limit/lockscreen.json`.

## Data access and limitations

- The widget reads provider CLI output, Codex thread/rollout metadata, and its own configuration/state. Task titles and working-directory information can appear in the interface, diagnostics, or notifications.
- It adds no telemetry or external collection endpoint. Provider processes handle authentication and may contact their services.
- Widget preferences and the quota-only Claude snapshot use XDG state directories. The panel caches rendered icons locally; installer manifests live under `${XDG_DATA_HOME:-~/.local/share}/usage-limit/`.
- The widget launcher defaults to `GDK_BACKEND=x11`. Wayland sessions need XWayland; positioning, pinning, click-through, and multiple monitors depend on the window manager. Native Wayland support is not provided.
- Provider output may change between CLI versions. A provider can fail while another returns data. Task status can be inferred rather than authoritative. The Git worktree view from [v0.1.0](https://github.com/mehiel-victor/usage-limit/tree/v0.1.0) is not included.

## Troubleshooting

For GTK/Cairo errors, install the [quick-start packages](../README.md#quick-start), including `python3-gi-cairo`, and use system Python. Plain virtual environments may not see distro bindings. The panel launcher uses `/usr/bin/python3`; its `--check` can identify missing Ayatana imports before installation.

For missing panel icons, check the desktop's AppIndicators extension/support after imports pass. If Ayatana is installed only in the local fallback, plain Python test commands may need `GI_TYPELIB_PATH="$HOME/.local/share/usage-limit/typelibs"`; the panel launcher sets this path itself. For missing usage, confirm the CLI works as the same user or check Claude account eligibility, status-line execution, and snapshot age. For broken task links, check Codex Desktop's URL handler. If you moved the checkout, rerun the relevant installer.

Optional diagnostics: `USAGE_LIMIT_DEBUG=1 ./launch-usage-limit` writes `/tmp/usage_limit_debug.log`. Review and redact provider output, task titles, paths, and screenshots before sharing. Use [GitHub issues](https://github.com/mehiel-victor/usage-limit/issues) for reproducible problems and the [security policy](../SECURITY.md) for sensitive reports.
