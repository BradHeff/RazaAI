"""`raza`: the one command for RazaAI on the Jetson.

    raza                     start a session in the current directory
    raza "question"          start a session with a first message
    raza -p "question"       print one answer and exit (scripts, pipes)
    raza doctor              check the device, Ollama and the model
    raza config              show effective settings without secrets
    raza models [--from X]   build the `raza` model in Ollama
    raza update              pull the latest code and dependencies
    raza learn               review incident learning and refresh knowledge
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .profiles import JETSON

SUBCOMMANDS = ("doctor", "config", "models", "update", "learn")
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def configure(profile=JETSON):
    """Set profile defaults before importing application modules."""
    os.environ["RAZAAI_PROFILE"] = profile.name
    root = Path(os.getenv("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "razaai"
    os.environ.setdefault("RAZAAI_STATE_DIR", str(root))


def setup_models(profile=JETSON, source=None, runner=subprocess.run):
    """Create the `raza` tag from the profile's base model, a tag or a local GGUF."""
    from .config import OLLAMA_HOST

    env = dict(os.environ, OLLAMA_HOST=OLLAMA_HOST)
    base = source or profile.base_model
    if any(c in base for c in "\n\r"):
        raise ValueError("Model source must be a single tag or GGUF path")
    local = Path(base).expanduser()
    if local.is_file():
        base = json.dumps(str(local.resolve()))
    elif runner(["ollama", "show", base], env=env, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL).returncode:
        runner(["ollama", "pull", base], env=env, check=True)
    with tempfile.TemporaryDirectory(prefix="raza-model-") as temp:
        path = Path(temp) / "Modelfile"
        path.write_text(profile.modelfile(base), encoding="utf-8")
        runner(["ollama", "create", profile.model, "-f", str(path)], env=env, check=True)
    print(f"Ready: {profile.model} (from {source or profile.base_model})")
    if source:
        print("Update MODEL_LINEAGE['raza'] in app/config.py so RazaAI describes this model correctly.")
    return 0


def update(runner=subprocess.run):
    """Fast-forward the checkout and refresh Python dependencies."""
    if not (PROJECT_ROOT / ".git").exists():
        print(f"raza: {PROJECT_ROOT} is not a git checkout; reinstall with install.sh.", file=sys.stderr)
        return 1
    python = str(PROJECT_ROOT / ".venv/bin/python")
    steps = [
        ["git", "-C", str(PROJECT_ROOT), "pull", "--ff-only"],
        [python, "-m", "pip", "install", "-q", "-r", str(PROJECT_ROOT / "requirements.txt")],
        [python, "-m", "scripts.upgrade_cleanup"],
    ]
    for step in steps:
        if runner(step, cwd=PROJECT_ROOT).returncode:
            print(f"raza: '{' '.join(step[:4])} …' failed", file=sys.stderr)
            return 1
    print("RazaAI is up to date. Run `raza models` if the default model changed.")
    return 0


def show_config():
    from . import config

    print(json.dumps({
        "profile": config.PROFILE.name,
        "model": config.OLLAMA_MODEL,
        "code_model": config.CODE_MODEL,
        "base_model": config.PROFILE.base_model,
        "context": config.OLLAMA_NUM_CTX,
        "batch": config.OLLAMA_NUM_BATCH,
        "keep_alive": config.OLLAMA_KEEP_ALIVE,
        "think": os.getenv("RAZAAI_THINK", config.PROFILE.think),
        "ollama": config.OLLAMA_HOST,
        "state": str(config.state_dir()),
        "home": str(PROJECT_ROOT),
    }, indent=2))
    return 0


def _subcommand_parser():
    parser = argparse.ArgumentParser(prog="raza", description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="Check the device, Ollama and the model")
    commands.add_parser("config", help="Show effective settings without secrets")
    models = commands.add_parser("models", help="Build the raza model in Ollama")
    models.add_argument("--from", dest="source", help="Ollama tag or local GGUF to build from")
    commands.add_parser("update", help="Pull the latest code and dependencies")
    commands.add_parser("learn", help="Review incident learning and refresh the knowledge index")
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    if argv and argv[0] in ("-v", "--version"):
        from .config import APP_VERSION

        print(f"RazaAI {APP_VERSION}")
        return 0
    configure()
    if not argv or argv[0] not in SUBCOMMANDS:
        from .main import main as session_main

        return session_main(argv)
    args = _subcommand_parser().parse_args(argv)
    if args.command == "models":
        return setup_models(source=args.source)
    if args.command == "update":
        return update()
    if args.command == "config":
        return show_config()
    if args.command == "learn":
        from scripts.learning_loop import main as learn

        return learn()
    from .doctor import main as doctor

    return doctor()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, FileNotFoundError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"raza: {exc}") from None
