# Changes

## 21.0.0

RazaAI now targets one device, the Jetson Orin Nano 8 GB, and starts with one command: `raza`.

* Replaced the full-screen Textual interface with an inline terminal in the style of Claude Code: a prompt at the bottom, a spinner while it works, each tool call shown with a one-line result, Esc or Ctrl+C to interrupt without losing the conversation, text typed during a turn kept for the next prompt, an arrow-key choice to apply a proposed code change, `!` for shell commands, and `raza -p` for one answer on stdout (with piped input).
* `raza` works in the directory it starts in. `raza doctor`, `config`, `models`, `update` and `learn` replace the `razaai-8g` and `raza-code` launchers.
* Added field network tools: port check, traceroute, HTTP and TLS certificate check, subnet calculator, LAN neighbours, LAN scan (private ranges only) and Wi-Fi scan. The agent offers them when a request is about ports, paths, web services, subnets, the LAN or Wi-Fi.
* One model tag, `raza`, with an 8,192-token context and thinking off by default. The memory check now estimates weight size from parameters and quantization, allows 8-bit and QAT builds that fit, explains a missing model, and caches its verdict instead of calling Ollama on every request.
* The model loads in the background while you type the first message.
* `install.sh` replaces `deploy.sh`. `sudo ./install.sh --ollama` installs Ollama settings that listen on localhost only; the previous override exposed Ollama's unauthenticated API on every interface.
* Removed the workstation profile, browser interface, HTTP service, lightweight HTTP client, release packaging, training and model-lifecycle tools.
* `raza doctor` reports missing field tool packages and warns while the old `razaai-server` service is enabled. It accepts every power mode, and the Jetson guide recommends 25W for carrying the board because MAXN SUPER runs hot.
* Added newer small models (Qwen3.5 4B, Nemotron 3 Nano 4B, Granite 4 micro, MiniCPM5 2B, Gemma 4 E2B) to the bake-off candidates.
* Coding plans now require the fields each change needs: a patch must carry the old and new text, and a new or replaced file its content. Small models had been sending patches without the new code.
* The bake-off records each model's peak temperature, can wait for the board to cool between models (`--cooldown`), logs why answer and coding cases failed, and keeps a partial report when it is stopped, including by `kill -INT` or `kill -TERM` when started with `nohup`.

Also in this release, from work merged after 20.16.0:

* Added a model bake-off (`scripts.model_bakeoff`) that scores candidate models on persona, rules, tool use, answers, coding, speed and memory through the real agent, and ranks them for the Jetson profile.
* Host lookups such as "look up the IP address for intranet.example.edu.au" now offer the model `dns_lookup`. Previously no networking tool was offered.
* Explained RazaAI's Cortana-inspired identity and principled loyalty in the README and her self-introduction.
* Unified the persona across conversation, coding and model setup. Loyalty includes protective disagreement, independent reasoning and accepting corrections.
* Removed automatic sarcastic leads from basic identity and credential questions.

## 20.16.0

Both profiles open the terminal by default. `code [directory]` starts a coding workspace. The optional browser is exclusive to the workstation profile.

* Added `razaai` for RTX 4080 and larger GPUs, and `razaai-8g` for the Jetson Orin Nano 8 GB. Profiles select models, context limits, prompt batches, ports and separate state directories.
* Added model setup from public sources, existing Ollama models or local GGUF files. Explicit model overrides now take effect.
* Replaced the architecture-specific installation lock with dependency resolution on the target device. User service installation uses the actual checkout path and account.
* Fixed overlapping requests creating separate agents for the same session. Busy sessions cannot be deleted. Incoming connection counts and malformed request bodies are bounded.
* Applied profile memory limits to model warmup and inference.
* Updated the browser interface, keyboard controls, token storage and stream error handling.
* Removed credentials, private field notes, generated data and obsolete development output from the public source set. Files remain available locally.
* Removed retired training experiments, fixed model templates and duplicate milestone runners. Model setup generates definitions from the current hardware profile.
* Rewrote the README and setup guides, added interface screenshots and an MIT licence, and shortened source comments.

Earlier development notes are retained locally. Hardware validation requirements are in the developer guide.
