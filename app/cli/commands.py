"""Slash commands for the RazaAI terminal.

Parsing is pure so it can be tested without a terminal. Commands that need the
agent's state (coding approvals, model report, digest) are forwarded to the
agent as a prompt, because the agent owns that state.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CommandResult:
    handled: bool
    action: str | None = None
    message: str | None = None
    prompt: str | None = None
    topic: str | None = None


# (command, description) in the order /help and the completion menu show them.
COMMANDS: tuple[tuple[str, str], ...] = (
    ("/help", "Show commands and keyboard shortcuts"),
    ("/clear", "Clear the screen and start a fresh conversation"),
    ("/status", "Model, context window, memory and workspace"),
    ("/tools", "List the tools RazaAI can use on this device"),
    ("/model", "Which model answers and why"),
    ("/workspace", "Show the coding workspace and project profile"),
    ("/approve", "Apply the pending code change and run the checks"),
    ("/reject", "Discard the pending code change"),
    ("/undo", "Restore the files from before the last applied change"),
    ("/checkpoint", "Commit the workspace on a raza/ branch [message]"),
    ("/digest", "Summarise this session and remember what mattered"),
    ("/audit", "Quick self-audit of RazaAI's own code (/audit full for all)"),
    ("/improvements", "Evidence-backed improvement opportunities (signals, history)"),
    ("/improve", "Build and verify a self-improvement candidate <topic> (needs RAZAAI_SELFOPS=1)"),
    ("/debug", "Show routing and tool diagnostics from the last turn"),
    ("/exit", "Quit RazaAI"),
)

# Forms of the commands above that take an argument, listed in /help.
SUBCOMMANDS: tuple[tuple[str, str], ...] = (
    ("/audit full", "Audit all of RazaAI's own code, not just the hot spots"),
    ("/improvements signals", "Outcome signals behind the improvement list"),
    ("/improvements history", "Improvement candidates built so far and their results"),
    ("/improve <topic>", "Build and verify a candidate for one topic"),
    ("/improve auto", "Pick the best-evidenced opportunity and build it"),
)

SHORTCUTS = (
    ("Enter", "send"),
    ("\\ then Enter, Alt+Enter or Ctrl+J", "new line"),
    ("Esc or Ctrl+C", "interrupt RazaAI while it is working"),
    ("Ctrl+C twice or Ctrl+D", "quit"),
    ("Up / Down, Ctrl+R", "history and history search"),
    ("Ctrl+L", "clear the screen"),
    ("! <command>", "run a shell command in the workspace"),
    ("/", "show commands"),
)


def help_text() -> str:
    lines = ["**RazaAI commands**", ""]
    lines += [f"- `{name}` : {description}" for name, description in COMMANDS]
    lines += [f"- `{name}` : {description}" for name, description in SUBCOMMANDS]
    lines += ["", "**Shortcuts**", ""]
    lines += [f"- `{keys}` : {description}" for keys, description in SHORTCUTS]
    lines += [
        "",
        "RazaAI works in the directory you start it from. Ask for a code change and it "
        "proposes a diff first: choose Yes to apply it and run the project's checks, or "
        "use `/approve`, `/reject` and `/undo`. Checks run under bubblewrap when it is installed.",
    ]
    return "\n".join(lines)


def parse_command(text: str) -> CommandResult:
    value = (text or "").strip()
    if not value.startswith("/"):
        return CommandResult(False)

    command = value.casefold()
    if command in {"/exit", "/quit", "/bye"}:
        return CommandResult(True, "quit")
    if command in {"/clear", "/reset", "/new"}:
        return CommandResult(True, "clear")
    if command == "/debug":
        return CommandResult(True, "debug")
    if command == "/status":
        return CommandResult(True, "status")
    if command == "/tools":
        return CommandResult(True, "tools")
    if command in {"/help", "/?"}:
        return CommandResult(True, "message", help_text())
    # Coding-session commands go to the agent, which owns the coworker state.
    if command == "/model":
        return CommandResult(True, "agent", prompt=value)
    if command in {"/approve", "/reject", "/undo", "/workspace"} or command.startswith("/checkpoint"):
        return CommandResult(True, "agent", prompt=value)
    if command in {"/audit", "/audit quick"}:
        return CommandResult(True, "agent", prompt="audit your code and report the findings")
    if command == "/audit full":
        return CommandResult(True, "agent", prompt="run a full audit of your code and report the findings")
    if command in {"/digest", "/summary"}:
        return CommandResult(
            True, "agent", prompt="summarize this session and remember what mattered"
        )
    if command in {"/improvements", "/improve discover"}:
        return CommandResult(True, "discover_improvements")
    if command == "/improvements signals":
        return CommandResult(True, "improvement_signals")
    if command == "/improvements history":
        return CommandResult(True, "improvement_history")
    if command == "/improve auto":
        return CommandResult(True, "improve_auto")
    if command == "/improve":
        return CommandResult(
            True,
            "message",
            "Usage: `/improve <topic>`, `/improve auto`, or `/improvements`.",
        )
    if command.startswith("/improve "):
        topic = value[len("/improve "):].strip()
        if not topic:
            return CommandResult(True, "message", "Usage: `/improve <topic or capability>`.")
        return CommandResult(True, "improve", topic=topic)
    return CommandResult(True, "message", f"Unknown command: `{value}`. Type `/help`.")


# Agent methods behind the self-improvement report commands.
AGENT_REPORTS = {
    "discover_improvements": "discover_self_improvements",
    "improvement_signals": "improvement_signal_report",
    "improvement_history": "improvement_history_report",
    "improve_auto": "run_auto_self_improvement",
    "improve": "run_self_improvement",
}
