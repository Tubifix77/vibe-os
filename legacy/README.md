# Legacy source archive

This directory contains the original VibeOS Python modules as they existed before the voice-pipeline refactor.

They are preserved for reference and rollback. The active application remains under `vibe_os/`. Do not import modules from this archive in normal runtime code.

The original voice implementation used blocking `sounddevice.rec()/wait()`, repeated Whisper Tiny transcription for wake-word detection, and SciPy's general-purpose resampling function. See the active `vibe_os/stt.py` for the first incremental replacement.
