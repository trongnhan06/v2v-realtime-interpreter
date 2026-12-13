"""Public exports of the Windows audio foundation (capture layer of Phase 2).

``ring_buffer`` owns the 16 kHz / 32 ms sample flow, ``discovery`` owns the
enumerated WASAPI endpoints and capturable meeting processes, ``capture`` owns
the three input sources, and ``playback`` owns the direct headphone output path
(adaptive ``1.00x -> 1.25x`` catch-up plus the off-callback speaking notifier).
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
from app.audio.ducking import (
    DEFAULT_DUCK_RAMP_MS,
    DEFAULT_DUCKING_LEVEL,
    DEFAULT_RAMP_STEP_MS,
    DEFAULT_RESTORE_RAMP_MS,
    DUCKING_LEVEL_MAX,
    DUCKING_LEVEL_MIN,
    AutoDuckingController,
    DuckingStats,
    PycawVolumeBackend,
    VolumeSessionBackend,
    compute_ramp_steps,
    resolve_process_tree_pids,
)
from app.audio.playback import (
    DEFAULT_FADE_MS,
    DEFAULT_IDLE_DEBOUNCE_MS,
    DEFAULT_MAX_QUEUE_SECONDS,
    MAX_SPEED_FACTOR,
    MIN_SPEED_FACTOR,
    AdaptiveSpeedController,
    AudioPlaybackError,
    HeadphoneOutputEngine,
    PlaybackStats,
    apply_edge_fade,
    prepare_playback_pcm,
    time_scale_wsola,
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
    "DEFAULT_DUCK_RAMP_MS",
    "DEFAULT_DUCKING_LEVEL",
    "DEFAULT_FADE_MS",
    "DEFAULT_IDLE_DEBOUNCE_MS",
    "DEFAULT_MAX_QUEUE_SECONDS",
    "DEFAULT_PRE_SPEECH_MS",
    "DEFAULT_RAMP_STEP_MS",
    "DEFAULT_RESTORE_RAMP_MS",
    "DUCKING_LEVEL_MAX",
    "DUCKING_LEVEL_MIN",
    "EXCLUDED_PROCESS_NAMES",
    "FRAME_SAMPLES",
    "KNOWN_MEETING_APPS",
    "MAX_SPEED_FACTOR",
    "MIN_SPEED_FACTOR",
    "TARGET_SAMPLE_RATE_HZ",
    "AdaptiveSpeedController",
    "AudioCaptureError",
    "AudioCaptureSource",
    "AudioDiscoveryService",
    "AudioFrame",
    "AudioPlaybackError",
    "AudioRingBuffer",
    "AutoDuckingController",
    "BrowserTabAudioIngestor",
    "CaptureStats",
    "DuckingStats",
    "HeadphoneOutputEngine",
    "MicrophoneCapture",
    "PlaybackStats",
    "ProcessLoopbackCapture",
    "PycawVolumeBackend",
    "RingBufferStats",
    "VolumeSessionBackend",
    "apply_edge_fade",
    "compute_ramp_steps",
    "compute_rms_dbfs",
    "create_capture_source",
    "float32_to_pcm16_bytes",
    "normalize_to_mono_16k",
    "pcm16_bytes_to_float32",
    "prepare_playback_pcm",
    "query_active_audio_pids",
    "resolve_process_tree_pids",
    "time_scale_wsola",
]
