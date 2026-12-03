"""Tests for the optional Rust audio sidecar adapter."""

import io
import subprocess
import unittest
from unittest.mock import Mock, patch

import numpy as np

from vibe_os.rust_audio import RustAudioResampler


class PartialWriter(io.BytesIO):
    def __init__(self, max_write):
        super().__init__()
        self.max_write = max_write

    def write(self, payload):
        return super().write(payload[: self.max_write])


class PartialReader(io.BytesIO):
    def __init__(self, payload, max_read):
        super().__init__(payload)
        self.max_read = max_read

    def read(self, size=-1):
        if size < 0:
            size = self.max_read
        return super().read(min(size, self.max_read))


class FakeProcess:
    def __init__(self, output, max_read=None, max_write=None, returncode=None):
        self.stdin = PartialWriter(max_write) if max_write else io.BytesIO()
        self.stdout = (
            PartialReader(output, max_read) if max_read else io.BytesIO(output)
        )
        self.returncode = returncode
        self.killed = False
        self.waited = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.waited = True
        self.returncode = 0
        return 0

    def kill(self):
        self.killed = True
        self.returncode = -9


class StuckProcess(FakeProcess):
    def wait(self, timeout=None):
        if not self.killed:
            raise subprocess.TimeoutExpired("vibeos-audio", timeout)
        self.waited = True
        self.returncode = 0
        return 0


class RustAudioAdapterTests(unittest.TestCase):
    @patch("vibe_os.rust_audio.atexit.register")
    @patch("vibe_os.rust_audio.subprocess.Popen")
    @patch("vibe_os.rust_audio.Path.is_file", return_value=True)
    def test_sends_float32_and_reads_exact_converted_frame(
        self, _is_file, popen, _register
    ):
        expected = np.linspace(-0.5, 0.5, 1600, dtype="<f4")
        process = FakeProcess(expected.tobytes())
        popen.return_value = process

        converter = RustAudioResampler(44_100)
        source = np.linspace(-1.0, 1.0, 4410, dtype=np.float32)
        result = converter.convert(source)

        self.assertEqual(result.size, 1600)
        np.testing.assert_allclose(result, expected)
        written = process.stdin.getvalue()
        np.testing.assert_array_equal(
            np.frombuffer(written, dtype="<f4"), source
        )
        self.assertEqual(
            popen.call_args.args[0][-2:],
            ["--input-rate", "44100"],
        )
        converter.close()
        self.assertTrue(process.waited)

    @patch("vibe_os.rust_audio.atexit.register")
    @patch("vibe_os.rust_audio.subprocess.Popen")
    @patch("vibe_os.rust_audio.Path.is_file", return_value=True)
    def test_rejects_non_mono_shapes_without_writing_to_sidecar(
        self, _is_file, popen, _register
    ):
        process = FakeProcess(b"")
        popen.return_value = process
        converter = RustAudioResampler(44_100)

        for invalid in (
            np.zeros((4410, 2), dtype=np.float32),
            np.asarray(0.25, dtype=np.float32),
        ):
            with self.subTest(shape=invalid.shape), self.assertRaisesRegex(
                ValueError, "one-dimensional mono"
            ):
                converter.convert(invalid)

        self.assertEqual(process.stdin.getvalue(), b"")
        self.assertEqual(converter._total_input_samples, 0)
        converter.close()

    @patch("vibe_os.rust_audio.atexit.register")
    @patch("vibe_os.rust_audio.subprocess.Popen")
    @patch("vibe_os.rust_audio.Path.is_file", return_value=True)
    def test_sanitizes_input_without_mutating_callers_array(
        self, _is_file, popen, _register
    ):
        process = FakeProcess(np.zeros(2, dtype="<f4").tobytes())
        popen.return_value = process
        converter = RustAudioResampler(44_100)
        source = np.array([np.nan, np.inf, -np.inf, 2.0, -2.0], dtype=np.float32)
        original = source.copy()

        result = converter.convert(source)

        self.assertEqual(result.size, 2)
        written = np.frombuffer(process.stdin.getvalue(), dtype="<f4")
        np.testing.assert_array_equal(written, [0.0, 1.0, -1.0, 1.0, -1.0])
        np.testing.assert_equal(source, original)
        converter.close()

    @patch("vibe_os.rust_audio.atexit.register")
    @patch("vibe_os.rust_audio.subprocess.Popen")
    @patch("vibe_os.rust_audio.Path.is_file", return_value=True)
    def test_invalid_sidecar_output_closes_process_and_is_rejected(
        self, _is_file, popen, _register
    ):
        for invalid_output in (
            np.full(1600, np.nan, dtype="<f4"),
            np.full(1600, 1.01, dtype="<f4"),
        ):
            with self.subTest(sample=invalid_output[0]):
                process = FakeProcess(invalid_output.tobytes())
                popen.return_value = process
                converter = RustAudioResampler(44_100)

                with self.assertRaisesRegex(RuntimeError, "returned invalid audio"):
                    converter.convert(np.zeros(4410, dtype=np.float32))

                self.assertTrue(converter.closed)
                self.assertTrue(process.waited)
                self.assertTrue(process.stdout.closed)

    @patch("vibe_os.rust_audio.atexit.register")
    @patch("vibe_os.rust_audio.subprocess.Popen")
    @patch("vibe_os.rust_audio.Path.is_file", return_value=True)
    def test_arbitrary_input_chunks_keep_the_cumulative_sample_count(
        self, _is_file, popen, _register
    ):
        expected = np.arange(1600, dtype="<f4")
        process = FakeProcess(expected.tobytes())
        popen.return_value = process
        converter = RustAudioResampler(44_100)

        chunks = [np.zeros(137, dtype=np.float32) for _ in range(32)]
        chunks.append(np.zeros(26, dtype=np.float32))
        converted = [converter.convert(chunk) for chunk in chunks]

        self.assertEqual(sum(part.size for part in converted), 1600)
        np.testing.assert_array_equal(np.concatenate(converted), expected)
        self.assertEqual(converter._total_input_samples, 4410)
        self.assertEqual(converter._total_output_samples, 1600)
        converter.close()

    @patch("vibe_os.rust_audio.atexit.register")
    @patch("vibe_os.rust_audio.subprocess.Popen")
    @patch("vibe_os.rust_audio.Path.is_file", return_value=True)
    def test_rejects_non_integer_or_non_16khz_output(self, _is_file, popen, _register):
        for output_rate in (8_000, 16_000.0, "16000", True):
            with self.subTest(output_rate=output_rate):
                with self.assertRaises(ValueError):
                    RustAudioResampler(44_100, output_rate)
        popen.assert_not_called()

    @patch("vibe_os.rust_audio.subprocess.Popen")
    def test_rejects_invalid_input_sample_rates_before_starting_process(self, popen):
        for sample_rate in (0, 7_999, 192_001, 44_100.5):
            with self.subTest(sample_rate=sample_rate):
                with self.assertRaises(ValueError):
                    RustAudioResampler(sample_rate)
        popen.assert_not_called()

    @patch("vibe_os.rust_audio.atexit.unregister")
    @patch("vibe_os.rust_audio.atexit.register")
    @patch("vibe_os.rust_audio.subprocess.Popen")
    @patch("vibe_os.rust_audio.Path.is_file", return_value=True)
    def test_context_manager_closes_the_sidecar(
        self, _is_file, popen, _register, unregister
    ):
        process = FakeProcess(b"")
        popen.return_value = process
        with RustAudioResampler(44_100) as converter:
            self.assertFalse(converter.closed)
        self.assertTrue(converter.closed)
        self.assertTrue(process.waited)
        self.assertTrue(process.stdout.closed)
        unregister.assert_called_once_with(converter.close)
        converter.close()
        unregister.assert_called_once_with(converter.close)
        with self.assertRaises(RuntimeError):
            converter.__enter__()

    @patch("vibe_os.rust_audio.atexit.register")
    @patch("vibe_os.rust_audio.subprocess.Popen")
    @patch("vibe_os.rust_audio.Path.is_file", return_value=True)
    def test_close_kills_sidecar_when_graceful_shutdown_times_out(
        self, _is_file, popen, _register
    ):
        process = StuckProcess(b"")
        popen.return_value = process
        converter = RustAudioResampler(44_100)

        converter.close()

        self.assertTrue(converter.closed)
        self.assertTrue(process.killed)
        self.assertTrue(process.waited)
        self.assertTrue(process.stdout.closed)

    @patch("vibe_os.rust_audio.atexit.register")
    @patch("vibe_os.rust_audio.subprocess.Popen")
    @patch("vibe_os.rust_audio.Path.is_file", return_value=True)
    def test_handles_partial_pipe_reads_and_writes(
        self, _is_file, popen, _register
    ):
        expected = np.arange(8, dtype="<f4")
        process = FakeProcess(expected.tobytes(), max_read=3, max_write=5)
        popen.return_value = process
        converter = RustAudioResampler(44_100)
        source = np.linspace(-0.5, 0.5, 22, dtype=np.float32)

        result = converter.convert(source)

        np.testing.assert_array_equal(result, expected)
        np.testing.assert_array_equal(
            np.frombuffer(process.stdin.getvalue(), dtype="<f4"), source
        )
        converter.close()

    @patch("vibe_os.rust_audio.atexit.register")
    @patch("vibe_os.rust_audio.subprocess.Popen")
    @patch("vibe_os.rust_audio.Path.is_file", return_value=True)
    def test_unexpected_eof_closes_sidecar_and_prevents_reuse(
        self, _is_file, popen, _register
    ):
        process = FakeProcess(b"")
        popen.return_value = process
        converter = RustAudioResampler(44_100)

        with self.assertRaisesRegex(RuntimeError, "pipe/protocol failed"):
            converter.convert(np.zeros(4410, dtype=np.float32))

        self.assertTrue(converter.closed)
        self.assertTrue(process.waited)
        self.assertTrue(process.stdout.closed)
        with self.assertRaisesRegex(RuntimeError, "process is not running"):
            converter.convert(np.zeros(4410, dtype=np.float32))

    @patch("vibe_os.rust_audio.atexit.register")
    @patch("vibe_os.rust_audio.subprocess.Popen")
    @patch("vibe_os.rust_audio.Path.is_file", return_value=True)
    def test_reports_sidecar_that_exited_before_conversion(
        self, _is_file, popen, _register
    ):
        process = FakeProcess(b"", returncode=2)
        popen.return_value = process
        converter = RustAudioResampler(44_100)

        with self.assertRaisesRegex(RuntimeError, "process is not running"):
            converter.convert(np.zeros(4410, dtype=np.float32))

        converter.close()

    @patch("vibe_os.rust_audio.atexit.register")
    @patch(
        "vibe_os.rust_audio.subprocess.Popen",
        side_effect=OSError("sidecar could not be started"),
    )
    @patch("vibe_os.rust_audio.Path.is_file", return_value=True)
    def test_reports_sidecar_startup_failure(self, _is_file, _popen, _register):
        with self.assertRaisesRegex(OSError, "could not be started"):
            RustAudioResampler(44_100)

    @patch("vibe_os.rust_audio.Path.is_file", return_value=False)
    def test_reports_missing_executable(self, _is_file):
        with self.assertRaises(FileNotFoundError):
            RustAudioResampler(44_100)


if __name__ == "__main__":
    unittest.main()
