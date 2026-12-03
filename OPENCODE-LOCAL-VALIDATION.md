# OpenCode local validation handoff

This repository is being developed without relying on GitHub Actions. Run local compile and automated verification on this PC when asked.

## Scope

- Inspect the current checkout and branch first.
- Do not wait for GitHub Actions or treat missing workflow results as a pass.
- Do not perform physical microphone tests yet; those belong to the later hardware-validation phase.
- Preserve existing settings and default behaviour.
- Keep Python/SciPy as the default audio backend. Rust remains opt-in until compiled and compared on real hardware.
- Do not change Ollama/Qwen, the agent loop, parser, Docker sandbox, Piper, or text mode unless a genuine regression is found and the fix is narrowly scoped.

## First pass: automated checks

From the repository root, run:

```powershell
.\scripts\validate_local.ps1
```

This runs Python syntax compilation, Python regression tests, Rust formatting, Rust unit tests, a Rust release build, a second Python regression run with the Rust executable present and all optional voice backends disabled, and `scripts/test_rust_sidecar.py` against the built executable. The validation script temporarily clears optional Rust audio, WebRTC VAD, faster-whisper device/compute, and Picovoice environment variables for deterministic Python regression runs, then restores their original values. The sidecar smoke test checks fragmented stdin writes, output sample count, finite output from both normal and corrupt samples, malformed trailing bytes, invalid sample-rate arguments, and the Python adapter talking to the real compiled executable across fragmented 44.1 kHz chunks, a corrupt-sample frame, and Python-adapter 8 kHz, 48 kHz, and 192 kHz input-rate coverage. It does not need a microphone, Ollama, Docker, or Piper. If Rust/Cargo is missing, Python checks still run but the script exits with code 3 to make it clear that the overall validation is incomplete.

If Python dependencies are missing, install:

```powershell
python -m pip install -r requirements-test.txt
```

If Cargo is missing, install the stable Rust toolchain, reopen the terminal, and rerun the script. Do not silently skip Rust validation and report the whole project as verified.

## Fixing failures

1. Capture the complete output and identify the first failing command.
2. Inspect the relevant implementation and tests before editing.
3. Fix the underlying issue; do not weaken or delete tests merely to obtain a green run.
4. Note that `cargo fmt` formats Rust files in place; review and retain its formatting changes rather than treating them as unrelated edits.
5. Add a regression test for every bug that can be tested without hardware.
6. Rerun the full validation script after each meaningful fix.
7. Review the final diff for unrelated changes, changed defaults, secrets, generated build output, and accidental legacy-file edits.
8. Report exact commands, pass/fail results, toolchain versions, and remaining blockers. Distinguish 'not run' from 'passed'.

## After automated validation

Do not start microphone testing yet. Wait until the project owner explicitly begins the physical-test phase. The later phase should compare the default Python/SciPy path and optional Rust path using PHYSICAL-TEST-PLAN.md, including wake reliability, first-word clipping, timing, transcripts, CPU/RAM, and full application regression.

## Important

A successful compile or unit-test run does not prove that the microphone works, speech recognition is accurate, or Rust is faster. Record those as separate hardware-validation questions.
