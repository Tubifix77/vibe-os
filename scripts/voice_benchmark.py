"""Collect repeatable wake, capture and transcription timings on real hardware.

Run from the repository root:
    python scripts/voice_benchmark.py --count 10 --output logs/voice-benchmark.jsonl

This script exercises voice input only. It does not start Ollama, Docker, the agent,
or Piper, so its measurements isolate the microphone/wake/STT stages.
"""

import argparse
import json
import math
import os
import platform
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vibe_os import stt
from vibe_os.stt import get_last_metrics, listen_command, wait_for_wake

try:
    import psutil
except ImportError:
    psutil = None


def positive_int(value):
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("count must be a positive integer") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("count must be a positive integer")
    return parsed


def system_memory_total_mib():
    if psutil is None:
        return None
    try:
        return psutil.virtual_memory().total / (1024 * 1024)
    except Exception:
        return None


def collect_hardware_metadata():
    """Collect non-sensitive hardware and default input-device details."""
    metadata = {
        "machine": platform.machine(),
        "processor": platform.processor() or None,
        "logical_cpu_count": os.cpu_count(),
        "microphone": None,
    }
    try:
        device = stt.sd.query_devices(kind="input")
        microphone = {
            "name": device.get("name"),
            "host_api": None,
            "max_input_channels": device.get("max_input_channels"),
            "default_samplerate": device.get("default_samplerate"),
        }
        try:
            host_apis = stt.sd.query_hostapis()
            host_api_index = device.get("hostapi")
            if host_api_index is not None:
                microphone["host_api"] = host_apis[host_api_index].get("name")
        except Exception:
            pass
        metadata["microphone"] = microphone
    except Exception as exc:
        metadata["microphone_query_error"] = type(exc).__name__
    return metadata


def sidecar_cpu_snapshot():
    """Return (PID, user+system CPU seconds) for the optional Rust child process."""
    if psutil is None:
        return None, None
    converter = getattr(stt, "_rust_resampler", None)
    process = getattr(converter, "process", None)
    pid = getattr(process, "pid", None)
    if pid is None:
        return None, None
    try:
        times = psutil.Process(pid).cpu_times()
        return pid, float(times.user + times.system)
    except Exception:
        # Keep the PID so a failed CPU-time read is not mistaken for a newly
        # started child process on the next snapshot.
        return pid, None


def process_memory_snapshot():
    """Return end-of-interaction Python and Rust-child resident memory in MiB."""
    if psutil is None:
        return None, None
    try:
        python_rss = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
    except Exception:
        python_rss = None
    sidecar_rss = None
    converter = getattr(stt, "_rust_resampler", None)
    process = getattr(converter, "process", None)
    pid = getattr(process, "pid", None)
    if pid is not None:
        try:
            sidecar_rss = psutil.Process(pid).memory_info().rss / (1024 * 1024)
        except Exception:
            pass
    return python_rss, sidecar_rss


def sidecar_cpu_delta(start, end):
    """Measure Rust child CPU used during one interaction when snapshots exist."""
    start_pid, start_seconds = start
    end_pid, end_seconds = end
    if end_pid is None or end_seconds is None:
        return None
    if start_pid == end_pid and start_pid is not None and start_seconds is None:
        return None
    baseline = start_seconds if start_pid == end_pid and start_seconds is not None else 0.0
    return max(0.0, end_seconds - baseline)


def collect_interaction(index):
    """Run one wake/command cycle and return end-to-end input timing."""
    started = time.perf_counter()
    python_cpu_started = time.process_time()
    sidecar_started = sidecar_cpu_snapshot()
    wait_for_wake()
    command = listen_command()
    elapsed = time.perf_counter() - started
    python_cpu_elapsed = time.process_time() - python_cpu_started
    sidecar_elapsed = sidecar_cpu_delta(sidecar_started, sidecar_cpu_snapshot())
    python_rss_mb, sidecar_rss_mb = process_memory_snapshot()
    metrics = get_last_metrics()
    if sidecar_elapsed is not None:
        total_cpu_elapsed = python_cpu_elapsed + sidecar_elapsed
    elif metrics.get("audio_backend") == "rust":
        # The child exists, but its CPU cannot be measured without psutil.
        total_cpu_elapsed = None
    else:
        # SciPy runs in the Python process; there is no separate audio child.
        total_cpu_elapsed = python_cpu_elapsed
    return {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": index,
        "command": command,
        "interaction_elapsed_seconds": elapsed,
        "interaction_python_cpu_seconds": python_cpu_elapsed,
        "interaction_sidecar_cpu_seconds": sidecar_elapsed,
        "interaction_total_cpu_seconds": total_cpu_elapsed,
        "python_rss_mib_at_end": python_rss_mb,
        "sidecar_rss_mib_at_end": sidecar_rss_mb,
        **metrics,
    }


def interaction_record(result, redact_command=False):
    """Return a JSON-safe record with optional transcript redaction."""
    record = dict(result)
    if redact_command and "command" in record:
        record["command"] = "[redacted]"
    return record


def _summarize_metrics(results, keys):
    metrics = {}
    for key in keys:
        values = [
            result[key]
            for result in results
            if isinstance(result.get(key), (int, float))
            and math.isfinite(result[key])
        ]
        if values:
            metrics[key] = {
                "mean": statistics.fmean(values),
                "median": statistics.median(values),
                "min": min(values),
                "max": max(values),
            }
    return metrics


def _count_stop_reasons(results, key):
    counts = {}
    for result in results:
        reason = result.get(key)
        if reason is not None:
            counts[reason] = counts.get(reason, 0) + 1
    return dict(sorted(counts.items()))


def summarize_interactions(results):
    """Summarize timings overall and separately for each actual backend combination."""
    keys = (
        "interaction_elapsed_seconds",
        "interaction_python_cpu_seconds",
        "interaction_sidecar_cpu_seconds",
        "interaction_total_cpu_seconds",
        "python_rss_mib_at_end",
        "sidecar_rss_mib_at_end",
        "wake_wait_seconds",
        "wake_endpoint_delay_seconds",
        "porcupine_init_seconds",
        "porcupine_cpu_seconds",
        "wake_inference_seconds",
        "wake_model_load_seconds",
        "command_model_load_seconds",
        "command_capture_seconds",
        "command_endpoint_delay_seconds",
        "command_audio_seconds",
        "command_transcription_seconds",
        "resampling_seconds",
    )
    summary = {
        "type": "summary",
        "completed_samples": len(results),
        "metrics": _summarize_metrics(results, keys),
        "by_backend": {},
        "stop_reasons": {
            "wake": _count_stop_reasons(results, "wake_capture_stop_reason"),
            "command": _count_stop_reasons(results, "command_capture_stop_reason"),
        },
    }
    groups = {}
    for result in results:
        audio = result.get("audio_backend", "unknown")
        vad = result.get("vad_backend", "unknown")
        wake = result.get("wake_backend", "unknown")
        label = f"audio={audio}|vad={vad}|wake={wake}"
        groups.setdefault(label, []).append(result)
    for label, grouped_results in sorted(groups.items()):
        summary["by_backend"][label] = {
            "completed_samples": len(grouped_results),
            "metrics": _summarize_metrics(grouped_results, keys),
        }
    return summary


def main():
    parser = argparse.ArgumentParser(description="Benchmark VibeOS voice input.")
    parser.add_argument(
        "--count",
        type=positive_int,
        default=10,
        help="Number of wake-and-command cycles to collect (default: 10).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Optional JSONL output path for the measurements.",
    )
    parser.add_argument(
        "--redact-commands",
        action="store_true",
        help="Do not write recognized command text to the console or JSONL file.",
    )
    args = parser.parse_args()
    count = args.count
    stt_runtime_options = stt._stt_runtime_options()

    output = None
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        output = args.output.open("a", encoding="utf-8")

    session = {
        "type": "session",
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "requested_audio_backend": os.environ.get("VIBEOS_AUDIO_BACKEND", "scipy"),
        "requested_vad_backend": os.environ.get("VIBEOS_VAD", "amplitude"),
        "stt_device": stt_runtime_options["device"],
        "stt_compute_type": stt_runtime_options["compute_type"],
        "porcupine_configured": bool(os.environ.get("PICOVOICE_ACCESS_KEY", "").strip()),
        "sample_count": count,
        "commands_redacted": args.redact_commands,
        "sidecar_cpu_measurement_available": psutil is not None,
        "memory_measurement_available": psutil is not None,
        "system_memory_total_mib": system_memory_total_mib(),
        "timing_semantics": (
            "interaction_elapsed_seconds includes idle time waiting for the wake phrase "
            "and time spent speaking; interaction_python_cpu_seconds measures Python "
            "CPU and interaction_sidecar_cpu_seconds measures the Rust child when psutil "
            "is installed"
        ),
        **collect_hardware_metadata(),
    }
    session_line = json.dumps(session, ensure_ascii=False)
    print(session_line, flush=True)
    if output:
        output.write(session_line + "\n")
        output.flush()

    print(f"Collecting {count} voice interactions. Say 'Computer' and a command.")
    print("Say 'Computer, stop benchmark' to finish early. Press Ctrl+C to stop.")
    results = []
    try:
        for index in range(1, count + 1):
            result = collect_interaction(index)
            results.append(result)
            command = result["command"]
            line = json.dumps(
                interaction_record(result, args.redact_commands),
                ensure_ascii=False,
            )
            print(line, flush=True)
            if output:
                output.write(line + "\n")
                output.flush()
            if command.strip().lower() in {
                "quit",
                "exit",
                "stop benchmark",
            }:
                break
    except KeyboardInterrupt:
        print("\nBenchmark interrupted.")
    finally:
        summary = summarize_interactions(results)
        summary_line = json.dumps(summary, ensure_ascii=False)
        print(summary_line, flush=True)
        if output:
            output.write(summary_line + "\n")
            output.close()


if __name__ == "__main__":
    main()
