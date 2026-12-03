# VibeOS Rust audio core

This is an experimental, standalone Rust implementation of low-level audio
processing currently present in the Python voice input path. It is developed
alongside Python. The application keeps the Python/SciPy path as its default;
the Rust backend is available only when explicitly opted in.

## Current scope

- Stateful mono f32 streaming resampling, including 44.1 kHz to 16 kHz.
- Windowed-sinc low-pass filtering to suppress aliasing before downsampling.
- Arbitrary input chunk sizes without losing samples at chunk boundaries.
- Causal FIR filtering with a fixed 32-input-sample delay (about 0.73 ms at 44.1 kHz), avoiding a wait for future microphone frames.
- Fixed-size frame buffering with an explicit way to retrieve the final incomplete frame.
- Peak/RMS measurement and the existing amplitude-threshold speech gate.
- Non-finite audio values are normalized to silence so a corrupt float cannot poison the resampled stream or captured command.
- Pre-roll, trailing-silence, and maximum-duration command segmentation.
- No Python, neural model, cloud, or third-party crate dependency.

Wake detection, WebRTC VAD, Whisper, microphone device selection, and the VibeOS
agent remain in their existing Python components. Rust should not duplicate
model inference or change application settings.

## Build and test

Install the Rust stable toolchain, then from the repository root:

    cargo fmt --manifest-path rust/Cargo.toml
    cargo test --manifest-path rust/Cargo.toml
    cargo build --release --manifest-path rust/Cargo.toml
    python scripts/test_rust_sidecar.py

The resampler precomputes its rational phase kernels at startup, avoiding repeated window and sinc trigonometry in the real-time output loop. Kernel storage is capped at 16,384 phases (about 8.1 MiB of f64 coefficients at 65 taps per phase), preventing pathological memory use for nearly-coprime rate pairs; the app's fixed 16 kHz output stays within this bound. For the default 44.1 kHz to 16 kHz ratio this is 160 reusable 65-tap kernels; the 48 kHz to 16 kHz ratio uses one. Output positions advance with an integer remainder accumulator instead of a 128-bit multiply/divide for every sample. Output vectors are sized from the available input backlog to avoid repeated growth allocations, and the CLI batches encoded samples into buffered writes. Regression tests check phase-period sizing, full-cycle indexing, and verify the precomputed coefficients against the direct windowed-sinc formula. The tests check output duration across supported input rates, 100 ms live-frame output, chunk-boundary
invariance, bounded memory, passband level, DC gain, anti-alias attenuation, frame
buffering, level measurement, and command segmentation including its maximum-duration cap, non-finite input sanitization, terminal resampler finalization, bounded pre-roll retention, speech-threshold validation, and fragmented CLI input framing, batched little-endian output writes, and corrupt floating-point values sent through the real executable and through the Python adapter, plus fragmented audio chunks passed through the Python adapter to the compiled sidecar. A resampler is terminal after `finish()`; repeated finishes and later pushes return no further samples. The segmenter rejects non-finite or negative speech thresholds.

To mirror the current
Python capture defaults at 16 kHz, construct the segmenter with frame size 1600,
pre-roll 3 frames, silence limit 15 frames, maximum 150 frames, and threshold
0.02.

## Streaming process protocol

The vibeos-audio executable is a small pipe-compatible prototype:

- stdin: little-endian mono IEEE-754 f32 samples at 44,100 Hz by default.
- stdout: little-endian mono f32 samples at 16,000 Hz.
- stderr: diagnostics only.
- Optional argument: --input-rate 48000 (or another supported rate).
- EOF finalizes the stream; an incomplete 4-byte sample is reported as an error.

The Python adapter in vibe_os/rust_audio.py starts this process only when
VIBEOS_AUDIO_BACKEND=rust is explicitly set. It streams float32 frames to stdin,
reads the corresponding 16 kHz frames from stdout, and falls back to the
existing SciPy path if the executable is absent or exits unexpectedly. The
default remains Python/SciPy until both backends have been compared on real
microphone recordings and the full application has passed its physical test
plan.
