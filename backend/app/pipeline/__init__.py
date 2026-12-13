"""Public exports of the streaming AI pipeline modules (Phase 3).

``vad`` owns the CPU-only Silero VAD streaming scorer and the dual-mode
endpointing engine that decides when an utterance starts, grows (``partial``)
and commits (``final``). ``asr`` owns the GPU streaming ASR worker, the
four-layer hallucination shield, the LocalAgreement-2 stabilizer and the live
glossary bias formatting. ``mt_server`` owns the isolated ``llama-server.exe``
child process (Windows Job Object kill-on-close, health checks, bounded
auto-restart) and ``mt_client`` streams translation tokens from it over SSE
with the frozen system-prompt KV anchor. TTS plugs into the same package.
"""

from __future__ import annotations

from app.pipeline.asr import (
    DEFAULT_ASR_MODEL_DIR,
    DEFAULT_ASR_MODEL_SUBPATH,
    LOCKED_COMPUTE_TYPE,
    MAX_GLOSSARY_PROMPT_CHARS,
    AsrEngineBackend,
    AsrStats,
    AsrTranscriptEvent,
    FasterWhisperBackend,
    GlossaryBiasFormatter,
    HallucinationShield,
    LocalAgreementTracker,
    RawAsrResult,
    RawAsrSegment,
    ShieldVerdict,
    StreamingAsrWorker,
)
from app.pipeline.mt_client import (
    STATIC_SYSTEM_PROMPT,
    LlamaMtClient,
    MtClientStats,
    MtStreamResult,
    MtTokenEvent,
    MtTranslationError,
    build_mt_messages,
)
from app.pipeline.mt_server import (
    LlamaServerConfig,
    LlamaServerError,
    LlamaServerManager,
    LlamaServerStatus,
    WindowsJobObject,
)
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
    "DEFAULT_ASR_MODEL_DIR",
    "DEFAULT_ASR_MODEL_SUBPATH",
    "LOCKED_COMPUTE_TYPE",
    "MAX_GLOSSARY_PROMPT_CHARS",
    "PRE_SPEECH_FRAMES",
    "STATIC_SYSTEM_PROMPT",
    "VAD_CONTEXT_SAMPLES",
    "VAD_FRAME_SAMPLES",
    "VAD_PROFILES",
    "AsrEngineBackend",
    "AsrStats",
    "AsrTranscriptEvent",
    "CommitReason",
    "DualModeVadEndpointing",
    "FasterWhisperBackend",
    "GlossaryBiasFormatter",
    "HallucinationShield",
    "LlamaMtClient",
    "LlamaServerConfig",
    "LlamaServerError",
    "LlamaServerManager",
    "LlamaServerStatus",
    "LocalAgreementTracker",
    "MtClientStats",
    "MtStreamResult",
    "MtTokenEvent",
    "MtTranslationError",
    "RawAsrResult",
    "RawAsrSegment",
    "ShieldVerdict",
    "SileroStreamingVadScorer",
    "StreamingAsrWorker",
    "VadFrameDecision",
    "VadFrameScorer",
    "VadModeProfile",
    "VadSpeechSegment",
    "VadState",
    "VadStats",
    "WindowsJobObject",
    "build_mt_messages",
]
