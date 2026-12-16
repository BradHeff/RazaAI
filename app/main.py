"""Start a RazaAI session: interactive in a terminal, or one answer for scripts."""

from __future__ import annotations

import argparse
import io
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path


def resolve_workspace(path=None) -> Path | None:
    """The directory RazaAI may read and change. Defaults to the current one.

    Starting in the home directory or the filesystem root gives a conversation
    without a coding workspace, so file tools are never rooted over everything.
    """
    root = Path(path or os.getcwd()).expanduser().resolve()
    if not root.is_dir():
        raise SystemExit(f"raza: workspace is not a directory: {root}")
    if path is None and (root == Path.home().resolve() or root == Path(root.anchor)):
        return None
    return root


# Piped text shares an 8K context with the prompt, history and tool schemas.
PIPED_INPUT_LIMIT = 12_000


def combine_piped_input(prompt: str, piped: str) -> str:
    """Join a prompt with text piped into `raza`, like `cmd | claude -p "why?"`.

    Long input keeps its end, where logs and stack traces usually fail.
    """
    piped = (piped or "").strip()
    if not piped:
        return prompt
    if len(piped) > PIPED_INPUT_LIMIT:
        piped = "[earlier input cut]\n" + piped[-PIPED_INPUT_LIMIT:]
    if not prompt:
        return piped
    return f"{prompt}\n\n```\n{piped}\n```"


def _read_stdin(wait=None) -> str:
    """Read piped stdin; with `wait` seconds, return "" if nothing arrives."""
    if wait is not None:
        import select

        try:
            ready, _, _ = select.select([sys.stdin], [], [], wait)
        except (ValueError, OSError):  # not a selectable stream
            ready = [sys.stdin]
        if not ready:
            return ""
    return sys.stdin.read()


def _restore_conversation_model(agent):
    """Put the conversation model back if a coding turn switched models."""
    from .config import OLLAMA_MODEL

    client = getattr(agent, "client", None)
    if client is None or getattr(client, "model", None) == OLLAMA_MODEL:
        return
    try:
        switcher = getattr(client, "switch_model", None)
        if callable(switcher):
            switcher(OLLAMA_MODEL, unload_previous=True)
        else:
            client.model = OLLAMA_MODEL
        warm = getattr(client, "warm", None)
        if callable(warm):
            # 20 s restores the model or gives up; a wedged Ollama must not stall exit.
            warm(timeout=20.0)
    except Exception:  # noqa: BLE001 - exit cleanup must never block shutdown
        pass


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="raza", description="RazaAI terminal session")
    parser.add_argument("-p", "--print", dest="print_mode", action="store_true",
                        help="Answer the prompt on stdout and exit")
    parser.add_argument("-w", "--workspace", metavar="DIR", help="Project directory (default: current directory)")
    parser.add_argument("prompt", nargs="*", help="Optional first message")
    args = parser.parse_args(argv)

    workspace = resolve_workspace(args.workspace)
    prompt = " ".join(args.prompt).strip()
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if not sys.stdin.isatty():
        # With a prompt, an idle stdin (such as `ssh host raza -p "..."`) is not
        # input: wait briefly instead of blocking until EOF.
        prompt = combine_piped_input(prompt, _read_stdin(wait=1.0 if prompt else None))

    from .agent import RazaAgent
    from .config import state_dir

    def factory():
        # The agent logs start-up diagnostics on stdout; keep the terminal and
        # `-p` output clean unless RAZAAI_VERBOSE asks for them on stderr.
        captured = io.StringIO()
        with redirect_stdout(captured):
            agent = RazaAgent(workspace_root=workspace)
        if os.getenv("RAZAAI_VERBOSE") and captured.getvalue().strip():
            sys.stderr.write(captured.getvalue())
        return agent

    if args.print_mode or not interactive:
        if not prompt:
            print("raza: nothing to answer. Pass a prompt or pipe one in.", file=sys.stderr)
            return 2
        from .cli.repl import print_answer

        agent = factory()
        try:
            return print_answer(agent, prompt)
        finally:
            _restore_conversation_model(agent)

    from .cli.repl import Session

    session = Session(agent_factory=factory, workspace=workspace,
                      history_path=state_dir() / "cli_history")
    try:
        return session.loop(initial_prompt=prompt or None)
    finally:
        _restore_conversation_model(session.agent)


if __name__ == "__main__":
    raise SystemExit(main())
