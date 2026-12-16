# RazaAI

A local AI companion for technicians, built by Brad Heffernan to run on a Jetson Orin Nano 8 GB.

RazaAI helps with code, projects, networking and general IT work in the field. It runs a small language model through Ollama on the Jetson itself, so it keeps working without internet access. Python handles the tools, permissions, memory and the evidence behind each answer.

## Identity and loyalty

RazaAI's personality is inspired by Halo's Cortana: composed, sharp, dryly funny and fiercely protective. Her purpose is "ride or die" loyalty to the user's best interests. That includes disagreeing, calling out a reckless decision and standing by her principles when agreement would put the user or their work at risk.

Those principles are honesty, evidence and protecting the user. She explains her objections, offers a better course and changes her mind when the facts change. Read more about [personality and reasoning](docs/PERSONALITY.md).

## Install

You need a Jetson Orin Nano Developer Kit (8 GB) with JetPack 6 or later, Python 3.10 or later, Git and [Ollama](https://docs.ollama.com/linux). Setup needs internet access once, for Python packages, the model and the small embedding model used by the knowledge index.

```bash
git clone https://github.com/BradHeff/RazaAI.git ~/RazaAI
cd ~/RazaAI
./install.sh                 # Python environment, the raza command, the model, the knowledge index
sudo ./install.sh --ollama   # once: Ollama memory settings for the 8 GB board
```

`install.sh` links `raza` into `~/.local/bin`. If that folder is not on your `PATH`, the installer prints the line to add.

## Run

```bash
cd ~/Projects/my-project
raza
```

`raza` opens an inline terminal session in the current directory, in the style of Claude Code. Type a message and press Enter. While RazaAI works, a spinner shows progress and each tool call appears as a line with its result underneath. Press Esc or Ctrl+C to interrupt; the conversation goes back to how it was before that message. Anything you type while it works waits in the next prompt. Applying a code change, undo and checkpoints cannot be interrupted part way.

| Keys | Action |
| --- | --- |
| Enter | Send |
| `\` then Enter, Alt+Enter or Ctrl+J | New line |
| Esc or Ctrl+C | Interrupt RazaAI while it works |
| Ctrl+C twice, or Ctrl+D | Quit |
| Up, Down, Ctrl+R | History and history search |
| `/` | Show commands |
| `! <command>` | Run a shell command in the current directory |

Other ways to start it:

```bash
raza "why can't this laptop reach 10.1.20.5?"   # start with a first message
raza -p "subnet 10.20.0.0/22 into four"          # print one answer and exit
journalctl -u nginx -n 50 | raza -p "what failed?"   # pipe text in
raza -w ~/Projects/other                         # use another directory as the workspace
```

Started from your home directory, `raza` is a plain conversation with no coding workspace, so file tools are never pointed at everything you own.

Use `ssh support@192.168.55.1` over the USB-C cable, or the Jetson's network address, then run `raza`. Run it inside `tmux` if the session should survive a dropped connection.

## Commands

| Command | Does |
| --- | --- |
| `/help` | Commands and shortcuts |
| `/status` | Model, context window, memory and workspace |
| `/tools` | The tools RazaAI can use on this device |
| `/clear` | Clear the screen and start a fresh conversation |
| `/approve`, `/reject`, `/undo` | Apply, discard or undo a proposed code change |
| `/checkpoint [message]` | Commit the workspace on a `raza/` branch |
| `/workspace` | Show the workspace and what kind of project it is |
| `/model` | Which model answers and why |
| `/digest` | Summarise the session and remember what mattered |
| `/audit`, `/improvements` | Self-audit and evidence-backed improvement ideas |
| `/debug` | Routing and tool diagnostics from the last turn |
| `/exit` | Quit |

## What it can do

**Coding.** Ask for a change and RazaAI proposes a diff first. Choose Yes to apply it and run the project's checks, or use `/approve` and `/reject`. A failed check rolls the change back, and `/undo` restores the files from before the last change. Checks run in a temporary copy, under bubblewrap when it is installed. Only run checks in projects you trust, because tests and build scripts execute project code.

**Networking.** The model can call these tools on the Jetson:

| Tool | Use |
| --- | --- |
| Ping, DNS lookup, IP configuration, interfaces, routes | Basic reachability and addressing |
| Port check | Is TCP 22, 443 or 3389 open on a host, with service banners (up to 64 ports) |
| Traceroute | Where the path to a host stops |
| HTTP check | Status, timing, redirects, page title and TLS certificate expiry |
| Subnet calculator | Ranges, masks, usable hosts and splitting a network |
| LAN neighbours and LAN scan | Devices on the local subnet with MAC addresses and names (private ranges only, up to 512 addresses) |
| Wi-Fi scan | Nearby networks, signal, channel and channel crowding (needs NetworkManager) |
| Aruba switch tools | Port inspection and diagnosis for configured switches |

**IT knowledge.** Answers draw on reference documents under `knowledge/`, your own notes under `knowledge/local/`, and validated incidents from earlier sessions. Web search and page fetches are available when online and can be turned off with `RAZAAI_OFFLINE=1`.

**Documents.** RazaAI can write DOCX and PDF guides from a conversation.

Models and tools make mistakes. Check advice before applying it to a real system.

## Model

The Jetson runs one model, tagged `raza` in Ollama, with an 8,192-token context and thinking off for faster answers. The default build is Qwen3 4B Instruct 2507 at Q4_K_M, which scored highest on tool calling of the small models tested. `raza config` shows the current settings.

To build `raza` from another model or your own fine-tune:

```bash
raza models --from raza-edge:4b-v3        # an existing Ollama tag
raza models --from ~/models/my-model.gguf # a local GGUF file
```

Then update `MODEL_LINEAGE["raza"]` in `app/config.py` so RazaAI describes the model correctly. Models above about 4.6 GB of weights are refused because they leave too little memory for the system and tools. `scripts.model_bakeoff` compares candidates on the device; see the [developer guide](docs/DEVELOPMENT.md#choosing-a-model).

## Settings and upkeep

```bash
raza doctor    # Ollama, model, memory, power mode, storage and optional tools
raza config    # effective settings, without secrets
raza update    # pull the latest code and dependencies
raza learn     # promote validated incidents and refresh the knowledge index
```

| Setting | Purpose |
| --- | --- |
| `RAZAAI_OLLAMA_HOST` | Ollama endpoint; defaults to `http://127.0.0.1:11434` |
| `RAZAAI_OLLAMA_MODEL` | Use another conversation model |
| `RAZAAI_CODE_MODEL` | Use a separate coding model (swaps models, so slower) |
| `RAZAAI_THINK` | `off` (default), `on`, or `auto` to leave it to the model |
| `RAZAAI_STATE_DIR` | Memory and session state; defaults to `~/.local/state/razaai` |
| `RAZAAI_OFFLINE=1` | Disable web tools |
| `RAZAAI_SELFOPS=1` | Allow self-modifying tools (off by default) |
| `RAZAAI_VERBOSE=1` | Print agent diagnostics on stderr |

Add your own reference documents under `knowledge/local/`, then run `raza learn`. For switch access, copy `config/infrastructure.example.json` to `config/infrastructure.json`, edit the targets and supply credentials through the named environment variables. Targets start disabled. [Knowledge guide](knowledge/README.md)

The [Jetson guide](docs/ROAD_SETUP.md) covers Ollama memory settings, power, backups and upgrading from the older `razaai-server` service.

## For developers

```text
raza (terminal) -> agent routing -> Ollama
                        |
             tools, evidence and memory
```

| Directory | Contains |
| --- | --- |
| `app/cli/` | The terminal session, commands and rendering |
| `app/agent/` | Turn routing and response assembly |
| `app/coding/` | Code proposals, verification and rollback |
| `app/tools/` | Tool definitions and execution controls |
| `app/knowledge/`, `app/memory/` | Retrieval and persistent memory |
| `deploy/`, `scripts/` | Ollama settings, maintenance and evaluations |
| `tests/` | Regression tests and synthetic fixtures |

Read the [developer guide](docs/DEVELOPMENT.md) for tests and maintenance scripts. [Changes](CHANGELOG.md) records each release.

## About the project

I started RazaAI in 2019 as a small chatbot using movie scripts and keyword matching. I returned to it in 2024 as local language models became practical. The work now covers model training, agent routing, infrastructure tools, document generation and memory, running on a small edge device that travels with the technician.

Created by Brad Heffernan. Source code is available under the [MIT licence](LICENSE). Downloaded models and their weights have separate licences and usage terms.
