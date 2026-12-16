"""RazaAI feedback commands and version authority."""

from pathlib import Path

from app.config import APP_VERSION
from app.cli.commands import parse_command


def main():
    print("=" * 78)
    print("RazaAI Step 20.7.0 Commands + Version Authority")
    print("=" * 78)

    version_tuple = tuple(int(part) for part in APP_VERSION.split("."))
    assert version_tuple >= (20, 7, 0)
    print("[PASS] application version is at or beyond the completed 20.7.0 milestone")

    signals = parse_command("/improvements signals")
    history = parse_command("/improvements history")
    assert signals.handled and signals.action == "improvement_signals"
    assert history.handled and history.action == "improvement_history"
    print("[PASS] feedback signal/history slash commands are first-class actions")

    help_result = parse_command("/help")
    assert "/improvements signals" in help_result.message
    assert "/improvements history" in help_result.message
    assert "/improve auto" in help_result.message
    print("[PASS] /help exposes the complete adaptive improvement workflow")

    from app.agent.agent import RazaAgent
    from app.cli.commands import AGENT_REPORTS
    assert AGENT_REPORTS["improvement_signals"] == "improvement_signal_report"
    assert AGENT_REPORTS["improvement_history"] == "improvement_history_report"
    assert callable(getattr(RazaAgent, "improvement_signal_report", None))
    assert callable(getattr(RazaAgent, "improvement_history_report", None))
    print("[PASS] feedback signal and history commands reach the agent reports")

    from tests.run_offline import discover
    assert {'test_step20_7_1_feedback_commands_version', 'test_step20_7_0_feedback_loop'} <= set(discover())
    print("[PASS] the offline runner includes these regression checks")

    print()
    print("=" * 78)
    print("STEP 20.7.0 COMMANDS + VERSION AUTHORITY PASSED")
    print("=" * 78)


if __name__ == "__main__":
    main()
