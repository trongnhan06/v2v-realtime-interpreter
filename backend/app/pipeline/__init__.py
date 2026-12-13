"""Public exports of the streaming AI pipeline modules (Phase 3).

``vad`` owns the CPU-only Silero VAD streaming scorer and the dual-mode
endpointing engine that decides when an utterance starts, grows (``partial``)
and commits (``final``). ``asr`` owns the GPU streaming ASR worker, the
four-layer hallucination shield, the LocalAgreement-2 stabilizer and the live
glossary bias formatting. ``mt_server`` owns the isolated ``llama-server.exe``
child process (Windows Job Object kill-on-close, health checks, bounded
auto-restart) and ``mt_client`` streams translation tokens from it over SSE
with the frozen system-prompt KV anchor. ``context`` supplies the 3-sentence
sliding context, the relevance-ranked live glossary block and the dual-mode
clause chunker that feeds TTS while MT is still streaming. ``tts`` owns the
language-routed CPU speech synthesizer: three ``sherpa-onnx`` Piper voices
(``0 MB`` VRAM) plus the optional lazy ``VieNeu-TTS v3 Nano`` Vietnamese voice,
with adaptive playback speed clamped to ``[1.0, 1.25]``.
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
from app.pipeline.context import (
    DEFAULT_MAX_CONTEXT_CHARS,
    DEFAULT_MAX_CONTEXT_SENTENCES,
    DEFAULT_MAX_GLOSSARY_CHARS,
    DEFAULT_MAX_GLOSSARY_ENTRIES,
    ClauseChunk,
    ClauseReason,
    ContextTurn,
    MtGlossaryFormatter,
    SlidingContextManager,
    StreamingClauseChunker,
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
from app.pipeline.tts import (
    DEFAULT_TTS_MODELS_DIR,
    DEFAULT_TTS_NUM_THREADS,
    DEFAULT_VIENEU_RUNTIME_DIR,
    DEFAULT_VIENEU_STEPS,
    DEFAULT_VIENEU_VOICE,
    ENGINE_SHERPA_PIPER,
    ENGINE_VIENEU,
    SUPPORTED_TTS_LANGS,
    CpuTtsRouter,
    SherpaPiperBackend,
    TtsStats,
    TtsSynthesisError,
    TtsSynthesisResult,
    TtsVoiceBackend,
    VieNeuViBackend,
    ViVoiceEngine,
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
    "DEFAULT_MAX_CONTEXT_CHARS",
    "DEFAULT_MAX_CONTEXT_SENTENCES",
    "DEFAULT_MAX_GLOSSARY_CHARS",
    "DEFAULT_MAX_GLOSSARY_ENTRIES",
    "DEFAULT_TTS_MODELS_DIR",
    "DEFAULT_TTS_NUM_THREADS",
    "DEFAULT_VIENEU_RUNTIME_DIR",
    "DEFAULT_VIENEU_STEPS",
    "DEFAULT_VIENEU_VOICE",
    "ENGINE_SHERPA_PIPER",
    "ENGINE_VIENEU",
    "LOCKED_COMPUTE_TYPE",
    "MAX_GLOSSARY_PROMPT_CHARS",
    "PRE_SPEECH_FRAMES",
    "STATIC_SYSTEM_PROMPT",
    "SUPPORTED_TTS_LANGS",
    "VAD_CONTEXT_SAMPLES",
    "VAD_FRAME_SAMPLES",
    "VAD_PROFILES",
    "AsrEngineBackend",
    "AsrStats",
    "AsrTranscriptEvent",
    "ClauseChunk",
    "ClauseReason",
    "CommitReason",
    "ContextTurn",
    "CpuTtsRouter",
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
    "MtGlossaryFormatter",
    "MtStreamResult",
    "MtTokenEvent",
    "MtTranslationError",
    "RawAsrResult",
    "RawAsrSegment",
    "SherpaPiperBackend",
    "ShieldVerdict",
    "SileroStreamingVadScorer",
    "SlidingContextManager",
    "StreamingAsrWorker",
    "StreamingClauseChunker",
    "TtsStats",
    "TtsSynthesisError",
    "TtsSynthesisResult",
    "TtsVoiceBackend",
    "VadFrameDecision",
    "VadFrameScorer",
    "VadModeProfile",
    "VadSpeechSegment",
    "VadState",
    "VadStats",
    "ViVoiceEngine",
    "VieNeuViBackend",
    "WindowsJobObject",
    "build_mt_messages",
]
