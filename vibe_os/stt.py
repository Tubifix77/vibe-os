"""VibeOS Computer — low-latency local speech input.

First incremental voice-pipeline refactor:
- Keep the existing wake phrase and Whisper models/settings.
- Keep the microphone stream open while waiting, rather than repeatedly
  starting/stopping sounddevice.rec().
- Do not run Whisper on silence: only transcribe detected speech.
- Use polyphase resampling, which is more efficient for this fixed rate ratio.
"""

import atexit
import math
import operator
import os
import re
import sys
import time
from collections import deque

import numpy as np
import sounddevice as sd
from faster_whisper import WhisperModel
from scipy.signal import firwin, resample_poly

RATE = 16000
MIC_RATE = 44100
WAKE_WORD = "computer"
SILENCE_THRESHOLD = 0.02
SILENCE_DURATION = 1.5  # seconds; preserve the existing command end-of-speech setting
WAKE_CHUNK = 2  # legacy base window; speech-gated candidates are capped at max(6s, 3x this value)
MAX_LISTEN = 15  # max seconds for command

# Audio is read in short frames from a persistent InputStream.
FRAME_SECONDS = 0.1
WAKE_SILENCE = 0.6
PRE_ROLL_FRAMES = 3

# Match scipy.signal.resample_poly's default 44.1 kHz -> 16 kHz Kaiser FIR.
# Supplying the cached float32 coefficients avoids redesigning an 8,821-tap
# filter on every 100 ms microphone frame without changing the filter response.
_SCIPY_RESAMPLE_FILTER = firwin(
    2 * 10 * 441 + 1, 1 / 441, window=("kaiser", 5.0)
).astype(np.float32)

_porcupine_engine = None
_wake_model = None
_cmd_model = None
_pending_command_audio = None
_audio_overflow_warning_emitted = False
_vad = None
_vad_initialized = False
_vad_failed_instance = None
_vad_warning_emitted = False
_last_metrics = {}
_rust_resampler = None
_rust_backend_disabled = False
_rust_warning_emitted = False


def _stt_runtime_options():
    """Read opt-in faster-whisper runtime settings without changing defaults."""
    device = os.environ.get("VIBEOS_STT_DEVICE", "cpu").strip().lower()
    compute_type = os.environ.get("VIBEOS_STT_COMPUTE_TYPE", "int8").strip().lower()
    if device not in {"cpu", "cuda", "auto"}:
        raise ValueError("VIBEOS_STT_DEVICE must be cpu, cuda, or auto")
    supported_compute_types = {
        "default",
        "auto",
        "int8",
        "int8_float32",
        "int8_float16",
        "int8_bfloat16",
        "int16",
        "float16",
        "bfloat16",
        "float32",
    }
    if compute_type not in supported_compute_types:
        raise ValueError("VIBEOS_STT_COMPUTE_TYPE is not a supported CTranslate2 compute type")
    return {"device": device, "compute_type": compute_type}


def _reset_metrics(wake_backend):
    global _last_metrics
    runtime_options = _stt_runtime_options()
    _last_metrics = {
        "wake_backend": wake_backend,
        "stt_device": runtime_options["device"],
        "stt_compute_type": runtime_options["compute_type"],
        "audio_backend": "scipy",
        "vad_backend": "amplitude",
        "resampling_seconds": 0.0,
        "wake_wait_seconds": 0.0,
        "wake_endpoint_delay_seconds": None,
        "wake_capture_stop_reason": None,
        "porcupine_init_seconds": 0.0,
        "porcupine_cpu_seconds": 0.0,
        "wake_inference_seconds": 0.0,
        "wake_model_load_seconds": None,
        "command_model_load_seconds": None,
        "command_capture_seconds": 0.0,
        "command_endpoint_delay_seconds": None,
        "command_capture_stop_reason": None,
        "command_audio_seconds": 0.0,
        "command_transcription_seconds": 0.0,
    }


def get_last_metrics():
    """Return timing and audio-duration metrics for the last voice interaction."""
    return dict(_last_metrics)


def _close_porcupine_engine(engine=None):
    """Release the cached wake engine, or a not-yet-cached failed instance."""
    global _porcupine_engine
    target = _porcupine_engine if engine is None else engine
    if target is None:
        return
    if target is _porcupine_engine:
        _porcupine_engine = None
    try:
        target.delete()
    except Exception:
        pass


atexit.register(_close_porcupine_engine)


def _get_porcupine():
    """Create the optional on-device Porcupine engine once per process."""
    global _porcupine_engine
    if _porcupine_engine is not None:
        return _porcupine_engine
    access_key = os.environ.get("PICOVOICE_ACCESS_KEY", "").strip()
    if not access_key:
        return None

    try:
        import pvporcupine
    except ImportError:
        print(
            "Picovoice key is set but pvporcupine is not installed; "
            "falling back to Whisper Tiny.",
            flush=True,
        )
        return None

    engine = None
    try:
        try:
            sensitivity = float(os.environ.get("PICOVOICE_SENSITIVITY", "0.5"))
            if not math.isfinite(sensitivity):
                raise ValueError("Porcupine sensitivity must be finite")
            sensitivity = max(0.0, min(1.0, sensitivity))
        except ValueError:
            sensitivity = 0.5
        engine = pvporcupine.create(
            access_key=access_key,
            keywords=[WAKE_WORD],
            sensitivities=[sensitivity],
        )
        if engine.sample_rate != RATE:
            _close_porcupine_engine(engine)
            print(
                "Porcupine sample rate is incompatible with the audio pipeline; "
                "falling back to Whisper Tiny.",
                flush=True,
            )
            return None
        try:
            raw_frame_length = engine.frame_length
            if isinstance(raw_frame_length, bool):
                raise ValueError("invalid Porcupine frame length")
            frame_length = operator.index(raw_frame_length)
            if frame_length <= 0:
                raise ValueError("invalid Porcupine frame length")
        except (AttributeError, TypeError, ValueError, OverflowError):
            _close_porcupine_engine(engine)
            print(
                "Porcupine returned an invalid frame length; "
                "falling back to Whisper Tiny.",
                flush=True,
            )
            return None
        _porcupine_engine = engine
        return engine
    except Exception as exc:
        if engine is not None:
            _close_porcupine_engine(engine)
        print(
            f"Could not initialize Porcupine ({exc}); falling back to Whisper Tiny.",
            flush=True,
        )
        return None


def _get_vad():
    """Load optional WebRTC VAD when explicitly enabled in the environment."""
    global _vad, _vad_initialized, _vad_failed_instance
    if _vad_initialized:
        _last_metrics["vad_backend"] = "webrtcvad" if _vad is not None else "amplitude"
        return _vad
    _vad_initialized = True
    _vad_failed_instance = None

    enabled = os.environ.get("VIBEOS_VAD", "").strip().lower()
    if enabled not in ("webrtc", "webrtcvad", "1", "true", "yes"):
        return None

    try:
        import webrtcvad
    except ImportError:
        print(
            "WebRTC VAD is enabled but webrtcvad is not installed; "
            "using the existing amplitude threshold.",
            flush=True,
        )
        return None

    try:
        aggressiveness = int(os.environ.get("VIBEOS_VAD_AGGRESSIVENESS", "2"))
        aggressiveness = max(0, min(3, aggressiveness))
    except ValueError:
        aggressiveness = 2
    try:
        _vad = webrtcvad.Vad(aggressiveness)
    except Exception as exc:
        print(
            f"Could not initialize WebRTC VAD ({exc}); "
            "using the existing amplitude threshold.",
            flush=True,
        )
        return None
    _last_metrics["vad_backend"] = "webrtcvad"
    print(f"WebRTC VAD enabled (aggressiveness {aggressiveness}).", flush=True)
    return _vad


def _is_speech(audio, vad=None):
    """Classify a 100 ms frame using WebRTC VAD or the legacy level threshold."""
    global _vad, _vad_initialized, _vad_failed_instance, _vad_warning_emitted
    if vad is None or vad is _vad_failed_instance:
        return _peak(audio) >= SILENCE_THRESHOLD

    pcm = np.clip(np.rint(audio * 32767.0), -32768, 32767).astype(np.int16)
    vad_frame_samples = int(RATE * 0.02)  # WebRTC VAD accepts 10/20/30 ms frames.
    try:
        for start in range(0, pcm.size - vad_frame_samples + 1, vad_frame_samples):
            frame = pcm[start:start + vad_frame_samples]
            if vad.is_speech(frame.tobytes(), RATE):
                return True
        return False
    except Exception as exc:
        # A broken optional VAD must not stop microphone input. Disable it for
        # this process and preserve the original amplitude-threshold fallback.
        _vad = None
        _vad_initialized = True
        _vad_failed_instance = vad
        _last_metrics["vad_backend"] = "amplitude"
        if not _vad_warning_emitted:
            print(
                f"WebRTC VAD failed during processing ({exc}); using amplitude threshold.",
                flush=True,
            )
            _vad_warning_emitted = True
        return _peak(audio) >= SILENCE_THRESHOLD


def _get_wake_model():
    global _wake_model
    if _wake_model is None:
        print("Loading wake word model...", flush=True)
        load_started = time.perf_counter()
        _wake_model = WhisperModel("tiny", **_stt_runtime_options())
        _last_metrics["wake_model_load_seconds"] = (
            time.perf_counter() - load_started
        )
        print("Ready. Say Computer...", flush=True)
    return _wake_model


def _get_cmd_model():
    global _cmd_model
    if _cmd_model is None:
        print("Loading command model...", flush=True)
        load_started = time.perf_counter()
        _cmd_model = WhisperModel("base", **_stt_runtime_options())
        _last_metrics["command_model_load_seconds"] = (
            time.perf_counter() - load_started
        )
    return _cmd_model


def _read_frame(stream):
    """Read one microphone frame and convert it to mono 16 kHz float audio."""
    frames = int(FRAME_SECONDS * MIC_RATE)
    global _audio_overflow_warning_emitted
    audio, overflowed = stream.read(frames)
    if overflowed and not _audio_overflow_warning_emitted:
        # Keep the loop alive, but make dropped microphone frames visible.
        print(
            "Warning: microphone input overflow; some audio may have been lost.",
            flush=True,
        )
        _audio_overflow_warning_emitted = True
    try:
        raw_audio = np.asarray(audio, dtype=np.float32)
    except (TypeError, ValueError, OverflowError) as exc:
        raise RuntimeError(
            "microphone returned audio that cannot be converted to float32 samples"
        ) from exc
    if raw_audio.ndim == 1:
        mono = raw_audio
    elif raw_audio.ndim == 2 and raw_audio.shape[1] == 1:
        mono = raw_audio[:, 0]
    else:
        raise RuntimeError(
            f"microphone returned shape {raw_audio.shape}; expected {frames} mono samples"
        )
    if mono.size != frames:
        raise RuntimeError(
            f"microphone returned {mono.size} samples; expected {frames} mono samples"
        )
    # Keep corrupted device samples from propagating NaN/Inf through either
    # resampling backend and into VAD/Whisper. Normal microphone samples are
    # already in this range, so the existing signal is unchanged.
    np.nan_to_num(mono, copy=False, nan=0.0, posinf=1.0, neginf=-1.0)
    np.clip(mono, -1.0, 1.0, out=mono)
    resample_started = time.perf_counter()
    global _rust_resampler, _rust_backend_disabled, _rust_warning_emitted
    if (
        os.environ.get("VIBEOS_AUDIO_BACKEND", "").strip().lower() == "rust"
        and not _rust_backend_disabled
    ):
        try:
            if _rust_resampler is None:
                try:
                    from vibe_os.rust_audio import create_resampler
                except ImportError:
                    # The documented launcher runs main.py from inside vibe_os,
                    # where modules are imported by their short names.
                    from rust_audio import create_resampler

                _rust_resampler = create_resampler(MIC_RATE, RATE)
            converted = _rust_resampler.convert(mono)
            expected = int(round(mono.size * RATE / MIC_RATE))
            if converted.size != expected:
                raise RuntimeError(
                    f"Rust resampler returned {converted.size} samples; expected {expected}"
                )
            if not np.all(np.isfinite(converted)) or np.any(np.abs(converted) > 1.0):
                raise RuntimeError("Rust resampler returned invalid audio samples")
            _last_metrics["audio_backend"] = "rust"
            _last_metrics["resampling_seconds"] = (
                _last_metrics.get("resampling_seconds", 0.0)
                + time.perf_counter() - resample_started
            )
            return converted
        except Exception as exc:
            _rust_backend_disabled = True
            if _rust_resampler is not None:
                try:
                    _rust_resampler.close()
                except Exception:
                    pass
                _rust_resampler = None
            if not _rust_warning_emitted:
                print(
                    f"Rust audio backend unavailable ({exc}); falling back to SciPy.",
                    flush=True,
                )
                _rust_warning_emitted = True
    converted = resample_poly(
        mono, 160, 441, window=_SCIPY_RESAMPLE_FILTER.copy()
    ).astype(np.float32, copy=False)
    _last_metrics["audio_backend"] = "scipy"
    _last_metrics["resampling_seconds"] = (
        _last_metrics.get("resampling_seconds", 0.0)
        + time.perf_counter() - resample_started
    )
    return converted


def _peak(audio):
    return float(np.max(np.abs(audio))) if audio.size else 0.0


def _wake_phrase_match(transcript):
    """Match the wake phrase at the start, not incidental mentions in a command."""
    return re.match(
        r"^\s*(?:hey[\s,]+)?computer\b",
        transcript or "",
        flags=re.IGNORECASE,
    )


def _command_after_wake(transcript):
    """Return words after a leading wake phrase in the same utterance."""
    match = _wake_phrase_match(transcript)
    if not match:
        return ""
    return transcript[match.end():].lstrip(" ,.!?:;-").strip()


def record_chunk(duration):
    """Compatibility helper: record a fixed duration using a streaming input."""
    if isinstance(duration, (str, bytes, bool, np.bool_)):
        raise ValueError("recording duration must be a finite non-negative number")
    try:
        duration_seconds = float(duration)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("recording duration must be a finite non-negative number") from exc
    if not math.isfinite(duration_seconds) or duration_seconds < 0:
        raise ValueError("recording duration must be a finite non-negative number")

    # Round to the nearest complete input frame, with half frames rounded up
    # (built-in round uses ties-to-even and can unexpectedly turn 50 ms into 0).
    frame_count = duration_seconds / FRAME_SECONDS
    if not math.isfinite(frame_count):
        raise ValueError("recording duration is too large")
    remaining = int(math.floor(frame_count + 0.5 + 1.0e-12))
    if remaining > sys.maxsize:
        raise ValueError("recording duration is too large")
    if remaining == 0:
        return np.zeros(0, dtype=np.float32)

    chunks = []
    with sd.InputStream(
        samplerate=MIC_RATE, channels=1, dtype="float32"
    ) as stream:
        for _ in range(remaining):
            chunks.append(_read_frame(stream))
    return np.concatenate(chunks).astype(np.float32, copy=False)


def record_until_silence():
    """Capture speech with pre-roll and stop after the configured silence."""
    print("  [listening]", flush=True)
    pre_roll = deque(maxlen=PRE_ROLL_FRAMES)
    chunks = []
    started = False
    silent_frames = 0
    max_frames = int(round(MAX_LISTEN / FRAME_SECONDS))
    silence_limit_frames = int(round(SILENCE_DURATION / FRAME_SECONDS))
    vad = _get_vad()

    with sd.InputStream(
        samplerate=MIC_RATE, channels=1, dtype="float32"
    ) as stream:
        for _ in range(max_frames):
            frame = _read_frame(stream)
            loud = _is_speech(frame, vad)

            if not started:
                pre_roll.append(frame)
                if loud:
                    started = True
                    chunks.extend(pre_roll)
                    pre_roll.clear()
                continue

            chunks.append(frame)
            if loud:
                silent_frames = 0
            else:
                silent_frames += 1
                if silent_frames >= silence_limit_frames:
                    break

    if not started:
        _last_metrics["command_endpoint_delay_seconds"] = None
        _last_metrics["command_capture_stop_reason"] = "no_speech"
    elif silent_frames >= silence_limit_frames:
        _last_metrics["command_endpoint_delay_seconds"] = (
            silent_frames * FRAME_SECONDS
        )
        _last_metrics["command_capture_stop_reason"] = "silence"
    else:
        _last_metrics["command_endpoint_delay_seconds"] = None
        _last_metrics["command_capture_stop_reason"] = "max_duration"

    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32, copy=False)


def transcribe(audio, model):
    if audio is None or len(audio) == 0:
        return ""
    segments, _ = model.transcribe(audio, beam_size=1, language="en")
    return " ".join(segment.text for segment in segments).strip()


def _wait_for_wake_porcupine(engine):
    """Run Porcupine on 16 kHz frames and preserve the utterance after detection."""
    global _pending_command_audio
    if "porcupine_cpu_seconds" not in _last_metrics:
        _reset_metrics("porcupine")
    history = deque(maxlen=10)  # one second of pre-roll at 100 ms per frame
    audio_buffer = np.zeros(0, dtype=np.int16)
    silence_limit = int(round(WAKE_SILENCE / FRAME_SECONDS))
    max_frames = int(round(MAX_LISTEN / FRAME_SECONDS))
    vad = _get_vad()

    print("Listening for wake word: Computer (Porcupine)", flush=True)
    try:
        with sd.InputStream(
            samplerate=MIC_RATE, channels=1, dtype="float32"
        ) as stream:
            while True:
                audio = _read_frame(stream)
                history.append(audio.copy())
                pcm = np.clip(
                    np.rint(audio * 32767.0), -32768, 32767
                ).astype(np.int16)
                audio_buffer = np.concatenate((audio_buffer, pcm))

                detected = False
                while audio_buffer.size >= engine.frame_length:
                    pcm_frame = audio_buffer[:engine.frame_length]
                    audio_buffer = audio_buffer[engine.frame_length:]
                    process_started = time.thread_time()
                    keyword_index = engine.process(pcm_frame.tolist())
                    _last_metrics["porcupine_cpu_seconds"] += (
                        time.thread_time() - process_started
                    )
                    if keyword_index >= 0:
                        detected = True
                        break

                if not detected:
                    continue

                captured = list(history)
                silent_frames = 0
                remaining_frames = max(0, max_frames - len(captured))
                for _ in range(remaining_frames):
                    if silent_frames >= silence_limit:
                        break
                    frame = _read_frame(stream)
                    captured.append(frame)
                    if _is_speech(frame, vad):
                        silent_frames = 0
                    else:
                        silent_frames += 1

                if silent_frames >= silence_limit:
                    _last_metrics["wake_endpoint_delay_seconds"] = (
                        silent_frames * FRAME_SECONDS
                    )
                    _last_metrics["wake_capture_stop_reason"] = "silence"
                else:
                    _last_metrics["wake_endpoint_delay_seconds"] = None
                    _last_metrics["wake_capture_stop_reason"] = "max_duration"

                _pending_command_audio = np.concatenate(captured).astype(
                    np.float32, copy=False
                )
                print("Wake word detected.", flush=True)
                return True
    except Exception:
        _close_porcupine_engine(engine)
        raise


def wait_for_wake():
    """Wait for the existing 'Computer' wake phrase.

    Uses optional on-device Porcupine when PICOVOICE_ACCESS_KEY is configured;
    otherwise retains the existing Whisper Tiny speech-gated wake detector.
    Audio following the wake phrase is retained for Base command transcription.
    """
    global _pending_command_audio
    # Validate explicit STT runtime overrides before allocating a wake engine
    # or opening the microphone, so invalid settings cannot leak Porcupine.
    _stt_runtime_options()
    wake_wait_started = time.perf_counter()
    _pending_command_audio = None
    porcupine_init_started = time.perf_counter()
    porcupine = _get_porcupine()
    porcupine_init_elapsed = time.perf_counter() - porcupine_init_started
    if porcupine is not None:
        _reset_metrics("porcupine")
        _last_metrics["porcupine_init_seconds"] = porcupine_init_elapsed
        try:
            detected = _wait_for_wake_porcupine(porcupine)
            _last_metrics["wake_wait_seconds"] = (
                time.perf_counter() - wake_wait_started
            )
            return detected
        except Exception as exc:
            print(
                f"Porcupine runtime failed ({exc}); falling back to Whisper Tiny.",
                flush=True,
            )

    _reset_metrics("whisper-tiny")
    _last_metrics["porcupine_init_seconds"] = porcupine_init_elapsed
    model = _get_wake_model()
    vad = _get_vad()
    pre_roll = deque(maxlen=PRE_ROLL_FRAMES)
    candidate = []
    speech_active = False
    silence_frames = 0
    candidate_frames = 0
    wake_detected = False
    wake_silence_limit = int(round(WAKE_SILENCE / FRAME_SECONDS))
    wake_candidate_limit = int(round(max(6.0, WAKE_CHUNK * 3) / FRAME_SECONDS))
    max_utterance_frames = int(round(MAX_LISTEN / FRAME_SECONDS))

    print("Listening for wake word: Computer", flush=True)
    with sd.InputStream(
        samplerate=MIC_RATE, channels=1, dtype="float32"
    ) as stream:
        while True:
            frame = _read_frame(stream)
            loud = _is_speech(frame, vad)

            if not speech_active:
                pre_roll.append(frame)
                if not loud:
                    continue
                speech_active = True
                candidate.extend(pre_roll)
                pre_roll.clear()
                candidate_frames = len(candidate)
                silence_frames = 0
                continue

            candidate.append(frame)
            candidate_frames += 1
            if loud:
                silence_frames = 0
            else:
                silence_frames += 1

            # Once Tiny has found the wake phrase, keep capturing the same
            # utterance until its end. This prevents a long inline command
            # from being truncated at the wake-candidate evaluation window.
            if wake_detected:
                if (
                    silence_frames >= wake_silence_limit
                    or candidate_frames >= max_utterance_frames
                ):
                    _pending_command_audio = np.concatenate(candidate).astype(
                        np.float32, copy=False
                    )
                    if silence_frames >= wake_silence_limit:
                        _last_metrics["wake_endpoint_delay_seconds"] = (
                            silence_frames * FRAME_SECONDS
                        )
                        _last_metrics["wake_capture_stop_reason"] = "silence"
                    else:
                        _last_metrics["wake_endpoint_delay_seconds"] = None
                        _last_metrics["wake_capture_stop_reason"] = "max_duration"
                    print("Wake word detected.", flush=True)
                    _last_metrics["wake_wait_seconds"] = (
                        time.perf_counter() - wake_wait_started
                    )
                    return True
                continue

            # Run Whisper once per spoken phrase, not once per silent 2s window.
            if (
                silence_frames >= wake_silence_limit
                or candidate_frames >= wake_candidate_limit
            ):
                audio = np.concatenate(candidate).astype(np.float32, copy=False)
                inference_started = time.perf_counter()
                heard = transcribe(audio, model)
                _last_metrics["wake_inference_seconds"] += (
                    time.perf_counter() - inference_started
                )
                if _wake_phrase_match(heard):
                    wake_detected = True
                    # If the phrase has already ended, hand off immediately.
                    # Otherwise the loop above keeps collecting the full utterance.
                    if (
                        silence_frames >= wake_silence_limit
                        or candidate_frames >= max_utterance_frames
                    ):
                        _pending_command_audio = audio.copy()
                        if silence_frames >= wake_silence_limit:
                            _last_metrics["wake_endpoint_delay_seconds"] = (
                                silence_frames * FRAME_SECONDS
                            )
                            _last_metrics["wake_capture_stop_reason"] = "silence"
                        else:
                            _last_metrics["wake_endpoint_delay_seconds"] = None
                            _last_metrics["wake_capture_stop_reason"] = "max_duration"
                        print("Wake word detected.", flush=True)
                        _last_metrics["wake_wait_seconds"] = (
                            time.perf_counter() - wake_wait_started
                        )
                        return True
                else:
                    candidate = []
                    pre_roll.clear()
                    speech_active = False
                    silence_frames = 0
                    candidate_frames = 0


def listen_command():
    """Record and transcribe a command after the wake phrase."""
    global _pending_command_audio
    if "command_transcription_seconds" not in _last_metrics:
        _reset_metrics("unknown")
    pending_audio = _pending_command_audio
    _pending_command_audio = None

    model = _get_cmd_model()
    if pending_audio is not None:
        # Re-decode the full wake utterance with Base. Tiny is only the wake
        # gate and may miss command words after correctly hearing "Computer".
        _last_metrics["command_audio_seconds"] = len(pending_audio) / RATE
        inference_started = time.perf_counter()
        inline_transcript = transcribe(pending_audio, model)
        _last_metrics["command_transcription_seconds"] += (
            time.perf_counter() - inference_started
        )
        if _wake_phrase_match(inline_transcript):
            inline_command = _command_after_wake(inline_transcript)
        else:
            # Some recognizers omit the wake phrase from the final transcript.
            # The wake engine already confirmed it, so treat this as the command.
            inline_command = inline_transcript
        if inline_command:
            return inline_command

    # The user said only the wake phrase, or Base could not recover an inline
    # command. Start a fresh capture for the follow-up command.
    capture_started = time.perf_counter()
    audio = record_until_silence()
    _last_metrics["command_capture_seconds"] += (
        time.perf_counter() - capture_started
    )
    _last_metrics["command_audio_seconds"] = len(audio) / RATE
    inference_started = time.perf_counter()
    command = transcribe(audio, model)
    _last_metrics["command_transcription_seconds"] += (
        time.perf_counter() - inference_started
    )
    return command
