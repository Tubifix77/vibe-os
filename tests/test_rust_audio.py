"""Tests for the optional Rust audio sidecar adapter."""

import io
import unittest
from unittest.mock import Mock, patch

import numpy as np

from vibe_os.rust_audio import RustAudioResampler


class FakeProcess:
    def __init__(self, output):
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(output)
        self.returncode = None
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
    def test_rejects_non_16khz_output(self, _is_file, popen, _register):
        with self.assertRaises(ValueError):
            RustAudioResampler(44_100, 8_000)
        popen.assert_not_called()

    @patch("vibe_os.rust_audio.subprocess.Popen")
    def test_rejects_invalid_input_sample_rates_before_starting_process(self, popen):
        for sample_rate in (0, 7_999, 192_001, 44_100.5):
            with self.subTest(sample_rate=sample_rate):
                with self.assertRaises(ValueError):
                    RustAudioResampler(sample_rate)
        popen.assert_not_called()

    @patch("vibe_os.rust_audio.atexit.register")
    @patch("vibe_os.rust_audio.subprocess.Popen")
    @patch("vibe_os.rust_audio.Path.is_file", return_value=True)
    def test_context_manager_closes_the_sidecar(self, _is_file, popen, _register):
        process = FakeProcess(b"")
        popen.return_value = process
        with RustAudioResampler(44_100) as converter:
            self.assertFalse(converter.closed)
        self.assertTrue(converter.closed)
        self.assertTrue(process.waited)
        with self.assertRaises(RuntimeError):
            converter.__enter__()

    @patch("vibe_os.rust_audio.Path.is_file", return_value=False)
    def test_reports_missing_executable(self, _is_file):
        with self.assertRaises(FileNotFoundError):
            RustAudioResampler(44_100)


if __name__ == "__main__":
    unittest.main()
