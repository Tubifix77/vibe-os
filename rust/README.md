# VibeOS Rust audio core

This is an experimental, standalone Rust implementation of low-level audio
processing currently present in the Python voice input path. It is developed
alongside Python and is **not enabled by the application yet**.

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
- EOF flushes the FIR tail; an incomplete 4-byte sample is reported as an error.

A future Python adapter can start this process only when explicitly configured,
stream raw float32 frames to stdin, read converted frames from stdout, and fall
back to the existing SciPy path if the executable is absent or exits
unexpectedly. Do not enable that adapter by default until the Rust and Python
outputs have been compared on real microphone recordings and the full
application has passed its physical test plan.
