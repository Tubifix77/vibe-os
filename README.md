# VibeOS Computer

A local voice-enabled LLM agent inspired by the Star Trek TNG computer. You talk, it listens, executes commands inside a disposable Docker container, and speaks the results back. The core agent, speech recognition, and speech output run locally. The optional Porcupine wake-word engine also performs on-device inference but requires a Picovoice account AccessKey.

## How it works

You give it a task in text or voice. The agent sends it to a local LLM (Ollama), which responds with natural bash/code blocks. A parser extracts the commands, executes them in a sandboxed Docker container, and feeds the results back. The agent summarizes the outcome and speaks it aloud via Piper TTS.

The key design insight: instead of forcing the LLM into a rigid tool-call format, we asked it what format it naturally produces and built the parser around that. Bash fences become shell commands. Language fences with a `# /path` comment become file writes. No JSON schemas, no function calling — just natural code.

## Features

- **Two modes:** `python main.py` (text) or `python main.py --voice` (TNG experience with wake word)
- **Natural format parser:** LLM writes bash blocks naturally, parser reads them — no rigid tool-call schemas
- **Sandboxed execution:** Commands run in a disposable Docker container (Debian). Kill and respawn any time.
- **Voice I/O:** Piper TTS (lessac voice) for output and faster-whisper for commands. Wake detection uses optional on-device Porcupine for the built-in "Computer" keyword when configured; otherwise it falls back to the existing speech-gated Whisper Tiny detector. Whisper Base transcribes commands, including commands spoken immediately after "Computer".
- **Base64 command encoding:** Permanent fix for shell quoting issues
- **Stateless by design:** Fresh each session. State lives in the container, not the agent.

## Stack

- **LLM:** qwen3:8b via Ollama (thinking OFF, 5.2GB VRAM)
- **TTS:** Piper with lessac voice
- **STT:** Porcupine (optional "Computer" wake detection) or faster-whisper Tiny fallback; faster-whisper Base for commands
- **Sandbox:** Docker Desktop (python:3.11-slim)
- **Host:** Windows 11, Python

## Architecture

```
Repository
├── vibe_os/
│   ├── main.py          # Entry point, mode selection
│   ├── agent.py         # Agent loop (prompt → LLM → parse → execute → speak)
│   ├── parser.py        # Natural format parser
│   ├── sandbox.py       # Docker container management
│   ├── llm_client.py    # Ollama API wrapper
│   ├── tts.py           # Piper TTS output
│   ├── stt.py           # Streaming audio, wake detection, STT and VAD
│   ├── tools.py         # Tool registry and execution
│   ├── config.py        # Settings
│   └── logger.py        # Logging
├── legacy/vibe_os/      # Original Python reference snapshot
├── tests/               # Automated regression tests
└── requirements*.txt    # Runtime and development dependencies
    ↓
Docker Container (disposable)
└── Debian trixie — commands execute here via base64-encoded bash
```

## Installation

Use Python 3.11 and install the host dependencies from the repository root:

```bash
python -m pip install -r requirements.txt
```

You also need Docker Desktop running and Ollama serving `qwen3:8b` at `localhost:11434`. The Piper voice model files must be present in `vibe_os/voices/`.

### Optional dedicated wake-word engine

For faster, dedicated local wake-word detection, install the optional Porcupine dependency:

```bash
python -m pip install -r requirements-wakeword.txt
```

Create a free Picovoice Console account, obtain an AccessKey, and set it as the `PICOVOICE_ACCESS_KEY` environment variable before launching VibeOS. For PowerShell:

```powershell
$env:PICOVOICE_ACCESS_KEY = "your-access-key"
$env:PICOVOICE_SENSITIVITY = "0.5"
```

Sensitivity ranges from 0.0 (less sensitive) to 1.0 (more sensitive); start with 0.5 and tune against false wakes and missed wakes. The wake-word model processes audio locally. Keep the key in your environment; never commit it to the repository. If the key is absent or Porcupine cannot initialize, VibeOS automatically uses its existing Whisper Tiny wake detector instead.

### Optional voice activity detection

For noise-robust speech start/end detection, install the lightweight WebRTC VAD option:

```bash
python -m pip install -r requirements-vad.txt
```

Enable it before launching:

```powershell
$env:VIBEOS_VAD = "webrtcvad"
$env:VIBEOS_VAD_AGGRESSIVENESS = "2"
```

Aggressiveness ranges from 0 (least aggressive) to 3 (most aggressive). If WebRTC VAD is not enabled, cannot be loaded, or fails during processing, the original `SILENCE_THRESHOLD=0.02` amplitude gate remains the fallback. The existing 0.6-second wake endpoint, 1.5-second command silence, and 15-second command cap are unchanged.

### Optional faster-whisper device selection

The existing CPU/int8 settings remain the default. For an explicitly configured CUDA test on a machine with a working CTranslate2 CUDA runtime, set:

```powershell
$env:VIBEOS_STT_DEVICE = "cuda"
$env:VIBEOS_STT_COMPUTE_TYPE = "float16"
```

Supported device values are `cpu`, `cuda`, and `auto`. Compute type accepts CTranslate2 values such as `int8`, `int8_float16`, `float16`, `float32`, `default`, and `auto`. The chosen values are recorded in voice benchmark session metadata. CUDA STT competes with Ollama for GPU memory, so compare end-to-end behaviour while the LLM is running before keeping this override. Set these variables before launching VibeOS and restart the process after changing them because Whisper models are loaded once and cached. Unset both variables to retain the original CPU/int8 configuration.

## Usage

The application modules live in the `vibe_os/` directory. Run the entry point from that directory so its existing local imports resolve correctly:

```bash
cd vibe_os

# Text mode
python main.py

# Voice mode (TNG experience)
python main.py --voice
```

### Experimental Rust audio backend

The Rust audio core is an optional side-by-side implementation. It does not
change the default Python/SciPy path.

Build it from the repository root with the Rust stable toolchain:

```powershell
cargo test --manifest-path rust/Cargo.toml
cargo build --release --manifest-path rust/Cargo.toml
```

Only after building, opt in for a test session:

```powershell
$env:VIBEOS_AUDIO_BACKEND = "rust"
cd vibe_os
python main.py --voice
```

The Python voice input layer will use the Rust 44.1 kHz-to-16 kHz streaming
resampler when the executable is present. If it cannot start or stops working,
it automatically falls back to SciPy. Leave the variable unset for the existing
default. See [rust/README.md](rust/README.md) for the binary protocol and design.

## Development and tests

Install the development dependencies and run the automated tests from the repository root:

```powershell
python -m pip install -r requirements-dev.txt
.\scripts\validate_local.ps1
```

The local validation script runs Python syntax checks and regression tests, then Rust formatting, unit tests, a release build, and a real sidecar protocol smoke test when Cargo is installed. It does not need a microphone, Ollama, Docker, or Piper. See [OPENCODE-LOCAL-VALIDATION.md](OPENCODE-LOCAL-VALIDATION.md) for the later OpenCode handoff and [TEST-LEDGER.md](TEST-LEDGER.md) for the consolidated automated, integration, and physical test checklist. Do not mark checks complete until actually run. You do not need to wait for GitHub Actions.

The test suite mocks microphone I/O; it does not require an actual microphone. GitHub Actions runs the same tests on pushes to `main` and pull requests.

For final real-device validation, follow [PHYSICAL-TEST-PLAN.md](PHYSICAL-TEST-PLAN.md). The voice-only benchmark can collect JSONL timing samples without starting the agent:

```powershell
python -m pip install -r requirements-benchmark.txt  # optional: include Rust sidecar CPU and memory in benchmark results
python scripts/voice_benchmark.py --count 10 --output logs/voice-benchmark.jsonl

# Optional: omit recognized command text from console and JSONL output
python scripts/voice_benchmark.py --count 10 --redact-commands --output logs/voice-benchmark-redacted.jsonl
```


## Origin

Built by Tue Boas and Claude (Anthropic) as a vibe coding project in April 2026. The architecture document (`tng-computer-architecture.md`) tells the full story of design decisions, model selection, and lessons learned.

## License

MIT


## Development notes

- The original Python implementation is preserved in `legacy/vibe_os/` as a reference snapshot.
- The active voice input refactor is in `vibe_os/stt.py`. It keeps the existing `Computer` wake phrase, Whisper model choices, language, and command timing settings while using short reads from a streaming input. Porcupine and WebRTC VAD are optional; Whisper Tiny and the original amplitude threshold remain the fallback paths.
- Hardware validation is still required; see `NEXT-STEPS.md` for the staged Rust/audio roadmap and measurements to collect.
