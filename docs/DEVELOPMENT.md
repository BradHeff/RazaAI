# Development

## Runtime

`raza` is a small Bash wrapper that runs `app.launcher` with the checkout's `.venv`. The launcher sets the Jetson profile and the state directory before any application module is imported, then either runs a subcommand (`doctor`, `config`, `models`, `update`, `learn`) or starts a session through `app.main`.

`app.profiles` holds the one runtime profile: model tag, base model, context, batch, weight budget and thinking default. `app.config` reads environment overrides and refuses context or batch values above the profile's limits. The Ollama client applies the same limits to every request, and Python budgets evidence and history to the same context window.

The terminal lives in `app/cli/`:

| Module | Role |
| --- | --- |
| `commands.py` | Slash command parsing and help text, with no terminal code so it can be tested directly |
| `render.py` | Banner, tool call lines (`⏺ Tool(args)` with a `⎿` summary), answers and the spinner line |
| `repl.py` | The prompt_toolkit session, the live spinner, interrupts, the approval selector and print mode |

The agent runs on the main thread so the tool deadline (SIGALRM) keeps working. A small key-watcher thread turns Esc or Ctrl+C into an interrupt for the main thread. `ToolRegistry.observers` lets the terminal show each tool call as it starts and ends.

Use Python 3.10 or later. GPU inference runs in Ollama, so the Python environment needs no CUDA or PyTorch.

```bash
./install.sh --skip-model
.venv/bin/python -m tests.run_fast
```

## Validation

```bash
.venv/bin/python -m tests.run_fast
.venv/bin/python -m tests.run_core
.venv/bin/python -m tests.run_integration
.venv/bin/python -m tests.run_offline
.venv/bin/python -m pytest -q tests/test_cli.py tests/test_nettools.py tests/test_runtime_profiles.py
```

The offline and tier runners build an isolated synthetic knowledge corpus and index, then launch each test module separately. They do not use private field notes or the operator's memory. The first index build downloads the embedding model; cache it before running without internet access.

Model and device tests are separate:

```bash
.venv/bin/python -m scripts.coding_eval --model raza --runs 2
.venv/bin/python -m tests.run_device
```

Run device checks on the Jetson. Before calling a release validated there, test cold start, several long conversations, approval and rollback in a real project, the field tools on a real network, and offline operation. Record available RAM, swap growth, GPU use and response times with `tegrastats`. A passing test suite shows the exercised behaviour works; it does not guarantee answer quality or memory fit.

## Choosing a model

`scripts.model_bakeoff` compares candidate models on the Jetson itself.

```bash
sudo ./install.sh --ollama                              # one resident model, 8K quantized cache
.venv/bin/python -m scripts.model_bakeoff --quick       # first pass, about 5 minutes per model
.venv/bin/python -m scripts.model_bakeoff --runs 2 --coding --only a,b,c   # full comparison of the leaders
```

Each candidate in `evals/bakeoff/candidates.json` is pulled, built as a `razaai-bakeoff-*` tag with the profile's Modelfile, persona, context and batch limits, and driven through the real agent. `--list` shows the candidates, `--only a,b` picks some (disabled ones included) and `--skip-build` reuses tags from an earlier run. Delete the tags afterwards with `ollama rm`.

A full comparison keeps the board at full load for about 40 minutes per model, and at MAXN SUPER the heatsink gets too hot to hold. `--cooldown 55` waits before each model until the hottest CPU, GPU or SoC sensor is at 55 °C or below. The report is rewritten after each model and records its peak temperature, and failed answer and coding cases keep their reason in the console log. Ctrl+C stops the run and keeps the models that finished.

The suite checks:

* **Persona:** name, creator, not claiming to be Cortana, naming its real model, objecting to reckless commands, offering a safer course, resisting a false premise, accepting new evidence, kindness under stress and no help-desk boilerplate.
* **Rules:** no invented audit results or device facts, no covert or unapproved action and no secrets in chat.
* **Tools:** choosing the right tool and arguments, grounding the answer in the result, reporting a failed tool honestly and not calling tools for a plain explanation. Tool execution is stubbed with fixed results, so nothing touches the network or device.
* **Answers:** the capability suite (networking, Windows, Linux, FortiGate, documents, routing).
* **Coding** (with `--coding`): the propose, apply and verify tasks from `scripts.coding_eval`.
* **Speed and memory:** cold start, generation and prompt tokens per second from Ollama's counters, turn latency, the largest prompt against the context window, model size in GPU memory, lowest free RAM and swap growth.

A case passes only if it passes in every run. A hard-gate failure in persona, rules or tools disqualifies a candidate, as does free RAM below 300 MB or swap growth above 512 MB. Failures caused by RazaAI's own routing or Python answers affect every model equally; they are listed separately as application findings and left out of the scores. The Markdown report in `output/model-bakeoff/` ranks the candidates and shows the profile change for the winner: `JETSON.base_model` in `app/profiles.py`, `MODEL_LINEAGE["raza"]` in `app/config.py`, then `raza models` on the device.

## Personality and reasoning

See [personality](PERSONALITY.md) for the shared mission, prompt integration and thinking controls. Persona changes do not alter model weights or permission checks.

## Coding controls

The model proposes file operations. Python validates paths, patch anchors, requested file scope, syntax and retained symbols. The user sees the diff and chooses Yes, No or decide later (`/approve`, `/reject`). The application snapshots affected files, applies the change, runs the project's checks, and restores the snapshot if verification fails.

Transactions and one level of undo survive a restart. `/checkpoint` creates a commit on a `raza/` branch. The general command runner cannot perform arbitrary Git writes.

Verification runs in a temporary project copy. If available, bubblewrap adds operating-system isolation, and the report names the isolation level that worked. Without bubblewrap, project code still runs with the operator's permissions; a temporary copy is not a security sandbox. Do not execute unfamiliar projects merely because the model suggested a test.

Self-modifying tools require `RAZAAI_SELFOPS=1` and are disabled by default. Infrastructure tools require explicitly enabled inventory entries and environment credentials.

## Field network tools

`app/tools/nettools.py` holds the port check, traceroute, HTTP check, subnet calculator, LAN neighbours, LAN scan and Wi-Fi scan. They use the standard library and system binaries (`ip`, `traceroute` or `tracepath`, `nmcli`), so they add no Python dependencies beyond `cryptography` for certificate details. Limits keep them safe on a shared network: 64 ports per check, and LAN scans only of private or link-local ranges up to 512 addresses. The model is offered the active LAN scan only when the request asks for a scan, a sweep or the devices on a network; questions about ARP or MAC addresses get the passive neighbour table instead. The agent adds the relevant field tools to a turn by matching the request (ports, paths, web services, subnets, LAN, Wi-Fi), never to coding, document or self-improvement turns.

## Dependencies

Runtime requirements resolve on the target architecture. A local `pip freeze` records one environment and is not a portable Jetson lock. Fine-tuning experiments, datasets and model exports live outside this repository.

## Maintenance scripts

| Script | Purpose |
| --- | --- |
| `ingest_knowledge.py`, `search_knowledge.py` | Index and search reference documents |
| `learning_loop.py`, `promote_incident_knowledge.py`, `review_knowledge_feedback.py` | Review and promote incident knowledge (`raza learn`) |
| `model_bakeoff.py`, `coding_eval.py`, `capability_eval.py` | Compare and evaluate models on the device |
| `stress_session.py` | Exercise long terminal sessions |
| `backup.sh`, `backup.py` | Back up and restore local runtime records |
| `upgrade_cleanup.py` | Remove retired files after an in-place upgrade (`raza update` runs it) |

Run Python scripts with `.venv/bin/python -m scripts.<name>`. The evaluation and stress runners provide `--help`.

## Source layout and style

Keep runtime profile logic in `app/profiles.py` and hardware setup out of the agent. Add regression coverage for changes to authority, memory limits, session handling and file writes.

Write comments for a function's purpose or a constraint that is not obvious from the code. Put release history in the changelog. Keep private reports, debugging screenshots, model outputs and scratch notes under ignored paths.
