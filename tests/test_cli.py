"""The Claude Code style terminal: commands, rendering, interrupts and print mode."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from rich.console import Console

from app.cli import render
from app.cli.commands import COMMANDS, parse_command
from app.cli.repl import Session, print_answer
from app.ollama_client import OllamaError
from app.tools.registry import ToolRegistry
from app.tools.result import ToolResult

ROOT = Path(__file__).resolve().parent.parent


class FakeRegistry:
    def __init__(self):
        self.observers = []
        self.selfops_enabled = False

    def execute(self, name, arguments=None):
        for observer in self.observers:
            observer("start", name, dict(arguments or {}))
        result = ToolResult(True, name, result={"target": "1.1.1.1", "packets_transmitted": 4,
                                                 "packets_received": 4, "rtt": {"avg_ms": 12.5}})
        for observer in self.observers:
            observer("end", name, result)
        return result

    def list_tools(self):
        return [{"name": "ping_host", "category": "network"}, {"name": "apply_self_patch", "category": "selfops"}]

    def is_self_modifying(self, name):
        return name == "apply_self_patch"


class FakeAgent:
    def __init__(self, reply="All good.", raise_with=None, use_tool=False):
        self.reply = reply
        self.raise_with = raise_with
        self.use_tool = use_tool
        self.messages = [{"role": "system", "content": "x"}]
        self.tools = FakeRegistry()
        self.asked = []

    def ask(self, prompt, on_stream=None, on_thinking=None):
        self.asked.append(prompt)
        self.messages.append({"role": "user", "content": prompt})
        if on_stream:
            on_stream("partial ")
        if self.use_tool:
            self.tools.execute("ping_host", {"target": "1.1.1.1"})
        if self.raise_with is not None:
            raise self.raise_with
        self.messages.append({"role": "assistant", "content": self.reply})
        return self.reply


def make_session(agent):
    buffer = io.StringIO()
    console = Console(file=buffer, width=100, force_terminal=False, color_system=None)
    return Session(agent, console=console, workspace=tempfile.gettempdir()), buffer


class CommandTests(unittest.TestCase):
    def test_every_listed_command_is_handled(self):
        for name, _description in COMMANDS:
            result = parse_command(name)
            self.assertTrue(result.handled, name)
            self.assertFalse((result.message or "").startswith("Unknown command"), name)

    def test_help_forms_with_arguments_are_handled(self):
        from app.cli.commands import SUBCOMMANDS, help_text

        for name, _description in SUBCOMMANDS:
            example = name.replace("<topic>", "dns")
            result = parse_command(example)
            self.assertTrue(result.handled, example)
            self.assertNotEqual(result.action, "message", example)
            self.assertIn(name, help_text())

    def test_actions(self):
        self.assertEqual(parse_command("/exit").action, "quit")
        self.assertEqual(parse_command("/clear").action, "clear")
        self.assertEqual(parse_command("/status").action, "status")
        self.assertEqual(parse_command("/tools").action, "tools")
        self.assertEqual(parse_command("/approve").prompt, "/approve")
        self.assertEqual(parse_command("/checkpoint fix dns").prompt, "/checkpoint fix dns")
        self.assertEqual(parse_command("/improve dns").topic, "dns")
        self.assertFalse(parse_command("ping 1.1.1.1").handled)
        self.assertIn("Unknown command", parse_command("/nope").message)
        self.assertIn("/approve", parse_command("/help").message)


class RenderTests(unittest.TestCase):
    def test_tool_call_and_summary(self):
        call = render.tool_call_text("ping_host", {"target": "1.1.1.1", "count": 4}).plain
        self.assertTrue(call.startswith(f"{render.BULLET} Ping(1.1.1.1"), call)
        ok = ToolResult(True, "ping_host", result={"packets_transmitted": 4, "packets_received": 3,
                                                   "rtt": {"avg_ms": 9.1}})
        self.assertEqual(render.summarize_result("ping_host", ok), "3/4 replies · avg 9.1 ms")
        failed = ToolResult(False, "ping_host", error="host unreachable")
        self.assertIn("Error: host unreachable", render.summarize_result("ping_host", failed))
        ports = ToolResult(True, "port_check", result={"ports": [{"port": 22, "state": "open"},
                                                                  {"port": 80, "state": "closed"}]})
        self.assertEqual(render.summarize_result("port_check", ports), "open: 22 of 2 ports")
        dns = ToolResult(True, "dns_lookup", result={"addresses": [{"family": "IPv4", "address": "10.42.7.19"},
                                                                    {"family": "IPv6", "address": "fd00::19"}]})
        self.assertEqual(render.summarize_result("dns_lookup", dns), "10.42.7.19, fd00::19")
        missing = ToolResult(True, "dns_lookup", result={"addresses": [], "error": "Name or service not known"})
        self.assertIn("Name or service not known", render.summarize_result("dns_lookup", missing))


class SessionTests(unittest.TestCase):
    def test_turn_shows_echo_tool_activity_and_reply(self):
        agent = FakeAgent(reply="Reachable.", use_tool=True)
        session, out = make_session(agent)
        self.assertTrue(session.handle("is 1.1.1.1 up?"))
        text = out.getvalue()
        self.assertIn("> is 1.1.1.1 up?", text)
        self.assertIn("Ping(1.1.1.1)", text)
        self.assertIn("4/4 replies · avg 12.5 ms", text)
        self.assertIn("Reachable.", text)
        # Text streamed before the tool call is kept, not lost.
        self.assertIn("partial", text)
        self.assertLess(text.index("Ping(1.1.1.1)"), text.index("Reachable."))

    def test_interrupt_restores_history(self):
        agent = FakeAgent(raise_with=KeyboardInterrupt())
        session, out = make_session(agent)
        before = list(agent.messages)
        session.handle("long question")
        self.assertIn("Interrupted", out.getvalue())
        self.assertEqual(agent.messages, before)

    def test_backend_error_is_reported(self):
        agent = FakeAgent(raise_with=OllamaError("connection refused"))
        session, out = make_session(agent)
        session.handle("hello")
        self.assertIn("Ollama error: connection refused", out.getvalue())

    def test_commands_without_the_model(self):
        agent = FakeAgent()
        session, out = make_session(agent)
        self.assertFalse(session.handle("/exit"))
        session.handle("/help")
        session.handle("/tools")
        session.handle("/debug")
        text = out.getvalue()
        self.assertIn("/approve", text)
        self.assertIn("ping_host", text)
        self.assertNotIn("apply_self_patch", text)  # locked self-modifying tools stay hidden
        self.assertEqual(agent.asked, [])

    def test_agent_commands_are_forwarded(self):
        agent = FakeAgent(reply="Nothing pending.")
        session, _out = make_session(agent)
        session.handle("/reject")
        self.assertEqual(agent.asked, ["/reject"])

    def test_shell_command(self):
        agent = FakeAgent()
        session, out = make_session(agent)
        session.handle("!echo raza-shell-ok")
        self.assertIn("raza-shell-ok", out.getvalue())
        self.assertEqual(agent.asked, [])

    def test_clear_with_factory_builds_a_fresh_agent(self):
        made = []

        def factory():
            made.append(FakeAgent())
            return made[-1]

        buffer = io.StringIO()
        session = Session(agent_factory=factory, console=Console(file=buffer, width=80, color_system=None))
        session.handle("/clear")
        self.assertEqual(len(made), 2)
        self.assertIs(session.agent, made[-1])
        self.assertIn(session._on_tool, made[-1].tools.observers)


    def test_report_commands_reach_the_agent_reports(self):
        class ReportAgent(FakeAgent):
            def discover_self_improvements(self):
                return "report: discover"

            def improvement_signal_report(self):
                return "report: signals"

            def improvement_history_report(self):
                return "report: history"

            def run_auto_self_improvement(self):
                return "report: auto"

            def run_self_improvement(self, topic):
                return f"report: improve {topic}"

        agent = ReportAgent()
        session, out = make_session(agent)
        for command in ("/improvements", "/improvements signals", "/improvements history",
                        "/improve auto", "/improve dns failover"):
            session.handle(command)
        text = out.getvalue()
        for expected in ("discover", "signals", "history", "auto", "improve dns failover"):
            self.assertIn(f"report: {expected}", text)
        self.assertEqual(agent.asked, [])

    def test_final_reply_replaces_the_streamed_draft(self):
        class RevisingAgent(FakeAgent):
            def ask(self, prompt, on_stream=None, on_thinking=None):
                on_stream("draft that the checks rejected")
                return "corrected answer"

        session, out = make_session(RevisingAgent())
        session.handle("hello")
        self.assertIn("corrected answer", out.getvalue())
        self.assertNotIn("draft that the checks rejected", out.getvalue())

    def test_model_is_warmed_in_the_background(self):
        import threading

        warmed = threading.Event()
        calls = []

        class Client:
            model = "raza"

            def warm(self, timeout):
                calls.append(timeout)
                warmed.set()

        agent = FakeAgent()
        agent.client = Client()
        session, _out = make_session(agent)
        thread = session.warm_in_background()
        thread.join(5)
        self.assertTrue(warmed.is_set())
        self.assertEqual(calls, [120.0])
        self.assertIsNone(make_session(FakeAgent())[0].warm_in_background())


    def test_ctrl_c_outside_a_turn_keeps_the_session(self):
        from unittest import mock

        agent = FakeAgent()
        session, out = make_session(agent)
        inputs = iter(["!sleep 30", "/exit"])

        class Prompt:
            def prompt(self, default=""):
                return next(inputs)

        with mock.patch.object(session, "_make_prompt_session", return_value=Prompt()), \
             mock.patch.object(session, "run_shell", side_effect=KeyboardInterrupt), \
             mock.patch.object(session, "warm_in_background"):
            self.assertEqual(session.loop(), 0)
        self.assertIn("Interrupted", out.getvalue())


class InterruptKeyTests(unittest.TestCase):
    def watch(self, interruptible, data):
        import threading
        import time
        from unittest import mock
        from app.cli import repl

        read_end, write_end = os.pipe()
        sent = []
        try:
            with mock.patch.object(repl.sys, "stdin", mock.Mock(fileno=lambda: read_end, isatty=lambda: True)), \
                 mock.patch.object(repl.signal, "pthread_kill", side_effect=lambda tid, sig: sent.append(sig)):
                watcher = repl._KeyWatcher(interruptible=interruptible)
                thread = threading.Thread(target=watcher._watch, daemon=True)
                thread.start()
                os.write(write_end, data)
                time.sleep(0.4)
                watcher._stop.set()
                thread.join(2)
        finally:
            os.close(read_end)
            os.close(write_end)
        return watcher, sent

    def test_ctrl_c_and_esc_interrupt_a_normal_turn(self):
        import signal

        for key in (b"\x03", b"\x1b"):
            watcher, sent = self.watch(True, key)
            self.assertTrue(watcher.fired)
            self.assertEqual(sent, [signal.SIGINT])

    def test_protected_turns_swallow_the_keys(self):
        watcher, sent = self.watch(False, b"\x03")
        self.assertFalse(watcher.fired)
        self.assertTrue(watcher.deferred)
        self.assertEqual(sent, [])

    def test_arrow_keys_do_not_interrupt(self):
        watcher, sent = self.watch(True, b"\x1b[A")
        self.assertFalse(watcher.fired)
        self.assertEqual(sent, [])

    def test_keys_typed_during_a_turn_are_kept(self):
        watcher, sent = self.watch(True, b"check port 22\x7f3\x1b[D")
        self.assertEqual(sent, [])
        self.assertEqual(watcher.typed, "check port 23")

    def test_type_ahead_prefills_the_next_prompt(self):
        from unittest import mock
        from app.cli import repl

        agent = FakeAgent()
        session, _out = make_session(agent)
        defaults = []
        inputs = iter(["first question", "/exit"])

        class Prompt:
            def prompt(self, default=""):
                defaults.append(default)
                return next(inputs)

        class Watcher:
            def __init__(self, interruptible=True):
                self.typed, self.deferred = "and then traceroute it", False

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch.object(session, "_make_prompt_session", return_value=Prompt()), \
             mock.patch.object(session, "warm_in_background"), mock.patch.object(repl, "_KeyWatcher", Watcher):
            session.loop()
        self.assertEqual(defaults, ["", "and then traceroute it"])

    def test_which_commands_are_protected(self):
        from app.cli.repl import is_protected

        self.assertTrue(is_protected("/approve"))
        self.assertTrue(is_protected("/checkpoint fix dns"))
        self.assertFalse(is_protected("/reject"))
        self.assertFalse(is_protected("why is dns slow?"))


class PipedInputTests(unittest.TestCase):
    def test_prompt_and_piped_text_are_combined(self):
        from app.main import PIPED_INPUT_LIMIT, combine_piped_input

        self.assertEqual(combine_piped_input("why?", ""), "why?")
        self.assertEqual(combine_piped_input("", "error: disk full\n"), "error: disk full")
        joined = combine_piped_input("what failed?", "line 1\nline 2")
        self.assertTrue(joined.startswith("what failed?\n\n```\nline 1"))
        long = "x" * (PIPED_INPUT_LIMIT + 500) + "THE END"
        cut = combine_piped_input("summarise", long)
        self.assertIn("[earlier input cut]", cut)
        self.assertIn("THE END", cut)
        self.assertLess(len(cut), PIPED_INPUT_LIMIT + 200)

    def test_idle_stdin_does_not_block_a_prompt(self):
        import time

        script = ("import sys, time; sys.argv=['raza']; from app import main as m; "
                  "t=time.monotonic(); text=m._read_stdin(wait=0.3); "
                  "print(repr(text), round(time.monotonic()-t, 1))")
        proc = subprocess.Popen([sys.executable, "-c", script], cwd=ROOT, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True)
        started = time.monotonic()
        line = proc.stdout.readline()  # stdin stays open and empty, like an idle ssh pipe
        proc.stdin.close()
        proc.wait(5)
        self.assertLess(time.monotonic() - started, 4)
        self.assertTrue(line.startswith("''"), line)


class PrintModeTests(unittest.TestCase):
    def test_answer_on_stdout(self):
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(print_answer(FakeAgent(reply="42"), "q", out=out, err=err), 0)
        self.assertEqual(out.getvalue(), "42\n")

    def test_error_exit_code(self):
        out, err = io.StringIO(), io.StringIO()
        code = print_answer(FakeAgent(raise_with=OllamaError("down")), "q", out=out, err=err)
        self.assertEqual(code, 1)
        self.assertIn("down", err.getvalue())
        self.assertEqual(out.getvalue(), "")


class RegistryObserverTests(unittest.TestCase):
    def test_observers_see_start_and_end_and_cannot_break_tools(self):
        registry = ToolRegistry()
        events = []
        registry.observers.append(lambda event, name, payload: events.append((event, name)))
        registry.observers.append(lambda *_: 1 / 0)
        result = registry.execute("subnet_calculator", {"network": "10.0.0.0/30"})
        self.assertTrue(result.success, result.error)
        self.assertEqual(events, [("start", "subnet_calculator"), ("end", "subnet_calculator")])


class LauncherTests(unittest.TestCase):
    def run_raza(self, *args, **env):
        environment = dict(os.environ, **env)
        environment.pop("RAZAAI_PROFILE", None)
        return subprocess.run([str(ROOT / "raza"), *args], capture_output=True, text=True,
                              env=environment, timeout=120)

    def test_version_and_help(self):
        self.assertIn("RazaAI", self.run_raza("--version").stdout)
        helped = self.run_raza("--help").stdout
        for word in ("raza doctor", "raza models", "raza update", "raza -p"):
            self.assertIn(word, helped)

    def test_config(self):
        with tempfile.TemporaryDirectory() as state:
            result = self.run_raza("config", RAZAAI_STATE_DIR=state)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["profile"], "jetson")
        self.assertEqual(data["model"], "raza")
        self.assertEqual(data["code_model"], "raza")
        self.assertEqual(data["context"], 8192)
        self.assertEqual(data["think"], "off")

    def test_print_mode_without_prompt(self):
        result = subprocess.run([str(ROOT / "raza"), "-p"], capture_output=True, text=True,
                                input="", timeout=120)
        self.assertEqual(result.returncode, 2)
        self.assertIn("nothing to answer", result.stderr)

    def test_workspace_defaults(self):
        from app.main import resolve_workspace

        cwd = os.getcwd()
        try:
            os.chdir(Path.home())
            self.assertIsNone(resolve_workspace(None))
            with tempfile.TemporaryDirectory() as temp:
                os.chdir(temp)
                self.assertEqual(resolve_workspace(None), Path(temp).resolve())
                self.assertEqual(resolve_workspace(temp), Path(temp).resolve())
        finally:
            os.chdir(cwd)


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.exit(0 if result.wasSuccessful() else 1)
