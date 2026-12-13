"""Public exports of the Windows audio foundation (capture layer of Phase 2).

``ring_buffer`` owns the 16 kHz / 32 ms sample flow, ``discovery`` owns the
enumerated WASAPI endpoints and capturable meeting processes.
"""

from __future__ import annotations

from app.audio.capture import (
    AudioCaptureError,
    AudioCaptureSource,
    BrowserTabAudioIngestor,
    CaptureStats,
    MicrophoneCapture,
    ProcessLoopbackCapture,
    create_capture_source,
)
from app.audio.discovery import (
    EXCLUDED_PROCESS_NAMES,
    KNOWN_MEETING_APPS,
    AudioDiscoveryService,
    query_active_audio_pids,
)
from app.audio.ring_buffer import (
    DEFAULT_PRE_SPEECH_MS,
    FRAME_SAMPLES,
    TARGET_SAMPLE_RATE_HZ,
    AudioFrame,
    AudioRingBuffer,
    RingBufferStats,
    compute_rms_dbfs,
    float32_to_pcm16_bytes,
    normalize_to_mono_16k,
    pcm16_bytes_to_float32,
)

__all__ = [
    "DEFAULT_PRE_SPEECH_MS",
    "EXCLUDED_PROCESS_NAMES",
    "FRAME_SAMPLES",
    "KNOWN_MEETING_APPS",
    "TARGET_SAMPLE_RATE_HZ",
    "AudioCaptureError",
    "AudioCaptureSource",
    "AudioDiscoveryService",
    "AudioFrame",
    "AudioRingBuffer",
    "BrowserTabAudioIngestor",
    "CaptureStats",
    "MicrophoneCapture",
    "ProcessLoopbackCapture",
    "RingBufferStats",
    "compute_rms_dbfs",
    "create_capture_source",
    "float32_to_pcm16_bytes",
    "normalize_to_mono_16k",
    "pcm16_bytes_to_float32",
    "query_active_audio_pids",
]
