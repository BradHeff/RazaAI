#!/usr/bin/env bash
# Install RazaAI on a Jetson Orin Nano 8 GB (JetPack 6 or later).
#
#   ./install.sh               Python environment, the `raza` command, the model
#   ./install.sh --skip-model  everything except the Ollama model download
#   sudo ./install.sh --ollama apply the Ollama memory settings (once, as root)
set -euo pipefail
project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$project_root"

if [[ "${1:-}" == "--ollama" ]]; then
  if [[ "$EUID" -ne 0 ]]; then
    echo 'Run the Ollama step with sudo: sudo ./install.sh --ollama' >&2; exit 1
  fi
  install -d /etc/systemd/system/ollama.service.d
  install -m 644 deploy/ollama-override.conf /etc/systemd/system/ollama.service.d/razaai.conf
  # Retire the override name used by earlier releases so settings cannot conflict.
  rm -f /etc/systemd/system/ollama.service.d/razaai-8g.conf
  systemctl daemon-reload
  systemctl restart ollama
  echo 'Ollama is set for one resident model with an 8K quantized KV cache.'
  exit 0
fi
if [[ $# -gt 1 || ( $# -eq 1 && "$1" != --skip-model ) ]]; then
  echo 'Usage: ./install.sh [--skip-model] | sudo ./install.sh --ollama' >&2; exit 2
fi
if [[ "$EUID" -eq 0 ]]; then
  echo 'Run ./install.sh as your normal user; only the --ollama step needs sudo.' >&2; exit 1
fi
if [[ "$(uname -m)" != aarch64 || ! -f /etc/nv_tegra_release ]]; then
  echo 'Note: this build is tuned for an NVIDIA Jetson; continuing anyway.' >&2
fi

python3 -c 'import sys; sys.exit("Python 3.10 or later is required" if sys.version_info < (3, 10) else 0)'
command -v ollama >/dev/null || { echo 'Install Ollama first: https://docs.ollama.com/linux' >&2; exit 1; }

[ -x .venv/bin/python3 ] || python3 -m venv .venv
.venv/bin/python -m scripts.upgrade_cleanup
.venv/bin/python -m pip install -q --upgrade pip
# Wheels resolve on this architecture; never reuse another machine's freeze.
.venv/bin/python -m pip install -q -r requirements.txt
.venv/bin/python -m pip check

# Earlier releases kept the Jetson profile's state under razaai-8g. Copy it once.
state_home="${XDG_STATE_HOME:-$HOME/.local/state}"
if [ -d "$state_home/razaai-8g" ] && [ ! -e "$state_home/razaai" ]; then
  cp -a "$state_home/razaai-8g" "$state_home/razaai"
  echo "Copied memory and history from $state_home/razaai-8g to $state_home/razaai"
fi

# The vector index stores this machine's paths, so build it here, never copy it.
if ! .venv/bin/python -m scripts.ingest_knowledge >/dev/null; then
  echo 'Knowledge index not built (the embedding model needs a network once). Run: raza learn' >&2
fi

mkdir -p "$HOME/.local/bin"
ln -sfn "$project_root/raza" "$HOME/.local/bin/raza"

if [[ "${1:-}" != --skip-model ]]; then
  ./raza models
fi

case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) echo "Add ~/.local/bin to PATH: echo 'export PATH=\$HOME/.local/bin:\$PATH' >> ~/.bashrc" ;;
esac
if [ ! -f /etc/systemd/system/ollama.service.d/razaai.conf ]; then
  echo 'Next, once: sudo ./install.sh --ollama'
fi
echo 'Installed. cd into a project and run: raza'
