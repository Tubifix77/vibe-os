"""Tests for repeatable voice benchmark metadata and argument validation."""

import argparse
import unittest
from unittest.mock import patch

from scripts import voice_benchmark


class VoiceBenchmarkTests(unittest.TestCase):
    def test_positive_int_accepts_positive_counts(self):
        self.assertEqual(voice_benchmark.positive_int("1"), 1)
        self.assertEqual(voice_benchmark.positive_int("10"), 10)

    def test_positive_int_rejects_zero_negative_and_non_integer(self):
        for value in ("0", "-1", "ten"):
            with self.subTest(value=value):
                with self.assertRaises(argparse.ArgumentTypeError):
                    voice_benchmark.positive_int(value)

    def test_rust_total_cpu_is_unknown_when_sidecar_cannot_be_measured(self):
        with patch.object(voice_benchmark, "wait_for_wake"), patch.object(
            voice_benchmark, "listen_command", return_value="open browser"
        ), patch.object(
            voice_benchmark,
            "get_last_metrics",
            return_value={"audio_backend": "rust"},
        ), patch.object(
            voice_benchmark, "sidecar_cpu_snapshot", return_value=(None, None)
        ):
            result = voice_benchmark.collect_interaction(1)

        self.assertIsNone(result["interaction_sidecar_cpu_seconds"])
        self.assertIsNone(result["interaction_total_cpu_seconds"])

    def test_sidecar_cpu_delta_handles_persistent_and_new_child_processes(self):
        self.assertEqual(
            voice_benchmark.sidecar_cpu_delta((123, 2.5), (123, 4.0)),
            1.5,
        )
        self.assertEqual(
            voice_benchmark.sidecar_cpu_delta((None, None), (456, 0.75)),
            0.75,
        )
        self.assertIsNone(
            voice_benchmark.sidecar_cpu_delta((123, 2.5), (None, None))
        )

    def test_sidecar_cpu_delta_does_not_assume_zero_after_failed_snapshot(self):
        self.assertIsNone(
            voice_benchmark.sidecar_cpu_delta((123, None), (123, 4.0))
        )

    def test_system_memory_metadata_is_optional_and_failure_safe(self):
        old_psutil = voice_benchmark.psutil
        try:
            voice_benchmark.psutil = None
            self.assertIsNone(voice_benchmark.system_memory_total_mib())
            voice_benchmark.psutil = type(
                "BrokenPsutil", (), {"virtual_memory": staticmethod(
                    lambda: (_ for _ in ()).throw(RuntimeError("unavailable"))
                )}
            )()
            self.assertIsNone(voice_benchmark.system_memory_total_mib())
        finally:
            voice_benchmark.psutil = old_psutil

    def test_process_memory_snapshot_reports_python_and_rust_rss(self):
        class FakeProcess:
            def __init__(self, pid):
                self.pid = pid

            def memory_info(self):
                return type("Memory", (), {"rss": self.pid * 1024 * 1024})()

        fake_psutil = type(
            "FakePsutil",
            (),
            {"Process": staticmethod(lambda pid: FakeProcess(pid))},
        )()
        old_psutil = voice_benchmark.psutil
        old_resampler = voice_benchmark.stt._rust_resampler
        try:
            voice_benchmark.psutil = fake_psutil
            voice_benchmark.stt._rust_resampler = type(
                "FakeResampler", (), {"process": type("Child", (), {"pid": 7})()}
            )()
            with patch.object(voice_benchmark.os, "getpid", return_value=3):
                self.assertEqual(voice_benchmark.process_memory_snapshot(), (3.0, 7.0))
        finally:
            voice_benchmark.psutil = old_psutil
            voice_benchmark.stt._rust_resampler = old_resampler

    def test_sidecar_cpu_snapshot_reads_child_process_cpu(self):
        fake_process = type(
            "FakeProcess", (), {"cpu_times": lambda self: type(
                "Times", (), {"user": 1.25, "system": 0.5}
            )()}
        )()
        fake_psutil = type(
            "FakePsutil", (), {"Process": staticmethod(lambda pid: fake_process)}
        )()
        old_psutil = voice_benchmark.psutil
        old_resampler = voice_benchmark.stt._rust_resampler
        try:
            voice_benchmark.psutil = fake_psutil
            voice_benchmark.stt._rust_resampler = type(
                "FakeResampler", (), {"process": type("Child", (), {"pid": 42})()}
            )()
            self.assertEqual(
                voice_benchmark.sidecar_cpu_snapshot(),
                (42, 1.75),
            )
        finally:
            voice_benchmark.psutil = old_psutil
            voice_benchmark.stt._rust_resampler = old_resampler

    def test_interaction_record_can_redact_recognized_command(self):
        source = {"sample": 1, "command": "private spoken text", "wake_wait_seconds": 2.0}

        redacted = voice_benchmark.interaction_record(source, redact_command=True)

        self.assertEqual(redacted["command"], "[redacted]")
        self.assertEqual(source["command"], "private spoken text")
        self.assertEqual(
            voice_benchmark.interaction_record(source)["command"],
            "private spoken text",
        )

    def test_summary_reports_mean_median_minimum_and_maximum(self):
        results = [
            {
                "interaction_elapsed_seconds": 2.0,
                "wake_wait_seconds": 1.0,
                "wake_endpoint_delay_seconds": 0.6,
                "command_endpoint_delay_seconds": 1.5,
                "wake_capture_stop_reason": "silence",
                "command_capture_stop_reason": "silence",
            },
            {
                "interaction_elapsed_seconds": 4.0,
                "wake_wait_seconds": 3.0,
                "wake_endpoint_delay_seconds": 0.6,
                "command_endpoint_delay_seconds": 1.5,
                "wake_capture_stop_reason": "silence",
                "command_capture_stop_reason": "max_duration",
            },
            {
                "interaction_elapsed_seconds": 6.0,
                "wake_wait_seconds": 5.0,
                "wake_capture_stop_reason": "max_duration",
                "command_capture_stop_reason": "no_speech",
            },
        ]

        summary = voice_benchmark.summarize_interactions(results)

        self.assertEqual(summary["completed_samples"], 3)
        self.assertEqual(
            summary["metrics"]["interaction_elapsed_seconds"],
            {"mean": 4.0, "median": 4.0, "min": 2.0, "max": 6.0},
        )
        self.assertEqual(summary["metrics"]["wake_wait_seconds"]["median"], 3.0)
        self.assertEqual(summary["metrics"]["wake_endpoint_delay_seconds"]["median"], 0.6)
        self.assertEqual(summary["metrics"]["command_endpoint_delay_seconds"]["median"], 1.5)
        self.assertEqual(
            summary["stop_reasons"],
            {
                "wake": {"max_duration": 1, "silence": 2},
                "command": {"max_duration": 1, "no_speech": 1, "silence": 1},
            },
        )

    def test_summary_handles_no_results(self):
        self.assertEqual(
            voice_benchmark.summarize_interactions([]),
            {
                "type": "summary",
                "completed_samples": 0,
                "metrics": {},
                "by_backend": {},
                "stop_reasons": {"wake": {}, "command": {}},
            },
        )

    def test_summary_separates_actual_audio_vad_and_wake_backends(self):
        results = [
            {
                "audio_backend": "scipy",
                "vad_backend": "amplitude",
                "wake_backend": "whisper-tiny",
                "resampling_seconds": 0.02,
            },
            {
                "audio_backend": "rust",
                "vad_backend": "amplitude",
                "wake_backend": "whisper-tiny",
                "resampling_seconds": 0.01,
            },
            {
                "audio_backend": "rust",
                "vad_backend": "webrtcvad",
                "wake_backend": "porcupine",
                "resampling_seconds": 0.005,
            },
        ]

        summary = voice_benchmark.summarize_interactions(results)

        self.assertEqual(summary["completed_samples"], 3)
        self.assertEqual(len(summary["by_backend"]), 3)
        rust_group = summary["by_backend"][
            "audio=rust|vad=amplitude|wake=whisper-tiny"
        ]
        self.assertEqual(rust_group["completed_samples"], 1)
        self.assertEqual(rust_group["metrics"]["resampling_seconds"]["mean"], 0.01)

    def test_interaction_records_total_elapsed_voice_input_time(self):
        with patch.object(voice_benchmark, "wait_for_wake"), patch.object(
            voice_benchmark, "listen_command", return_value="open browser"
        ), patch.object(
            voice_benchmark, "get_last_metrics", return_value={"wake_wait_seconds": 1.0}
        ):
            result = voice_benchmark.collect_interaction(3)

        self.assertEqual(result["sample"], 3)
        self.assertEqual(result["command"], "open browser")
        self.assertEqual(result["wake_wait_seconds"], 1.0)
        self.assertGreaterEqual(result["interaction_elapsed_seconds"], 0.0)
        self.assertGreaterEqual(result["interaction_python_cpu_seconds"], 0.0)
        self.assertIsNone(result["interaction_sidecar_cpu_seconds"])
        self.assertEqual(
            result["interaction_total_cpu_seconds"],
            result["interaction_python_cpu_seconds"],
        )

    def test_hardware_metadata_records_default_microphone_without_secrets(self):
        device = {
            "name": "Test Microphone",
            "hostapi": 0,
            "max_input_channels": 2,
            "default_samplerate": 48_000.0,
        }
        with patch.object(voice_benchmark.stt.sd, "query_devices", return_value=device), patch.object(
            voice_benchmark.stt.sd, "query_hostapis", return_value=[{"name": "Test Host"}]
        ):
            metadata = voice_benchmark.collect_hardware_metadata()

        self.assertEqual(metadata["microphone"]["name"], "Test Microphone")
        self.assertEqual(metadata["microphone"]["host_api"], "Test Host")
        self.assertEqual(metadata["microphone"]["max_input_channels"], 2)
        self.assertNotIn("PICOVOICE_ACCESS_KEY", metadata)

    def test_hardware_metadata_survives_missing_audio_device(self):
        with patch.object(
            voice_benchmark.stt.sd, "query_devices", side_effect=RuntimeError("no device")
        ):
            metadata = voice_benchmark.collect_hardware_metadata()
        self.assertIsNone(metadata["microphone"])
        self.assertEqual(metadata["microphone_query_error"], "RuntimeError")


if __name__ == "__main__":
    unittest.main()
