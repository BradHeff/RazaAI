"""Rich renderables for the RazaAI terminal: banner, messages and tool activity."""

from __future__ import annotations

import json
import os
from pathlib import Path

from rich.console import Group
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

ACCENT = "#4a8b3b"
DIM = "grey50"
BULLET = "⏺"
ELBOW = "⎿"

# Short display names, in the style of Claude Code's Read(...) / Bash(...) lines.
TOOL_LABELS = {
    "workspace_read_file": "Read",
    "workspace_write_file": "Write",
    "workspace_patch_file": "Update",
    "workspace_list": "List",
    "workspace_search": "Search",
    "workspace_mkdir": "Mkdir",
    "workspace_run_command": "Bash",
    "workspace_git_status": "GitStatus",
    "workspace_git_diff": "GitDiff",
    "workspace_status": "Workspace",
    "search_web": "WebSearch",
    "fetch_web_page": "WebFetch",
    "search_knowledge": "Knowledge",
    "remember_memory": "Remember",
    "search_memory": "Recall",
    "ping_host": "Ping",
    "dns_lookup": "DNS",
    "port_check": "PortCheck",
    "traceroute": "Traceroute",
    "http_check": "HTTPCheck",
    "subnet_calculator": "Subnet",
    "lan_neighbors": "Neighbours",
    "lan_scan": "LANScan",
    "wifi_scan": "WiFi",
    "get_system_info": "System",
    "get_network_interfaces": "Interfaces",
    "get_ip_configuration": "IPConfig",
    "get_routing_table": "Routes",
    "create_document": "Document",
}

# The most telling argument to show for each tool; others are joined compactly.
_PRIMARY_ARGS = ("path", "file", "target", "host", "hostname", "url", "query", "command",
                 "network", "cidr", "pattern", "interface", "topic", "title")


def tool_label(name: str) -> str:
    return TOOL_LABELS.get(name, name)


def _short(value, limit=60) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def tool_call_text(name: str, arguments: dict | None) -> Text:
    """`⏺ Ping(1.1.1.1)` for one tool call."""
    arguments = dict(arguments or {})
    primary = next((k for k in _PRIMARY_ARGS if arguments.get(k) not in (None, "")), None)
    if primary is not None:
        shown = _short(arguments.pop(primary))
        extra = ", ".join(f"{k}: {_short(v, 24)}" for k, v in arguments.items() if v not in (None, "", [], {}))
        inner = shown + (f", {extra}" if extra else "")
    else:
        inner = ", ".join(f"{k}: {_short(v, 24)}" for k, v in arguments.items() if v not in (None, "", [], {}))
    line = Text()
    line.append(f"{BULLET} ", style=ACCENT)
    line.append(tool_label(name), style="bold")
    line.append(f"({_short(inner, 90)})", style=None)
    return line


def _plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def summarize_result(name: str, result) -> str:
    """One-line human summary of a ToolResult, shown under the call."""
    if result is None:
        return "no result"
    if not getattr(result, "success", False):
        return f"Error: {_short(getattr(result, 'error', '') or 'failed', 140)}"
    data = getattr(result, "result", None)
    seconds = getattr(result, "execution_time", 0.0) or 0.0
    took = f" · {seconds:.1f}s" if seconds >= 1 else ""
    try:
        if isinstance(data, dict):
            if name == "ping_host":
                rtt = (data.get("rtt") or {}).get("avg_ms")
                got = data.get("packets_received")
                sent = data.get("packets_transmitted")
                if sent is not None:
                    return f"{got}/{sent} replies" + (f" · avg {rtt} ms" if rtt is not None else "") + took
            if name == "dns_lookup":
                if data.get("error") and not data.get("addresses"):
                    return f"Error: {_short(data['error'], 140)}"
                addresses = [a.get("address") if isinstance(a, dict) else a for a in data.get("addresses") or []]
                shown = ", ".join(str(a) for a in addresses[:4] if a)
                more = f" (+{len(addresses) - 4})" if len(addresses) > 4 else ""
                return (shown + more if shown else "no addresses") + took
            if name == "port_check":
                ports = data.get("ports") or []
                opened = [str(p["port"]) for p in ports if p.get("state") == "open"]
                return (f"open: {', '.join(opened)}" if opened else "no open ports") + f" of {_plural(len(ports), 'port')}" + took
            if name == "http_check":
                parts = [str(data.get("status") or data.get("error") or "no response")]
                if data.get("elapsed_ms") is not None:
                    parts.append(f"{data['elapsed_ms']} ms")
                cert = data.get("certificate") or {}
                if cert.get("days_remaining") is not None:
                    parts.append(f"cert {cert['days_remaining']} days left")
                return " · ".join(parts) + took
            if name == "traceroute":
                hops = data.get("hops") or []
                return f"{_plural(len(hops), 'hop')}" + (" · reached" if data.get("reached") else "") + took
            if name in {"lan_scan", "lan_neighbors"}:
                hosts = data.get("hosts") or data.get("neighbors") or []
                return f"{_plural(len(hosts), 'host')} found" + took
            if name == "wifi_scan":
                return f"{_plural(len(data.get('networks') or []), 'network')}" + took
            if name == "subnet_calculator":
                return f"{data.get('network')} · {data.get('usable_hosts')} usable hosts"
            if name == "workspace_read_file":
                text = data.get("content") or data.get("text") or ""
                return f"Read {_plural(len(str(text).splitlines()), 'line')}" + took
            if name == "search_web":
                return f"{_plural(len(data.get('results') or []), 'result')}" + took
            if data.get("error"):
                return f"Error: {_short(data['error'], 140)}"
        if isinstance(data, list):
            return f"{_plural(len(data), 'item')}" + took
    except Exception:  # noqa: BLE001 - a summary must never break the display
        pass
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str)
    first = next((line for line in str(text).splitlines() if line.strip()), "done")
    return _short(first, 110) + took


def tool_result_text(name: str, result) -> Text:
    line = Text("  ")
    line.append(f"{ELBOW}  ", style=DIM)
    ok = bool(getattr(result, "success", False))
    line.append(summarize_result(name, result), style=DIM if ok else "red")
    return line


def assistant_message(text: str, *, error: bool = False):
    """`⏺ <markdown>` with a hanging indent, like Claude Code's replies."""
    grid = Table.grid(padding=(0, 1))
    grid.add_column(width=1, no_wrap=True)
    grid.add_column(ratio=1)
    body = Text(text, style="red") if error else Markdown(text or "", code_theme="monokai")
    grid.add_row(Text(BULLET, style="red" if error else "white"), body)
    return grid


def user_echo(text: str) -> Text:
    echo = Text()
    for index, line in enumerate(str(text).splitlines() or [""]):
        echo.append(("> " if index == 0 else "  ") + line + "\n", style=DIM)
    echo.rstrip()
    return echo


def _home_relative(path) -> str:
    try:
        resolved = Path(path).resolve()
        home = Path.home().resolve()
        return "~/" + str(resolved.relative_to(home)) if resolved != home and home in resolved.parents else str(resolved)
    except Exception:  # noqa: BLE001
        return str(path)


def banner(*, version: str, model: str, context: int, workspace, think: str):
    title = Text()
    title.append("✻ ", style=ACCENT)
    title.append("Welcome to RazaAI", style="bold")
    title.append(f"  v{version}", style=DIM)
    lines = [
        title,
        Text(""),
        Text("  /help for help · /status for the device · ! for a shell command", style=DIM),
        Text(""),
        Text(f"  cwd: {_home_relative(workspace or os.getcwd())}", style=DIM),
        Text(f"  model: {model} · {context:,} token context · thinking {think}", style=DIM),
    ]
    return Panel(Group(*lines), border_style=ACCENT, expand=False, padding=(0, 2))


def spinner_line(frame: str, verb: str, seconds: float, tokens: int, thinking_chars: int,
                 interruptible: bool = True) -> Text:
    line = Text()
    line.append(f"{frame} ", style=ACCENT)
    line.append(f"{verb}…", style=f"bold {ACCENT}")
    details = [f"{int(seconds)}s"]
    if tokens:
        details.append(f"↓ {tokens:,} tokens")
    if thinking_chars:
        details.append("thinking")
    details.append("esc to interrupt" if interruptible else "applying, please wait")
    line.append(f" ({' · '.join(details)})", style=DIM)
    return line
