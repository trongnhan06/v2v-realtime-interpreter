"""Public exports of the streaming AI pipeline modules (Phase 3).

``vad`` owns the CPU-only Silero VAD streaming scorer and the dual-mode
endpointing engine that decides when an utterance starts, grows (``partial``)
and commits (``final``). ASR / MT / TTS modules plug into the same package.
"""

from __future__ import annotations

from app.pipeline.vad import (
    PRE_SPEECH_FRAMES,
    VAD_CONTEXT_SAMPLES,
    VAD_FRAME_SAMPLES,
    VAD_PROFILES,
    CommitReason,
    DualModeVadEndpointing,
    SileroStreamingVadScorer,
    VadFrameDecision,
    VadFrameScorer,
    VadModeProfile,
    VadSpeechSegment,
    VadState,
    VadStats,
)

__all__ = [
    "PRE_SPEECH_FRAMES",
    "VAD_CONTEXT_SAMPLES",
    "VAD_FRAME_SAMPLES",
    "VAD_PROFILES",
    "CommitReason",
    "DualModeVadEndpointing",
    "SileroStreamingVadScorer",
    "VadFrameDecision",
    "VadFrameScorer",
    "VadModeProfile",
    "VadSpeechSegment",
    "VadState",
    "VadStats",
]
