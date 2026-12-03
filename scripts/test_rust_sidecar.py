"""Smoke-test the built Rust audio sidecar using its real stdin/stdout protocol.

Run after `cargo build --release --manifest-path rust/Cargo.toml`.
"""

import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vibe_os.rust_audio import RustAudioResampler

BINARY_NAME = "vibeos-audio.exe" if os.name == "nt" else "vibeos-audio"
EXECUTABLE = ROOT / "rust" / "target" / "release" / BINARY_NAME


def run_valid_stream(duration_seconds, input_rate=44_100, corrupt_samples=False):
    input_count = int(input_rate * duration_seconds)
    samples = [
        0.5 * math.sin(2.0 * math.pi * 440.0 * i / input_rate)
        for i in range(input_count)
    ]
    if corrupt_samples and len(samples) >= 5:
        samples[0] = float("nan")
        samples[1] = float("inf")
        samples[2] = float("-inf")
        samples[3] = 2.0
        samples[4] = -2.0
    payload = struct.pack(f"<{len(samples)}f", *samples)
    process = subprocess.Popen(
        [str(EXECUTABLE), "--input-rate", str(input_rate)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    output_parts = []
    reader_errors = []

    def drain_stdout():
        try:
            while True:
                chunk = process.stdout.read(8192)
                if not chunk:
                    break
                output_parts.append(chunk)
        except Exception as exc:
            reader_errors.append(exc)

    reader = threading.Thread(target=drain_stdout, daemon=True)
    reader.start()
    try:
        # Deliberately split writes at non-float boundaries to exercise the CLI
        # carry buffer as well as the operating-system pipe.
        offsets = (1, 3, 10, 41, 4094, 8197, 16381, len(payload))
        start = 0
        for end in offsets:
            if start >= len(payload):
                break
            view = memoryview(payload[start:end])
            while view:
                written = process.stdin.write(view)
                if not written:
                    raise RuntimeError("sidecar stopped accepting input")
                view = view[written:]
            process.stdin.flush()
            start = end
        if start < len(payload):
            view = memoryview(payload[start:])
            while view:
                written = process.stdin.write(view)
                if not written:
                    raise RuntimeError("sidecar stopped accepting input")
                view = view[written:]
        process.stdin.close()
        reader.join(timeout=10)
        if reader.is_alive():
            raise RuntimeError("sidecar stdout did not close within 10 seconds")
        if reader_errors:
            raise RuntimeError(f"failed while reading sidecar stdout: {reader_errors[0]}")
        stderr = process.stderr.read()
        return_code = process.wait(timeout=10)
    finally:
        # Do not leak a child process or a blocked reader thread when a pipe
        # assertion fails halfway through the integration test.
        if process.poll() is None:
            try:
                process.stdin.close()
            except (OSError, ValueError):
                pass
            process.kill()
            process.wait(timeout=10)
        reader.join(timeout=2)
    output = b"".join(output_parts)
    if return_code != 0:
        raise RuntimeError(f"sidecar exited {return_code}: {stderr.decode(errors='replace')}")
    expected_count = math.ceil(input_count * 16_000 / input_rate)
    if len(output) != expected_count * 4:
        raise RuntimeError(
            f"expected {expected_count} output samples, received {len(output) // 4}"
        )
    values = struct.unpack(f"<{len(output) // 4}f", output)
    if not all(math.isfinite(value) for value in values):
        raise RuntimeError("sidecar emitted a non-finite output sample")
    if any(abs(value) > 1.0 for value in values):
        raise RuntimeError("sidecar emitted an out-of-range output sample")
    if stderr:
        raise RuntimeError(f"unexpected sidecar stderr: {stderr.decode(errors='replace')}")


def run_python_adapter_smoke():
    """Exercise the Python adapter against the actual compiled sidecar."""
    original_executable = os.environ.get("VIBEOS_AUDIO_EXECUTABLE")
    os.environ["VIBEOS_AUDIO_EXECUTABLE"] = str(EXECUTABLE)
    try:
        converter = RustAudioResampler(44_100)
        try:
            source = (
                0.5
                * np.sin(
                    2.0 * math.pi * 440.0 * np.arange(4_410, dtype=np.float64) / 44_100
                )
            ).astype(np.float32)
            chunks = [source[index:index + 137] for index in range(0, 4_410, 137)]
            output_parts = [converter.convert(chunk) for chunk in chunks]
            fragmented_output = np.concatenate(output_parts)
            if fragmented_output.size != 1_600:
                raise RuntimeError(
                    f"Python adapter returned {fragmented_output.size} samples for 100 ms"
                )

            next_frame = np.zeros(4_410, dtype=np.float32)
            second_output = converter.convert(next_frame)
            if second_output.size != 1_600:
                raise RuntimeError(
                    f"Python adapter returned {second_output.size} samples for next frame"
                )

            corrupt_frame = np.zeros(4_410, dtype=np.float32)
            corrupt_frame[:5] = [np.nan, np.inf, -np.inf, 2.0, -2.0]
            corrupt_output = converter.convert(corrupt_frame)
            if corrupt_output.size != 1_600:
                raise RuntimeError(
                    f"Python adapter returned {corrupt_output.size} samples for corrupt frame"
                )

            complete_output = np.concatenate(
                (fragmented_output, second_output, corrupt_output)
            )
            if not np.all(np.isfinite(complete_output)):
                raise RuntimeError("Python adapter received non-finite output")
            if np.any(np.abs(complete_output) > 1.0):
                raise RuntimeError("Python adapter received out-of-range output")
        finally:
            converter.close()

        converter_48k = RustAudioResampler(48_000)
        try:
            output_48k = converter_48k.convert(np.zeros(4_800, dtype=np.float32))
            if output_48k.size != 1_600:
                raise RuntimeError(
                    f"Python adapter returned {output_48k.size} samples for 48 kHz input"
                )
            if not np.all(np.isfinite(output_48k)):
                raise RuntimeError("Python adapter returned non-finite 48 kHz output")
            if np.any(np.abs(output_48k) > 1.0):
                raise RuntimeError("Python adapter returned out-of-range 48 kHz output")
        finally:
            converter_48k.close()

        for input_rate in (8_000, 192_000):
            converter_boundary = RustAudioResampler(input_rate)
            try:
                input_samples = np.zeros(input_rate // 10, dtype=np.float32)
                boundary_output = converter_boundary.convert(input_samples)
                if boundary_output.size != 1_600:
                    raise RuntimeError(
                        f"Python adapter returned {boundary_output.size} samples "
                        f"for 100 ms at {input_rate} Hz"
                    )
                if not np.all(np.isfinite(boundary_output)):
                    raise RuntimeError(
                        f"Python adapter returned non-finite output at {input_rate} Hz"
                    )
                if np.any(np.abs(boundary_output) > 1.0):
                    raise RuntimeError(
                        f"Python adapter returned out-of-range output at {input_rate} Hz"
                    )
            finally:
                converter_boundary.close()
    finally:
        if original_executable is None:
            os.environ.pop("VIBEOS_AUDIO_EXECUTABLE", None)
        else:
            os.environ["VIBEOS_AUDIO_EXECUTABLE"] = original_executable


def run_invalid_input_checks():
    malformed = subprocess.run(
        [str(EXECUTABLE)],
        input=b"\x00",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=10,
        check=False,
    )
    if malformed.returncode != 2 or b"incomplete f32 sample" not in malformed.stderr:
        raise RuntimeError("malformed trailing bytes were not rejected clearly")

    for rate in ("0", "7999", "192001", "not-a-rate"):
        invalid_rate = subprocess.run(
            [str(EXECUTABLE), "--input-rate", rate],
            input=b"",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            check=False,
        )
        if invalid_rate.returncode != 2 or not invalid_rate.stderr:
            raise RuntimeError(f"invalid input rate {rate!r} was not rejected clearly")


    for arguments in (
        ["--unknown"],
        ["--input-rate"],
        ["--input-rate", "44100", "extra"],
    ):
        invalid_arguments = subprocess.run(
            [str(EXECUTABLE), *arguments],
            input=b"",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            check=False,
        )
        if invalid_arguments.returncode != 2 or not invalid_arguments.stderr:
            raise RuntimeError(
                f"invalid CLI arguments {arguments!r} were not rejected clearly"
            )


def main():
    if not EXECUTABLE.is_file():
        print(f"Rust sidecar not found: {EXECUTABLE}", file=sys.stderr)
        return 2
    for duration in (0.1, 1.0, 3.0):
        run_valid_stream(duration)
    run_valid_stream(0.25, input_rate=48_000)
    run_valid_stream(0.1, input_rate=8_000)
    run_valid_stream(0.1, input_rate=192_000)
    run_valid_stream(0.1, corrupt_samples=True)
    run_invalid_input_checks()
    run_python_adapter_smoke()
    print("Rust sidecar and Python adapter integration checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
