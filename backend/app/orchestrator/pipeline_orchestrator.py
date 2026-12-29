"""Overlapped 3-stage pipeline orchestrator for one live interpretation session.

Phase 2 owns the Windows audio layer and Phase 3 owns the five AI modules. This
module is the conductor that makes them one pipeline:

``AudioRingBuffer`` -> CPU Silero VAD (stage 1) -> GPU ASR + 4-layer shield
(stage 2) -> overlapped SSE MT / sliding context / live glossary /
``StreamingClauseChunker`` (stage 3A) **in parallel with** CPU TTS + headphone
playback (stage 3B) -> ``AutoDuckingController``.

Three invariants drive the design:

* **Real overlap.** The first clause released by the chunker is handed to the
  already awaiting TTS task while ``LlamaMtClient.stream_translate`` is still
  reading the remaining tokens, so TTFA never waits for the full sentence.
* **Bounded backpressure.** Every stage queue has a fixed ``maxsize``; overload
  drops stale ``partial`` work first, always preserves the newest ``final``,
  and every ``/ws/events`` subscriber owns its own bounded queue so one slow
  browser tab can never stall the audio/AI path.
* **Zero-leak teardown.** ``stop_session()`` and a failed ``start_session()``
  both stop capture, playback and ducking (restoring the meeting app's original
  volume) inside ``try/finally`` and leave no running asyncio task behind.

The ASR worker, MT client and TTS router are owned by the Sidecar lifespan (they
stay warm across sessions); only capture, playback, ducking and the four
per-session asyncio tasks are created and destroyed here.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import re
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import uuid4

import numpy as np

from app.audio.capture import create_capture_source
from app.audio.ducking import AutoDuckingController, DuckingStats
from app.audio.noise_suppression import StreamingMicNoiseSuppressor
from app.audio.playback import MAX_SPEED_FACTOR, HeadphoneOutputEngine
from app.audio.ring_buffer import AudioFrame, AudioRingBuffer, compute_rms_dbfs
from app.core.power import (
    acquire_meeting_execution_state,
    release_meeting_execution_state,
)
from app.core.schemas import (
    AudioSourceMode,
    GlossaryEntryDto,
    LanguageCode,
    LatencyBreakdownDto,
    SessionConfigDto,
    SessionState,
    SessionStatusResponse,
    SidecarEventDto,
    SidecarEventType,
    SpeakerSeparationMode,
    SpeedMode,
)
from app.pipeline.asr import AsrTranscriptEvent, StreamingAsrWorker
from app.pipeline.context import (
    ClauseChunk,
    MtGlossaryFormatter,
    SessionProperNounTracker,
    SlidingContextManager,
    StreamingClauseChunker,
)
from app.pipeline.discourse import (
    DiscourseStateTracker,
    apply_discourse_bridge,
    condense_spoken_translation,
    strip_context_replay,
    strip_context_replay_detail,
)
from app.pipeline.mt_client import LlamaMtClient
from app.pipeline.prosody import (
    DEFAULT_MAX_HOLD_S,
    DEFAULT_MAX_MERGED_CHARS,
    SemanticFragmentCoalescer,
    compute_boundary_pause_ms,
    deduplicate_leading_seam,
    split_complete_sentences,
)
from app.pipeline.tts import CpuTtsRouter
from app.pipeline.vad import DualModeVadEndpointing, VadSpeechSegment

_LOGGER = logging.getLogger(__name__)

CaptureFactory = Callable[[SessionConfigDto, AudioRingBuffer, Callable[[str], None]], Any]
PlaybackFactory = Callable[[SessionConfigDto], Any]
DuckingFactory = Callable[[SessionConfigDto, Callable[[DuckingStats], None]], Any]
RingBufferFactory = Callable[[], AudioRingBuffer]

_SENTINEL: Final[object] = object()
_FRAME_READ_TIMEOUT_S: Final[float] = 0.05
_CAPTURE_FRAME_MS: Final[float] = 32.0
_TASK_JOIN_TIMEOUT_S: Final[float] = 5.0
_CANCEL_WAIT_S: Final[float] = 1.0
_SUPPORTED_LANGS: Final[frozenset[str]] = frozenset(
    {"vi", "en", "zh", "ja", "ko", "fr", "de", "es", "it", "ru"}
)
_CJK_SOURCE_LANGS: Final[frozenset[str]] = frozenset({"zh", "ja"})
#: ``ADR-012`` Pillar 2: seam dedupe window after a ``max_duration`` cut.
_MAX_SEAM_DEDUPE_GAP_S: Final[float] = 3.5


def _utterance_id_for(event: AsrTranscriptEvent) -> str:
    """Stable subtitle/utterance id (multi-sentence splits keep unique suffixes)."""
    return f"utt-{event.segment_id}{event.utterance_suffix}"


def _language_value(language: LanguageCode | str) -> str:
    """Normalize a ``LanguageCode``/string to its lowercase wire value."""
    value = language.value if isinstance(language, LanguageCode) else str(language)
    return value.strip().lower()
_PLAYBACK_QUEUE_ULTRA_FAST_S: Final[float] = 3.5
_PLAYBACK_QUEUE_BALANCED_S: Final[float] = 6.0
_PLAYBACK_QUEUE_STABLE_2_3S_S: Final[float] = 8.0
_PLAYBACK_PREBUFFER_STABLE_2_3S_S: Final[float] = 0.65
_PLAYBACK_PREBUFFER_MAX_WAIT_STABLE_2_3S_S: Final[float] = 0.90
_UNSTARTED_CLAUSE_DROP_SECONDS: Final[float] = 5.0
_STABLE_2_3S_UNSTARTED_CLAUSE_DROP_SECONDS: Final[float] = 6.5
#: Dynamic-EVS bounds (``ADR-008``): the continuation hold is capped by the
#: remaining ``< 1.0 s`` TTFA budget, never by the coalescer's 750 ms ceiling alone.
_TTFA_SOFT_CEILING_S: Final[float] = 0.92
_DEFAULT_CONTINUATION_HOLD_S: Final[float] = 0.40
_MIN_CONTINUATION_HOLD_S: Final[float] = 0.20
_MAX_CONTINUATION_HOLD_S: Final[float] = 0.75
#: ``STABLE_2_3S`` profile bounds: wider sentence accumulation & MT context
#: isolated strictly behind ``SpeedMode.STABLE_2_3S`` so legacy benchmarks keep
#: their sub-second SLA untouched.
_STABLE_2_3S_TARGET_CEILING_S: Final[float] = 2.40
_STABLE_2_3S_DEFAULT_HOLD_S: Final[float] = 1.00
_STABLE_2_3S_MIN_HOLD_S: Final[float] = 0.55
_STABLE_2_3S_MAX_HOLD_S: Final[float] = 1.35
_STABLE_2_3S_MAX_MERGED_CHARS: Final[int] = 320
_STABLE_2_3S_MT_CONTEXT_TURNS: Final[int] = 3
_STABLE_2_3S_MT_CONTEXT_CHARS: Final[int] = 560
#: ``ADR-008`` pause budget: the mandatory boundary silence is paid back by a
#: matching tempo lift so one chunk's total audio length matches the pause-free
#: v1.2 duration (otherwise the playback FIFO drifts behind on continuous speech).
_TTS_SPEECH_CHARS_PER_SECOND: Final[float] = 15.0
_MIN_ESTIMATED_SPEECH_S: Final[float] = 0.45
#: Predictive queue budget (``ADR-008`` Attempt 2): one clause may only add
#: enough speech for the FIFO to reach this ceiling, so a long burst can never
#: push the *next* sentence's first audio past the ``p95 <= 1500 ms`` gate.
_TARGET_POST_ENQUEUE_QUEUE_S: Final[float] = 0.90
_MIN_SPEECH_BUDGET_S: Final[float] = 0.30
#: The adaptive path always compresses speech towards ``1.35-1.55x`` via the queue
#: budget, so its ToBI floors (``80 / 180 / 220 ms``) are the admissible pauses.
_CONGESTED_QUEUE_S: Final[float] = 0.0
_CONGESTED_PAUSE_SPEED: Final[float] = 1.35
#: Consecutive identical ASR finals inside this window are treated as an echo.
_ECHO_SUPPRESSION_WINDOW_S: Final[float] = 3.0
#: ``ADR-011``: short continuation fragments (``<= 5`` Latin words or ``<= 16``
#: CJK chars) are ALWAYS translated without context turns so HY-MT1.5-1.8B cannot
#: replay earlier sentences; longer continuations still strip any leading replay.
_SHORT_FRAGMENT_MAX_WORDS: Final[int] = 5
_SHORT_FRAGMENT_MAX_CJK_CHARS: Final[int] = 16
_CJK_CHAR_RE: Final[re.Pattern[str]] = re.compile(
    r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]"
)


def estimate_speaking_rate_factor(
    text: str,
    duration_ms: float,
    source_lang: LanguageCode,
) -> float:
    """Map the source speaker's measured pace onto a TTS tempo floor (``ADR-006``).

    English/Vietnamese use words per second (fast native speech is ``> 4.6 wps``
    i.e. ``~275+ WPM``); Chinese uses CJK characters per second. The result never
    exceeds ``1.48x`` so the voice stays intelligible, and short/empty segments
    keep the neutral ``1.0x``.
    """
    normalized = " ".join(text.split())
    duration_s = float(duration_ms) / 1000.0
    if not normalized or duration_s <= 0.0 or duration_ms < 250.0:
        return 1.0
    if _language_value(source_lang) in _CJK_SOURCE_LANGS:
        count = len(_CJK_CHAR_RE.findall(normalized))
        if count == 0:
            return 1.0
        characters_per_second = count / duration_s
        if characters_per_second <= 4.5:
            return 1.0
        if characters_per_second <= 7.5:
            return 1.0 + 0.42 * (characters_per_second - 4.5) / 3.0
        return 1.48
    words_per_second = len(normalized.split()) / duration_s
    if words_per_second <= 2.8:
        return 1.0
    if words_per_second <= 3.6:
        return 1.0 + 0.18 * (words_per_second - 2.8) / 0.8
    if words_per_second <= 4.6:
        return 1.18 + 0.20 * (words_per_second - 3.6) / 1.0
    return 1.48



def _default_capture_factory(
    config: SessionConfigDto,
    ring_buffer: AudioRingBuffer,
    on_error: Callable[[str], None],
) -> Any:
    """Build the real Phase 2 capture source selected by ``config.source_mode``."""
    return create_capture_source(config, ring_buffer, on_error=on_error)


def _effective_fixed_tts_speed(config: SessionConfigDto) -> float:
    """Resolve the optional ``tts_speed`` contract field into a concrete multiplier."""
    return 1.0 if config.tts_speed is None else float(config.tts_speed)


def _default_playback_factory(config: SessionConfigDto) -> Any:
    """Build the real headphone output engine for ``config.output_device_id``."""
    return HeadphoneOutputEngine(
        device_id=config.output_device_id,
        adaptive_speed_enabled=config.adaptive_speed_enabled,
        fixed_speed=_effective_fixed_tts_speed(config),
    )


def _default_ducking_factory(
    config: SessionConfigDto,
    on_state_change: Callable[[DuckingStats], None],
) -> Any:
    """Build the real ``pycaw`` auto-ducking controller for the configured PID."""
    return AutoDuckingController(
        target_pid=config.target_process_pid,
        enabled=config.auto_ducking_enabled,
        ducking_level=config.ducking_level,
        on_state_change=on_state_change,
    )


def _default_ring_buffer_factory() -> AudioRingBuffer:
    """Build the bounded ``16 kHz`` capture ring buffer."""
    return AudioRingBuffer()


def _idle_config() -> SessionConfigDto:
    """Valid placeholder config used by ``session_status()`` before the first start."""
    return SessionConfigDto(
        source_mode=AudioSourceMode.MICROPHONE,
        target_process_pid=None,
        input_device_id=None,
        output_device_id=None,
        source_lang=LanguageCode.EN,
        target_lang=LanguageCode.VI,
        speed_mode=SpeedMode.ULTRA_FAST,
        auto_ducking_enabled=True,
        ducking_level=0.3,
        adaptive_speed_enabled=True,
    )


def _is_short_fragment(text: str) -> bool:
    """Whether a final is a short fragment (``<= 5`` Latin words / ``<= 16`` CJK chars)."""
    cjk_chars = len(_CJK_CHAR_RE.findall(text))
    if cjk_chars * 2 >= max(len(text), 1):
        return cjk_chars <= _SHORT_FRAGMENT_MAX_CJK_CHARS
    words = [word for word in text.split() if any(char.isalnum() for char in word)]
    return len(words) <= _SHORT_FRAGMENT_MAX_WORDS


def _echo_key(text: str) -> str:
    """Case-folded alphanumeric fingerprint used to detect duplicate ASR finals."""
    return "".join(char for char in text.casefold() if char.isalnum())


def _force_put(queue: asyncio.Queue[Any], item: Any) -> None:
    """Enqueue ``item`` even when the queue is full, evicting the oldest entry."""
    while True:
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            with contextlib.suppress(asyncio.QueueEmpty):
                queue.get_nowait()
            continue
        return


def _discard_queue(queue: asyncio.Queue[Any]) -> None:
    """Drop every pending item but keep a shutdown sentinel already in the queue."""
    sentinels: list[Any] = []
    while True:
        try:
            item = queue.get_nowait()
        except asyncio.QueueEmpty:
            break
        if item is _SENTINEL:
            sentinels.append(item)
    for sentinel in sentinels:
        _force_put(queue, sentinel)


@dataclass(frozen=True, slots=True)
class TranscriptRecord:
    """One finished bilingual utterance, kept for ``.txt`` / ``.md`` / ``.srt`` export."""

    utterance_id: str
    sequence: int
    started_at: datetime
    ended_at: datetime
    source_lang: LanguageCode
    target_lang: LanguageCode
    source_text: str
    translated_text: str
    latency: LatencyBreakdownDto | None = None
    speaker_id: str | None = None
    speaker_label: str | None = None
    is_overlapping_speech: bool = False


def _attach_speaker_fields(event: AsrTranscriptEvent, turn: Any) -> AsrTranscriptEvent:
    """Return ``event`` carrying the speaker attribution of one separated turn."""
    return replace(
        event,
        speaker_id=getattr(turn, "speaker_id", None),
        speaker_label=getattr(turn, "speaker_label", None),
        is_overlapping_speech=bool(getattr(turn, "is_overlapping_speech", False)),
    )


def _wire_overlap(speaker_id: str | None, speaker_label: str | None, flag: bool) -> bool | None:
    """Keep legacy speaker-less events at ``null`` while exposing ``False`` when diarized."""
    if speaker_id or speaker_label:
        return bool(flag)
    return True if flag else None


@dataclass(frozen=True, slots=True)
class OrchestratorStats:
    """Consistent snapshot of the orchestrator state and session counters."""

    state: SessionState
    session_id: str | None
    utterances_completed: int
    partials_emitted: int
    clauses_synthesized: int
    dropped_partials: int
    dropped_finals: int
    dropped_mt_utterances: int
    dropped_subscriber_events: int
    dropped_tts_clauses: int
    cancellations: int
    errors: int
    last_total_ttfa_ms: float
    dropped_continuation_clauses: int = 0


@dataclass(frozen=True, slots=True)
class _TtsClauseTask:
    """One speakable clause queued for the concurrent CPU TTS stage."""

    utterance_id: str
    clause: ClauseChunk
    target_lang: LanguageCode
    commit_timestamp_s: float
    asr_ms: float
    mt_ttft_ms: float
    is_continuation_open: bool = False
    speaker_id: str | None = None
    speaker_label: str | None = None
    is_overlapping_speech: bool = False


class _AsrPriorityInbox:
    """Final-first ASR inbox with a single coalesced ``partial`` slot.

    ``ADR-005`` root cause: one FIFO let periodic ``partial`` snapshots queue
    ahead of the ``final`` of the same utterance, so a GPU decode of stale
    partial audio delayed the real transcript by ``2.5-4.0 s``. Here every
    ``final`` lands in its own bounded deque that is always drained first, the
    ``partial`` work is coalesced to one newest slot, and a ``final`` immediately
    discards any queued partial it supersedes.
    """

    def __init__(self, maxsize: int) -> None:
        if not isinstance(maxsize, int) or isinstance(maxsize, bool) or maxsize < 1:
            raise ValueError(f"maxsize must be a positive integer, got {maxsize!r}")
        self._maxsize = maxsize
        self._finals: deque[VadSpeechSegment] = deque()
        self._latest_partial: VadSpeechSegment | None = None
        self._closed = False
        self._wakeup = asyncio.Event()
        self.dropped_finals = 0
        self.dropped_partials = 0

    def __len__(self) -> int:
        return len(self._finals) + (1 if self._latest_partial is not None else 0)

    @property
    def empty(self) -> bool:
        return not self._finals and self._latest_partial is None

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def has_pending_finals(self) -> bool:
        """Whether at least one ``final`` segment is waiting in the inbox."""
        return bool(self._finals)

    def put_nowait(self, segment: VadSpeechSegment) -> None:
        """Enqueue one VAD segment without ever blocking the capture loop."""
        if self._closed:
            return
        if segment.is_final:
            latest = self._latest_partial
            if latest is not None and latest.segment_id <= segment.segment_id:
                self._latest_partial = None
                self.dropped_partials += 1
            self._finals.append(segment)
            while len(self._finals) > self._maxsize:
                self._finals.popleft()
                self.dropped_finals += 1
        else:
            if self._latest_partial is not None:
                self.dropped_partials += 1
            self._latest_partial = segment
        self._wakeup.set()

    def get_nowait(self) -> Any:
        """Pop the next final, else the latest partial, else raise ``QueueEmpty``."""
        if self._finals:
            return self._finals.popleft()
        partial = self._latest_partial
        if partial is not None:
            self._latest_partial = None
            return partial
        if self._closed:
            return _SENTINEL
        raise asyncio.QueueEmpty

    async def get(self) -> Any:
        """Await the next final (preferred) or the latest partial, or the sentinel."""
        while True:
            if self._finals:
                return self._finals.popleft()
            partial = self._latest_partial
            if partial is not None:
                self._latest_partial = None
                return partial
            if self._closed:
                return _SENTINEL
            self._wakeup.clear()
            await self._wakeup.wait()

    def discard(self) -> list[VadSpeechSegment]:
        """Drop every pending segment and return them (used by teardown)."""
        dropped = list(self._finals)
        if self._latest_partial is not None:
            dropped.append(self._latest_partial)
        self._finals.clear()
        self._latest_partial = None
        return dropped

    def close(self) -> None:
        """Stop accepting work and wake a blocked reader with the sentinel."""
        self._closed = True
        self._wakeup.set()


class PipelineOrchestrator:
    """Wire capture, VAD, ASR, overlapped MT/TTS and playback into one session.

    All heavy dependencies (``vad``, ``asr_worker``, ``mt_client``, ``tts_router``)
    are injected and kept warm by the Sidecar; the four audio factories default
    to the real Phase 2 classes but can be replaced by lightweight fakes so the
    concurrency contract is testable without GPU, speakers or ``pycaw``.
    """

    def __init__(
        self,
        *,
        vad: DualModeVadEndpointing,
        asr_worker: StreamingAsrWorker,
        mt_client: LlamaMtClient,
        tts_router: CpuTtsRouter,
        context_manager: SlidingContextManager | None = None,
        glossary_formatter: MtGlossaryFormatter | None = None,
        capture_factory: CaptureFactory | None = None,
        playback_factory: PlaybackFactory | None = None,
        ducking_factory: DuckingFactory | None = None,
        ring_buffer_factory: RingBufferFactory | None = None,
        asr_queue_maxsize: int = 4,
        mt_queue_maxsize: int = 4,
        tts_queue_maxsize: int = 8,
        subscriber_queue_maxsize: int = 64,
        skip_partial_asr: bool = False,
        diarizer: Any | None = None,
        overlap_detector: Any | None = None,
        speaker_separator: Any | None = None,
    ) -> None:
        for name, value in (
            ("asr_queue_maxsize", asr_queue_maxsize),
            ("mt_queue_maxsize", mt_queue_maxsize),
            ("tts_queue_maxsize", tts_queue_maxsize),
            ("subscriber_queue_maxsize", subscriber_queue_maxsize),
        ):
            if not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer, got {value!r}")

        self._vad = vad
        self._asr_worker = asr_worker
        self._mt_client = mt_client
        self._tts_router = tts_router
        self._context_manager = context_manager or SlidingContextManager()
        self._glossary_formatter = glossary_formatter or MtGlossaryFormatter()
        self._proper_nouns = SessionProperNounTracker()
        self._coalescer = SemanticFragmentCoalescer()
        self._discourse = DiscourseStateTracker()
        self._mic_noise_suppressor = StreamingMicNoiseSuppressor()
        # ``ADR-012`` optional multi-speaker stack (``None`` -> legacy behavior).
        self._diarizer = diarizer
        self._overlap_detector = overlap_detector
        self._speaker_separator = speaker_separator
        self._coalescer_pending_speaker: str | None = None
        self._speaker_degraded_notified = False
        self._tts_boundary_supported: bool | None = None
        self._tts_max_speech_supported: bool | None = None
        self._tts_continuation_supported: bool | None = None
        self._mt_context_limits_supported: bool | None = None
        self._mt_temperature_supported: bool | None = None
        #: ``ADR-012`` zero-stall partial throttling: latency of the latest ASR decode.
        self._last_asr_ms = 0.0
        self._last_final_key: str | None = None
        self._last_final_at_s = 0.0
        self._last_final_text: str | None = None
        self._last_final_commit_reason: str | None = None
        self._last_final_commit_at_s = 0.0
        self._dropped_echo_finals = 0
        self._manual_glossary: list[GlossaryEntryDto] = []
        self._capture_factory = capture_factory or _default_capture_factory
        self._playback_factory = playback_factory or _default_playback_factory
        self._ducking_factory = ducking_factory or _default_ducking_factory
        self._ring_buffer_factory = ring_buffer_factory or _default_ring_buffer_factory

        self._asr_queue_maxsize = asr_queue_maxsize
        self._mt_queue_maxsize = mt_queue_maxsize
        self._tts_queue_maxsize = tts_queue_maxsize
        self._subscriber_queue_maxsize = subscriber_queue_maxsize
        #: ``ADR-007`` battery tier: GPU ``partial`` decodes are skipped so the
        #: next ``FinalAsr`` always finds the GPU idle (zero queue wait).
        self._skip_partial_asr = bool(skip_partial_asr)

        self._state: SessionState = SessionState.IDLE
        self._config: SessionConfigDto = _idle_config()
        self._session_id: str | None = None
        self._started_at: datetime = datetime.now(UTC)
        self._error_message: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None

        self._ring_buffer: AudioRingBuffer | None = None
        self._capture: Any | None = None
        self._playback: Any | None = None
        self._ducker: Any | None = None

        self._asr_queue: _AsrPriorityInbox | None = None
        self._mt_queue: asyncio.Queue[Any] | None = None
        self._tts_queue: asyncio.Queue[Any] | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._active_mt_task: asyncio.Task[None] | None = None

        self._subscribers: set[asyncio.Queue[SidecarEventDto]] = set()
        self._transcripts: list[TranscriptRecord] = []

        self._sequence = 0
        self._transcript_sequence = 0
        self._utterances_completed = 0
        self._partials_emitted = 0
        self._clauses_synthesized = 0
        self._dropped_partials = 0
        self._dropped_finals = 0
        self._dropped_mt_utterances = 0
        self._dropped_subscriber_events = 0
        self._dropped_tts_clauses = 0
        self._dropped_continuation_clauses = 0
        self._skipped_utterances: set[str] = set()
        self._started_tts_utterances: set[str] = set()
        self._cancellations = 0
        self._errors = 0
        self._last_total_ttfa_ms = 0.0

    # ------------------------------------------------------------------ session

    async def start_session(self, config: SessionConfigDto) -> SessionStatusResponse:
        """Start capture, playback, ducking and the four pipeline loops."""
        if self._state in (SessionState.RUNNING, SessionState.STARTING):
            raise RuntimeError("Session already active")

        self._state = SessionState.STARTING
        self._config = config
        self._session_id = uuid4().hex[:12]
        self._started_at = datetime.now(UTC)
        self._error_message = None
        self._reset_session_counters()
        self._stop_event = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._asr_queue = _AsrPriorityInbox(self._asr_queue_maxsize)
        self._mt_queue = asyncio.Queue(maxsize=self._mt_queue_maxsize)
        self._tts_queue = asyncio.Queue(maxsize=self._tts_queue_maxsize)

        if not acquire_meeting_execution_state():
            _LOGGER.debug("Meeting execution state not acquired (non-Windows or unsupported)")

        try:
            self._vad.reset()
            self._vad.set_speed_mode(config.speed_mode)
            self._mic_noise_suppressor.reset()
            self._asr_worker.set_source_language(config.source_lang)
            self._asr_worker.reset_stream()
            self._coalescer.reset()
            self._coalescer_pending_speaker = None
            self._apply_coalescer_profile(config.speed_mode)
            self._discourse.reset()
            reset_diarizer = getattr(self._diarizer, "reset_session", None)
            if callable(reset_diarizer):
                reset_diarizer()
            self._apply_tts_voice_config(config.tts_voice_id, config.target_lang)
            self._set_asr_recent_context(None)
            self._proper_nouns.clear()
            self._sync_effective_glossary(config.target_lang)
            self._context_manager.clear()

            ring_buffer = self._ring_buffer_factory()
            self._ring_buffer = ring_buffer

            ducker = self._ducking_factory(config, self._on_ducking_stats)
            self._ducker = ducker
            ducker.set_enabled(config.auto_ducking_enabled)
            ducker.set_ducking_level(config.ducking_level)
            ducker.set_target_pid(config.target_process_pid)
            ducker.start()

            playback = self._playback_factory(config)
            self._playback = playback
            playback.start()
            playback.set_adaptive_speed(config.adaptive_speed_enabled)
            self._apply_playback_fixed_speed(playback, config)
            playback.set_playback_state_callback(ducker.on_speaking_changed)
            self._apply_playback_queue_cap(playback, config.speed_mode)

            capture = self._capture_factory(config, ring_buffer, self._on_capture_error)
            self._capture = capture
            capture.start()

            self._tasks = [
                asyncio.create_task(self._vad_loop(), name="p4-vad-loop"),
                asyncio.create_task(self._asr_loop(), name="p4-asr-loop"),
                asyncio.create_task(self._mt_loop(), name="p4-mt-loop"),
                asyncio.create_task(self._tts_loop(), name="p4-tts-loop"),
            ]
        except BaseException as exc:
            self._state = SessionState.ERROR
            self._error_message = str(exc) or exc.__class__.__name__
            await self._shutdown_pipeline()
            self._emit(
                SidecarEventType.ERROR,
                source_lang=config.source_lang,
                target_lang=config.target_lang,
                error_message=self._error_message,
            )
            self._emit_session_state()
            _LOGGER.exception("Session start failed; all resources rolled back")
            raise

        self._state = SessionState.RUNNING
        self._emit_session_state()
        _LOGGER.info("Session %s started (%s)", self._session_id, config.source_mode.value)
        return self.session_status()

    async def stop_session(self) -> SessionStatusResponse:
        """Stop the session and release every audio/ducking/task resource idempotently."""
        if self._state in (SessionState.IDLE, SessionState.STOPPING):
            return self.session_status()

        self._state = SessionState.STOPPING
        await self._shutdown_pipeline()
        self._state = SessionState.IDLE
        self._emit_session_state()
        _LOGGER.info("Session %s stopped", self._session_id)
        return self.session_status()

    async def update_config(self, config: SessionConfigDto) -> SessionStatusResponse:
        """Apply a hot config change to the running session."""
        if self._state is not SessionState.RUNNING:
            raise RuntimeError("No active session to update")
        current = self._config
        if config.source_mode != current.source_mode:
            raise ValueError(
                "source_mode cannot change while a session is running; stop and start again"
            )
        if (
            config.source_mode is AudioSourceMode.PROCESS_LOOPBACK
            and config.target_process_pid != current.target_process_pid
        ):
            raise ValueError(
                "target_process_pid cannot change while capturing a process; "
                "stop and start again"
            )

        if (
            config.tts_voice_id != current.tts_voice_id
            or config.target_lang != current.target_lang
        ):
            self._apply_tts_voice_config(config.tts_voice_id, config.target_lang)
        if (
            config.noise_suppression_enabled != current.noise_suppression_enabled
            and config.noise_suppression_enabled
        ):
            self._mic_noise_suppressor.reset()
        self._config = config
        self._vad.set_speed_mode(config.speed_mode)
        self._apply_coalescer_profile(config.speed_mode)
        self._asr_worker.set_source_language(config.source_lang)
        if config.source_lang is not current.source_lang:
            self._coalescer.reset()
            self._discourse.reset()
            self._set_asr_recent_context(None)
        if config.target_lang != current.target_lang:
            self._sync_effective_glossary(config.target_lang)
        playback = self._playback
        if playback is not None:
            if config.output_device_id != current.output_device_id:
                device_setter = getattr(playback, "set_output_device", None)
                if callable(device_setter):
                    try:
                        await asyncio.to_thread(device_setter, config.output_device_id)
                    except Exception as exc:
                        self._record_error(f"Output device switch failed: {exc}")
            playback.set_adaptive_speed(config.adaptive_speed_enabled)
            self._apply_playback_fixed_speed(playback, config)
            self._apply_playback_queue_cap(playback, config.speed_mode)
        ducker = self._ducker
        if ducker is not None:
            ducker.set_enabled(config.auto_ducking_enabled)
            ducker.set_ducking_level(config.ducking_level)
            ducker.set_target_pid(config.target_process_pid)
        self._emit_session_state()
        return self.session_status()

    # ------------------------------------------------------------- glossary & history

    def set_glossary(self, entries: Sequence[GlossaryEntryDto]) -> list[GlossaryEntryDto]:
        """Replace the user's manual glossary and rebuild the effective one.

        Auto-detected proper nouns live in a separate tracker, so this method
        (and ``GET /api/glossary``) only ever exposes what the user typed.
        """
        self._manual_glossary = list(entries)
        self._sync_effective_glossary(self._config.target_lang)
        return list(self._manual_glossary)

    def get_glossary(self) -> list[GlossaryEntryDto]:
        """Return only the user's manual glossary, never auto-detected names."""
        return list(self._manual_glossary)

    def _sync_effective_glossary(self, target_lang: LanguageCode) -> None:
        """Push manual terms + session proper nouns to ASR biasing and MT prompts."""
        manual = list(self._manual_glossary)
        target_value = _language_value(target_lang)
        manual_keys = {
            (entry.source_term.strip().casefold(), _language_value(entry.target_lang))
            for entry in manual
        }
        effective = list(manual)
        for entry in self._proper_nouns.entries_for_target(target_lang):
            key = (entry.source_term.strip().casefold(), target_value)
            if key in manual_keys:
                continue
            effective.append(entry)
        self._asr_worker.set_glossary(effective)
        self._glossary_formatter.set_entries(effective)

    def _masked_source_text(
        self,
        text: str,
        source_lang: LanguageCode,
        target_lang: LanguageCode,
    ) -> tuple[str, dict[str, str]]:
        """Mask glossary terms and proper nouns with ASCII sentinels.

        ``HY-MT1.5`` echoes any natural-language glossary block verbatim back into
        its streaming answer, which would then be spoken by TTS. Replacing each
        term with a sentinel (and unmasking the stream in
        :class:`LlamaMtClient`) keeps the prompt clean while guaranteeing the
        exact target term -- names stay byte-for-byte original in every target
        language, including Chinese.
        """
        plan: dict[str, tuple[str, str]] = {}
        for entry in self._glossary_formatter.matching_entries(
            source_lang=source_lang,
            target_lang=target_lang,
            source_text=text,
        ):
            source_term = entry.source_term.strip()
            target_term = entry.target_term
            if not source_term or not target_term:
                continue
            if source_term.casefold() not in text.casefold():
                continue
            plan.setdefault(source_term.casefold(), (source_term, target_term))
        for name in self._proper_nouns.terms():
            if name.casefold() not in text.casefold():
                continue
            plan.setdefault(name.casefold(), (name, name))
        if not plan:
            return text, {}

        ordered = sorted(plan.values(), key=lambda pair: len(pair[0]), reverse=True)
        replacements: dict[str, str] = {}

        def _replace(match: re.Match[str]) -> str:
            key = match.group(0).casefold()
            _source_term, target_term = plan.get(key, (match.group(0), match.group(0)))
            sentinel = f"ZXQTERM{len(replacements) + 1}QXZ"
            replacements[sentinel] = target_term
            return sentinel

        pattern = re.compile(
            "|".join(rf"(?<!\w){re.escape(term)}(?!\w)" for term, _ in ordered),
            re.IGNORECASE,
        )
        return pattern.sub(_replace, text), replacements

    def get_transcript_history(self) -> list[TranscriptRecord]:
        """Return every finished utterance recorded in this process."""
        return list(self._transcripts)

    def clear_transcript_history(self) -> None:
        """Drop the recorded transcript history."""
        self._transcripts.clear()

    # ------------------------------------------------------------------ barge-in

    async def cancel_current_utterance(self) -> None:
        """Abort the in-flight MT stream, drop queued speech and flush playback."""
        task = self._active_mt_task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                await asyncio.wait_for(task, timeout=_CANCEL_WAIT_S)
        tts_queue = self._tts_queue
        if tts_queue is not None:
            _discard_queue(tts_queue)
        self._discourse.reset()
        playback = self._playback
        if playback is not None:
            playback.flush()

    def ingest_browser_pcm16(self, data: bytes | bytearray | memoryview) -> int:
        """Push Browser Tab Capture PCM16LE bytes; ``0`` outside ``BROWSER_TAB`` mode."""
        capture = self._capture
        if capture is None or self._config.source_mode is not AudioSourceMode.BROWSER_TAB:
            return 0
        ingest = getattr(capture, "ingest_pcm16", None)
        if not callable(ingest):
            return 0
        return int(ingest(data))

    # ------------------------------------------------------------------ events

    def subscribe_events(self) -> asyncio.Queue[SidecarEventDto]:
        """Create a bounded subscriber queue fed by every published event."""
        queue: asyncio.Queue[SidecarEventDto] = asyncio.Queue(
            maxsize=self._subscriber_queue_maxsize
        )
        self._subscribers.add(queue)
        return queue

    def unsubscribe_events(self, queue: asyncio.Queue[SidecarEventDto]) -> None:
        """Remove a subscriber queue (idempotent)."""
        self._subscribers.discard(queue)

    # ------------------------------------------------------------------ status

    def session_status(self) -> SessionStatusResponse:
        """Return the frozen ``SessionStatusResponse`` for the current state."""
        return SessionStatusResponse(
            state=self._state,
            session_id=self._session_id or "",
            config=self._config,
            started_at=self._started_at,
            error_message=self._error_message,
        )

    def stats(self) -> OrchestratorStats:
        """Return a consistent snapshot of the orchestrator counters."""
        return OrchestratorStats(
            state=self._state,
            session_id=self._session_id,
            utterances_completed=self._utterances_completed,
            partials_emitted=self._partials_emitted,
            clauses_synthesized=self._clauses_synthesized,
            dropped_partials=self._dropped_partials,
            dropped_finals=self._dropped_finals,
            dropped_mt_utterances=self._dropped_mt_utterances,
            dropped_subscriber_events=self._dropped_subscriber_events,
            dropped_tts_clauses=self._dropped_tts_clauses,
            cancellations=self._cancellations,
            errors=self._errors,
            last_total_ttfa_ms=self._last_total_ttfa_ms,
            dropped_continuation_clauses=self._dropped_continuation_clauses,
        )

    @property
    def skip_partial_asr(self) -> bool:
        """Whether GPU ``partial`` decodes are gated off (``ADR-007`` battery tier)."""
        return self._skip_partial_asr

    def set_skip_partial_asr(self, enabled: bool) -> None:
        """Toggle GPU ``partial`` gating mid-session (``ADR-009`` hot-swap).

        Safe to call from the power watcher at any moment: only the boolean the
        VAD enqueue path reads changes, so no queue or worker is disturbed.
        """
        self._skip_partial_asr = bool(enabled)

    # ------------------------------------------------------------------ stage 1: VAD

    async def _vad_loop(self) -> None:
        stop_event = self._stop_event
        ring_buffer = self._ring_buffer
        if stop_event is None or ring_buffer is None:
            return
        while not stop_event.is_set():
            frame = await asyncio.to_thread(ring_buffer.read_frame, _FRAME_READ_TIMEOUT_S)
            if frame is None:
                if ring_buffer.closed:
                    return
                continue
            vad_frame = self._preprocess_capture_frame(frame)
            decision = await asyncio.to_thread(self._vad.process_frame, vad_frame)
            if decision.partial_segment is not None:
                self._enqueue_asr(decision.partial_segment)
            if decision.final_segment is not None:
                self._enqueue_asr(decision.final_segment)

    def _preprocess_capture_frame(self, frame: AudioFrame) -> AudioFrame:
        """Apply CPU noise suppression only on physical microphone frames when enabled."""
        if (
            self._config.source_mode is not AudioSourceMode.MICROPHONE
            or not bool(self._config.noise_suppression_enabled)
        ):
            return frame
        samples = frame.samples if isinstance(frame, AudioFrame) else frame
        if getattr(samples, "size", 0) != 512:
            return frame
        cleaned = self._mic_noise_suppressor.process_frame(samples)
        if not isinstance(frame, AudioFrame):
            return cleaned  # type: ignore[return-value]
        return AudioFrame(
            samples=cleaned,
            sequence=frame.sequence,
            timestamp_s=frame.timestamp_s,
            rms_dbfs=compute_rms_dbfs(cleaned),
        )

    def _enqueue_asr(self, segment: VadSpeechSegment) -> None:
        """Feed the priority inbox: finals always win, partials coalesce to one slot.

        ``ADR-012`` zero-stall throttle: a ``partial`` snapshot is dropped when
        partial ASR is disabled, when a ``final`` is already waiting (never delay
        the real transcript behind stale audio), or in ``ULTRA_FAST`` when the
        latest ASR decode exceeded ``220 ms``.
        """
        if not segment.is_final:
            if self._skip_partial_asr:
                self._dropped_partials += 1
                return
            inbox = self._asr_queue
            if inbox is None:
                return
            if inbox.has_pending_finals or (
                self._config.speed_mode is SpeedMode.ULTRA_FAST
                and self._last_asr_ms > 220.0
            ):
                self._dropped_partials += 1
                return
        inbox = self._asr_queue
        if inbox is None:
            return
        partials_before = inbox.dropped_partials
        finals_before = inbox.dropped_finals
        inbox.put_nowait(segment)
        self._dropped_partials += inbox.dropped_partials - partials_before
        self._dropped_finals += inbox.dropped_finals - finals_before

    # ------------------------------------------------------------------ stage 2: ASR

    def _active_speaker_mode(self) -> SpeakerSeparationMode:
        """Resolve the configured separation mode (``None`` means legacy ``off``)."""
        mode = self._config.speaker_separation_mode
        return SpeakerSeparationMode.OFF if mode is None else SpeakerSeparationMode(mode)

    def _speaker_stack_ready(self) -> bool:
        return (
            self._diarizer is not None
            and self._overlap_detector is not None
            and self._speaker_separator is not None
        )

    def _notify_speaker_degraded(self, message: str) -> None:
        """Warn once per session and fall back to speaker-less translation."""
        if self._speaker_degraded_notified:
            return
        self._speaker_degraded_notified = True
        _LOGGER.warning("%s", message)
        self._record_error(message)

    async def _transcribe_segment_events(
        self, segment: VadSpeechSegment
    ) -> list[AsrTranscriptEvent]:
        """Transcribe one VAD segment, optionally attributing/separating speakers."""
        mode = self._active_speaker_mode()
        if mode is SpeakerSeparationMode.OFF or not segment.is_final:
            event = await asyncio.to_thread(self._asr_worker.transcribe_segment, segment)
            return [] if event is None else [event]
        if not self._speaker_stack_ready():
            self._notify_speaker_degraded(
                "Speaker separation is not configured; continuing without speaker labels"
            )
            event = await asyncio.to_thread(self._asr_worker.transcribe_segment, segment)
            return [] if event is None else [event]
        if mode is SpeakerSeparationMode.DIARIZE:
            return await self._transcribe_diarize(segment)
        return await self._transcribe_focus_dominant(segment)

    async def _transcribe_diarize(
        self, segment: VadSpeechSegment
    ) -> list[AsrTranscriptEvent]:
        """Run CPU diarization concurrently with GPU ASR (``~0 ms`` added TTFA)."""
        turns_task = asyncio.to_thread(
            self._speaker_separator.process_segment,
            segment.audio,
            segment.sample_rate_hz,
            mode=SpeakerSeparationMode.DIARIZE,
            diarizer=self._diarizer,
            overlap_detector=self._overlap_detector,
            focused_speaker_id=None,
        )
        asr_task = asyncio.to_thread(self._asr_worker.transcribe_segment, segment)
        turns_result, event_result = await asyncio.gather(
            turns_task, asr_task, return_exceptions=True
        )
        if isinstance(event_result, BaseException):
            raise event_result
        turns: list[Any] = []
        if isinstance(turns_result, BaseException):
            if isinstance(turns_result, asyncio.CancelledError):
                raise turns_result
            self._notify_speaker_degraded(f"Speaker diarization degraded: {turns_result}")
        else:
            turns = list(turns_result or [])
        if len(turns) >= 2:
            return await self._transcribe_turns(segment, turns)
        if event_result is None:
            return []
        if turns:
            return [_attach_speaker_fields(event_result, turns[0])]
        return [event_result]

    async def _transcribe_focus_dominant(
        self, segment: VadSpeechSegment
    ) -> list[AsrTranscriptEvent]:
        """Isolate the dominant/focused speaker on CPU before GPU ASR."""
        try:
            turns = await asyncio.to_thread(
                self._speaker_separator.process_segment,
                segment.audio,
                segment.sample_rate_hz,
                mode=SpeakerSeparationMode.FOCUS_DOMINANT,
                diarizer=self._diarizer,
                overlap_detector=self._overlap_detector,
                focused_speaker_id=self._config.focused_speaker_id,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._notify_speaker_degraded(f"Speaker separation degraded: {exc}")
            event = await asyncio.to_thread(self._asr_worker.transcribe_segment, segment)
            return [] if event is None else [event]
        turn_list = list(turns or [])
        if not turn_list:
            event = await asyncio.to_thread(self._asr_worker.transcribe_segment, segment)
            return [] if event is None else [event]
        return await self._transcribe_turns(segment, turn_list)

    async def _transcribe_turns(
        self, segment: VadSpeechSegment, turns: Sequence[Any]
    ) -> list[AsrTranscriptEvent]:
        """Transcribe each separated turn and attach its speaker attribution."""
        events: list[AsrTranscriptEvent] = []
        multiple = len(turns) > 1
        for index, turn in enumerate(turns):
            turn_audio = np.asarray(turn.audio, dtype=np.float32).reshape(-1)
            if turn_audio.size == 0:
                continue
            if turn_audio is segment.audio:
                turn_segment = segment
            else:
                sample_rate_hz = int(getattr(turn, "sample_rate_hz", 0) or segment.sample_rate_hz)
                duration_ms = float(turn_audio.size) / max(float(sample_rate_hz), 1.0) * 1000.0
                turn_segment = replace(
                    segment,
                    audio=turn_audio,
                    sample_rate_hz=sample_rate_hz,
                    duration_ms=duration_ms,
                    speech_frames=max(1, int(round(turn_audio.size / 512.0))),
                    rms_dbfs=compute_rms_dbfs(turn_audio),
                )
            event = await asyncio.to_thread(self._asr_worker.transcribe_segment, turn_segment)
            if event is None:
                continue
            if multiple:
                event = replace(
                    event, utterance_suffix=f"{event.utterance_suffix}-s{index + 1}"
                )
            events.append(_attach_speaker_fields(event, turn))
        return events

    def _push_final_to_coalescer(
        self, event: AsrTranscriptEvent, source_lang: LanguageCode
    ) -> None:
        """Feed the semantic coalescer, never merging across different speakers."""
        coalescer = self._coalescer
        if coalescer.has_pending and self._coalescer_pending_speaker != event.speaker_id:
            pending = coalescer.flush()
            self._coalescer_pending_speaker = None
            if pending is not None:
                self._handle_final_event(pending)
        ready = coalescer.push(
            event,
            source_lang,
            max_hold_s=self._continuation_hold_budget(),
        )
        self._coalescer_pending_speaker = event.speaker_id if coalescer.has_pending else None
        for item in ready:
            self._handle_final_event(item)

    async def _asr_loop(self) -> None:
        queue = self._asr_queue
        if queue is None:
            return
        coalescer = self._coalescer
        while True:
            if coalescer.has_pending:
                remaining = coalescer.remaining_hold_s() or 0.0
                try:
                    segment = await asyncio.wait_for(queue.get(), timeout=remaining)
                except TimeoutError:
                    expired = coalescer.flush_if_expired()
                    if expired is not None:
                        self._coalescer_pending_speaker = None
                        self._handle_final_event(expired)
                    continue
            else:
                segment = await queue.get()
            if segment is _SENTINEL:
                pending = coalescer.flush()
                self._coalescer_pending_speaker = None
                if pending is not None:
                    self._emit_final_asr(pending)
                return
            started_at = time.perf_counter()
            try:
                events = await self._transcribe_segment_events(segment)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._record_error(f"ASR failed: {exc}")
                continue
            elapsed_ms = (time.perf_counter() - started_at) * 1000.0
            if not events:
                self._last_asr_ms = elapsed_ms
                continue
            if len(events) == 1:
                reported_ms = float(getattr(events[0], "asr_latency_ms", 0.0) or 0.0)
                self._last_asr_ms = reported_ms if reported_ms > 0.0 else elapsed_ms
            else:
                reported_total = sum(
                    float(getattr(event, "asr_latency_ms", 0.0) or 0.0) for event in events
                )
                self._last_asr_ms = max(reported_total, elapsed_ms)
            for event in events:
                if event.is_final:
                    self._update_source_speaking_rate(event, segment)
                    source_lang = self._resolve_source_language(event.language)
                    self._push_final_to_coalescer(event, source_lang)
                else:
                    self._partials_emitted += 1
                    config = self._config
                    self._emit(
                        SidecarEventType.PARTIAL_ASR,
                        utterance_id=f"utt-{event.segment_id}",
                        source_lang=self._resolve_source_language(event.language),
                        target_lang=config.target_lang,
                        source_text=event.text,
                        is_final=False,
                    )

    def _handle_final_event(self, event: AsrTranscriptEvent) -> None:
        """Publish one complete (possibly coalesced) final and queue it for MT.

        A final whose text is identical (case/punctuation-insensitive) to the one
        emitted less than ``_ECHO_SUPPRESSION_WINDOW_S`` ago is an ASR/loopback
        echo: it must not be re-translated or re-spoken (``ADR-008`` Attempt 3).
        """
        key = _echo_key(event.text)
        now = time.perf_counter()
        if (
            key
            and key == self._last_final_key
            and (now - self._last_final_at_s) <= _ECHO_SUPPRESSION_WINDOW_S
        ):
            self._dropped_echo_finals += 1
            _LOGGER.debug("Suppressed duplicate ASR echo %r", event.text[:80])
            return
        self._last_final_key = key or None
        self._last_final_at_s = now
        source_lang = self._resolve_source_language(event.language)
        language_value = _language_value(
            source_lang if source_lang is not LanguageCode.AUTO else event.language
        )
        handled = event
        if (
            self._last_final_text
            and self._last_final_commit_reason == "max_duration"
            and (now - self._last_final_commit_at_s) <= _MAX_SEAM_DEDUPE_GAP_S
        ):
            deduplicated = deduplicate_leading_seam(
                self._last_final_text, handled.text, language_value
            )
            if deduplicated != handled.text:
                handled = replace(handled, text=deduplicated, stable_text=deduplicated)
        sentences = split_complete_sentences(handled.text, language_value)
        if len(sentences) <= 1:
            ready_events = [handled]
        else:
            ready_events = [
                replace(
                    handled,
                    text=sentence,
                    stable_text=sentence,
                    unstable_text="",
                    utterance_suffix=f"{handled.utterance_suffix}-{index + 1}",
                )
                for index, sentence in enumerate(sentences)
            ]
        for item in ready_events:
            self._emit_final_asr(item)
            self._set_asr_recent_context(item.text)
            self._enqueue_mt(item)
        self._last_final_text = ready_events[-1].text
        self._last_final_commit_reason = str(event.commit_reason)
        self._last_final_commit_at_s = now

    def _emit_final_asr(self, event: AsrTranscriptEvent) -> None:
        """Emit the ``FinalAsr`` subtitle event for one complete transcript."""
        self._emit(
            SidecarEventType.FINAL_ASR,
            utterance_id=_utterance_id_for(event),
            source_lang=self._resolve_source_language(event.language),
            target_lang=self._config.target_lang,
            source_text=event.text,
            is_final=True,
            speaker_id=event.speaker_id,
            speaker_label=event.speaker_label,
            is_overlapping_speech=_wire_overlap(
                event.speaker_id, event.speaker_label, event.is_overlapping_speech
            ),
        )

    def _enqueue_mt(self, event: AsrTranscriptEvent) -> None:
        """Enqueue a final transcript for MT, evicting the oldest turn under load."""
        queue = self._mt_queue
        if queue is None:
            return
        while True:
            try:
                queue.put_nowait(event)
                return
            except asyncio.QueueFull:
                self._dropped_mt_utterances += 1
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()

    # -------------------------------------------------- stage 3A: overlapped MT

    async def _mt_loop(self) -> None:
        queue = self._mt_queue
        if queue is None:
            return
        stop_event = self._stop_event
        while True:
            event = await queue.get()
            if event is _SENTINEL:
                return
            turn = asyncio.create_task(self._run_mt_turn(event), name="p4-mt-turn")
            self._active_mt_task = turn
            try:
                await turn
            except asyncio.CancelledError:
                if stop_event is not None and stop_event.is_set():
                    raise
                self._cancellations += 1
            except Exception as exc:
                self._record_error(f"MT turn failed: {exc}")
            finally:
                self._active_mt_task = None

    async def _run_mt_turn(self, asr_event: AsrTranscriptEvent) -> None:
        config = self._config
        target_lang = config.target_lang
        source_lang = self._resolve_source_language(asr_event.language)
        utterance_id = _utterance_id_for(asr_event)

        decision = self._discourse.observe_source(
            asr_event.text,
            source_lang,
            commit_reason=asr_event.commit_reason,
        )
        source_text = decision.cleaned_source or asr_event.text

        # Layer 3: remember any name introduced in this sentence BEFORE building
        # the prompt, so even the very first "My name is Somchai" turn is anchored.
        new_names = self._proper_nouns.extract_and_remember(source_text, source_lang)
        if new_names:
            self._sync_effective_glossary(target_lang)

        if source_lang is target_lang:
            self._record_transcript(
                asr_event,
                source_lang=source_lang,
                target_lang=target_lang,
                translated_text=source_text,
            )
            self._emit(
                SidecarEventType.FINAL_MT,
                utterance_id=utterance_id,
                source_lang=source_lang,
                target_lang=target_lang,
                source_text=source_text,
                translated_text=source_text,
                is_final=True,
                speaker_id=asr_event.speaker_id,
                speaker_label=asr_event.speaker_label,
                is_overlapping_speech=_wire_overlap(
                    asr_event.speaker_id,
                    asr_event.speaker_label,
                    asr_event.is_overlapping_speech,
                ),
            )
            return

        chunker = StreamingClauseChunker(target_lang, speed_mode=config.speed_mode)
        is_stable_profile = config.speed_mode is SpeedMode.STABLE_2_3S
        context_limit = _STABLE_2_3S_MT_CONTEXT_TURNS if is_stable_profile else 2
        recent_turns = self._context_manager.recent_turns(
            target_lang=target_lang, limit=context_limit
        )
        context_turns = tuple(
            (turn.source_text, turn.translated_text) for turn in recent_turns
        )
        previous_translated = recent_turns[-1].translated_text if recent_turns else None
        if _is_short_fragment(source_text):
            # ``ADR-011``: NEVER pass prior context on short fragments (<= 5 Latin
            # words / <= 16 CJK chars) -- HY-MT1.5-1.8B replays whole prior turns.
            context_turns = ()
        masked_text, replacements = self._masked_source_text(
            source_text, source_lang, target_lang
        )
        accumulated = ""
        mt_ttft_ms = 0.0
        bridge_applied = False
        replay_decided = previous_translated is None
        raw_stream_prefix = ""
        stream_kwargs: dict[str, Any] = {}
        if context_turns:
            stream_kwargs["context_turns"] = context_turns
            if is_stable_profile and self._mt_supports_context_limits():
                stream_kwargs["max_context_turns"] = _STABLE_2_3S_MT_CONTEXT_TURNS
                stream_kwargs["max_context_chars"] = _STABLE_2_3S_MT_CONTEXT_CHARS
        if replacements:
            stream_kwargs["replacements"] = replacements
        if decision.is_continuation_from_previous:
            stream_kwargs["is_continuation_from_previous"] = True
        if (
            config.speed_mode is SpeedMode.ULTRA_FAST
            and self._mt_supports_temperature()
        ):
            stream_kwargs["temperature"] = 0.0

        def _prepare_spoken_text(
            text: str, *, apply_bridge: bool, strip_replay: bool = True
        ) -> str:
            prepared = (
                strip_context_replay(text, previous_translated, target_lang)
                if strip_replay and previous_translated
                else text
            )
            if apply_bridge:
                prepared = apply_discourse_bridge(prepared, decision, target_lang)
            return condense_spoken_translation(prepared, target_lang)

        async def _emit_clause(clause: ClauseChunk, *, is_last: bool = False) -> None:
            """Queue one clause, applying anti-replay, bridge and spoken economy."""
            nonlocal bridge_applied, replay_decided, raw_stream_prefix
            clause_text = clause.text
            if previous_translated is not None and not replay_decided:
                separator = (
                    ""
                    if _language_value(target_lang) in _CJK_SOURCE_LANGS
                    else " "
                )
                raw_stream_prefix = (
                    clause_text
                    if not raw_stream_prefix
                    else f"{raw_stream_prefix}{separator}{clause_text}"
                )
                remainder, matched = strip_context_replay_detail(
                    raw_stream_prefix, previous_translated, target_lang
                )
                if matched:
                    if not any(char.isalnum() for char in remainder):
                        return
                    clause_text = remainder
                replay_decided = True
            outgoing = clause
            prepared_plain = _prepare_spoken_text(
                clause_text, apply_bridge=False, strip_replay=False
            )
            if not bridge_applied:
                bridged_text = apply_discourse_bridge(prepared_plain, decision, target_lang)
                if bridged_text != prepared_plain:
                    bridge_applied = True
                    outgoing = replace(
                        clause,
                        text=condense_spoken_translation(bridged_text, target_lang),
                    )
                elif prepared_plain != clause.text:
                    outgoing = replace(clause, text=prepared_plain)
            elif prepared_plain != clause.text:
                outgoing = replace(clause, text=prepared_plain)
            await self._queue_tts_clause(
                asr_event,
                utterance_id,
                outgoing,
                target_lang,
                mt_ttft_ms,
                is_continuation_open=(
                    (is_last or outgoing.is_final) and decision.is_continuation_open
                ),
            )

        try:
            async for token in self._mt_client.stream_translate(
                masked_text,
                target_lang,
                **stream_kwargs,
            ):
                if not token.is_final:
                    accumulated = token.accumulated_text
                    mt_ttft_ms = token.ttft_ms
                    self._emit(
                        SidecarEventType.PARTIAL_MT,
                        utterance_id=utterance_id,
                        source_lang=source_lang,
                        target_lang=target_lang,
                        source_text=source_text,
                        translated_text=accumulated,
                        is_final=False,
                        speaker_id=asr_event.speaker_id,
                        speaker_label=asr_event.speaker_label,
                        is_overlapping_speech=_wire_overlap(
                            asr_event.speaker_id,
                            asr_event.speaker_label,
                            asr_event.is_overlapping_speech,
                        ),
                    )
                    for clause in chunker.feed(token.delta):
                        await _emit_clause(clause)
                    continue

                accumulated = token.accumulated_text or accumulated
                mt_ttft_ms = token.ttft_ms or mt_ttft_ms
                final_clauses = chunker.feed(token.delta) if token.delta else []
                tail = chunker.flush()
                if tail is not None:
                    for clause in final_clauses:
                        await _emit_clause(clause)
                    await _emit_clause(tail, is_last=True)
                else:
                    for position, clause in enumerate(final_clauses):
                        await _emit_clause(
                            clause, is_last=position == len(final_clauses) - 1
                        )
                final_text = _prepare_spoken_text(
                    accumulated, apply_bridge=bridge_applied
                )
                if final_text.strip():
                    self._context_manager.add_turn(
                        source_text,
                        final_text,
                        source_lang=source_lang,
                        target_lang=target_lang,
                    )
                self._record_transcript(
                    asr_event,
                    source_lang=source_lang,
                    target_lang=target_lang,
                    translated_text=final_text,
                )
                self._emit(
                    SidecarEventType.FINAL_MT,
                    utterance_id=utterance_id,
                    source_lang=source_lang,
                    target_lang=target_lang,
                    source_text=source_text,
                    translated_text=final_text,
                    is_final=True,
                    speaker_id=asr_event.speaker_id,
                    speaker_label=asr_event.speaker_label,
                    is_overlapping_speech=_wire_overlap(
                        asr_event.speaker_id,
                        asr_event.speaker_label,
                        asr_event.is_overlapping_speech,
                    ),
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._record_error(
                f"MT failed for {utterance_id}: {exc}",
                utterance_id=utterance_id,
                source_lang=source_lang,
                target_lang=target_lang,
                source_text=source_text,
            )

    async def _queue_tts_clause(
        self,
        asr_event: AsrTranscriptEvent,
        utterance_id: str,
        clause: ClauseChunk,
        target_lang: LanguageCode,
        mt_ttft_ms: float,
        *,
        is_continuation_open: bool = False,
    ) -> None:
        """Hand one clause to the concurrent TTS stage (bounded backpressure)."""
        queue = self._tts_queue
        if queue is None:
            return
        await queue.put(
            _TtsClauseTask(
                utterance_id=utterance_id,
                clause=clause,
                target_lang=target_lang,
                commit_timestamp_s=asr_event.commit_timestamp_s,
                asr_ms=asr_event.asr_latency_ms,
                mt_ttft_ms=mt_ttft_ms,
                is_continuation_open=is_continuation_open,
                speaker_id=asr_event.speaker_id,
                speaker_label=asr_event.speaker_label,
                is_overlapping_speech=asr_event.is_overlapping_speech,
            )
        )

    # -------------------------------------------------- stage 3B: CPU TTS overlap

    async def _tts_loop(self) -> None:
        queue = self._tts_queue
        if queue is None:
            return
        while True:
            item = await queue.get()
            if item is _SENTINEL:
                return
            playback = self._playback
            if playback is None:
                continue
            if self._is_stale_tts_clause(item, has_newer=not queue.empty()):
                if item.clause.is_first:
                    self._dropped_tts_clauses += 1
                else:
                    self._dropped_continuation_clauses += 1
                _LOGGER.debug(
                    "Shedding stale unstarted TTS clause of %s (%.0f ms old)",
                    item.utterance_id,
                    (time.perf_counter() - item.commit_timestamp_s) * 1000.0,
                )
                continue

            try:
                adaptive = bool(self._config.adaptive_speed_enabled)
                speed = (
                    playback.recommended_tts_speed()
                    if adaptive
                    else _effective_fixed_tts_speed(self._config)
                )
                queued_s = self._playback_queue_seconds(playback) if adaptive else 0.0
                pause_speed = (
                    max(speed, _CONGESTED_PAUSE_SPEED)
                    if adaptive and queued_s >= _CONGESTED_QUEUE_S
                    else speed
                )
                boundary_pause_ms = compute_boundary_pause_ms(
                    item.clause.text,
                    is_utterance_final=item.clause.is_final,
                    speed=pause_speed,
                    is_continuation_open=item.is_continuation_open,
                )
                max_speech_duration_s: float | None = None
                if adaptive:
                    speed = self._prosody_compensated_speed(
                        item.clause.text, speed, boundary_pause_ms
                    )
                    max_speech_duration_s = max(
                        _MIN_SPEECH_BUDGET_S,
                        _TARGET_POST_ENQUEUE_QUEUE_S
                        - queued_s
                        - boundary_pause_ms / 1000.0,
                    )
                result = await asyncio.to_thread(
                    self._synthesize_clause,
                    item.clause.text,
                    item.target_lang,
                    speed,
                    boundary_pause_ms,
                    max_speech_duration_s,
                    item.is_continuation_open,
                )
                first_audio_s = time.perf_counter()
                playback.enqueue(
                    result.samples,
                    sample_rate_hz=result.sample_rate_hz,
                    already_speed_adjusted=result.already_speed_adjusted,
                )
                self._clauses_synthesized += 1
                if item.clause.is_first:
                    self._started_tts_utterances.add(item.utterance_id)
                latency: LatencyBreakdownDto | None = None
                if item.clause.is_first:
                    total_ttfa_ms = (first_audio_s - item.commit_timestamp_s) * 1000.0
                    self._last_total_ttfa_ms = total_ttfa_ms
                    latency = LatencyBreakdownDto(
                        capture_ms=_CAPTURE_FRAME_MS,
                        asr_ms=item.asr_ms,
                        mt_ttft_ms=item.mt_ttft_ms,
                        tts_ttfa_ms=result.ttfa_ms,
                        total_ttfa_ms=total_ttfa_ms,
                    )
                self._emit(
                    SidecarEventType.TTS_STATUS,
                    utterance_id=item.utterance_id,
                    target_lang=item.target_lang,
                    translated_text=item.clause.text,
                    is_final=item.clause.is_final,
                    latency=latency,
                    tts_speed_multiplier=result.applied_speed,
                    tts_queue_seconds=playback.queued_seconds(),
                    speaker_id=item.speaker_id,
                    speaker_label=item.speaker_label,
                    is_overlapping_speech=_wire_overlap(
                        item.speaker_id, item.speaker_label, item.is_overlapping_speech
                    ),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._record_error(
                    f"TTS failed for {item.utterance_id}: {exc}",
                    utterance_id=item.utterance_id,
                    target_lang=item.target_lang,
                )

    # ------------------------------------------------------------------ helpers

    def _continuation_hold_budget(self) -> float:
        """Dynamic-EVS hold budget derived from the measured first-clause TTFA.

        In legacy ``ULTRA_FAST``/``BALANCED`` modes the hold stays tightly inside
        the ``< 1.0 s`` SLA (``min(750 ms, max(200 ms, 920 ms - last TTFA))``).
        In ``STABLE_2_3S`` the hold widens into the 2-3 s window so clauses and
        slow-speaker pauses coalesce naturally before MT.
        """
        last_s = self._last_total_ttfa_ms / 1000.0
        if self._config.speed_mode is SpeedMode.STABLE_2_3S:
            if last_s <= 0.0:
                return _STABLE_2_3S_DEFAULT_HOLD_S
            return min(
                _STABLE_2_3S_MAX_HOLD_S,
                max(_STABLE_2_3S_MIN_HOLD_S, _STABLE_2_3S_TARGET_CEILING_S - last_s),
            )
        if last_s <= 0.0:
            return _DEFAULT_CONTINUATION_HOLD_S
        return min(
            _MAX_CONTINUATION_HOLD_S,
            max(_MIN_CONTINUATION_HOLD_S, _TTFA_SOFT_CEILING_S - last_s),
        )

    def _apply_coalescer_profile(self, speed_mode: SpeedMode) -> None:
        """Retune coalescer bounds for ``STABLE_2_3S`` while keeping legacy modes exact."""
        if speed_mode is SpeedMode.STABLE_2_3S:
            self._coalescer.configure(
                max_hold_s=_STABLE_2_3S_MAX_HOLD_S,
                max_merged_chars=_STABLE_2_3S_MAX_MERGED_CHARS,
            )
        else:
            self._coalescer.configure(
                max_hold_s=DEFAULT_MAX_HOLD_S,
                max_merged_chars=DEFAULT_MAX_MERGED_CHARS,
            )

    def _mt_supports_context_limits(self) -> bool:
        """Detect whether ``mt_client.stream_translate`` accepts context limit kwargs."""
        if self._mt_context_limits_supported is None:
            try:
                parameters = inspect.signature(self._mt_client.stream_translate).parameters
                self._mt_context_limits_supported = (
                    "max_context_turns" in parameters
                    and "max_context_chars" in parameters
                )
            except (TypeError, ValueError):
                self._mt_context_limits_supported = False
        return self._mt_context_limits_supported

    def _mt_supports_temperature(self) -> bool:
        """Detect whether ``mt_client.stream_translate`` accepts a greedy ``temperature``."""
        if self._mt_temperature_supported is None:
            try:
                parameters = inspect.signature(self._mt_client.stream_translate).parameters
                self._mt_temperature_supported = "temperature" in parameters
            except (TypeError, ValueError):
                self._mt_temperature_supported = False
        return self._mt_temperature_supported

    def _prosody_compensated_speed(
        self, text: str, speed: float, boundary_pause_ms: float
    ) -> float:
        """Pay for the boundary silence with an equivalent tempo lift.

        ``boundary_pause_ms`` is appended after WSOLA, so it lengthens the audio
        chunk without shortening the speech. On non-stop speech that surplus
        accumulates in the playback FIFO until the listener falls behind. The
        tempo is therefore raised just enough for ``speech + pause`` to equal the
        pause-free duration (``speed = s0 / (1 - s0 * pause / speech)``), capped
        at the ``ADR-006`` ``1.55x`` ceiling. The pause itself is never shortened.
        """
        if boundary_pause_ms <= 0.0:
            return speed
        characters = len(text.strip())
        speech_s = max(_MIN_ESTIMATED_SPEECH_S, characters / _TTS_SPEECH_CHARS_PER_SECOND)
        pause_s = boundary_pause_ms / 1000.0
        denominator = 1.0 - (float(speed) * pause_s / speech_s)
        if denominator <= 0.55:
            return MAX_SPEED_FACTOR
        return min(MAX_SPEED_FACTOR, max(float(speed), float(speed) / denominator))

    def _playback_queue_seconds(self, playback: Any) -> float:
        """Outstanding playback audio in seconds (``0.0`` when unsupported)."""
        getter = getattr(playback, "queued_seconds", None)
        if not callable(getter):
            return 0.0
        try:
            return max(float(getter()), 0.0)
        except (TypeError, ValueError):
            return 0.0

    def _synthesize_clause(
        self,
        text: str,
        target_lang: LanguageCode,
        speed: float,
        boundary_pause_ms: float,
        max_speech_duration_s: float | None,
        is_continuation_open: bool = False,
    ) -> Any:
        """Synthesize one clause, passing only the keywords the router supports.

        Unit-test and third-party routers may keep the old signature, so the
        ``boundary_pause_ms`` / ``max_speech_duration_s`` / ``is_continuation_open``
        capabilities are detected once from the bound method and each keyword is
        only sent when it exists.
        """
        if (
            self._tts_boundary_supported is None
            or self._tts_max_speech_supported is None
            or self._tts_continuation_supported is None
        ):
            try:
                parameters = inspect.signature(self._tts_router.synthesize).parameters
                self._tts_boundary_supported = "boundary_pause_ms" in parameters
                self._tts_max_speech_supported = "max_speech_duration_s" in parameters
                self._tts_continuation_supported = "is_continuation_open" in parameters
            except (TypeError, ValueError):
                self._tts_boundary_supported = False
                self._tts_max_speech_supported = False
                self._tts_continuation_supported = False
        kwargs: dict[str, Any] = {"speed": speed}
        if self._tts_boundary_supported:
            kwargs["boundary_pause_ms"] = boundary_pause_ms
        if self._tts_max_speech_supported and max_speech_duration_s is not None:
            kwargs["max_speech_duration_s"] = max_speech_duration_s
        if self._tts_continuation_supported and is_continuation_open:
            kwargs["is_continuation_open"] = True
        return self._tts_router.synthesize(text, target_lang, **kwargs)

    def _is_stale_tts_clause(self, item: _TtsClauseTask, *, has_newer: bool) -> bool:
        """Iron Law (``ADR-006``): a sentence that started speaking is always finished.

        Earlier ``ADR-005`` deadline shedding dropped *continuation* clauses when
        the listener was behind, so the user heard half a sentence and then a jump
        to the next one. Now:

        1. A clause whose utterance already voiced Clause 0, or any non-first
           clause at all, is never stale -- it must be spoken so the sentence is
           read ``100%`` complete.
        2. Only an **unstarted** first clause may be skipped, and only in
           ``ULTRA_FAST`` when newer work is waiting and the clause is older than
           ``5.0 s`` (extreme congestion: that whole sentence is stale).
        """
        if item.utterance_id in self._skipped_utterances:
            return True
        if not item.clause.is_first or item.utterance_id in self._started_tts_utterances:
            return False
        if self._config.speed_mode is SpeedMode.ULTRA_FAST:
            drop_after_s = _UNSTARTED_CLAUSE_DROP_SECONDS
        elif self._config.speed_mode is SpeedMode.STABLE_2_3S:
            drop_after_s = _STABLE_2_3S_UNSTARTED_CLAUSE_DROP_SECONDS
        else:
            return False
        age_s = time.perf_counter() - item.commit_timestamp_s
        if has_newer and age_s > drop_after_s:
            self._skipped_utterances.add(item.utterance_id)
            return True
        return False

    def _apply_playback_fixed_speed(self, playback: Any, config: SessionConfigDto) -> None:
        """Push the locked fixed TTS speed onto a capable playback engine."""
        setter = getattr(playback, "set_fixed_speed", None)
        if callable(setter):
            setter(_effective_fixed_tts_speed(config))

    def _apply_playback_queue_cap(self, playback: Any, speed_mode: SpeedMode) -> None:
        """Apply the speaker FIFO ceiling and ``STABLE_2_3S`` pacing buffer."""
        setter = getattr(playback, "set_max_queue_seconds", None)
        if callable(setter):
            if speed_mode is SpeedMode.ULTRA_FAST:
                limit = _PLAYBACK_QUEUE_ULTRA_FAST_S
            elif speed_mode is SpeedMode.STABLE_2_3S:
                limit = _PLAYBACK_QUEUE_STABLE_2_3S_S
            else:
                limit = _PLAYBACK_QUEUE_BALANCED_S
            setter(limit)
        prebuffer_setter = getattr(playback, "set_playout_prebuffer_seconds", None)
        if callable(prebuffer_setter):
            if speed_mode is SpeedMode.STABLE_2_3S:
                prebuffer_setter(
                    _PLAYBACK_PREBUFFER_STABLE_2_3S_S,
                    max_wait_seconds=_PLAYBACK_PREBUFFER_MAX_WAIT_STABLE_2_3S_S,
                )
            else:
                prebuffer_setter(0.0)

    def _apply_tts_voice_config(
        self, voice_id: str | None, target_lang: LanguageCode
    ) -> None:
        """Hot-switch the CPU TTS voice for the next clause (compatible with fakes)."""
        setter = getattr(self._tts_router, "set_voice", None)
        if callable(setter):
            setter(voice_id, target_lang)

    def _resolve_source_language(self, detected: str) -> LanguageCode:
        config = self._config
        if config.source_lang is not LanguageCode.AUTO:
            return config.source_lang
        value = str(detected).strip().lower()
        if value in _SUPPORTED_LANGS:
            return LanguageCode(value)
        return LanguageCode.AUTO

    def _set_asr_recent_context(self, text: str | None) -> None:
        """Feed the rolling tail-words context to an ASR worker that supports it."""
        setter = getattr(self._asr_worker, "set_recent_context", None)
        if not callable(setter):
            return
        try:
            setter(text)
        except Exception as exc:
            self._record_error(f"ASR recent-context update failed: {exc}")

    def _update_source_speaking_rate(
        self, event: AsrTranscriptEvent, segment: VadSpeechSegment
    ) -> None:
        """Raise the playback tempo floor when the source speaker talks fast."""
        playback = self._playback
        if playback is None:
            return
        setter = getattr(playback, "set_source_rate_factor", None)
        if not callable(setter):
            return
        if not self._config.adaptive_speed_enabled:
            try:
                setter(1.0)
            except Exception as exc:
                self._record_error(f"Playback speed update failed: {exc}")
            return
        factor = estimate_speaking_rate_factor(
            event.text,
            segment.duration_ms,
            self._resolve_source_language(event.language),
        )
        try:
            setter(factor)
        except Exception as exc:
            self._record_error(f"Playback speed update failed: {exc}")


    def _record_transcript(
        self,
        asr_event: AsrTranscriptEvent,
        *,
        source_lang: LanguageCode,
        target_lang: LanguageCode,
        translated_text: str,
    ) -> None:
        ended_at = datetime.now(UTC)
        elapsed_s = max(time.perf_counter() - asr_event.commit_timestamp_s, 0.0)
        started_at = ended_at - timedelta(seconds=elapsed_s)
        self._transcript_sequence += 1
        self._utterances_completed += 1
        self._transcripts.append(
            TranscriptRecord(
                utterance_id=_utterance_id_for(asr_event),
                sequence=self._transcript_sequence,
                started_at=started_at,
                ended_at=ended_at,
                source_lang=source_lang,
                target_lang=target_lang,
                source_text=asr_event.text,
                translated_text=translated_text,
                speaker_id=asr_event.speaker_id,
                speaker_label=asr_event.speaker_label,
                is_overlapping_speech=asr_event.is_overlapping_speech,
            )
        )

    def _record_error(self, message: str, **fields: Any) -> None:
        self._errors += 1
        _LOGGER.warning(message)
        self._emit(SidecarEventType.ERROR, error_message=message, **fields)

    def _reset_session_counters(self) -> None:
        self._last_final_key = None
        self._last_final_at_s = 0.0
        self._last_final_text = None
        self._last_final_commit_reason = None
        self._last_final_commit_at_s = 0.0
        self._dropped_echo_finals = 0
        self._utterances_completed = 0
        self._partials_emitted = 0
        self._clauses_synthesized = 0
        self._dropped_partials = 0
        self._dropped_finals = 0
        self._dropped_mt_utterances = 0
        self._dropped_subscriber_events = 0
        self._dropped_tts_clauses = 0
        self._dropped_continuation_clauses = 0
        self._skipped_utterances: set[str] = set()
        self._started_tts_utterances = set()
        self._cancellations = 0
        self._errors = 0
        self._last_total_ttfa_ms = 0.0
        self._last_asr_ms = 0.0
        self._coalescer_pending_speaker = None
        self._speaker_degraded_notified = False
        self._transcripts.clear()

    def _emit_session_state(self) -> None:
        self._emit(
            SidecarEventType.SESSION_STATE,
            source_lang=self._config.source_lang,
            target_lang=self._config.target_lang,
            error_message=self._error_message if self._state is SessionState.ERROR else None,
        )

    def _emit(
        self,
        event_type: SidecarEventType,
        *,
        utterance_id: str | None = None,
        source_lang: LanguageCode | None = None,
        target_lang: LanguageCode | None = None,
        source_text: str | None = None,
        translated_text: str | None = None,
        is_final: bool | None = None,
        latency: LatencyBreakdownDto | None = None,
        tts_speed_multiplier: float | None = None,
        tts_queue_seconds: float | None = None,
        ducking_active: bool | None = None,
        error_message: str | None = None,
        speaker_id: str | None = None,
        speaker_label: str | None = None,
        is_overlapping_speech: bool | None = None,
    ) -> None:
        self._sequence += 1
        event = SidecarEventDto(
            event_type=event_type,
            timestamp=datetime.now(UTC),
            utterance_id=utterance_id,
            sequence=self._sequence,
            source_lang=source_lang,
            target_lang=target_lang,
            source_text=source_text,
            translated_text=translated_text,
            is_final=is_final,
            latency=latency,
            tts_speed_multiplier=tts_speed_multiplier,
            tts_queue_seconds=tts_queue_seconds,
            ducking_active=ducking_active,
            error_message=error_message,
            speaker_id=speaker_id,
            speaker_label=speaker_label,
            is_overlapping_speech=is_overlapping_speech,
        )
        for queue in tuple(self._subscribers):
            self._offer_event(queue, event)

    def _offer_event(
        self, queue: asyncio.Queue[SidecarEventDto], event: SidecarEventDto
    ) -> None:
        """Drop the oldest event of one saturated subscriber instead of blocking."""
        try:
            queue.put_nowait(event)
            return
        except asyncio.QueueFull:
            self._dropped_subscriber_events += 1
        with contextlib.suppress(asyncio.QueueEmpty):
            queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            queue.put_nowait(event)

    def _dispatch(self, callback: Callable[[], None]) -> None:
        """Run a capture/ducking callback on the session event loop thread."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(callback)
        except RuntimeError:  # the loop closed between the check and the call
            _LOGGER.debug("Dropping callback: session loop is closed")

    def _on_capture_error(self, message: str) -> None:
        self._dispatch(lambda: self._record_error(f"Capture failed: {message}"))

    def _on_ducking_stats(self, stats: DuckingStats) -> None:
        self._dispatch(lambda: self._handle_ducking_stats(stats))

    def _handle_ducking_stats(self, stats: DuckingStats) -> None:
        self._emit(
            SidecarEventType.DUCKING_STATE,
            ducking_active=stats.is_ducked,
            error_message=stats.last_error,
        )

    # ------------------------------------------------------------------ teardown

    async def _shutdown_pipeline(self) -> None:
        stop_event = self._stop_event
        if stop_event is not None:
            stop_event.set()

        capture, self._capture = self._capture, None
        if capture is not None:
            with contextlib.suppress(Exception):
                capture.stop()

        ring_buffer, self._ring_buffer = self._ring_buffer, None
        if ring_buffer is not None:
            with contextlib.suppress(Exception):
                ring_buffer.close()

        for queue in (self._mt_queue, self._tts_queue):
            if queue is None:
                continue
            _discard_queue(queue)
            _force_put(queue, _SENTINEL)

        inbox = self._asr_queue
        if inbox is not None:
            inbox.discard()
            inbox.close()

        active = self._active_mt_task
        if active is not None and not active.done():
            active.cancel()

        await self._join_tasks()
        self._coalescer.reset()
        self._coalescer_pending_speaker = None
        self._discourse.reset()

        playback, self._playback = self._playback, None
        ducker, self._ducker = self._ducker, None
        try:
            if playback is not None:
                with contextlib.suppress(Exception):
                    playback.stop()
        finally:
            if ducker is not None:
                with contextlib.suppress(Exception):
                    ducker.stop()
        self._active_mt_task = None
        self._asr_queue = None
        self._mt_queue = None
        self._tts_queue = None

        if not release_meeting_execution_state():
            _LOGGER.debug("Meeting execution state not released (non-Windows or unsupported)")

    async def _join_tasks(self) -> None:
        tasks = [task for task in self._tasks if not task.done()]
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=_TASK_JOIN_TIMEOUT_S)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            errors = [task.exception() for task in done if task.cancelled() is False]
            for error in errors:
                if error is not None and not isinstance(error, asyncio.CancelledError):
                    _LOGGER.warning("Pipeline task ended with %s", error)
        self._tasks.clear()

    # ------------------------------------------------------------------ lifecycle

    async def __aenter__(self) -> PipelineOrchestrator:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.stop_session()


__all__ = [
    "CaptureFactory",
    "DuckingFactory",
    "OrchestratorStats",
    "PipelineOrchestrator",
    "PlaybackFactory",
    "RingBufferFactory",
    "TranscriptRecord",
    "estimate_speaking_rate_factor",
]

