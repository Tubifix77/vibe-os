"""Optional bridge to the standalone Rust audio resampler.

The Python/SciPy implementation remains the default. Set
VIBEOS_AUDIO_BACKEND=rust after building rust/Cargo.toml to opt in.
"""

import atexit
import os
from pathlib import Path
import subprocess
import sys

import numpy as np


class RustAudioResampler:
    """Persistent pipe to the Rust mono-f32 streaming resampler."""

    def __init__(self, input_rate: int, output_rate: int = 16_000):
        if not isinstance(input_rate, int) or not 8_000 <= input_rate <= 192_000:
            raise ValueError("input rate must be an integer between 8000 and 192000 Hz")
        if (
            not isinstance(output_rate, int)
            or isinstance(output_rate, bool)
            or output_rate != 16_000
        ):
            raise ValueError("the current Rust sidecar outputs integer 16000 Hz")
        configured = os.environ.get("VIBEOS_AUDIO_EXECUTABLE", "").strip()
        if configured:
            executable = Path(configured).expanduser()
        else:
            root = Path(__file__).resolve().parents[1]
            binary = "vibeos-audio.exe" if sys.platform == "win32" else "vibeos-audio"
            executable = root / "rust" / "target" / "release" / binary
        if not executable.is_file():
            raise FileNotFoundError(
                f"Rust audio executable not found at {executable}; "
                "build it with cargo build --release --manifest-path rust/Cargo.toml"
            )

        self.process = subprocess.Popen(
            [str(executable), "--input-rate", str(input_rate)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,
            bufsize=0,
        )
        self.input_rate = input_rate
        self.output_rate = output_rate
        self._total_input_samples = 0
        self._total_output_samples = 0
        self.closed = False
        atexit.register(self.close)

    def convert(self, samples: np.ndarray) -> np.ndarray:
        """Convert one arbitrary input chunk, returning its matching output."""
        if self.closed or self.process.poll() is not None:
            raise RuntimeError("Rust audio process is not running")
        # The sidecar protocol is mono. Refuse multi-channel arrays rather
        # than silently interleaving channels into a corrupt single stream.
        raw = np.asarray(samples)
        if raw.ndim != 1:
            raise ValueError("Rust audio input must be a one-dimensional mono sample array")
        # Match the Rust sidecar's input contract at the Python boundary:
        # finite mono float32 samples in [-1, 1]. Copy before sanitizing so a
        # caller's array is never modified as a side effect of conversion.
        source = np.array(raw, dtype="<f4", copy=True).reshape(-1)
        np.nan_to_num(source, copy=False, nan=0.0, posinf=1.0, neginf=-1.0)
        np.clip(source, -1.0, 1.0, out=source)
        next_input_total = self._total_input_samples + source.size
        target_output_total = (
            next_input_total * self.output_rate + self.input_rate - 1
        ) // self.input_rate
        expected = target_output_total - self._total_output_samples
        try:
            self._write_all(source.tobytes())
            self.process.stdin.flush()
            payload = self._read_exact(expected * 4)
        except (BrokenPipeError, OSError, RuntimeError, ValueError) as exc:
            # A partial write/read failure makes the byte-stream protocol
            # unusable: never leave a desynchronised sidecar around for the
            # next microphone frame. Close it now so callers can fall back.
            self.close()
            raise RuntimeError(f"Rust audio process pipe/protocol failed: {exc}") from exc
        converted = np.frombuffer(payload, dtype="<f4").astype(np.float32, copy=True)
        if not np.all(np.isfinite(converted)) or np.any(np.abs(converted) > 1.0):
            self.close()
            raise RuntimeError("Rust audio process returned invalid audio samples")
        self._total_input_samples = next_input_total
        self._total_output_samples = target_output_total
        return converted

    def _write_all(self, payload: bytes):
        view = memoryview(payload)
        while view:
            written = self.process.stdin.write(view)
            if not written:
                raise BrokenPipeError("Rust audio process stopped accepting input")
            view = view[written:]

    def _read_exact(self, size: int) -> bytes:
        chunks = []
        remaining = size
        while remaining:
            chunk = self.process.stdout.read(remaining)
            if not chunk:
                raise RuntimeError("Rust audio process closed its output unexpectedly")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def __enter__(self):
        if self.closed:
            raise RuntimeError("Rust audio process is already closed")
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False

    def close(self):
        if self.closed:
            return
        self.closed = True
        atexit.unregister(self.close)
        if self.process.stdin:
            try:
                self.process.stdin.close()
            except (OSError, ValueError):
                pass
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                self.process.kill()
            except OSError:
                pass
            self.process.wait()
        finally:
            if self.process.stdout:
                try:
                    self.process.stdout.close()
                except (OSError, ValueError):
                    pass


def create_resampler(input_rate: int, output_rate: int = 16_000):
    return RustAudioResampler(input_rate, output_rate)
