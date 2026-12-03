# Vibe-OS — Next Steps: Voice Input Improvements

**Status:** Python voice refactor and Rust sidecar prototype implemented; automated and physical validation pending  
**Scope:** Improve Phase 4 voice input without rewriting the agent, parser, Docker sandbox, Ollama integration, or Piper output.

## Why this is the next step

The current voice input in `vibe_os/stt.py` originally used faster-whisper for both wake-word detection and command transcription:

- The wake loop recorded a two-second chunk, ran Whisper Tiny on the CPU, and checked whether the transcript contained `computer`.
- Commands were transcribed with Whisper Base on the CPU.
- Recording was blocking (`sd.rec` followed by `sd.wait()`).
- Audio was resampled after each recording with SciPy.
- Command capture checked for silence in 0.5-second chunks and waited for 1.5 seconds of silence before stopping.

The incremental refactor now uses short reads from a persistent input stream while preserving the existing model and command settings. Optional Porcupine wake detection and WebRTC VAD have been integrated behind the existing voice interface; microphone validation and tuning remain outstanding.

## Proposed voice pipeline

```text
Microphone (continuous capture)
        |
        v
Porcupine (optional) / Whisper Tiny fallback — detect "Computer" locally
        |
        v
Voice activity detection (VAD) — find speech start/end
        |
        v
faster-whisper — transcribe the complete command
        |
        v
Existing Vibe-OS agent — Qwen via Ollama
        |
        v
Existing parser and disposable Docker sandbox
        |
        v
Existing Piper TTS response
```

Keep the voice engine as a separate input layer. The agent should continue receiving ordinary text, regardless of whether that text came from the keyboard or microphone.

## Recommended changes

### 1. Dedicated local wake-word detection

The optional **Picovoice Porcupine** backend is implemented for its built-in "Computer" keyword. It requires the `pvporcupine` package and a Picovoice AccessKey supplied through `PICOVOICE_ACCESS_KEY`; inference runs on-device. See the [official Python quick start](https://picovoice.ai/docs/quick-start/porcupine-python/) and [Porcupine overview](https://picovoice.ai/docs/porcupine/).

- If the key is absent, the package is missing, or initialization fails, VibeOS automatically falls back to the existing Whisper Tiny wake detector. No key is hard-coded or committed.
- The Whisper Tiny fallback is speech-gated, so it is not run continuously on silence.
- A community "Computer" openWakeWord model is also listed at [openWakeWord's model library](https://openwakeword.com/library/2333), but its published benchmark reports 55.6% recall and 6.37 false activations per hour at threshold 0.5. It is not adopted because that miss/false-trigger rate is not a suitable default.
- Wake detection remains separate from command transcription, which uses the existing Whisper Base model.
- Porcupine sensitivity is configurable through `PICOVOICE_SENSITIVITY` (0.0–1.0, default 0.5) and must be tuned with the actual microphone.

### 2. Speech segmentation and voice activity detection

Optional **WebRTC VAD** is implemented for speech start/end detection.

- It processes 20 ms, 16 kHz PCM frames with configurable aggressiveness.
- Enable explicitly with `VIBEOS_VAD=webrtcvad`; set `VIBEOS_VAD_AGGRESSIVENESS` from 0 to 3.
- When disabled or unavailable, the original `SILENCE_THRESHOLD=0.02` amplitude gate remains the fallback.
- Capture uses short frames and a pre-roll buffer to avoid clipping the first syllable.
- The existing 0.6-second wake endpoint, 1.5-second command silence, and 15-second command cap remain intact.
- VAD aggressiveness and microphone-level behaviour still need real-device validation.

### 3. Improve command transcription

Keep **faster-whisper** initially because Vibe-OS needs unrestricted, natural-language commands—not only a fixed set of smart-home phrases.

- Benchmark the existing Base model before changing it.
- Test an appropriate multilingual model if Danish and English are both required.
- Compare model sizes and quantization for recognition quality versus latency.
- Test CUDA acceleration on the RTX 3080, but measure it while Qwen3 8B is loaded too. Do not assume both models can comfortably share 10 GB of VRAM.
- Consider CPU/GPU placement based on measured end-to-end performance and memory pressure.
- Keep transcription settings conservative for interactive commands (for example, beam size 1 as a baseline).

### 4. Keep the existing Computer architecture

Do not replace these components as part of the voice-input optimization:

- Qwen3 through Ollama
- The agent loop and natural-format parser
- The disposable Docker sandbox
- Piper TTS and the existing spoken-response behavior

The STT layer should return a string to the existing agent. This keeps voice improvements isolated and makes keyboard mode unaffected.

## Hardware context

The architecture document currently describes this target machine:

- Windows 11
- Intel i5-9600K (6 cores)
- NVIDIA RTX 3080 with 10 GB VRAM
- 16 GB system RAM
- Qwen3 8B through Ollama
- Piper TTS

GPU acceleration for transcription must be tested with the LLM running, because VRAM is shared. CPU transcription may remain preferable in some configurations.

## Implementation sequence

1. **Baseline measurements:** Record wake detection time, command capture duration, transcription time, and total time from end of speech to text being passed to the agent.
2. **Wake-word validation:** Compare Porcupine and Whisper Tiny on the actual microphone for false activations, missed activations, CPU use, and latency. Porcupine requires a Picovoice AccessKey.
3. **VAD validation:** Compare optional WebRTC VAD with the original amplitude threshold across quiet speech, background noise, and different microphone levels.
4. **Transcription benchmark:** Compare the current CPU Base setup with suitable CPU/GPU and multilingual alternatives.
5. **Integrate behind the existing interface:** Keep `wait_for_wake()` and `listen_command()` or replace them with a small, clearly defined voice-input API that returns command text.
6. **Regression test:** Confirm text mode, voice mode, agent execution, Docker isolation, and Piper output still work.
7. **Document measured results:** Record hardware, model, language, recognition accuracy, latency, and VRAM/RAM use.

## Metrics to log

Measure each stage separately rather than judging only by the overall impression:

| Metric | What it tells us |
|---|---|
| Wake-word latency | Total time spent waiting for "Computer", including idle listening |
| False activations / missed wakes | Whether wake detection is reliable |
| End-of-speech delay | How long VAD waits after the user finishes |
| Transcription latency | Time to turn captured audio into text |
| Transcription accuracy | Whether commands are recognized correctly |
| End-to-agent latency | Time from end of speech until text reaches the agent |
| VRAM and RAM use | Whether STT competes with Qwen or the OS |

## Important design decisions

- **Do not use Speech-to-Phrase as the main recognizer.** It is designed for a constrained command vocabulary; Vibe-OS needs open-ended instructions such as "create a Python script that monitors my network."
- **Do not send audio to a cloud service.** Preserve the project's local-first design.
- **Do not promise a particular latency before benchmarking.** Wake detection, audio capture, transcription, LLM inference, and TTS are separate stages.
- **Keep the microphone capture rate and resampling explicit.** Verify the actual input device's supported sample rates and use a consistent 16 kHz mono stream where required by the models.

## Definition of done

- "Computer" is detected locally without running Whisper for every wake-listening chunk.
- Speech boundaries are detected reliably without the current fixed blocking-recording pattern.
- Natural-language commands are transcribed accurately in the required language(s).
- Voice input passes plain text into the existing agent.
- Text mode and the existing execution/sandbox/TTS behavior remain unchanged.
- Benchmarks document latency, recognition quality, and resource usage on the target hardware.

## Language scope

The existing voice pipeline is explicitly configured for English (`language="en"`). Keep that default unchanged during this optimisation work. Danish or multilingual recognition is a separate feature decision and is not part of this implementation.

## Follow-up: Rust direction and older-hardware considerations

### Context

The initial voice implementation was developed before the project explored Rust and was tested on a roughly 15-year-old laptop. Poor recognition quality and slow response may therefore reflect both hardware limits and pipeline design. Treat these as separate factors and benchmark before attributing the problem to either one.

### Architectural direction

Prefer a gradual, modular approach rather than rewriting the whole application:

| Component | Proposed direction |
|---|---|
| Microphone capture | Consider Rust for reliable, low-overhead real-time capture |
| Audio pipeline and buffering | Consider Rust for streaming, resampling, and event-driven coordination |
| Wake-word detection | Optional Porcupine built-in "Computer" engine with Whisper Tiny fallback |
| Voice activity detection | Optional WebRTC VAD with amplitude-threshold fallback |
| Speech recognition | Keep faster-whisper initially; benchmark model size and CPU/GPU execution |
| Agent and reasoning | Retain the existing Qwen/Ollama integration |
| Command execution | Retain the existing Python and Docker integration |
| Text-to-speech | Retain the existing Piper integration |

### Important performance distinction

Rust can improve the application-side audio infrastructure: capture, buffering, concurrency, event handling, and process coordination. It does not automatically make neural speech recognition faster. STT latency and accuracy depend heavily on the inference runtime, model, hardware acceleration, and model size. Measure these independently before deciding whether STT itself should move to a different runtime or language.

### Suggested implementation sequence

1. Establish a baseline on the older laptop and, if available, a newer target machine.
2. Measure wake-word detection, end-of-speech delay, transcription latency, transcription accuracy, memory use, and total time from speech ending to agent response.
3. Enable and benchmark the optional Porcupine wake detector on the target microphone.
4. Enable and tune WebRTC VAD with a small pre-roll buffer so the beginning of speech is not lost.
5. Benchmark faster-whisper configurations on the actual target hardware.
6. If profiling shows audio capture or orchestration overhead is significant, extract that layer behind a small interface and implement it in Rust.
7. Keep Python AI integrations and command execution working until there is a measured reason to replace them.

### Design principles

- Avoid a line-by-line rewrite solely for the sake of using Rust.
- Keep clear boundaries between audio input, wake detection, speech segmentation, transcription, agent reasoning, command execution, and speech output.
- Keep audio processing local unless a deliberate future design decision says otherwise.
- Preserve the existing text-mode workflow and agent behavior while improving voice mode.
- Treat the old laptop as a useful low-end compatibility test, but do not assume it represents the final deployment hardware.
- Make hardware-specific choices configurable rather than hard-coded.

### Decision to revisit

Decide whether the long-term target is the old laptop or a newer machine. This determines how aggressively to optimise for CPU-only inference, memory use, and small models. Also confirm whether voice input needs English only or both Danish and English.

## Implementation progress

### Completed on main

- Preserved the original Python modules under `legacy/vibe_os/` for reference.
- Kept the active application modules, configuration values, agent loop, Ollama model, Docker sandbox, and Piper TTS in place.
- Reworked `vibe_os/stt.py` to use short reads from `sounddevice.InputStream` instead of repeatedly starting blocking `sd.rec()` recordings.
- Added optional Porcupine on-device detection for the built-in "Computer" wake phrase, with finite sensitivity and positive frame-length validation, plus safe defaults for malformed values. The initialized engine is now reused across wake cycles and released on runtime failure or process exit, avoiding repeated engine initialization on every activation. The fallback Whisper Tiny path remains available without an AccessKey and is also used if Porcupine fails at runtime. Added configurable sensitivity, `requirements-wakeword.txt`, and environment-variable setup documentation.
- Added optional WebRTC VAD using valid 20 ms PCM frames, with configurable aggressiveness and the original amplitude threshold as the default/fallback. Added `requirements-vad.txt` and setup documentation. Runtime processing failures also disable the broken VAD and fall back to the amplitude threshold.
- Added speech gating so Whisper Tiny is run on detected speech candidates rather than continuously transcribing silence.
- Replaced general-purpose resampling with `scipy.signal.resample_poly` for the fixed 44.1 kHz to 16 kHz conversion.
- Cached the exact default SciPy Kaiser FIR coefficients for the fixed 44.1 kHz to 16 kHz ratio and pass a per-call copy into `resample_poly`. This avoids redesigning its 8,821-tap filter on every 100 ms microphone frame; a regression test compares output against SciPy's original default path and checks the cached coefficients are not mutated.
- Kept the existing `Computer` wake phrase, Tiny/Base Whisper model choices, CPU int8 configuration, English transcription, 0.02 threshold, 1.5-second command silence setting, and 15-second command cap.
- Added opt-in faster-whisper device and compute-type overrides (`VIBEOS_STT_DEVICE`, `VIBEOS_STT_COMPUTE_TYPE`) for CUDA/other CTranslate2 experiments while preserving CPU/int8 as the default. Benchmark session metadata records the effective STT runtime.
- Fixed the wake-to-command hand-off: if the user says "Computer, do this" in one uninterrupted utterance, the wake listener retains the full utterance and the existing Base model transcribes it as the command. Tiny is used only to gate wake detection; Base gets a second chance if Tiny missed command words.
- Both wake paths retain audio after detecting "Computer". The Whisper path continues capturing after detection mid-utterance rather than truncating a long inline command at its six-second candidate evaluation window. The existing 15-second maximum is retained.
- Replaced floating-point elapsed-time loops with integer frame counters so the 15-second maximum and silence boundaries do not drift by extra frames.
- Added unit regression tests for wake-phrase parsing, inline-audio hand-off, long utterance retention, Porcupine frame buffering and fallback, WebRTC VAD frame format, optional-package fallback, and aggressiveness bounds, 44.1 kHz-to-16 kHz frame sizing, and command-capture pre-roll/silence boundaries in `tests/test_stt.py`.
- Added parser regression tests in `tests/test_parser.py` and configuration-default tests in `tests/test_config.py`.
- Added runtime and development dependency manifests, a lightweight test dependency manifest, and a GitHub Actions workflow for syntax checks and unit tests on Linux and Windows. The Rust CI job additionally installs the Python test dependencies, reruns the full Python regression suite with the built Rust binary present, and runs the real executable/Python-adapter pipe integration check.
- The Python suite now contains 91 regression tests across speech input, the Rust process adapter, parser behaviour, configuration defaults, and benchmark tooling. The Rust crate now has 31 unit tests across the library and CLI for signal processing across supported sample rates (including 8 kHz and 192 kHz sidecar smoke coverage), streaming, command segmentation, non-finite sample handling in both the resampler and frame buffer, terminal stream finalization, speech-threshold and invalid level-threshold validation, bounded pre-roll retention, and fragmented stdin protocol framing.
- Added per-stage timing metrics for active audio backend, resampling, total wake-wait time, Porcupine initialization and processing, Whisper wake-model initialization and inference, command-model initialization, command capture, captured audio duration, and command transcription. Command capture also records its stop reason and actual trailing-silence endpoint delay. Both wake engines record wake-utterance endpoint delay and whether capture ended on silence or the duration cap.
- Added `scripts/voice_benchmark.py` to collect repeatable JSONL measurements without starting Ollama, Docker, the agent, or Piper. Each run now records a session header with Python version, OS/platform, CPU architecture/processor/logical-core count, default microphone name/host API/input channels/sample rate when available, requested audio/VAD backends, whether Porcupine is configured (never the key), and sample count. Benchmark count arguments are validated before opening the microphone. Each JSONL run ends with mean, median, minimum, and maximum summaries for available timing metrics, including partial runs. Each interaction record identifies the actual audio and VAD backends used, and the final summary now separates metrics by actual audio/VAD/wake backend combination so fallback samples are not blended into a misleading average. It also aggregates wake and command capture stop reasons. Wall-clock interaction time includes idle waiting for the wake phrase and time spent speaking. The benchmark separates Python CPU from Rust sidecar CPU and records end-of-interaction RSS in MiB for both processes; install optional `psutil` for child-process CPU and memory measurements. Use `--redact-commands` to keep recognized speech out of console and JSONL output.
- Added `PHYSICAL-TEST-PLAN.md` with baseline, Porcupine, WebRTC VAD, and full-application validation steps, plus `TEST-LEDGER.md` as the consolidated checklist for every automated, integration, microphone, and full-app test still owed.
- Added a one-time console warning if the audio input stream reports an overflow, so dropped microphone frames are visible during final hardware testing.
- Added microphone frame-shape and exact sample-count validation before resampling, preventing an unexpected multichannel or truncated device read from being silently flattened into mono audio. Unconvertible device payloads now raise a clear microphone-input error before either resampling backend is called.
- Added `vibe_os/__init__.py` and corrected the README launch instructions to run the entry point from the application directory.

### Validation still required

No CI result is required to continue development, and no one should wait for GitHub Actions. The assistant environment does not have a Rust compiler, so compilation and executable tests must be run locally later with OpenCode. The new `scripts/validate_local.ps1` runs Python syntax checks, Python regression tests, Rust formatting, Rust unit tests, a Rust release build, and a real sidecar protocol smoke test where the toolchains are installed. See `OPENCODE-LOCAL-VALIDATION.md` for the exact handoff instructions. Track every result in `TEST-LEDGER.md`; no item is complete until its actual command or physical procedure has been run and recorded. These checks do not require a microphone. Physical validation remains a separate final phase using `PHYSICAL-TEST-PLAN.md` and `scripts/voice_benchmark.py`.

### Rust sidecar implementation (code added; verification pending)

An isolated Rust audio crate now lives in `rust/`, alongside the Python implementation.

- Added a dependency-free streaming windowed-sinc resampler for mono float32 audio, including 44.1 kHz to 16 kHz conversion. Rational phase kernels are precomputed once at startup (160 phases for the default 44.1 kHz to 16 kHz ratio), with regression coverage for full-cycle indexing, removing repeated window/sinc trigonometry from the per-sample real-time loop.
- The FIR is causal with a fixed 32-input-sample delay (about 0.73 ms at 44.1 kHz), allowing each 100 ms microphone frame to produce its corresponding 16 kHz frame without waiting for future audio.
- Added arbitrary-chunk frame buffering, peak/RMS measurement, the original amplitude-threshold speech gate, and a pre-roll/silence/max-duration command segmenter as reusable Rust primitives. The segmenter can mirror the current 100 ms / 3-frame pre-roll / 1.5-second silence / 15-second maximum settings.
- Added a pipe-compatible `vibeos-audio` executable using little-endian float32 stdin/stdout.
- Added a Python subprocess adapter in `vibe_os/rust_audio.py`. It is opt-in via `VIBEOS_AUDIO_BACKEND=rust`; the default remains SciPy. Missing or failed Rust binaries automatically fall back to SciPy.
- Added Rust unit tests for duration, live frame output, chunk-boundary invariance, bounded memory, passband response, anti-alias filtering, frame buffering with final partial-frame draining and non-finite/out-of-range input sanitization, level measurement, and command segmentation, plus CLI tests for fragmented little-endian float input and incomplete trailing samples, and Python tests for the subprocess bridge, fallback, startup failure, partial pipe reads/writes, early process exit, shutdown timeout cleanup, strict sample-rate validation, input sanitization without caller mutation, non-mono input shape rejection, corrupt sidecar output rejection, and context-managed cleanup.
- Added a cross-platform GitHub Actions job to format, test, and build the Rust crate on Linux and Windows.

The Rust code has not yet been compiled in this environment because the Rust toolchain is unavailable here. Its resampler and segmenter now sanitize non-finite samples to silence, with regression tests to prevent corrupt floating-point input from contaminating the stream. Treat it as unverified until OpenCode runs the local formatting, test, and release-build commands. GitHub Actions is optional and is not a blocker. The default Python audio path remains unchanged.

### Next engineering step

Continue implementation work and close remaining code-level gaps without changing application defaults or unrelated systems. Once implementation is ready for validation, use OpenCode to run `scripts/validate_local.ps1` and fix genuine compile or test failures without weakening tests. Keep all microphone and physical checks deferred to the final PC session, then compare Rust and SciPy on the actual microphone. Only consider making Rust the default after audio quality, frame timing, stability, and end-to-end voice behaviour are confirmed. Keep Ollama, Docker, the agent prompt, and Piper unchanged.


### Local validation handoff

- `scripts/validate_local.ps1` is the repeatable Windows/PowerShell entry point for offline checks.
- `OPENCODE-LOCAL-VALIDATION.md` gives OpenCode the scope, commands, failure-handling rules, and explicit instruction to defer microphone tests.
- No paid GitHub Actions run or remote CI response is needed to continue coding.
