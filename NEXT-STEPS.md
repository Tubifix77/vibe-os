# Vibe-OS — Next Steps: Voice Input Improvements

**Status:** Proposed  
**Scope:** Improve Phase 4 voice input without rewriting the agent, parser, Docker sandbox, Ollama integration, or Piper output.

## Why this is the next step

The current voice input in `vibe_os/stt.py` uses faster-whisper for both wake-word detection and command transcription:

- The wake loop records a two-second chunk, runs Whisper Tiny on the CPU, and checks whether the transcript contains `computer`.
- Commands are transcribed with Whisper Base on the CPU.
- Recording is blocking (`sd.rec` followed by `sd.wait()`).
- Audio is resampled after each recording with SciPy.
- Command capture checks for silence in 0.5-second chunks and waits for 1.5 seconds of silence before stopping.

This is functional, but it does more speech recognition work than necessary for wake-word detection and adds avoidable capture/turnaround latency.

## Proposed voice pipeline

```text
Microphone (continuous capture)
        |
        v
openWakeWord — detect "Computer" locally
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

### 1. Replace Whisper-based wake-word detection

Use **openWakeWord** for local wake-word detection instead of repeatedly transcribing two-second audio chunks with Whisper Tiny.

- Start with a supported pre-trained wake-word model if it fits the desired activation phrase.
- Verify whether "Computer" is available as a suitable model; if not, evaluate training/custom-model options or another wake-word engine.
- Keep wake detection independent of the command transcription model.
- Add a confidence threshold and a short cooldown to reduce false activations and repeated triggers.

### 2. Add voice activity detection

Evaluate **Silero VAD** to detect when the user starts and finishes speaking.

- Capture audio continuously rather than starting and stopping blocking recordings for every chunk.
- Preserve a small pre-roll buffer so the first syllable is not clipped.
- Use VAD to determine command boundaries instead of relying only on a fixed silence threshold.
- Keep a configurable maximum command duration and a sensible end-of-speech silence window.
- Handle background noise and microphone-level differences.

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
2. **Wake-word experiment:** Add openWakeWord behind a small interface and compare false activations, missed activations, and CPU use.
3. **VAD experiment:** Add Silero VAD with pre-roll and configurable end-of-speech detection.
4. **Transcription benchmark:** Compare the current CPU Base setup with suitable CPU/GPU and multilingual alternatives.
5. **Integrate behind the existing interface:** Keep `wait_for_wake()` and `listen_command()` or replace them with a small, clearly defined voice-input API that returns command text.
6. **Regression test:** Confirm text mode, voice mode, agent execution, Docker isolation, and Piper output still work.
7. **Document measured results:** Record hardware, model, language, recognition accuracy, latency, and VRAM/RAM use.

## Metrics to log

Measure each stage separately rather than judging only by the overall impression:

| Metric | What it tells us |
|---|---|
| Wake-word latency | How quickly "Computer" is detected |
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

## Open question

Confirm the intended recognition languages before selecting the final Whisper model and configuration: **English only, or both Danish and English?**
