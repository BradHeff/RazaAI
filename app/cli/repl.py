"""Inline terminal session for RazaAI, modelled on Claude Code.

The conversation scrolls in the terminal's own buffer, so it survives SSH
reconnects, copy and paste, and `tmux` scrollback. The agent runs on the main
thread, which keeps the tool deadline signal working and lets Esc or Ctrl+C
interrupt a turn. A key-listener thread and Rich's refresh thread handle the
display.
"""

from __future__ import annotations

import io
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from rich.console import Console, Group
from rich.live import Live
from rich.text import Text

from . import render
from .commands import AGENT_REPORTS, COMMANDS, parse_command

THINKING_VERBS = (
    "Cogitating", "Contemplating", "Deliberating", "Pondering", "Ruminating",
    "Inferring", "Deciphering", "Deducing", "Calculating", "Correlating",
    "Cross-referencing", "Untangling", "Reasoning", "Brewing", "Simmering",
    "Percolating", "Moseying", "Meandering", "Wibbling", "Scheming", "Plotting",
    "Outsmarting", "Calculating odds", "Reading the room", "Choosing our moment",
)
SPINNER = ("·", "✢", "✳", "✶", "✻", "✽", "✻", "✶", "✳", "✢")

# Commands that change files or Git state must not be cut off half way through.
PROTECTED_PROMPTS = {"/approve", "/undo", "/checkpoint"}


def is_protected(prompt: str | None) -> bool:
    words = str(prompt or "").split()
    return bool(words) and words[0].casefold() in PROTECTED_PROMPTS


class _WorkingView:
    """Live renderable: streamed text so far plus the spinner line."""

    def __init__(self, console: Console):
        self.console = console
        self.started = time.monotonic()
        self.text = ""
        self.chunks = 0
        self.thinking_chars = 0
        self.verb = random.choice(THINKING_VERBS)
        self._verb_at = self.started
        self.interruptible = True
        self.queued = None  # callable returning text typed during the turn

    def add_chunk(self, chunk: str) -> None:
        self.text += chunk
        self.chunks += 1

    def take_text(self) -> str:
        text, self.text = self.text, ""
        return text

    def __rich__(self):
        now = time.monotonic()
        if now - self._verb_at > 4.0:
            self.verb = random.choice(THINKING_VERBS)
            self._verb_at = now
        frame = SPINNER[int(now * 8) % len(SPINNER)]
        parts = []
        if self.text.strip():
            # Only the tail fits on screen; the full answer is printed as
            # Markdown into the scrollback when the turn ends.
            height = max(3, self.console.size.height - 4)
            lines = self.text.rstrip().splitlines()[-height:]
            preview = Text()
            preview.append(f"{render.BULLET} ", style="white")
            preview.append("\n  ".join(lines))
            parts.append(preview)
            parts.append(Text(""))
        parts.append(render.spinner_line(frame, self.verb, now - self.started, self.chunks, self.thinking_chars,
                                         interruptible=self.interruptible))
        queued = " ".join(self.queued().split()) if self.queued else ""
        if queued:
            parts.append(Text(f"  > {queued[-70:]}", style=render.DIM))
        return Group(*parts)


class _KeyWatcher:
    """Turn Esc or Ctrl+C into an interrupt of the main thread while a turn runs.

    For a protected turn (applying a change, undo, checkpoint) the keys are
    swallowed instead, because the terminal would otherwise deliver Ctrl+C as
    SIGINT straight to the half-finished write.
    """

    def __init__(self, interruptible: bool = True):
        self.enabled = sys.stdin.isatty() and os.name == "posix"
        self.interruptible = interruptible
        self.fired = False
        self.deferred = False
        self.typed = ""  # type-ahead, offered as the next prompt's text
        self._stop = threading.Event()
        self._thread = None
        self._saved = None
        self._main = threading.main_thread().ident

    def __enter__(self):
        if not self.enabled:
            return self
        import termios

        fd = sys.stdin.fileno()
        try:
            self._saved = termios.tcgetattr(fd)
            mode = termios.tcgetattr(fd)
            # No echo, no line buffering, and Ctrl+C arrives as a byte so this
            # thread can deliver the interrupt to the main thread itself.
            mode[3] &= ~(termios.ECHO | termios.ICANON | termios.ISIG)
            mode[6][termios.VMIN] = 0
            mode[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, mode)
        except (termios.error, OSError):
            self.enabled = False
            return self
        self._thread = threading.Thread(target=self._watch, name="raza-keys", daemon=True)
        self._thread.start()
        return self

    def _watch(self):
        import select

        fd = sys.stdin.fileno()
        while not self._stop.is_set():
            ready, _, _ = select.select([fd], [], [], 0.1)
            if not ready:
                continue
            data = os.read(fd, 64)
            if not data:
                continue
            escape_alone = data == b"\x1b"
            if b"\x03" in data or escape_alone:
                if not self.interruptible:
                    self.deferred = True
                    continue
                self.fired = True
                try:
                    signal.pthread_kill(self._main, signal.SIGINT)
                except (AttributeError, ProcessLookupError, OSError):
                    pass
                return
            self._type_ahead(data)

    _ESCAPES = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|O.|.)?")

    def _type_ahead(self, data: bytes):
        # Drop arrow keys and other escape sequences; keep the typed text.
        text = self._ESCAPES.sub("", data.decode("utf-8", "ignore"))
        for char in text:
            if char in "\x7f\b":
                self.typed = self.typed[:-1]
            elif char in "\r\n":
                self.typed += "\n"
            elif char.isprintable() or char == "\t":
                self.typed += char
        self.typed = self.typed[-2000:]

    def __exit__(self, *exc):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
        if self._saved is not None:
            import termios

            try:
                termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, self._saved)
            except (termios.error, OSError):
                pass
        return False


class Session:
    """One interactive RazaAI session in the current terminal."""

    def __init__(self, agent=None, *, agent_factory=None, console: Console | None = None,
                 workspace=None, history_path=None):
        if agent is None and agent_factory is None:
            raise ValueError("Session needs an agent or an agent factory")
        self._factory = agent_factory
        self.agent = agent if agent is not None else agent_factory()
        self.console = console or Console(file=sys.__stdout__, highlight=False, soft_wrap=False)
        self.workspace = Path(workspace).resolve() if workspace else None
        self.history_path = Path(history_path) if history_path else None
        self.debug_log: list[str] = []
        self._last_interrupt = 0.0
        self._prompt_session = None
        self._type_ahead = ""
        self._attach_tool_observer()

    # ------------------------------------------------------------------ setup

    def _attach_tool_observer(self):
        registry = getattr(self.agent, "tools", None)
        observers = getattr(registry, "observers", None)
        if isinstance(observers, list):
            observers.append(self._on_tool)

    def _settings(self):
        from .. import config

        client = getattr(self.agent, "client", None)
        return {
            "version": config.APP_VERSION,
            "model": getattr(client, "model", None) or config.OLLAMA_MODEL,
            "context": int(getattr(self.agent, "context_window", None) or config.OLLAMA_CONTEXT_WINDOW),
            "think": os.getenv("RAZAAI_THINK", config.PROFILE.think),
        }

    def print_banner(self):
        settings = self._settings()
        self.console.print(render.banner(version=settings["version"], model=settings["model"],
                                         context=settings["context"], think=settings["think"],
                                         workspace=self.workspace or os.getcwd()))
        self.console.print()

    # --------------------------------------------------------------- display

    _view: _WorkingView | None = None
    _live: Live | None = None

    def _on_tool(self, event, name, payload):
        live, view = self._live, self._view
        target = live.console if live is not None else self.console
        if event == "start":
            if view is not None:
                pending = view.take_text()
                if pending.strip():
                    target.print(render.assistant_message(pending.strip()))
                    target.print()
            target.print(render.tool_call_text(name, payload))
        elif event == "end":
            target.print(render.tool_result_text(name, payload))
            target.print()

    def _on_stream(self, chunk):
        if self._view is not None:
            self._view.add_chunk(str(chunk or ""))

    def _on_thinking(self, chunk):
        if self._view is not None:
            self._view.thinking_chars += len(str(chunk or ""))

    # ------------------------------------------------------------ agent turns

    def _call_agent(self, prompt: str):
        import inspect

        ask = self.agent.ask
        try:
            parameters = inspect.signature(ask).parameters
        except (TypeError, ValueError):
            parameters = {}
        kwargs = {}
        if "on_stream" in parameters:
            kwargs["on_stream"] = self._on_stream
        if "on_thinking" in parameters:
            kwargs["on_thinking"] = self._on_thinking
        return ask(prompt, **kwargs)

    def run_turn(self, prompt: str | None, *, report: str | None = None, topic: str | None = None,
                 interruptible: bool = True) -> str | None:
        """Run one agent turn with the live spinner. Returns the reply, or None."""
        messages = getattr(self.agent, "messages", None)
        snapshot = len(messages) if isinstance(messages, list) else None
        captured = io.StringIO()
        view = _WorkingView(self.console)
        view.interruptible = interruptible
        self._view = view
        reply, error, interrupted = None, None, False
        watcher = _KeyWatcher(interruptible=interruptible)
        view.queued = lambda: watcher.typed
        try:
            with Live(view, console=self.console, refresh_per_second=8, transient=True,
                      redirect_stdout=False, redirect_stderr=False) as live:
                self._live = live
                with watcher, redirect_stdout(captured), redirect_stderr(captured):
                    try:
                        if report is not None:
                            runner = getattr(self.agent, report, None)
                            if runner is None:
                                raise RuntimeError("This agent does not provide that report.")
                            reply = runner(topic) if topic is not None else runner()
                        else:
                            reply = self._call_agent(prompt)
                    except KeyboardInterrupt:
                        interrupted = True
                    except Exception as exc:  # noqa: BLE001 - shown to the user, never fatal
                        error = exc
        except KeyboardInterrupt:
            interrupted = True
        finally:
            self._live = None
            self._view = None
            if captured.getvalue().strip():
                self.debug_log.append(captured.getvalue().strip()[-12000:])
                self.debug_log = self.debug_log[-8:]

        if watcher.typed.strip():
            self._type_ahead = (self._type_ahead + watcher.typed).lstrip("\n")
        if watcher.deferred:
            self.console.print(Text("  Esc and Ctrl+C wait until a change has been applied or undone.",
                                    style=render.DIM))
        if interrupted:
            if snapshot is not None and isinstance(getattr(self.agent, "messages", None), list):
                del self.agent.messages[snapshot:]
            partial = view.take_text().strip()
            if partial:
                self.console.print(render.assistant_message(partial))
            line = Text("  ")
            line.append(f"{render.ELBOW}  ", style=render.DIM)
            line.append("Interrupted · tell RazaAI what to do instead", style="red")
            self.console.print(line)
            self.console.print()
            return None
        if error is not None:
            from ..ollama_client import OllamaError

            label = "Ollama error" if isinstance(error, OllamaError) else "Error"
            self.console.print(render.assistant_message(f"{label}: {error}", error=True))
            self.console.print()
            return None
        text = str(reply if reply is not None else "").strip()
        if text:
            self.console.print(render.assistant_message(text))
            self.console.print()
        return text

    # -------------------------------------------------------------- commands

    def _coworker(self):
        return getattr(self.agent, "workspace_coworker", None) or getattr(self.agent, "project_coworker", None)

    def _has_pending_change(self) -> bool:
        coworker = self._coworker()
        checker = getattr(coworker, "has_pending", None)
        try:
            return bool(checker()) if callable(checker) else False
        except Exception:  # noqa: BLE001
            return False

    def offer_approval(self):
        """Claude Code style choice after RazaAI proposes a code change."""
        if not self._has_pending_change() or not sys.stdin.isatty():
            return
        choice = select_option(
            "Apply this change and run the project's checks?",
            ["Yes, apply and verify", "No, discard it", "Not now (use /approve later)"],
        )
        if choice == 0:
            self.console.print(render.user_echo("/approve"))
            self.run_turn("/approve", interruptible=False)
        elif choice == 1:
            self.console.print(render.user_echo("/reject"))
            self.run_turn("/reject")

    def show_status(self):
        from ..runtime_health import format_memory_line

        settings = self._settings()
        client = getattr(self.agent, "client", None)
        loaded = ""
        try:
            loaded = ", ".join(sorted(client.loaded_models())) or "none"
        except Exception:  # noqa: BLE001
            loaded = "unknown (Ollama unreachable?)"
        usage = getattr(client, "last_usage", None) or {}
        rows = [
            ("Version", settings["version"]),
            ("Model", settings["model"]),
            ("Resident in Ollama", loaded),
            ("Context window", f"{settings['context']:,} tokens"),
            ("Last turn", f"{usage.get('prompt_tokens') or '?'} in · {usage.get('output_tokens') or '?'} out"),
            ("Thinking", settings["think"]),
            ("Workspace", str(self.workspace or "none (conversation only)")),
            ("Device", format_memory_line()),
        ]
        width = max(len(k) for k, _ in rows)
        for key, value in rows:
            line = Text(f"  {key.ljust(width)}  ", style=render.DIM)
            line.append(str(value))
            self.console.print(line)
        self.console.print()

    def show_tools(self):
        registry = getattr(self.agent, "tools", None)
        listing = getattr(registry, "list_tools", None)
        if not callable(listing):
            self.console.print(Text("  No tool registry is attached.", style=render.DIM))
            return
        blocked = getattr(registry, "is_self_modifying", lambda _n: False)
        locked = not getattr(registry, "selfops_enabled", False)
        groups: dict[str, list[str]] = {}
        for meta in listing():
            if not meta.get("model_exposed", True) or (locked and blocked(meta["name"])):
                continue
            groups.setdefault(meta.get("category") or "other", []).append(meta["name"])
        for category in sorted(groups):
            line = Text(f"  {category:<14}", style=f"bold {render.ACCENT}")
            line.append(", ".join(sorted(groups[category])))
            self.console.print(line)
        self.console.print()

    def show_debug(self):
        if not self.debug_log:
            self.console.print(Text("  No routing or tool diagnostics captured yet.", style=render.DIM))
        else:
            self.console.print(Text(self.debug_log[-1], style=render.DIM))
        self.console.print()

    def clear(self):
        self.console.clear()
        if self._factory is not None:
            self.agent = self._factory()
            self._attach_tool_observer()
        elif isinstance(getattr(self.agent, "messages", None), list):
            self.agent.messages.clear()
        self.print_banner()

    def run_shell(self, command: str):
        cwd = str(self.workspace or os.getcwd())
        self.console.print(render.tool_call_text("workspace_run_command", {"command": command}))
        try:
            proc = subprocess.run(["bash", "-lc", command], cwd=cwd, capture_output=True, text=True, timeout=300)
            output = (proc.stdout + (("\n" + proc.stderr) if proc.stderr.strip() else "")).rstrip()
            lines = output.splitlines()
            shown = lines[:200]
            body = Text()
            for index, line in enumerate(shown or ["(no output)"]):
                body.append(("  ⎿  " if index == 0 else "     ") + line + "\n",
                            style=render.DIM if proc.returncode == 0 else "red")
            if len(lines) > len(shown):
                body.append(f"     … {len(lines) - len(shown)} more lines\n", style=render.DIM)
            if proc.returncode:
                body.append(f"     exit code {proc.returncode}\n", style="red")
            self.console.print(body, end="")
        except subprocess.TimeoutExpired:
            self.console.print(Text("  ⎿  timed out after 300 seconds", style="red"))
        except OSError as exc:
            self.console.print(Text(f"  ⎿  {exc}", style="red"))
        self.console.print()

    def handle(self, text: str) -> bool:
        """Handle one submitted input. Returns False when the session should end."""
        text = (text or "").strip()
        if not text:
            return True
        if text.startswith("!"):
            command = text[1:].strip()
            if command:
                self.run_shell(command)
            return True
        command = parse_command(text)
        if command.handled:
            if command.action == "quit":
                return False
            if command.action == "clear":
                self.clear()
                return True
            self.console.print(render.user_echo(text))
            if command.action == "status":
                self.show_status()
            elif command.action == "tools":
                self.show_tools()
            elif command.action == "debug":
                self.show_debug()
            elif command.action == "message":
                self.console.print(render.assistant_message(command.message or ""))
                self.console.print()
            elif command.action == "agent":
                self.run_turn(command.prompt, interruptible=not is_protected(command.prompt))
                self.offer_approval()
            elif command.action in AGENT_REPORTS:
                self.run_turn(None, report=AGENT_REPORTS[command.action], topic=command.topic)
            return True
        self.console.print(render.user_echo(text))
        self.run_turn(text)
        self.offer_approval()
        return True

    # ------------------------------------------------------------- the loop

    def _make_prompt_session(self):
        from prompt_toolkit import PromptSession
        from prompt_toolkit.completion import Completer, Completion
        from prompt_toolkit.formatted_text import FormattedText
        from prompt_toolkit.history import FileHistory, InMemoryHistory
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.styles import Style

        class SlashCompleter(Completer):
            def get_completions(self, document, complete_event):
                text = document.text_before_cursor
                if not text.startswith("/") or " " in text:
                    return
                for name, description in COMMANDS:
                    if name.startswith(text.casefold()):
                        yield Completion(name, start_position=-len(text), display=name, display_meta=description)

        bindings = KeyBindings()

        @bindings.add("enter")
        def _submit(event):
            buffer = event.current_buffer
            # A trailing backslash continues the message on a new line.
            if buffer.document.text_before_cursor.endswith("\\"):
                buffer.delete_before_cursor(1)
                buffer.insert_text("\n")
                return
            state = buffer.complete_state
            if state and state.completions:
                chosen = state.current_completion or state.completions[0]
                typed = buffer.document.text_before_cursor
                if chosen.text != typed:
                    # "/he" + Enter runs /help, as Claude Code does.
                    buffer.apply_completion(chosen)
            buffer.validate_and_handle()

        @bindings.add("escape", "enter")
        @bindings.add("c-j")
        def _newline(event):
            event.current_buffer.insert_text("\n")

        @bindings.add("c-l")
        def _clear(event):
            event.app.renderer.clear()

        history = InMemoryHistory()
        if self.history_path is not None:
            try:
                self.history_path.parent.mkdir(parents=True, exist_ok=True)
                history = FileHistory(str(self.history_path))
            except OSError:
                pass

        style = Style.from_dict({
            "rule": "#5a655d",
            "prompt": "bold",
            "bottom-toolbar": "noreverse #7d8a81 bg:default",
            "completion-menu.completion": "bg:#1b2420 #c8d6cc",
            "completion-menu.completion.current": "bg:#4a8b3b #ffffff",
            "completion-menu.meta.completion": "bg:#1b2420 #7d8a81",
            "completion-menu.meta.completion.current": "bg:#4a8b3b #ffffff",
        })

        def message():
            width = shutil.get_terminal_size((80, 24)).columns
            return FormattedText([("class:rule", "─" * width + "\n"), ("class:prompt", "> ")])

        def toolbar():
            width = shutil.get_terminal_size((80, 24)).columns
            settings = self._settings()
            usage = getattr(getattr(self.agent, "client", None), "last_usage", None) or {}
            used = usage.get("prompt_tokens")
            right = f"{settings['model']}" + (f" · {used:,}/{settings['context']:,} ctx" if isinstance(used, int) else "")
            left = "  ? /help · ! shell · esc to interrupt"
            if self._has_pending_change():
                left = "  ● change waiting: /approve or /reject"
            gap = max(1, width - len(left) - len(right) - 2)
            return FormattedText([("class:rule", "─" * width + "\n"), ("", left + " " * gap + right)])

        return PromptSession(
            message=message,
            bottom_toolbar=toolbar,
            completer=SlashCompleter(),
            complete_while_typing=True,
            history=history,
            key_bindings=bindings,
            multiline=True,
            style=style,
            erase_when_done=True,
            enable_history_search=False,
            prompt_continuation=lambda width, line_number, is_soft_wrap: "  ",
        )

    def warm_in_background(self):
        """Start loading the model while the technician types the first message."""
        warm = getattr(getattr(self.agent, "client", None), "warm", None)
        if not callable(warm):
            return None

        def run():
            try:
                warm(timeout=120.0)
            except Exception:  # noqa: BLE001 - the first turn reports a real failure
                pass

        thread = threading.Thread(target=run, name="raza-warm", daemon=True)
        thread.start()
        return thread

    def loop(self, initial_prompt: str | None = None) -> int:
        self.print_banner()
        self.warm_in_background()
        if initial_prompt:
            try:
                if not self.handle(initial_prompt):
                    return 0
            except KeyboardInterrupt:
                self.console.print(Text("  Interrupted", style="red"))
                self.console.print()
        self._prompt_session = self._make_prompt_session()
        while True:
            try:
                queued, self._type_ahead = self._type_ahead.rstrip("\n"), ""
                text = self._prompt_session.prompt(default=queued)
            except KeyboardInterrupt:
                now = time.monotonic()
                if now - self._last_interrupt < 2.0:
                    return 0
                self._last_interrupt = now
                self.console.print(Text("  Press Ctrl+C again to exit", style=render.DIM))
                continue
            except EOFError:
                return 0
            try:
                if not self.handle(text):
                    return 0
            except KeyboardInterrupt:
                # Outside an agent turn (a `!` command, /status, the approval
                # choice): stop that step and keep the session.
                self.console.print(Text("  Interrupted", style="red"))
                self.console.print()


# ---------------------------------------------------------------------------
# Small inline selector


def select_option(question: str, options: list[str], default: int = 0) -> int | None:
    """Arrow-key or number selection, drawn inline. Returns the index or None."""
    from prompt_toolkit.application import Application
    from prompt_toolkit.formatted_text import FormattedText
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import Layout
    from prompt_toolkit.layout.containers import Window
    from prompt_toolkit.layout.controls import FormattedTextControl

    state = {"index": default}
    bindings = KeyBindings()

    def text():
        fragments = [("bold", f"  {question}\n\n")]
        for index, option in enumerate(options):
            selected = index == state["index"]
            pointer = "❯ " if selected else "  "
            fragments.append(("#4a8b3b bold" if selected else "", f"  {pointer}{index + 1}. {option}\n"))
        fragments.append(("#7d8a81", "\n  Enter to select · Esc to decide later"))
        return FormattedText(fragments)

    @bindings.add("up")
    def _up(event):
        state["index"] = (state["index"] - 1) % len(options)

    @bindings.add("down")
    @bindings.add("tab")
    def _down(event):
        state["index"] = (state["index"] + 1) % len(options)

    @bindings.add("enter")
    def _enter(event):
        event.app.exit(result=state["index"])

    @bindings.add("escape")
    @bindings.add("c-c")
    def _cancel(event):
        event.app.exit(result=None)

    for number in range(1, min(len(options), 9) + 1):
        @bindings.add(str(number))
        def _pick(event, number=number):
            event.app.exit(result=number - 1)

    app = Application(layout=Layout(Window(FormattedTextControl(text), always_hide_cursor=True)),
                      key_bindings=bindings, full_screen=False, erase_when_done=True)
    try:
        return app.run()
    except (KeyboardInterrupt, EOFError):
        return None


# ---------------------------------------------------------------------------
# Non-interactive use


def print_answer(agent, prompt: str, *, out=None, err=None) -> int:
    """Answer one prompt on stdout, like `claude -p`. Diagnostics go to stderr."""
    out = out or sys.stdout
    err = err or sys.stderr
    captured = io.StringIO()
    try:
        with redirect_stdout(captured):
            reply = agent.ask(prompt)
    except KeyboardInterrupt:
        err.write("Interrupted.\n")
        return 130
    except Exception as exc:  # noqa: BLE001
        if captured.getvalue().strip() and os.getenv("RAZAAI_VERBOSE"):
            err.write(captured.getvalue())
        err.write(f"raza: {exc}\n")
        return 1
    if captured.getvalue().strip() and os.getenv("RAZAAI_VERBOSE"):
        err.write(captured.getvalue())
    out.write(str(reply or "").rstrip() + "\n")
    out.flush()
    return 0

