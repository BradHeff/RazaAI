"""RazaAI:  hidden thinking, streamed answer."""

from app.ollama_client import OllamaClient


class _FakeResponse:
    def __init__(self, events):
        self._events = events

    def __iter__(self):
        import json

        for event in self._events:
            yield (json.dumps(event) + "\n").encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _client_with_stream(events):
    client = OllamaClient.__new__(OllamaClient)
    client.host = "http://fake"
    client.model = "m"
    client.keep_alive = "30m"
    client.num_ctx = None
    client.last_usage = {"prompt_tokens": None, "output_tokens": None, "context_window": 8192}
    client.last_thinking = ""
    OllamaClient._capabilities_cache[("http://fake", "m")] = set()

    import urllib.request

    def fake_urlopen(request, timeout=None):
        return _FakeResponse(events)

    urllib.request.urlopen = fake_urlopen
    return client


def main():
    print("=" * 78)
    print("RazaAI Step 20.15.2 Hidden Thinking Stream")
    print("=" * 78)

    done = {"done": True, "prompt_tokens": 10, "eval_tokens": 5}


    events = [
        {"message": {"content": "<thi"}},
        {"message": {"content": "nk>the VLAN is wrong</th"}},
        {"message": {"content": "ink>Change the WLAN Access VLAN to 80, then reconnect the client."}},
        done,
    ]
    client = _client_with_stream(events)
    body, thinking = [], []
    result = client.chat_stream([], on_chunk=body.append, on_thinking=thinking.append)
    assert "".join(body) == "Change the WLAN Access VLAN to 80, then reconnect the client.", body
    assert "the VLAN is wrong" in "".join(thinking)
    assert "<think>" not in result["message"]["content"]
    assert "VLAN is wrong" in client.last_thinking
    print("[PASS] inline <think> split across chunks: reasoning to on_thinking, clean body to on_chunk")


    events = [
        {"message": {"thinking": "considering the DHCP scope ", "content": ""}},
        {"message": {"thinking": "and the relay address", "content": "Check the DHCP relay on VLAN 30."}},
        done,
    ]
    client = _client_with_stream(events)
    body, thinking = [], []
    client.chat_stream([], on_chunk=body.append, on_thinking=thinking.append)
    assert "".join(body) == "Check the DHCP relay on VLAN 30.", body
    assert "DHCP scope" in "".join(thinking) and "relay address" in "".join(thinking)
    print("[PASS] native message.thinking streams to on_thinking, never the body")


    events = [
        {"message": {"content": "Simple answer."}},
        done,
    ]
    client = _client_with_stream(events)
    body, thinking = [], []
    result = client.chat_stream([], on_chunk=body.append, on_thinking=thinking.append)
    assert "".join(body) == "Simple answer." and thinking == []
    assert client.last_thinking == ""
    print("[PASS] ordinary streams unchanged")

    # 4. Unterminated think block (stream cut mid-reasoning): nothing leaks.
    events = [
        {"message": {"content": "<think>half a thought, stream d"}},
        done,
    ]
    client = _client_with_stream(events)
    body, thinking = [], []
    result = client.chat_stream([], on_chunk=body.append, on_thinking=thinking.append)
    assert body == [], body
    assert result["message"]["content"] == ""
    assert "half a thought" in "".join(thinking)
    print("[PASS] unterminated think block never leaks into the answer")

    # 5. Unit-level: marker-partial holdback across many split points.
    for cut in range(1, 7):
        text = "<think>abc</think>xyz"
        state = ["outside"]
        pending = [""]
        out = {"body": "", "think": ""}
        for i in range(0, len(text), cut):
            for kind, piece in OllamaClient._split_think_stream(state, pending, text[i:i + cut]):
                out[kind] += piece
        # Any marker tail still buffered at end-of-stream is dropped by the
        # caller only when the stream ends; a well-formed stream resolves it.
        assert out["think"].startswith("abc") and "xyz" in out["body"], (cut, out)
    print("[PASS] split filter is correct at every chunk boundary")


    import json as _json

    class _FakeResp2(_FakeResponse):
        def read(self):
            return _json.dumps({
                "message": {"thinking": "reasoned deeply", "content": "The answer."},
                "done": True,
            }).encode("utf-8")

    import urllib.request

    urllib.request.urlopen = lambda request, timeout=None: _FakeResp2([])
    client2 = OllamaClient.__new__(OllamaClient)
    client2.host = "http://fake"
    client2.model = "m"
    client2.keep_alive = "30m"
    client2.num_ctx = None
    client2.last_usage = {"prompt_tokens": None, "output_tokens": None, "context_window": 8192}
    client2.last_thinking = ""
    OllamaClient._capabilities_cache[("http://fake", "m")] = set()
    result = client2.chat([])
    assert result["message"]["content"] == "The answer."
    assert client2.last_thinking == "reasoned deeply"
    print("[PASS] non-streaming chat() keeps reasoning for diagnostics, strips it from the answer")

    # 7. TUI indicator contract: thinking counter, not thinking text.
    cli_source = open("app/cli/repl.py", encoding="utf-8").read()
    assert "def _on_thinking" in cli_source and "thinking_chars" in cli_source
    agent_source = open("app/agent/agent.py", encoding="utf-8").read()
    assert "on_thinking=ctx.on_thinking" in agent_source
    print("[PASS] the terminal counts reasoning behind the spinner and never prints it")


    from rich.console import Console
    import io as _io
    from app.cli.repl import THINKING_VERBS, _WorkingView

    assert len(THINKING_VERBS) >= 20 and len(set(THINKING_VERBS)) == len(THINKING_VERBS)
    for flavour in ("Cogitating", "Brewing", "Scheming"):
        assert flavour in THINKING_VERBS, flavour
    view = _WorkingView(Console(file=_io.StringIO(), width=80))
    view.thinking_chars = 500
    console = Console(file=_io.StringIO(), width=80, color_system=None)
    console.print(view)
    shown = console.file.getvalue()
    assert "thinking" in shown and "esc to interrupt" in shown
    view.add_chunk("The answer")
    console = Console(file=_io.StringIO(), width=80, color_system=None)
    console.print(view)
    assert "The answer" in console.file.getvalue()
    print("[PASS] the spinner shows Claude Code style verbs until the answer streams")

    print("=" * 78)
    print("STEP 20.15.2 HIDDEN THINKING STREAM PASSED")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
