"""raza launcher, workspace banner, and version authority."""

from pathlib import Path

from app.config import APP_VERSION
from app.cli.commands import parse_command


def main():
    print("=" * 78)
    print("RazaAI Step 20.7.2 Coding Workspace UX")
    print("=" * 78)

    assert tuple(int(part) for part in APP_VERSION.split(".")) >= (20, 7, 2)
    print("[PASS] application version is at or beyond the 20.7.2 workspace milestone")

    import os
    import subprocess
    import tempfile
    from app.main import resolve_workspace

    with tempfile.TemporaryDirectory() as project:
        previous = os.getcwd()
        os.chdir(project)
        try:
            assert resolve_workspace() == Path(project).resolve()
        finally:
            os.chdir(previous)
        assert resolve_workspace(project) == Path(project).resolve()
    home = os.getcwd()
    os.chdir(Path.home())
    try:
        assert resolve_workspace() is None
    finally:
        os.chdir(home)
    print("[PASS] raza uses the directory it starts in as the coding workspace (never $HOME or /)")

    launcher = Path("raza")
    assert os.access(launcher, os.X_OK)
    result = subprocess.run(["bash", "-n", str(launcher)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "-m app.launcher" in launcher.read_text(encoding="utf-8")
    install = Path("install.sh").read_text(encoding="utf-8")
    assert '$HOME/.local/bin/raza' in install
    print("[PASS] install.sh puts the single raza command on PATH")

    from app.cli import render
    from rich.console import Console
    import io
    buffer = io.StringIO()
    Console(file=buffer, width=100, color_system=None).print(
        render.banner(version=APP_VERSION, model="raza", context=8192, think="off", workspace="/srv/project"))
    assert "/srv/project" in buffer.getvalue()
    print("[PASS] the active coding directory is shown when the session starts")

    agent = Path("app/agent/agent.py").read_text(encoding="utf-8")
    assert "RAZAAI CODING WORKSPACE" in agent
    assert "Work as a coding coworker" in agent
    assert "workspace_write_file" in agent
    assert "workspace_run_command" in agent
    assert "full infrastructure/playbook/self-repair prompt is irrelevant" in agent
    print("[PASS] coworker mode has a compact create/edit/verify contract")

    help_result = parse_command("/help")
    assert help_result.handled
    assert "works in the directory you start it from" in str(help_result.message)
    print("[PASS] /help advertises coding coworker mode")

    print()
    print("=" * 78)
    print("STEP 20.7.2 CODING WORKSPACE UX PASSED")
    print("=" * 78)


if __name__ == "__main__":
    main()
