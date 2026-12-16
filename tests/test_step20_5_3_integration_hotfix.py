"""RazaAI TUI/import + slash-command integration hotfix."""

from pathlib import Path
from app.config import OLLAMA_CONTEXT_WINDOW
from app.cli.commands import parse_command


def main():
    print("=" * 76)
    print("RazaAI Step 20.5.3 Integration Hotfix")
    print("=" * 76)

    assert isinstance(OLLAMA_CONTEXT_WINDOW, int) and OLLAMA_CONTEXT_WINDOW > 0

    import io
    from types import SimpleNamespace
    from rich.console import Console
    from app.cli.repl import Session
    agent = SimpleNamespace(messages=[], tools=None, client=None)
    session = Session(agent, console=Console(file=io.StringIO()), workspace=None)
    assert session._settings()["context"] == OLLAMA_CONTEXT_WINDOW
    print("[PASS] the CLI status falls back to the configured context window")

    improve = parse_command("/improve NPS EAP WiFi troubleshooting")
    assert improve.handled
    assert improve.action == "improve"
    assert improve.topic == "NPS EAP WiFi troubleshooting"
    assert improve.prompt is None
    print("[PASS] /improve uses the first-class controlled workflow contract")

    reasoning = Path(
        "tests/test_step20_5_reasoning_memory_commands.py"
    ).read_text(encoding="utf-8")
    assert 'assert improve.action == "agent"' not in reasoning
    assert 'assert improve.action == "improve"' in reasoning
    assert 'assert improve.prompt is None' in reasoning
    print("[PASS] legacy Step20.5 prompt-rewrite assertions are removed")

    print()
    print("=" * 76)
    print("STEP 20.5.3 INTEGRATION HOTFIX PASSED")
    print("=" * 76)


if __name__ == "__main__":
    main()
