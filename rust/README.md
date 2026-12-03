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
- Fixed-size frame buffering.
- Peak/RMS measurement and the existing amplitude-threshold speech gate.
- No Python, neural model, cloud, or third-party crate dependency.

Wake detection, WebRTC VAD, Whisper, microphone device selection, and the VibeOS
agent remain in their existing Python components. Rust should not duplicate
model inference or change application settings.

## Build and test

Install the Rust stable toolchain, then from the repository root:

    cargo fmt --manifest-path rust/Cargo.toml -- --check
    cargo test --manifest-path rust/Cargo.toml
    cargo build --release --manifest-path rust/Cargo.toml

The tests check output duration, chunk-boundary invariance, passband level,
anti-alias attenuation, frame buffering, and level measurement.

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
