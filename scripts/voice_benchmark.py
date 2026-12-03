"""Collect repeatable wake, capture and transcription timings on real hardware.

Run from the repository root:
    python scripts/voice_benchmark.py --count 10 --output logs/voice-benchmark.jsonl

This script exercises voice input only. It does not start Ollama, Docker, the agent,
or Piper, so its measurements isolate the microphone/wake/STT stages.
"""

import argparse
import json
import os
import platform
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vibe_os.stt import get_last_metrics, listen_command, wait_for_wake


def main():
    parser = argparse.ArgumentParser(description="Benchmark VibeOS voice input.")
    parser.add_argument(
        "--count",
        type=int,
        default=10,
        help="Number of wake-and-command cycles to collect (default: 10).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Optional JSONL output path for the measurements.",
    )
    args = parser.parse_args()
    count = max(1, args.count)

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
        "porcupine_configured": bool(os.environ.get("PICOVOICE_ACCESS_KEY", "").strip()),
        "sample_count": count,
    }
    session_line = json.dumps(session, ensure_ascii=False)
    print(session_line, flush=True)
    if output:
        output.write(session_line + "\n")
        output.flush()

    print(f"Collecting {count} voice interactions. Say 'Computer' and a command.")
    print("Say 'Computer, stop benchmark' to finish early. Press Ctrl+C to stop.")
    try:
        for index in range(1, count + 1):
            wait_for_wake()
            command = listen_command()
            result = {
                "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
                "sample": index,
                "command": command,
                **get_last_metrics(),
            }
            line = json.dumps(result, ensure_ascii=False)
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
        if output:
            output.close()


if __name__ == "__main__":
    main()
