# Jetson setup and upkeep

RazaAI targets the Jetson Orin Nano Developer Kit with 8 GB of memory shared between the CPU and GPU. Install JetPack and Ollama first, then follow the install steps in the [README](../README.md#install).

## Connecting

Use the terminal on the device, or connect over SSH. With JetPack's USB device networking, the Jetson is usually `192.168.55.1` on the USB-C cable:

```bash
ssh your-user@192.168.55.1
raza
```

Confirm the address with `ip address` if that does not answer; USB configuration varies by image. Use `tmux` if the session should survive a dropped connection.

The Orin Nano's USB-C port carries data, not power. Use the board's own power supply and cooling. [NVIDIA hardware guide](https://docs.nvidia.com/jetson/orin-nano-devkit/user-guide/hardware_layout.html)

## Ollama memory settings

`sudo ./install.sh --ollama` installs `deploy/ollama-override.conf` as `/etc/systemd/system/ollama.service.d/razaai.conf` and restarts Ollama. It sets:

| Setting | Why |
| --- | --- |
| `OLLAMA_HOST=127.0.0.1:11434` | Ollama answers only on the Jetson itself. Its API has no login, so it should not listen on the network. |
| `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0` | Halves the memory used by the conversation context |
| `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1` | One request and one model in memory at a time |
| `OLLAMA_CONTEXT_LENGTH=8192` | Matches the context RazaAI sends |
| `OLLAMA_KEEP_ALIVE=-1` | Keeps the model loaded so answers start quickly |

RazaAI checks a model's size before loading it and refuses weights above about 4.6 GB. That is a guard, not a guarantee: the desktop, browsers and other processes also use memory. Watch `ollama ps`, `free -h` and `tegrastats` during long sessions. [Ollama memory guidance](https://docs.ollama.com/faq)

To remove the settings, delete the override file, then run `sudo systemctl daemon-reload` and `sudo systemctl restart ollama`.

## Power, heat and boot

`raza doctor` reports the power mode and the hottest CPU, GPU and SoC sensors. The Orin Nano Super has three modes: 15W (ID 0), 25W (ID 1, the default) and MAXN SUPER (ID 2). [NVIDIA power modes](https://docs.nvidia.com/jetson/archives/r39.2.1/DeveloperGuide/SD/PlatformPowerAndPerformance/JetsonOrinNanoSeriesJetsonOrinNxSeriesAndJetsonAgxOrinSeries.html)

MAXN SUPER answers fastest and runs hottest. In a long model test at MAXN SUPER the board drew about 21 W, the CPU and GPU sat at 67 to 68 °C and the heatsink was too hot to hold. On the road, and whenever the board is in a bag or case, use 25W. Answers are slower there, because the clocks are lower.

```bash
sudo nvpmodel -q          # current mode
sudo nvpmodel -m 1        # 25W, for carrying
sudo nvpmodel -m 2        # MAXN SUPER, on the bench with good airflow
```

If `nvpmodel` asks to reboot, let it. Keep the fan and heatsink clear, and don't run long jobs with the board in a closed bag.

Booting to a console instead of the desktop frees several hundred megabytes:

```bash
sudo systemctl set-default multi-user.target
# Restore desktop boot:
sudo systemctl set-default graphical.target
```

## Optional packages

`raza doctor` lists anything missing. The field tools use these system packages:

```bash
sudo apt install -y bubblewrap traceroute network-manager iproute2
```

Bubblewrap isolates project checks during coding. NetworkManager provides `nmcli` for the Wi-Fi scan.

## Upgrading from the older install

Earlier releases ran a `razaai-server` HTTP service and an Ollama override that listened on every network interface. After installing this version:

```bash
sudo systemctl disable --now razaai-server
sudo ./install.sh --ollama
```

`systemctl cat razaai-server` shows the old unit file if you also want to delete it. `raza doctor` warns while the old service is enabled or no override is installed.

`install.sh` copies the older Jetson profile state in `~/.local/state/razaai-8g` to `~/.local/state/razaai` the first time it runs. The old HTTP service kept its state in its project's `data/` folder instead; copy `memory`, `incidents`, `knowledge_promotions`, `coding_transactions` and `improvement_feedback` from there into `~/.local/state/razaai`. The knowledge index is never copied, because it stores the paths of the machine that built it. `install.sh` and `raza learn` rebuild it.

## Updating

```bash
raza update   # git pull, Python dependencies and removal of retired files
raza models   # only when the default model has changed
```

## Backups and recovery

Back up `~/.local/state/razaai`, private files under `config/` and `knowledge/local/`, and any model weights you cannot download again. The vector index can be rebuilt from its reference documents.

`scripts/backup.sh backup` copies the state and project data to a private backup directory. It respects `XDG_STATE_HOME`. If you set `RAZAAI_STATE_DIR`, back up that directory separately.

If memory runs out, stop competing workloads, close the desktop session or unload a stray model with `ollama stop <model-tag>`.

## Incident learning

`raza learn` reviews validated incidents, updates their confidence and refreshes the knowledge index. Run it when no `raza` session is open, because the local vector store allows one process at a time. Failures return a nonzero exit code.
