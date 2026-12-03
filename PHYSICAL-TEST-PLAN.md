# VibeOS Physical Test Plan

This plan is intentionally separate from automated unit tests. Run it on the actual laptop and microphone only after the code changes are ready for hardware validation and the local automated checks have been completed. Track every result in [TEST-LEDGER.md](TEST-LEDGER.md); leave items pending until they have actually been performed.

Before starting this plan, ask OpenCode to follow [OPENCODE-LOCAL-VALIDATION.md](OPENCODE-LOCAL-VALIDATION.md) and run:

```powershell
.\\scripts\\validate_local.ps1
```

Do not treat a missing GitHub Actions result as a blocker or as evidence that tests passed. The local script is the source of the automated validation report. Keep all microphone and full-application checks below for the later physical-test phase.

## 1. Prepare

From the repository root:

```powershell
python -m pip install -r requirements.txt
```

Check that the microphone is visible to Windows and that the existing application dependencies are installed. Keep the current Ollama model, Docker image, Piper voice, and application settings unchanged. Install optional `psutil` to include Rust child-process CPU and memory measurements:

```powershell
python -m pip install -r requirements-benchmark.txt
```

For repeatable voice-only measurements, run:

```powershell
python scripts/voice_benchmark.py --count 10 --output logs/voice-benchmark-default.jsonl
```

The benchmark does not start the agent, Docker, Ollama, or Piper. Use `--redact-commands` if transcripts should not be stored in benchmark logs. Each JSONL file ends with an aggregate timing summary (mean, median, minimum, maximum) for completed interactions. Each JSONL file begins with a session record containing the Python version, operating system/platform, CPU architecture/processor/logical-core count, default microphone name/host API/input channels/sample rate when available, requested audio/VAD backends, whether Porcupine is configured (never the AccessKey), and sample count. Each interaction then records total elapsed wall-clock time, Python process CPU time, and Rust sidecar CPU time when optional `psutil` is installed from starting wake wait through completed command transcription. Wall-clock time includes the user's idle wait and speaking time, so compare Python and Rust child-process CPU time and per-stage timings for processing cost. The interaction also records the actual audio and VAD backends, resampling time, total wake-wait time (including idle listening), Porcupine initialization and CPU time, Whisper wake-model initialization and inference time, command-model initialization time, command capture time, captured audio duration, command transcription time, and recognized command.

## 2. Baseline: existing fallback path

Do not set `PICOVOICE_ACCESS_KEY` or `VIBEOS_VAD`. This exercises the original Whisper Tiny wake detector and the original amplitude threshold.

Run 10 samples and check:

- Wake phrase alone: say "Computer", wait for activation, then speak a command
- Short inline command: "Computer, list my files"
- Longer inline command: say "Computer" followed by a natural sentence lasting more than six seconds
- Different speaking volumes and distances
- Quiet room and ordinary background noise
- No command after wake: verify it waits for the follow-up command

Record missed wakes, false wakes, clipped first words, and incorrect transcripts.

## 3. Dedicated wake detector: Porcupine

Install the optional package:

```powershell
python -m pip install -r requirements-wakeword.txt
```

Set the AccessKey in the current PowerShell session (never commit it):

```powershell
$env:PICOVOICE_ACCESS_KEY = "your-access-key"
$env:PICOVOICE_SENSITIVITY = "0.5"
```

Run another 10-sample benchmark with a separate output file:

```powershell
python scripts/voice_benchmark.py --count 10 --output logs/voice-benchmark-porcupine.jsonl
```

Compare wake reliability and `porcupine_cpu_seconds` with the baseline. Tune sensitivity only after collecting the default results. A higher sensitivity may reduce missed wakes but can increase false activations.

## 4. Voice activity detection: WebRTC

Install the optional package:

```powershell
python -m pip install -r requirements-vad.txt
```

Enable moderate aggressiveness:

```powershell
$env:VIBEOS_VAD = "webrtcvad"
$env:VIBEOS_VAD_AGGRESSIVENESS = "2"
```

Run the benchmark again:

```powershell
python scripts/voice_benchmark.py --count 10 --output logs/voice-benchmark-vad.jsonl
```

Check whether the first syllable is retained, whether background noise causes false speech starts, and whether it stops too early or waits too long after the end of a command. Compare with the amplitude-threshold baseline.

## 5. Optional Rust audio backend comparison

Build the sidecar from the repository root:

```powershell
cargo test --manifest-path rust/Cargo.toml
cargo build --release --manifest-path rust/Cargo.toml
```

Then, from the application directory, enable the Rust backend for this PowerShell session:

```powershell
$env:VIBEOS_AUDIO_BACKEND = "rust"
python main.py --voice
```

For a separate voice-only benchmark, return to the repository root and run the script with the same environment variable set:

```powershell
cd ..
$env:VIBEOS_AUDIO_BACKEND = "rust"
python scripts/voice_benchmark.py --count 10 --output logs/voice-benchmark-rust.jsonl
```

Compare against the default SciPy run. Check for any fallback warning, missing or duplicated samples, first-word clipping, audible timing changes, CPU use, and transcript differences. Unset the variable to return to the default backend:

```powershell
Remove-Item Env:VIBEOS_AUDIO_BACKEND
```

The Rust backend is optional and experimental; do not make it the default based on a single benchmark.

## 6. Full application regression

After voice-only checks, run the real application from the application directory:

```powershell
cd vibe_os
python main.py
python main.py --voice
```

Confirm:

- Text mode still accepts tasks and exits with `quit`
- Voice mode wakes on "Computer"
- Same-utterance and separate-utterance commands both work
- Qwen via Ollama receives the recognized command
- Shell and file operations still run inside the disposable Docker sandbox
- Piper still speaks startup, final responses, and shutdown
- Reset still recreates the sandbox
- No API keys or microphone audio are written to the repository

## 7. Resource and reliability checks

On each target machine, record:

- CPU model and RAM
- GPU model and VRAM, if present
- Windows version and Python version
- Microphone model and selected Windows input device
- Wake backend and sensitivity
- VAD backend and aggressiveness
- CPU and memory use while idle and during transcription
- False wakes during at least 10 minutes of ordinary room audio
- Missed wakes over at least 20 intentional wake attempts
- Any microphone overflow warnings

Repeat the most important checks on the older laptop. Do not assume the newer target hardware represents the older laptop's performance.

## 8. Results to bring back

Keep the generated JSONL files and note any incorrect transcripts or missed/false detections. The useful comparison is:

| Configuration | Wake reliability | Wake CPU time | Python CPU / interaction | Rust CPU / interaction | End RSS (Python / Rust, MiB) | Command capture | STT time | Transcript quality |
|---|---|---:|---:|---:|---:|---:|---:|---|
| Whisper Tiny + amplitude gate | | | | | | | | |
| Porcupine + amplitude gate | | | | | | | | |
| Porcupine + WebRTC VAD | | | | | | | | |
| Porcupine + WebRTC VAD + Rust resampler | | | | | | | | |

Do not change the LLM, Docker, parser, Piper, or existing application defaults while collecting these results. This keeps the comparison focused on voice input.
