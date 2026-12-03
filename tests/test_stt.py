"""Regression tests for the voice input text-hand-off helpers."""

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import numpy as np

from vibe_os import stt
from vibe_os.stt import _command_after_wake


class WakePhraseCarryOverTests(unittest.TestCase):
    def setUp(self):
        self._saved_porcupine_engine = stt._porcupine_engine
        stt._porcupine_engine = None

    def tearDown(self):
        stt._close_porcupine_engine()
        stt._porcupine_engine = self._saved_porcupine_engine

    def test_command_after_wake_phrase_is_preserved(self):
        self.assertEqual(
            _command_after_wake("Computer, open the browser"),
            "open the browser",
        )

    def test_wake_phrase_without_command_returns_empty(self):
        self.assertEqual(_command_after_wake("Computer."), "")

    def test_wake_phrase_can_follow_a_filler_word(self):
        self.assertEqual(
            _command_after_wake("Hey computer: list my files"),
            "list my files",
        )

    def test_matching_is_case_insensitive(self):
        self.assertEqual(
            _command_after_wake("COMPUTER, check the weather"),
            "check the weather",
        )

    def test_missing_wake_phrase_returns_empty(self):
        self.assertEqual(_command_after_wake("open the browser"), "")

    def test_incidental_computer_mention_is_not_treated_as_wake_phrase(self):
        self.assertEqual(_command_after_wake("open the computer settings"), "")

    def test_inline_command_uses_base_without_waiting_for_more_audio(self):
        pending_audio = object()
        model = object()
        stt._pending_command_audio = pending_audio
        with patch.object(stt, "_get_cmd_model", return_value=model), patch.object(
            stt, "record_until_silence"
        ) as record, patch.object(stt, "transcribe", return_value="Computer, open the browser") as decode:
            self.assertEqual(stt.listen_command(), "open the browser")
        record.assert_not_called()
        decode.assert_called_once_with(pending_audio, model)
        self.assertIsNone(stt._pending_command_audio)

    def test_wake_phrase_only_then_records_a_separate_command(self):
        model = object()
        stt._pending_command_audio = "wake-audio"
        with patch.object(stt, "_get_cmd_model", return_value=model), patch.object(
            stt, "record_until_silence", return_value="command-audio"
        ) as record, patch.object(
            stt, "transcribe", side_effect=["Computer.", "list files"]
        ) as decode:
            self.assertEqual(stt.listen_command(), "list files")
        record.assert_called_once_with()
        self.assertEqual(
            decode.call_args_list,
            [call("wake-audio", model), call("command-audio", model)],
        )

    def test_base_model_strips_wake_phrase_from_inline_command(self):
        model = object()
        stt._pending_command_audio = "wake-and-command-audio"
        with patch.object(stt, "_get_cmd_model", return_value=model), patch.object(
            stt, "record_until_silence"
        ) as record, patch.object(
            stt, "transcribe", return_value="Computer, open the browser"
        ):
            self.assertEqual(stt.listen_command(), "open the browser")
        record.assert_not_called()

    def test_base_model_command_is_kept_if_it_omits_wake_phrase(self):
        model = object()
        stt._pending_command_audio = "wake-and-command-audio"
        with patch.object(stt, "_get_cmd_model", return_value=model), patch.object(
            stt, "record_until_silence"
        ) as record, patch.object(
            stt, "transcribe", return_value="open the browser"
        ):
            self.assertEqual(stt.listen_command(), "open the browser")
        record.assert_not_called()

    def test_command_about_a_computer_is_not_truncated(self):
        model = object()
        stt._pending_command_audio = "wake-and-command-audio"
        with patch.object(stt, "_get_cmd_model", return_value=model), patch.object(
            stt, "record_until_silence"
        ) as record, patch.object(
            stt, "transcribe", return_value="open the computer settings"
        ):
            self.assertEqual(stt.listen_command(), "open the computer settings")
        record.assert_not_called()

    def test_wake_detection_keeps_audio_after_six_second_candidate_window(self):
        quiet = np.zeros(1600, dtype=np.float32)
        speech = np.full(1600, 0.1, dtype=np.float32)
        # Three pre-roll frames (two quiet plus the first speech frame), enough
        # speech to reach the six-second candidate check, then trailing audio.
        frames = [quiet] * 3 + [speech] * 60 + [quiet] * 6
        stt._pending_command_audio = None
        with patch.object(stt, "_get_porcupine", return_value=None), patch.object(
            stt, "_get_wake_model", return_value=object()
        ), patch.object(stt, "_get_vad", return_value=None), patch.object(
            stt.sd, "InputStream"
        ) as input_stream, patch.object(
            stt, "_read_frame", side_effect=frames
        ), patch.object(stt, "transcribe", return_value="Computer"):
            input_stream.return_value.__enter__.return_value = object()
            self.assertTrue(stt.wait_for_wake())
        # 2 quiet pre-roll + 60 speech + 6 trailing-silence frames are retained.
        self.assertEqual(stt._pending_command_audio.size, 68 * 1600)
        self.assertGreaterEqual(stt.get_last_metrics()["wake_wait_seconds"], 0.0)
        self.assertEqual(stt.get_last_metrics()["wake_capture_stop_reason"], "silence")
        self.assertAlmostEqual(
            stt.get_last_metrics()["wake_endpoint_delay_seconds"], 0.6
        )

    def test_wake_capture_reports_max_duration_without_false_endpoint_delay(self):
        quiet = np.zeros(1600, dtype=np.float32)
        speech = np.full(1600, 0.1, dtype=np.float32)
        frames = [quiet] * 2 + [speech] * 148
        stt._pending_command_audio = None
        with patch.object(stt, "_get_porcupine", return_value=None), patch.object(
            stt, "_get_wake_model", return_value=object()
        ), patch.object(stt, "_get_vad", return_value=None), patch.object(
            stt.sd, "InputStream"
        ) as input_stream, patch.object(
            stt, "_read_frame", side_effect=frames
        ), patch.object(stt, "transcribe", return_value="Computer"):
            input_stream.return_value.__enter__.return_value = object()
            self.assertTrue(stt.wait_for_wake())

        self.assertEqual(stt._pending_command_audio.size, 150 * 1600)
        self.assertEqual(stt.get_last_metrics()["wake_capture_stop_reason"], "max_duration")
        self.assertIsNone(stt.get_last_metrics()["wake_endpoint_delay_seconds"])

    def test_porcupine_success_records_total_wake_wait_time(self):
        engine = object()
        with patch.object(stt, "_get_porcupine", return_value=engine), patch.object(
            stt, "_wait_for_wake_porcupine", return_value=True
        ) as wait:
            self.assertTrue(stt.wait_for_wake())

        wait.assert_called_once_with(engine)
        metrics = stt.get_last_metrics()
        self.assertEqual(metrics["wake_backend"], "porcupine")
        self.assertGreaterEqual(metrics["porcupine_init_seconds"], 0.0)
        self.assertGreaterEqual(metrics["wake_wait_seconds"], 0.0)

    def test_live_porcupine_failure_falls_back_to_whisper_tiny(self):
        quiet = np.zeros(1600, dtype=np.float32)
        speech = np.full(1600, 0.1, dtype=np.float32)
        frames = [quiet] * 3 + [speech] * 60 + [quiet] * 6
        with patch.object(stt, "_get_porcupine", return_value=object()), patch.object(
            stt, "_wait_for_wake_porcupine", side_effect=RuntimeError("test failure")
        ), patch.object(stt, "_get_wake_model", return_value=object()), patch.object(
            stt, "_get_vad", return_value=None
        ), patch.object(stt.sd, "InputStream") as input_stream, patch.object(
            stt, "_read_frame", side_effect=frames
        ), patch.object(stt, "transcribe", return_value="Computer"):
            input_stream.return_value.__enter__.return_value = object()
            self.assertTrue(stt.wait_for_wake())
        self.assertEqual(stt.get_last_metrics()["wake_backend"], "whisper-tiny")

    def test_porcupine_path_buffers_required_frame_sizes_and_captures_command(self):
        class FakePorcupine:
            sample_rate = stt.RATE
            frame_length = 512

            def __init__(self):
                self.results = iter([-1, -1, -1, 0])
                self.processed_lengths = []

            def process(self, frame):
                self.processed_lengths.append(len(frame))
                return next(self.results)

            def delete(self):
                self.deleted = True

        quiet = np.zeros(1600, dtype=np.float32)
        speech = np.full(1600, 0.1, dtype=np.float32)
        frames = [speech, speech] + [quiet] * 6
        engine = FakePorcupine()
        stt._pending_command_audio = None
        with patch.object(stt, "_get_vad", return_value=None), patch.object(
            stt.sd, "InputStream"
        ) as input_stream, patch.object(
            stt, "_read_frame", side_effect=frames
        ), patch.object(
            stt.time, "thread_time", side_effect=[1.0, 1.1, 1.1, 1.2, 1.2, 1.3, 1.3, 1.4]
        ):
            input_stream.return_value.__enter__.return_value = object()
            self.assertTrue(stt._wait_for_wake_porcupine(engine))
        self.assertEqual(engine.processed_lengths, [512] * 4)
        self.assertFalse(getattr(engine, "deleted", False))
        stt._close_porcupine_engine(engine)
        self.assertTrue(engine.deleted)
        self.assertAlmostEqual(stt.get_last_metrics()["porcupine_cpu_seconds"], 0.4)
        self.assertEqual(stt._pending_command_audio.size, 8 * 1600)
        self.assertEqual(stt.get_last_metrics()["wake_capture_stop_reason"], "silence")
        self.assertAlmostEqual(
            stt.get_last_metrics()["wake_endpoint_delay_seconds"], 0.6
        )

    def test_porcupine_runtime_failure_releases_cached_engine(self):
        class BrokenPorcupine:
            sample_rate = stt.RATE
            frame_length = 512

            def __init__(self):
                self.delete = Mock()

            def process(self, _frame):
                raise RuntimeError("decoder failed")

        engine = BrokenPorcupine()
        stt._porcupine_engine = engine
        speech = np.full(1600, 0.1, dtype=np.float32)
        with patch.object(stt, "_get_vad", return_value=None), patch.object(
            stt.sd, "InputStream"
        ) as input_stream, patch.object(
            stt, "_read_frame", return_value=speech
        ):
            input_stream.return_value.__enter__.return_value = object()
            with self.assertRaisesRegex(RuntimeError, "decoder failed"):
                stt._wait_for_wake_porcupine(engine)

        engine.delete.assert_called_once_with()
        self.assertIsNone(stt._porcupine_engine)

    def test_porcupine_is_disabled_without_an_access_key(self):
        with patch.dict(stt.os.environ, {"PICOVOICE_ACCESS_KEY": ""}):
            self.assertIsNone(stt._get_porcupine())

    def test_porcupine_initializes_once_and_reuses_the_builtin_keyword_engine(self):
        engine = SimpleNamespace(
            sample_rate=stt.RATE, frame_length=512, delete=Mock()
        )
        create = Mock(return_value=engine)
        module = SimpleNamespace(create=create)
        with patch.dict(stt.os.environ, {"PICOVOICE_ACCESS_KEY": "test-key", "PICOVOICE_SENSITIVITY": "0.5"}), patch.dict(
            sys.modules, {"pvporcupine": module}
        ):
            self.assertIs(stt._get_porcupine(), engine)
            self.assertIs(stt._get_porcupine(), engine)
        create.assert_called_once_with(
            access_key="test-key",
            keywords=[stt.WAKE_WORD],
            sensitivities=[0.5],
        )
        engine.delete.assert_not_called()
        stt._close_porcupine_engine()
        engine.delete.assert_called_once_with()

    def test_porcupine_non_finite_sensitivity_uses_safe_default(self):
        for configured in ("nan", "inf", "-inf"):
            with self.subTest(configured=configured):
                engine = SimpleNamespace(sample_rate=stt.RATE, frame_length=512)
                create = Mock(return_value=engine)
                module = SimpleNamespace(create=create)
                with patch.dict(
                    stt.os.environ,
                    {
                        "PICOVOICE_ACCESS_KEY": "test-key",
                        "PICOVOICE_SENSITIVITY": configured,
                    },
                ), patch.dict(sys.modules, {"pvporcupine": module}):
                    self.assertIs(stt._get_porcupine(), engine)
                create.assert_called_once_with(
                    access_key="test-key",
                    keywords=[stt.WAKE_WORD],
                    sensitivities=[0.5],
                )
                stt._close_porcupine_engine()

    def test_porcupine_releases_engine_when_frame_length_is_invalid(self):
        for frame_length in (0, -1, 512.0, 512.5, True):
            with self.subTest(frame_length=frame_length):
                engine = SimpleNamespace(
                    sample_rate=stt.RATE,
                    frame_length=frame_length,
                    delete=Mock(),
                )
                module = SimpleNamespace(create=Mock(return_value=engine))
                with patch.dict(
                    stt.os.environ, {"PICOVOICE_ACCESS_KEY": "test-key"}
                ), patch.dict(sys.modules, {"pvporcupine": module}):
                    self.assertIsNone(stt._get_porcupine())
                engine.delete.assert_called_once_with()

    def test_porcupine_releases_engine_when_sample_rate_is_incompatible(self):
        engine = SimpleNamespace(sample_rate=8000, delete=Mock())
        module = SimpleNamespace(create=Mock(return_value=engine))
        with patch.dict(stt.os.environ, {"PICOVOICE_ACCESS_KEY": "test-key", "PICOVOICE_SENSITIVITY": "0.5"}), patch.dict(
            sys.modules, {"pvporcupine": module}
        ):
            self.assertIsNone(stt._get_porcupine())
        engine.delete.assert_called_once_with()

    def test_porcupine_falls_back_when_optional_package_is_missing(self):
        with patch.dict(stt.os.environ, {"PICOVOICE_ACCESS_KEY": "test-key", "PICOVOICE_SENSITIVITY": "0.5"}), patch.dict(
            sys.modules, {"pvporcupine": None}
        ):
            self.assertIsNone(stt._get_porcupine())

    def test_webrtc_vad_receives_valid_20ms_pcm_frames(self):
        class FakeVad:
            def __init__(self):
                self.calls = 0

            def is_speech(self, frame, sample_rate):
                self.calls += 1
                self.asserted_length = len(frame)
                self.asserted_rate = sample_rate
                return self.calls == 3

        vad = FakeVad()
        speech = np.full(1600, 0.1, dtype=np.float32)
        self.assertTrue(stt._is_speech(speech, vad))
        self.assertEqual(vad.calls, 3)
        self.assertEqual(vad.asserted_length, 640)
        self.assertEqual(vad.asserted_rate, stt.RATE)

    def test_webrtc_vad_runtime_failure_falls_back_to_amplitude(self):
        class BrokenVad:
            def __init__(self):
                self.calls = 0

            def is_speech(self, _frame, _sample_rate):
                self.calls += 1
                raise RuntimeError("decoder failed")

        old_vad, old_initialized, old_failed, old_warning = (
            stt._vad,
            stt._vad_initialized,
            stt._vad_failed_instance,
            stt._vad_warning_emitted,
        )
        try:
            broken_vad = BrokenVad()
            stt._vad = broken_vad
            stt._vad_initialized = True
            stt._vad_warning_emitted = False
            stt._reset_metrics("test")
            loud = np.full(1600, 0.03, dtype=np.float32)
            quiet = np.full(1600, 0.01, dtype=np.float32)

            self.assertTrue(stt._is_speech(loud, broken_vad))
            self.assertFalse(stt._is_speech(quiet, broken_vad))
            self.assertEqual(broken_vad.calls, 1)
            self.assertIsNone(stt._vad)
            self.assertEqual(stt.get_last_metrics()["vad_backend"], "amplitude")
            self.assertTrue(stt._vad_warning_emitted)
        finally:
            (
                stt._vad,
                stt._vad_initialized,
                stt._vad_failed_instance,
                stt._vad_warning_emitted,
            ) = (old_vad, old_initialized, old_failed, old_warning)

    def test_legacy_amplitude_threshold_remains_the_default(self):
        loud = np.full(1600, 0.03, dtype=np.float32)
        quiet = np.full(1600, 0.01, dtype=np.float32)
        self.assertTrue(stt._is_speech(loud))
        self.assertFalse(stt._is_speech(quiet))

    def test_webrtc_vad_missing_optional_package_falls_back_to_amplitude(self):
        old_vad, old_initialized = stt._vad, stt._vad_initialized
        try:
            stt._vad = None
            stt._vad_initialized = False
            stt._reset_metrics("test")
            with patch.dict(stt.os.environ, {"VIBEOS_VAD": "webrtcvad"}), patch.dict(
                sys.modules, {"webrtcvad": None}
            ):
                self.assertIsNone(stt._get_vad())
            self.assertTrue(stt._vad_initialized)
            self.assertEqual(stt.get_last_metrics()["vad_backend"], "amplitude")
            self.assertTrue(stt._is_speech(np.full(1600, 0.03, dtype=np.float32)))
        finally:
            stt._vad, stt._vad_initialized = old_vad, old_initialized

    def test_webrtc_vad_aggressiveness_is_clamped_to_supported_range(self):
        old_vad, old_initialized = stt._vad, stt._vad_initialized
        try:
            for configured, expected in (("-10", 0), ("99", 3), ("invalid", 2)):
                with self.subTest(configured=configured):
                    stt._vad = None
                    stt._vad_initialized = False
                    stt._reset_metrics("test")
                    vad_instance = object()
                    module = SimpleNamespace(Vad=Mock(return_value=vad_instance))
                    with patch.dict(
                        stt.os.environ,
                        {
                            "VIBEOS_VAD": "webrtcvad",
                            "VIBEOS_VAD_AGGRESSIVENESS": configured,
                        },
                    ), patch.dict(sys.modules, {"webrtcvad": module}):
                        self.assertIs(stt._get_vad(), vad_instance)
                        self.assertIs(stt._get_vad(), vad_instance)
                    module.Vad.assert_called_once_with(expected)
                    self.assertEqual(stt.get_last_metrics()["vad_backend"], "webrtcvad")
        finally:
            stt._vad, stt._vad_initialized = old_vad, old_initialized

    def test_audio_frame_uses_opt_in_rust_backend(self):
        class FakeStream:
            def read(self, frames):
                return np.ones((frames, 1), dtype=np.float32), False

        class FakeResampler:
            def convert(self, samples):
                self.input_size = samples.size
                return np.zeros(1600, dtype=np.float32)

        fake = FakeResampler()
        stt._rust_resampler = None
        stt._rust_backend_disabled = False
        stt._reset_metrics("test")
        with patch.dict(stt.os.environ, {"VIBEOS_AUDIO_BACKEND": "rust"}), patch(
            "vibe_os.rust_audio.create_resampler", return_value=fake
        ) as create:
            converted = stt._read_frame(FakeStream())
        create.assert_called_once_with(stt.MIC_RATE, stt.RATE)
        self.assertEqual(fake.input_size, 4410)
        self.assertEqual(converted.size, 1600)
        self.assertEqual(stt.get_last_metrics()["audio_backend"], "rust")
        self.assertGreaterEqual(stt.get_last_metrics()["resampling_seconds"], 0.0)
        stt._rust_resampler = None
        stt._rust_backend_disabled = False

    def test_audio_frame_sanitizes_samples_before_optional_rust_backend(self):
        class FakeStream:
            def read(self, frames):
                samples = np.zeros((frames, 1), dtype=np.float32)
                samples[:5, 0] = [np.nan, np.inf, -np.inf, 3.0, -3.0]
                return samples, False

        class FakeResampler:
            def convert(self, samples):
                self.received = samples.copy()
                return np.zeros(1600, dtype=np.float32)

        fake = FakeResampler()
        stt._rust_resampler = None
        stt._rust_backend_disabled = False
        with patch.dict(stt.os.environ, {"VIBEOS_AUDIO_BACKEND": "rust"}), patch(
            "vibe_os.rust_audio.create_resampler", return_value=fake
        ):
            stt._read_frame(FakeStream())

        self.assertTrue(np.all(np.isfinite(fake.received)))
        np.testing.assert_array_equal(fake.received[:5], [0.0, 1.0, -1.0, 1.0, -1.0])
        stt._rust_resampler = None
        stt._rust_backend_disabled = False

    def test_audio_frame_falls_back_when_rust_returns_invalid_samples(self):
        class FakeStream:
            def read(self, frames):
                return np.ones((frames, 1), dtype=np.float32), False

        for invalid in (
            np.full(1600, np.nan, dtype=np.float32),
            np.full(1600, 1.1, dtype=np.float32),
            np.zeros(1599, dtype=np.float32),
        ):
            with self.subTest(invalid_value=invalid[0]):
                class FakeResampler:
                    def __init__(self):
                        self.closed = False

                    def convert(self, samples):
                        return invalid

                    def close(self):
                        self.closed = True

                fake = FakeResampler()
                stt._rust_resampler = None
                stt._rust_backend_disabled = False
                stt._reset_metrics("test")
                with patch.dict(
                    stt.os.environ, {"VIBEOS_AUDIO_BACKEND": "rust"}
                ), patch(
                    "vibe_os.rust_audio.create_resampler", return_value=fake
                ), patch.object(
                    stt, "resample_poly", return_value=np.zeros(1600, dtype=np.float32)
                ) as scipy_resample:
                    converted = stt._read_frame(FakeStream())

                scipy_resample.assert_called_once()
                self.assertEqual(converted.size, 1600)
                self.assertTrue(fake.closed)
                self.assertTrue(stt._rust_backend_disabled)
                self.assertEqual(stt.get_last_metrics()["audio_backend"], "scipy")

        stt._rust_resampler = None
        stt._rust_backend_disabled = False

    def test_audio_frame_falls_back_to_scipy_if_rust_backend_is_unavailable(self):
        class FakeStream:
            def read(self, frames):
                return np.ones((frames, 1), dtype=np.float32), False

        stt._rust_resampler = None
        stt._rust_backend_disabled = False
        stt._reset_metrics("test")
        with patch.dict(stt.os.environ, {"VIBEOS_AUDIO_BACKEND": "rust"}), patch(
            "vibe_os.rust_audio.create_resampler",
            side_effect=FileNotFoundError("no Rust executable"),
        ), patch.object(
            stt, "resample_poly", return_value=np.zeros(1600, dtype=np.float32)
        ) as scipy_resample:
            converted = stt._read_frame(FakeStream())
        scipy_resample.assert_called_once()
        self.assertEqual(converted.size, 1600)
        self.assertEqual(stt.get_last_metrics()["audio_backend"], "scipy")
        self.assertTrue(stt._rust_backend_disabled)
        stt._rust_backend_disabled = False


    def test_scipy_remains_the_default_audio_backend(self):
        class FakeStream:
            def read(self, frames):
                return np.ones((frames, 1), dtype=np.float32), False

        stt._reset_metrics("test")
        with patch.dict(stt.os.environ, {}, clear=True), patch.object(
            stt, "resample_poly", return_value=np.zeros(1600, dtype=np.float32)
        ) as scipy_resample, patch(
            "vibe_os.rust_audio.create_resampler"
        ) as rust_create:
            converted = stt._read_frame(FakeStream())

        self.assertEqual(converted.size, 1600)
        scipy_resample.assert_called_once()
        rust_create.assert_not_called()
        self.assertEqual(stt.get_last_metrics()["audio_backend"], "scipy")

    def test_audio_frame_sanitizes_non_finite_and_out_of_range_samples(self):
        class FakeStream:
            def read(self, frames):
                samples = np.zeros((frames, 1), dtype=np.float32)
                samples[0, 0] = np.nan
                samples[1, 0] = np.inf
                samples[2, 0] = -np.inf
                samples[3, 0] = 4.0
                samples[4, 0] = -4.0
                return samples, False

        captured = {}

        def fake_resample(samples, up, down, window=None):
            captured["samples"] = samples.copy()
            captured["window"] = window
            return np.zeros(1600, dtype=np.float32)

        with patch.object(stt, "resample_poly", side_effect=fake_resample):
            stt._read_frame(FakeStream())

        source = captured["samples"]
        self.assertTrue(np.all(np.isfinite(source)))
        np.testing.assert_array_equal(source[:5], [0.0, 1.0, -1.0, 1.0, -1.0])
        np.testing.assert_array_equal(captured["window"], stt._SCIPY_RESAMPLE_FILTER)

    def test_audio_frame_reports_unconvertible_device_data_before_any_backend(self):
        class FakeStream:
            def read(self, frames):
                return np.full((frames, 1), "not-a-sample", dtype=object), False

        old_resampler = stt._rust_resampler
        old_disabled = stt._rust_backend_disabled
        try:
            # Make the Rust case independent of test order and prior fallback state.
            stt._rust_resampler = None
            stt._rust_backend_disabled = False
            for backend in ("scipy", "rust"):
                with self.subTest(backend=backend), patch.dict(
                    stt.os.environ, {"VIBEOS_AUDIO_BACKEND": backend}, clear=True
                ), patch.object(stt, "resample_poly") as scipy_resample, patch(
                    "vibe_os.rust_audio.create_resampler"
                ) as rust_resampler:
                    with self.assertRaisesRegex(
                        RuntimeError, "cannot be converted to float32"
                    ):
                        stt._read_frame(FakeStream())
                    scipy_resample.assert_not_called()
                    rust_resampler.assert_not_called()
        finally:
            stt._rust_resampler = old_resampler
            stt._rust_backend_disabled = old_disabled

    def test_audio_frame_rejects_short_or_multichannel_device_reads(self):
        expected_frames = int(stt.FRAME_SECONDS * stt.MIC_RATE)

        class FakeStream:
            def __init__(self, audio):
                self.audio = audio

            def read(self, frames):
                self.asserted_frames = frames
                return self.audio, False

        malformed_reads = (
            np.zeros((expected_frames - 1, 1), dtype=np.float32),
            np.zeros((expected_frames, 2), dtype=np.float32),
            # Same total sample count, but two channels and half the frames.
            np.zeros((expected_frames // 2, 2), dtype=np.float32),
        )
        for audio in malformed_reads:
            with self.subTest(shape=audio.shape):
                stream = FakeStream(audio)
                with patch.object(stt, "resample_poly") as scipy_resample:
                    with self.assertRaisesRegex(RuntimeError, "expected .* mono samples"):
                        stt._read_frame(stream)
                self.assertEqual(stream.asserted_frames, expected_frames)
                scipy_resample.assert_not_called()

    def test_scipy_resampling_reuses_cached_filter_without_changing_output(self):
        source = np.linspace(-0.9, 0.9, 4410, dtype=np.float32)
        expected = stt.resample_poly(source, 160, 441)
        cached_filter = stt._SCIPY_RESAMPLE_FILTER.copy()

        class FakeStream:
            def read(self, frames):
                return source.reshape(-1, 1).copy(), False

        with patch.dict(stt.os.environ, {}, clear=True), patch.object(
            stt, "resample_poly", wraps=stt.resample_poly
        ) as resample:
            first = stt._read_frame(FakeStream())
            second = stt._read_frame(FakeStream())

        np.testing.assert_array_equal(first, expected)
        np.testing.assert_array_equal(second, expected)
        self.assertEqual(resample.call_count, 2)
        for call_args in resample.call_args_list:
            supplied_filter = call_args.kwargs["window"]
            np.testing.assert_array_equal(supplied_filter, cached_filter)
            self.assertIsNot(supplied_filter, stt._SCIPY_RESAMPLE_FILTER)
        np.testing.assert_array_equal(stt._SCIPY_RESAMPLE_FILTER, cached_filter)

    def test_audio_frame_resamples_from_44100_to_16000(self):
        class FakeStream:
            def read(self, frames):
                self.frames = frames
                return np.ones((frames, 1), dtype=np.float32), False

        stream = FakeStream()
        converted = stt._read_frame(stream)
        self.assertEqual(stream.frames, int(stt.FRAME_SECONDS * stt.MIC_RATE))
        self.assertEqual(converted.size, 1600)

    def test_stt_runtime_options_preserve_cpu_int8_defaults(self):
        with patch.dict(stt.os.environ, {}, clear=True):
            self.assertEqual(
                stt._stt_runtime_options(),
                {"device": "cpu", "compute_type": "int8"},
            )

    def test_stt_runtime_options_allow_opt_in_cuda_configuration(self):
        with patch.dict(
            stt.os.environ,
            {
                "VIBEOS_STT_DEVICE": "CUDA",
                "VIBEOS_STT_COMPUTE_TYPE": "FLOAT16",
            },
            clear=True,
        ):
            self.assertEqual(
                stt._stt_runtime_options(),
                {"device": "cuda", "compute_type": "float16"},
            )

    def test_invalid_stt_runtime_is_rejected_before_wake_engine_initialization(self):
        with patch.dict(
            stt.os.environ, {"VIBEOS_STT_DEVICE": "invalid"}, clear=True
        ), patch.object(stt, "_get_porcupine") as porcupine:
            with self.assertRaisesRegex(ValueError, "VIBEOS_STT_DEVICE"):
                stt.wait_for_wake()
        porcupine.assert_not_called()

    def test_stt_runtime_options_reject_unsupported_values(self):
        for environment, message in (
            ({"VIBEOS_STT_DEVICE": "tpu"}, "VIBEOS_STT_DEVICE"),
            ({"VIBEOS_STT_COMPUTE_TYPE": "unknown"}, "VIBEOS_STT_COMPUTE_TYPE"),
        ):
            with self.subTest(environment=environment), patch.dict(
                stt.os.environ, environment, clear=True
            ):
                with self.assertRaisesRegex(ValueError, message):
                    stt._stt_runtime_options()

    def test_both_whisper_models_use_the_selected_runtime_options(self):
        old_wake_model, old_cmd_model = stt._wake_model, stt._cmd_model
        try:
            stt._wake_model = None
            stt._cmd_model = None
            wake_model, command_model = object(), object()
            with patch.dict(
                stt.os.environ,
                {
                    "VIBEOS_STT_DEVICE": "cuda",
                    "VIBEOS_STT_COMPUTE_TYPE": "float16",
                },
                clear=True,
            ), patch.object(
                stt, "WhisperModel", side_effect=[wake_model, command_model]
            ) as model:
                stt._reset_metrics("test")
                self.assertIs(stt._get_wake_model(), wake_model)
                self.assertIs(stt._get_cmd_model(), command_model)

            self.assertEqual(
                model.call_args_list,
                [
                    call("tiny", device="cuda", compute_type="float16"),
                    call("base", device="cuda", compute_type="float16"),
                ],
            )
            self.assertEqual(stt.get_last_metrics()["stt_device"], "cuda")
            self.assertEqual(stt.get_last_metrics()["stt_compute_type"], "float16")
        finally:
            stt._wake_model, stt._cmd_model = old_wake_model, old_cmd_model

    def test_wake_model_load_time_is_recorded_only_when_model_is_created(self):
        old_model = stt._wake_model
        try:
            stt._wake_model = None
            stt._reset_metrics("test")
            with patch.object(stt, "WhisperModel", return_value=object()) as model:
                first = stt._get_wake_model()
                second = stt._get_wake_model()
            self.assertIs(first, second)
            model.assert_called_once_with("tiny", device="cpu", compute_type="int8")
            self.assertGreaterEqual(stt.get_last_metrics()["wake_model_load_seconds"], 0.0)
        finally:
            stt._wake_model = old_model

    def test_warm_wake_model_cycle_does_not_report_a_cold_load(self):
        old_model = stt._wake_model
        try:
            stt._wake_model = object()
            stt._reset_metrics("test")
            stt._get_wake_model()
            self.assertIsNone(stt.get_last_metrics()["wake_model_load_seconds"])
        finally:
            stt._wake_model = old_model

    def test_command_model_load_time_is_recorded_only_when_model_is_created(self):
        old_model = stt._cmd_model
        try:
            stt._cmd_model = None
            stt._reset_metrics("test")
            with patch.object(stt, "WhisperModel", return_value=object()) as model:
                first = stt._get_cmd_model()
                second = stt._get_cmd_model()
            self.assertIs(first, second)
            model.assert_called_once_with("base", device="cpu", compute_type="int8")
            self.assertGreaterEqual(stt.get_last_metrics()["command_model_load_seconds"], 0.0)
        finally:
            stt._cmd_model = old_model

    def test_compatibility_record_chunk_rounds_duration_to_whole_frames(self):
        frames = [np.full(1600, value, dtype=np.float32) for value in (0.1, 0.2, 0.3)]
        with patch.object(stt.sd, "InputStream") as input_stream, patch.object(
            stt, "_read_frame", side_effect=frames
        ) as read_frame:
            input_stream.return_value.__enter__.return_value = object()
            captured = stt.record_chunk(0.3)

        self.assertEqual(read_frame.call_count, 3)
        self.assertEqual(captured.size, 3 * 1600)

    def test_compatibility_record_chunk_rounds_half_frame_up(self):
        with patch.object(stt.sd, "InputStream") as input_stream, patch.object(
            stt, "_read_frame", return_value=np.zeros(1600, dtype=np.float32)
        ) as read_frame:
            input_stream.return_value.__enter__.return_value = object()
            captured = stt.record_chunk(0.05)

        self.assertEqual(read_frame.call_count, 1)
        self.assertEqual(captured.size, 1600)

    def test_compatibility_record_chunk_rounds_float_half_frame_up(self):
        frames = [np.zeros(1600, dtype=np.float32) for _ in range(2)]
        with patch.object(stt.sd, "InputStream") as input_stream, patch.object(
            stt, "_read_frame", side_effect=frames
        ) as read_frame:
            input_stream.return_value.__enter__.return_value = object()
            captured = stt.record_chunk(0.15)

        self.assertEqual(read_frame.call_count, 2)
        self.assertEqual(captured.size, 2 * 1600)

    def test_compatibility_record_chunk_zero_duration_does_not_open_microphone(self):
        with patch.object(stt.sd, "InputStream") as input_stream:
            captured = stt.record_chunk(0)

        self.assertEqual(captured.size, 0)
        input_stream.assert_not_called()

    def test_compatibility_record_chunk_rejects_invalid_durations(self):
        for duration in (
            -0.1,
            float("nan"),
            float("inf"),
            float("-inf"),
            1.0e308,
            1.0e307,
            "0.1",
            "invalid",
            None,
            True,
            np.bool_(True),
        ):
            with self.subTest(duration=duration):
                with patch.object(stt.sd, "InputStream") as input_stream:
                    with self.assertRaises(ValueError):
                        stt.record_chunk(duration)
                input_stream.assert_not_called()

    def test_command_capture_keeps_preroll_and_stops_after_silence(self):
        quiet = np.zeros(1600, dtype=np.float32)
        speech = np.full(1600, 0.1, dtype=np.float32)
        frames = [quiet, speech, speech] + [quiet] * 15
        with patch.object(stt, "_get_vad", return_value=None), patch.object(
            stt.sd, "InputStream"
        ) as input_stream, patch.object(
            stt, "_read_frame", side_effect=frames
        ):
            input_stream.return_value.__enter__.return_value = object()
            captured = stt.record_until_silence()
        self.assertEqual(captured.size, len(frames) * 1600)
        self.assertEqual(stt.get_last_metrics()["command_capture_stop_reason"], "silence")
        self.assertAlmostEqual(
            stt.get_last_metrics()["command_endpoint_delay_seconds"], 1.5
        )

    def test_command_capture_returns_empty_when_no_speech_is_detected(self):
        quiet = np.zeros(1600, dtype=np.float32)
        with patch.object(stt, "_get_vad", return_value=None), patch.object(
            stt.sd, "InputStream"
        ) as input_stream, patch.object(
            stt, "_read_frame", return_value=quiet
        ) as read_frame:
            input_stream.return_value.__enter__.return_value = object()
            captured = stt.record_until_silence()
        self.assertEqual(captured.size, 0)
        self.assertEqual(read_frame.call_count, int(stt.MAX_LISTEN / stt.FRAME_SECONDS))
        self.assertEqual(stt.get_last_metrics()["command_capture_stop_reason"], "no_speech")
        self.assertIsNone(stt.get_last_metrics()["command_endpoint_delay_seconds"])

    def test_command_capture_reports_max_duration_stop(self):
        speech = np.full(1600, 0.1, dtype=np.float32)
        with patch.object(stt, "_get_vad", return_value=None), patch.object(
            stt, "MAX_LISTEN", 0.3
        ), patch.object(stt.sd, "InputStream") as input_stream, patch.object(
            stt, "_read_frame", return_value=speech
        ):
            input_stream.return_value.__enter__.return_value = object()
            captured = stt.record_until_silence()

        self.assertEqual(captured.size, 3 * 1600)
        self.assertEqual(stt.get_last_metrics()["command_capture_stop_reason"], "max_duration")
        self.assertIsNone(stt.get_last_metrics()["command_endpoint_delay_seconds"])


if __name__ == "__main__":
    unittest.main()
