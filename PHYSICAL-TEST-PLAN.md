# VibeOS Physical Test Plan

This plan is intentionally separate from automated unit tests. Run it on the actual laptop and microphone after the code changes are ready for hardware validation.

## 1. Prepare

From the repository root:

```powershell
python -m pip install -r requirements.txt
```

Check that the microphone is visible to Windows and that the existing application dependencies are installed. Keep the current Ollama model, Docker image, Piper voice, and application settings unchanged.

For repeatable voice-only measurements, run:

```powershell
python scripts/voice_benchmark.py --count 10 --output logs/voice-benchmark-default.jsonl
```

The benchmark does not start the agent, Docker, Ollama, or Piper. It records wake-engine CPU time, Whisper wake inference time, command capture time, captured audio duration, command transcription time, and the recognized command.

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

Compare wake reliability and `wake_engine_cpu_seconds` with the baseline. Tune sensitivity only after collecting the default results. A higher sensitivity may reduce missed wakes but can increase false activations.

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

## 5. Full application regression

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

## 6. Resource and reliability checks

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

## 7. Results to bring back

Keep the generated JSONL files and note any incorrect transcripts or missed/false detections. The useful comparison is:

| Configuration | Wake reliability | Wake CPU time | Command capture | STT time | Transcript quality |
|---|---|---:|---:|---:|---|
| Whisper Tiny + amplitude gate | | | | | |
| Porcupine + amplitude gate | | | | | |
| Porcupine + WebRTC VAD | | | | | |

Do not change the LLM, Docker, parser, Piper, or existing application defaults while collecting these results. This keeps the comparison focused on voice input.
