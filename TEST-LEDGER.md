# VibeOS Test Ledger

This is the single checklist for validation still owed. Items are intentionally unchecked until someone runs them and records the actual result. Do not mark a check complete because code was written or because a CI workflow was added.

## A. Automated checks — run on the Windows PC with OpenCode

Run from the repository root using `scripts/validate_local.ps1`. OpenCode should fix genuine failures, add regression coverage where needed, and rerun the complete script. Do not weaken or delete tests to obtain a pass.

- [ ] Python syntax compilation (`compileall`)
- [ ] Python regression suite (currently 91 tests: STT, Rust adapter, parser, configuration, benchmark)
- [ ] Rust formatting (`cargo fmt`, as run by the local validation script)
- [ ] Rust unit suite (currently 31 tests across the library and CLI: resampling across supported rates, precomputed phase-kernel sizing, full-cycle indexing, coefficient equivalence, fixed causal latency, duration, chunk invariance, bounded history, filtering and DC gain, frame buffering with final partial-frame draining and non-finite/out-of-range sample sanitization, level measurement, segmentation, non-finite sample handling, terminal stream finalization, bounded pre-roll retention, speech-threshold and invalid level-threshold validation, fragmented stdin framing, batched little-endian output encoding, and malformed trailing input)
- [ ] Rust release build (`cargo build --release`)
- [ ] Real executable smoke test (`scripts/test_rust_sidecar.py`, automatically run by the local validation script)
- [ ] Confirm the Python suite passes with all optional voice backends disabled (SciPy, amplitude VAD, CPU/int8 Whisper defaults; missing-binary fallback is covered by regression tests; included in `validate_local.ps1`)
- [ ] Confirm the Python suite still passes with a built Rust executable available, without changing the default backend
- [ ] Record Python, Rust/Cargo, OS, exact commands, exit codes, and any warnings in the validation report

## B. Automated integration checks — after the local build is green

- [ ] Exercise the Rust sidecar over stdin/stdout with multiple writes and uneven byte chunk boundaries (covered by the real executable smoke test)
- [ ] Verify output sample count for 44.1 kHz to 16 kHz over short, 100 ms, and multi-second streams
- [ ] Verify malformed trailing bytes produce a clear non-zero exit and stderr diagnostic (the byte-framing helper has unit coverage)
- [ ] Verify explicit supported input rates (8 kHz, 44.1 kHz, 48 kHz, and 192 kHz) and invalid input-rate arguments behave correctly (supported-rate boundaries are included in the executable smoke test)
- [ ] Verify the Python adapter handles sidecar startup failure, early process exit, partial reads/writes, invalid input sanitization, non-mono input shape rejection, corrupt output rejection, and invalid microphone sample-conversion rejection and cached-filter equivalence, Porcupine engine reuse and failure cleanup, unexpected EOF cleanup, close, and context-manager cleanup
- [ ] Exercise the Python adapter against the actual compiled sidecar with fragmented 44.1 kHz chunks, consecutive 100 ms frames, and 8 kHz, 48 kHz, and 192 kHz frames
- [ ] Verify Rust opt-in falls back to SciPy if the binary is missing or fails; verify default remains SciPy
- [ ] Check that no API keys or secrets appear in logs, benchmark JSONL, or committed files

## C. Physical microphone tests — defer until A and B are complete

Follow `PHYSICAL-TEST-PLAN.md`. Keep separate JSONL outputs for each configuration and retain them for comparison.

### Baseline microphone and wake behaviour
- [ ] Confirm Windows detects the intended microphone and record its model/device name
- [ ] Run the default Whisper Tiny + amplitude-gate baseline (10 benchmark interactions)
- [ ] Test wake phrase alone, then command in a second utterance
- [ ] Test same-utterance wake plus short command
- [ ] Test same-utterance wake plus a natural command longer than six seconds
- [ ] Test quiet, normal, and loud speech at near and farther microphone distances
- [ ] Test quiet room and ordinary background noise
- [ ] Test wake with no follow-up command
- [ ] Record missed wakes, false wakes, clipped first syllables, incorrect transcripts, and overflow warnings
- [ ] Run at least 20 intentional wake attempts
- [ ] Listen for at least 10 minutes of ordinary room audio and record false activations

### Optional wake/VAD backends
- [ ] Install and test Porcupine with a locally supplied AccessKey; do not commit or log the key
- [ ] Record Porcupine default sensitivity before tuning; compare missed wakes and false activations
- [ ] Install and test WebRTC VAD at aggressiveness 2
- [ ] Compare VAD with amplitude gating for clipped starts, early stops, delayed stops, and noise-triggered starts
- [ ] Test the fallback path when Porcupine or WebRTC VAD is unavailable or fails to initialize

### Rust versus SciPy audio backend
- [ ] Build and run the Rust sidecar on the target Windows PC
- [ ] Benchmark SciPy default and Rust opt-in using the same microphone, room, speech, and command set
- [ ] Compare sample continuity, first-word clipping, timing, CPU, stability, fallback warnings, and transcript differences
- [ ] Repeat a longer continuous session to check process stability and memory growth
- [ ] Confirm removing `VIBEOS_AUDIO_BACKEND` restores the SciPy default

### Full application regression
- [ ] Start text mode and verify ordinary task input and `quit`
- [ ] Start voice mode and verify wake and command flow
- [ ] Verify same-utterance and separate-utterance commands reach the existing agent as text
- [ ] Verify Qwen through Ollama still works
- [ ] Verify shell/file operations remain inside the disposable Docker sandbox
- [ ] Verify Piper startup, response, and shutdown speech
- [ ] Verify sandbox reset/recreation
- [ ] Verify keyboard/text mode is unaffected by optional voice backends

### Hardware and resource coverage
- [ ] Record CPU, RAM, GPU/VRAM, Windows, Python, microphone, and input-device details
- [ ] Record idle and active CPU/RAM use; record VRAM while Qwen and STT are active
- [ ] Repeat the key baseline, wake, VAD, and stability checks on the older laptop
- [ ] Compare benchmark session metadata and per-stage timing across machines
- [ ] Record any regressions, limitations, and the backend/configuration actually tested

## D. Result recording

For every completed item, add the date, machine, configuration, exact command or procedure, pass/fail, and a short observation below or in the validation report. Keep benchmark JSONL files alongside the report (but do not commit secrets or raw microphone recordings).

| Date | Machine | Section/item | Result | Evidence/report |
|---|---|---|---|---|
| | | | Pending | |

## Current status

- Implementation and test cases have been added, but no local compilation, automated test run, or physical microphone test has been performed in this assistant environment.
- All checkboxes above remain pending until verified on the user's PC.
