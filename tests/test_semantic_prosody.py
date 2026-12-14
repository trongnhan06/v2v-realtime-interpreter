"""Tests for the ``ADR-008`` interrogative-modality shield & ToBI pauses (``P9-T01``).

The deterministic half proves the three new building blocks without touching a
model: the terminal-``F0`` rising-intonation detector, the interrogative /
incomplete-fragment classifier (``analyze_fragment``), the Dynamic-EVS
``SemanticFragmentCoalescer``, the ToBI boundary-pause table / PCM appender and
the MT + TTS wiring (``ensure_question_punctuation``, ``boundary_pause_ms``,
question-tail-safe ``StreamingClauseChunker``).

The final test starts the real isolated ``llama-server.exe`` with
``HY-MT1.5-1.8B-Q4_K_M`` on the RTX 3050 and proves six real questions
(``EN->VI`` Yes/No, Wh, Tag, rising declarative, ``VI->EN``, ``EN->ZH``) keep
their interrogative modality with a real KV-cache hit and ``0 MB`` extra VRAM
leak beyond the locked MT budget.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_semantic_prosody.py -v
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.audio.playback import MAX_SPEED_FACTOR, time_scale_wsola  # noqa: E402
from app.core.schemas import LanguageCode  # noqa: E402
from app.pipeline.context import StreamingClauseChunker  # noqa: E402
from app.pipeline.mt_client import (  # noqa: E402
    STATIC_SYSTEM_PROMPT,
    LlamaMtClient,
    _tail_delta,
)
from app.pipeline.mt_server import LlamaServerConfig, LlamaServerManager  # noqa: E402
from app.pipeline.prosody import (  # noqa: E402
    CLAUSE_PAUSE_MS,
    QUESTION_PAUSE_MS,
    SENTENCE_PAUSE_MS,
    SemanticFragmentCoalescer,
    analyze_fragment,
    append_prosodic_pause,
    compute_boundary_pause_ms,
    detect_rising_intonation,
    ensure_question_punctuation,
    normalize_question_punctuation,
)
from app.pipeline.tts import (  # noqa: E402
    CpuTtsRouter,
    TtsSynthesisResult,
    bound_speech_duration_speed,
)

from benchmarks.harness import VramPeakMonitor  # noqa: E402

VI = LanguageCode.VI
EN = LanguageCode.EN
ZH = LanguageCode.ZH

SAMPLE_RATE = 16_000
LLAMA_SERVER_BIN = REPO_ROOT / "models" / "llama-bin" / "llama-server.exe"
MT_MODEL_PATH = REPO_ROOT / "models" / "mt" / "HY-MT1.5-1.8B-Q4_K_M.gguf"


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------


def _tone(
    f0_start: float, f0_end: float, *, seconds: float = 0.45, pad_s: float = 0.1
) -> np.ndarray:
    """Linear chirp between two frequencies, with trailing digital silence."""
    time_axis = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    frequency = np.linspace(f0_start, f0_end, time_axis.size)
    phase = 2.0 * np.pi * np.cumsum(frequency) / SAMPLE_RATE
    wave = 0.45 * np.sin(phase)
    padding = np.zeros(int(SAMPLE_RATE * pad_s))
    return np.concatenate([wave, padding]).astype(np.float32)


def _event(
    text: str,
    *,
    segment_id: int = 1,
    language: str = "vi",
    commit_reason: str = "silence",
    rising_intonation: bool = False,
    asr_latency_ms: float = 120.0,
    commit_timestamp_s: float = 10.0,
) -> Any:
    from app.pipeline.asr import AsrTranscriptEvent

    return AsrTranscriptEvent(
        segment_id=segment_id,
        text=text,
        stable_text=text,
        unstable_text="",
        language=language,
        language_probability=0.99,
        is_final=True,
        commit_timestamp_s=commit_timestamp_s,
        asr_latency_ms=asr_latency_ms,
        mean_logprob=-0.2,
        max_no_speech_prob=0.01,
        commit_reason=commit_reason,
        rising_intonation=rising_intonation,
    )


# --------------------------------------------------------------------------------------
# Terminal-F0 rising intonation
# --------------------------------------------------------------------------------------


def test_detect_rising_intonation_accepts_terminal_rise() -> None:
    # The detector only looks at the final 350 ms of speech, so the chirp must fit
    # inside that analysis window (~1.2x per 350 ms already crosses 1.18).
    assert detect_rising_intonation(_tone(150.0, 230.0, seconds=0.30)) is True


def test_detect_rising_intonation_rejects_flat_and_falling_contours() -> None:
    assert detect_rising_intonation(_tone(160.0, 160.0)) is False
    assert detect_rising_intonation(_tone(220.0, 150.0)) is False


def test_detect_rising_intonation_ignores_short_or_silent_audio() -> None:
    assert detect_rising_intonation(_tone(150.0, 240.0, seconds=0.12, pad_s=0.0)) is False
    assert detect_rising_intonation(np.zeros(SAMPLE_RATE, dtype=np.float32)) is False
    with pytest.raises(ValueError):
        detect_rising_intonation(np.zeros(64, dtype=np.float32), 0)


# --------------------------------------------------------------------------------------
# Fragment classification
# --------------------------------------------------------------------------------------


def test_complete_declarative_passes_without_hold() -> None:
    analysis = analyze_fragment("We shipped the release today.", "en")
    assert analysis.is_question is False
    assert analysis.should_hold is False


def test_question_particles_and_marks_are_interrogative() -> None:
    assert analyze_fragment("Bạn đã xem lại báo cáo chưa?", "vi").is_question is True
    assert analyze_fragment("你已经把报告发给客户了吗？", "zh").is_question is True
    assert analyze_fragment("You already sent the invoice, right?", "en").is_question is True


def test_max_duration_cut_holds_an_unfinished_clause() -> None:
    analysis = analyze_fragment(
        "Mọi người đã xem lại bản báo cáo", "vi", commit_reason="max_duration"
    )
    assert analysis.should_hold is True
    assert analysis.hold_reason == "max_duration_cut"


def test_open_interrogative_and_dangling_connector_are_held() -> None:
    english = analyze_fragment(
        "Did you finish the deployment", "en", commit_reason="silence"
    )
    assert english.should_hold is True
    assert english.hold_reason == "open_interrogative"
    assert english.is_question is True

    vietnamese = analyze_fragment("Bạn có nghĩ là chúng ta nên gửi", "vi")
    assert vietnamese.should_hold is True
    assert vietnamese.is_question is True

    dangling = analyze_fragment("Chúng ta cần chuẩn bị tài liệu và", "vi")
    assert dangling.should_hold is True
    assert dangling.hold_reason == "dangling_connector"


def test_chinese_max_duration_cut_is_held_but_a_full_sentence_is_not() -> None:
    assert (
        analyze_fragment("你已经把这份报告", "zh", commit_reason="max_duration").should_hold
        is True
    )
    assert analyze_fragment("报告已经发出去了。", "zh").should_hold is False


def test_rising_intonation_turns_a_statement_into_a_question() -> None:
    analysis = analyze_fragment("You already sent it", "en", rising_intonation=True)
    assert analysis.is_question is True
    assert analysis.should_hold is False


def test_statement_openers_and_exclamations_stay_statements() -> None:
    assert analyze_fragment("How to configure the server.", "en").is_question is False
    assert analyze_fragment("What a great result!", "en").is_question is False
    assert analyze_fragment("Bạn có thể giúp tôi.", "vi").is_question is False


# --------------------------------------------------------------------------------------
# Punctuation repair
# --------------------------------------------------------------------------------------


def test_normalize_question_punctuation_replaces_or_appends() -> None:
    assert normalize_question_punctuation("Bạn đã ăn cơm.", is_question=True) == "Bạn đã ăn cơm?"
    assert normalize_question_punctuation("你吃饭了。", is_question=True) == "你吃饭了？"
    assert normalize_question_punctuation("Ready", is_question=True) == "Ready?"
    assert normalize_question_punctuation("Ready.", is_question=False) == "Ready."


def test_ensure_question_punctuation_preserves_modality_after_mt() -> None:
    assert (
        ensure_question_punctuation(
            "Bạn có chắc chắn về lịch trình này không?",
            "Are you sure about this schedule.",
            EN,
        )
        == "Are you sure about this schedule?"
    )
    assert (
        ensure_question_punctuation(
            "Have you reviewed the budget yet?", "Bạn đã xem ngân sách chưa", VI
        )
        == "Bạn đã xem ngân sách chưa?"
    )
    assert (
        ensure_question_punctuation("Have you reviewed the budget yet?", "你审阅预算了吗", ZH)
        == "你审阅预算了吗？"
    )
    assert (
        ensure_question_punctuation(
            "We shipped the release today.", "Chúng tôi đã phát hành hôm nay.", VI
        )
        == "Chúng tôi đã phát hành hôm nay."
    )
    assert ensure_question_punctuation("Are you serious?", "Bạn nói thật!", VI) == "Bạn nói thật!"


def test_rising_f0_never_flips_tonal_language_statements_into_questions() -> None:
    assert analyze_fragment("vào thứ Sáu.", "vi", rising_intonation=True).is_question is False
    assert analyze_fragment("这是真的。", "zh", rising_intonation=True).is_question is False
    assert (
        analyze_fragment(
            "The deployment failed.", "en", commit_reason="max_duration", rising_intonation=True
        ).is_question
        is False
    )
    assert (
        analyze_fragment(
            "The deployment failed because",
            "en",
            commit_reason="max_duration",
            rising_intonation=True,
        ).is_question
        is False
    )
    assert (
        analyze_fragment(
            "You already sent it", "en", commit_reason="silence", rising_intonation=True
        ).is_question
        is True
    )
    assert analyze_fragment("Bạn đã ăn cơm chứ", "vi").is_question is True
    assert analyze_fragment("Bạn đã ăn cơm chứ ạ", "vi").is_question is True


def test_repunctuation_delta_is_empty_and_never_queues_a_lone_mark() -> None:
    assert _tail_delta("Bạn đã xem lại báo cáo.", "Bạn đã xem lại báo cáo?") == ""
    assert _tail_delta("Bạn đã xem lại báo cáo", "Bạn đã xem lại báo cáo?") == ""

    chunker = StreamingClauseChunker("vi")
    assert chunker.feed("?") == []
    assert chunker.flush() is None
    assert chunker.feed("Bạn khỏe không?")[0].text == "Bạn khỏe không?"


# --------------------------------------------------------------------------------------
# ToBI boundary pauses
# --------------------------------------------------------------------------------------


def test_compute_boundary_pause_ms_uses_tobi_break_indices() -> None:
    assert compute_boundary_pause_ms("Xong rồi?", is_utterance_final=True) == QUESTION_PAUSE_MS
    assert compute_boundary_pause_ms("Xong rồi.", is_utterance_final=True) == SENTENCE_PAUSE_MS
    assert compute_boundary_pause_ms("Xong rồi,", is_utterance_final=False) == CLAUSE_PAUSE_MS
    assert compute_boundary_pause_ms("đang nói", is_utterance_final=False) == 0.0
    assert compute_boundary_pause_ms("hết câu", is_utterance_final=True) == SENTENCE_PAUSE_MS
    assert compute_boundary_pause_ms("   ", is_utterance_final=True) == 0.0


def test_compute_boundary_pause_never_drops_below_speed_floors() -> None:
    question = compute_boundary_pause_ms("Xong rồi?", is_utterance_final=True, speed=1.55)
    sentence = compute_boundary_pause_ms("Xong rồi.", is_utterance_final=True, speed=1.55)
    clause = compute_boundary_pause_ms("Xong rồi,", is_utterance_final=False, speed=1.55)
    assert 220.0 <= question < QUESTION_PAUSE_MS
    assert 180.0 <= sentence < SENTENCE_PAUSE_MS
    assert 80.0 <= clause < CLAUSE_PAUSE_MS


def test_append_prosodic_pause_adds_exact_silence_and_smooth_fade() -> None:
    speech = _tone(200.0, 200.0, seconds=0.25, pad_s=0.0)
    padded = append_prosodic_pause(speech, SAMPLE_RATE, 260.0)
    pause_samples = round(SAMPLE_RATE * 260.0 / 1000.0)
    assert padded.size == speech.size + pause_samples
    assert np.all(padded[-pause_samples:] == 0.0)
    fade_samples = round(SAMPLE_RATE * 12.0 / 1000.0)
    assert abs(float(padded[speech.size - fade_samples])) > abs(float(padded[speech.size - 1]))
    assert append_prosodic_pause(speech, SAMPLE_RATE, 0.0).size == speech.size
    with pytest.raises(ValueError):
        append_prosodic_pause(np.zeros((2, 2), dtype=np.float32), SAMPLE_RATE, 100.0)


# --------------------------------------------------------------------------------------
# Dynamic EVS coalescer
# --------------------------------------------------------------------------------------


def test_coalescer_merges_a_vietnamese_question_cut_in_half() -> None:
    coalescer = SemanticFragmentCoalescer()
    held = coalescer.push(
        _event("Mọi người đã xem lại bản báo cáo", commit_reason="max_duration", language="vi"),
        VI,
    )
    assert held == []
    assert coalescer.has_pending is True

    released = coalescer.push(
        _event("của tuần này chưa?", segment_id=2, language="vi"), VI
    )
    assert len(released) == 1
    merged = released[0]
    assert merged.text == "Mọi người đã xem lại bản báo cáo của tuần này chưa?"
    assert merged.segment_id == 2
    assert merged.asr_latency_ms == 240.0
    assert coalescer.has_pending is False


def test_coalescer_merges_english_and_chinese_questions() -> None:
    english = SemanticFragmentCoalescer()
    english.push(_event("Did you finish the", commit_reason="max_duration", language="en"), EN)
    merged_en = english.push(_event("deployment checklist?", segment_id=2, language="en"), EN)
    assert merged_en[0].text == "Did you finish the deployment checklist?"

    chinese = SemanticFragmentCoalescer()
    chinese.push(_event("你已经把这份报告", commit_reason="max_duration", language="zh"), ZH)
    merged_zh = chinese.push(_event("发给客户了吗？", segment_id=2, language="zh"), ZH)
    assert merged_zh[0].text == "你已经把这份报告发给客户了吗？"


def test_coalescer_lets_complete_utterances_pass_immediately() -> None:
    coalescer = SemanticFragmentCoalescer()
    event = _event("We shipped the release today.", language="en")
    released = coalescer.push(event, EN)
    assert released == [event]
    assert coalescer.has_pending is False


def test_coalescer_appends_question_mark_for_rising_declarative() -> None:
    coalescer = SemanticFragmentCoalescer()
    released = coalescer.push(
        _event("You already sent it", language="en", rising_intonation=True), EN
    )
    assert released[0].text == "You already sent it?"


def test_coalescer_timeout_flush_respects_the_750_ms_window() -> None:
    now = [100.0]
    coalescer = SemanticFragmentCoalescer(clock=lambda: now[0])
    coalescer.push(
        _event("Bạn có nghĩ là chúng ta nên", commit_reason="max_duration", language="vi"), VI
    )
    assert coalescer.remaining_hold_s() == pytest.approx(0.75)
    now[0] += 0.50
    assert coalescer.flush_if_expired() is None
    assert coalescer.remaining_hold_s() == pytest.approx(0.25)
    now[0] += 0.30
    flushed = coalescer.flush_if_expired()
    assert flushed is not None
    assert flushed.text.endswith("?")
    assert coalescer.has_pending is False
    assert coalescer.flush() is None


def test_coalescer_chains_three_fragments_within_the_hold_window() -> None:
    coalescer = SemanticFragmentCoalescer()
    coalescer.push(_event("Mọi người đã xem lại bản báo cáo", commit_reason="max_duration"), VI)
    coalescer.push(_event("của tuần này", segment_id=2, commit_reason="max_duration"), VI)
    released = coalescer.push(_event("chưa?", segment_id=3), VI)
    assert len(released) == 1
    assert released[0].text == "Mọi người đã xem lại bản báo cáo của tuần này chưa?"


def test_coalescer_releases_when_merged_text_exceeds_the_char_budget() -> None:
    coalescer = SemanticFragmentCoalescer(max_merged_chars=24)
    coalescer.push(
        _event("alpha beta gamma delta epsilon", commit_reason="max_duration", language="en"),
        EN,
    )
    released = coalescer.push(
        _event(
            "zeta eta theta iota kappa",
            segment_id=2,
            commit_reason="max_duration",
            language="en",
        ),
        EN,
    )
    assert len(released) == 1
    assert released[0].text.startswith("alpha beta gamma delta epsilon")


def test_coalescer_validation_and_reset() -> None:
    with pytest.raises(ValueError):
        SemanticFragmentCoalescer(max_hold_s=0.0)
    with pytest.raises(ValueError):
        SemanticFragmentCoalescer(max_merged_chars=8)
    coalescer = SemanticFragmentCoalescer()
    coalescer.push(_event("Chúng ta cần chuẩn bị tài liệu và", commit_reason="max_duration"), VI)
    assert coalescer.has_pending is True
    coalescer.reset()
    assert coalescer.has_pending is False


# --------------------------------------------------------------------------------------
# Chunker question-tail safety
# --------------------------------------------------------------------------------------


def test_chunker_keeps_a_question_particle_with_its_clause() -> None:
    coalescer_free = StreamingClauseChunker("vi")
    chunks = coalescer_free.feed("alpha beta gamma delta epsilon không ")
    assert len(chunks) == 1
    assert chunks[0].text == "alpha beta gamma delta epsilon"

    merged = StreamingClauseChunker("vi").feed("một hai ba, được không?")
    assert len(merged) == 1
    assert merged[0].text == "một hai ba, được không?"


def test_chunker_still_splits_ordinary_clauses() -> None:
    chunker = StreamingClauseChunker("en")
    chunks = chunker.feed("one two three, four five six")
    assert [chunk.text for chunk in chunks] == ["one two three,"]
    tail = chunker.flush()
    assert tail is not None
    assert tail.text == "four five six"
    assert tail.is_final is True


# --------------------------------------------------------------------------------------
# TTS wiring
# --------------------------------------------------------------------------------------


class _FakeVoice:
    engine_name = "fake_engine"
    voice_name = "fake_voice"
    sample_rate_hz = SAMPLE_RATE
    is_loaded = True

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def load(self) -> None:
        return None

    def unload(self) -> None:
        return None

    def synthesize(
        self,
        text: str,
        *,
        speed: float = 1.0,
        on_chunk: Any = None,
        boundary_pause_ms: float = 0.0,
        max_speech_duration_s: float | None = None,
    ) -> TtsSynthesisResult:
        self.calls.append(
            {
                "text": text,
                "speed": speed,
                "pause": boundary_pause_ms,
                "max_speech": max_speech_duration_s,
            }
        )
        samples = np.zeros(800, dtype=np.float32)
        return TtsSynthesisResult(
            samples=samples,
            sample_rate_hz=SAMPLE_RATE,
            target_lang="vi",
            engine_name=self.engine_name,
            voice_name=self.voice_name,
            applied_speed=speed,
            already_speed_adjusted=True,
            ttfa_ms=12.0,
            total_synth_ms=12.0,
            audio_duration_sec=0.05,
            rtf=0.24,
            chunks_count=1,
            rms_dbfs=-40.0,
            clipped_fraction=0.0,
        )


def test_tts_router_forwards_the_boundary_pause_to_the_backend() -> None:
    voices = {lang: _FakeVoice() for lang in ("vi", "en", "zh")}
    router = CpuTtsRouter(backends=voices, vieneu_backend=_FakeVoice())
    router.synthesize("Bạn đã ăn cơm?", VI, speed=1.2, boundary_pause_ms=320.0)
    assert voices["vi"].calls[-1]["pause"] == 320.0
    assert voices["vi"].calls[-1]["speed"] == pytest.approx(1.2)

    router.synthesize("Bạn đã ăn cơm.", VI)
    assert voices["vi"].calls[-1]["pause"] == 0.0
    assert voices["vi"].calls[-1]["max_speech"] is None


def test_tts_router_forwards_the_predicted_speech_budget() -> None:
    voices = {lang: _FakeVoice() for lang in ("vi", "en", "zh")}
    router = CpuTtsRouter(backends=voices, vieneu_backend=_FakeVoice())
    router.synthesize(
        "Một câu khá dài cần được đọc nhanh hơn để không dồn hàng đợi.",
        VI,
        speed=1.0,
        boundary_pause_ms=180.0,
        max_speech_duration_s=0.69,
    )
    call = voices["vi"].calls[-1]
    assert call["pause"] == 180.0
    assert call["max_speech"] == pytest.approx(0.69)


def test_bound_speech_duration_speed_caps_long_clips_and_keeps_short_ones() -> None:
    assert bound_speech_duration_speed(0.60, 1.0, 1.0) == pytest.approx(1.0)
    assert bound_speech_duration_speed(1.20, 1.2, 1.0) == pytest.approx(1.2)
    lifted = bound_speech_duration_speed(2.00, 1.0, 0.90)
    assert lifted == pytest.approx(MAX_SPEED_FACTOR)
    assert bound_speech_duration_speed(2.00, 1.0, None) == pytest.approx(1.0)
    assert bound_speech_duration_speed(0.0, 1.0, 0.5) == pytest.approx(1.0)


def test_wsola_keeps_the_exact_prosodic_pause_after_a_speed_lift() -> None:
    speech = _tone(220.0, 220.0, seconds=1.4, pad_s=0.0)
    scaled = time_scale_wsola(speech, SAMPLE_RATE, MAX_SPEED_FACTOR)
    padded = append_prosodic_pause(scaled, SAMPLE_RATE, 180.0)
    pause_samples = round(SAMPLE_RATE * 180.0 / 1000.0)
    assert padded.size == scaled.size + pause_samples
    assert np.all(padded[-pause_samples:] == 0.0)


# --------------------------------------------------------------------------------------
# MT wiring (deterministic SSE mock)
# --------------------------------------------------------------------------------------


def _sse_client(chunks: list[dict[str, Any]]) -> httpx.AsyncClient:
    lines = [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
    lines.append("data: [DONE]\n\n")
    body = "".join(lines).encode("utf-8")
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    return httpx.AsyncClient(transport=transport)


async def test_mt_client_preserves_question_punctuation_without_duplicating_delta() -> None:
    http = _sse_client(
        [
            {"choices": [{"delta": {"content": "Bạn đã xem lại báo cáo."}}]},
            {"choices": [{"delta": {}}], "timings": {"cache_n": 41}},
        ]
    )
    try:
        client = LlamaMtClient(http_client=http)
        events = [
            event
            async for event in client.stream_translate(
                "Did you review the report?", "vi"
            )
        ]
    finally:
        await http.aclose()
    final = events[-1]
    assert final.is_final is True
    assert final.accumulated_text == "Bạn đã xem lại báo cáo?"
    assert final.delta == ""
    assert final.cache_n == 41
    assert "questions as questions" in STATIC_SYSTEM_PROMPT


async def test_mt_client_leaves_statements_and_existing_marks_untouched() -> None:
    http = _sse_client([{"choices": [{"delta": {"content": "Xong rồi?"}}]}])
    try:
        client = LlamaMtClient(http_client=http)
        question = await client.translate("Xong rồi?", "vi")
    finally:
        await http.aclose()
    assert question.text == "Xong rồi?"

    http = _sse_client([{"choices": [{"delta": {"content": "Đã phát hành."}}]}])
    try:
        client = LlamaMtClient(http_client=http)
        statement = await client.translate("We shipped it.", "vi")
    finally:
        await http.aclose()
    assert statement.text == "Đã phát hành."


# --------------------------------------------------------------------------------------
# Live RTX 3050 proof: six real questions keep their interrogative modality
# --------------------------------------------------------------------------------------

_LIVE_READY = LLAMA_SERVER_BIN.is_file() and MT_MODEL_PATH.is_file()

_LIVE_CASES: tuple[tuple[str, LanguageCode, LanguageCode], ...] = (
    ("Did you finish the deployment checklist?", EN, VI),
    ("Why did the client postpone the launch date?", EN, VI),
    ("You already sent the invoice, right?", EN, VI),
    ("You already sent it?", EN, VI),
    ("Bạn có chắc chắn về lịch trình này không?", VI, EN),
    ("Have you reviewed the budget yet?", EN, ZH),
)
_QUESTION_CUES: dict[str, tuple[str, ...]] = {
    "vi": (
        "không",
        "chưa",
        "phải",
        "gì",
        "nào",
        "đâu",
        "sao",
        "à",
        "bao giờ",
        "khi nào",
        "thế nào",
        "tại sao",
        "vì sao",
        "ai",
        "mấy",
        "bao nhiêu",
        "hả",
        "chứ",
    ),
    "en": (
        "did",
        "do",
        "does",
        "can",
        "could",
        "have",
        "has",
        "is",
        "are",
        "was",
        "were",
        "would",
        "will",
        "should",
        "why",
        "how",
        "when",
        "where",
        "who",
        "which",
        "what",
    ),
    "zh": (
        "吗",
        "呢",
        "？",
        "为什么",
        "怎么",
        "什么",
        "哪",
        "谁",
        "是否",
        "有没有",
        "多久",
        "多少",
    ),
}
_LEAK_MARKERS = ("translate only", "translation:", "chỉ cần dịch", "bản dịch:", "译文", "翻译结果")


def _llama_server_pids() -> list[int]:
    import psutil

    return [
        process.pid
        for process in psutil.process_iter(["name"])
        if (process.info.get("name") or "").casefold() == "llama-server.exe"
    ]


@pytest.mark.skipif(not _LIVE_READY, reason="llama-server binary or MT GGUF not found")
async def test_live_rtx3050_six_questions_keep_interrogative_modality(
    tmp_path: Path,
) -> None:
    config = LlamaServerConfig(
        executable_path=LLAMA_SERVER_BIN,
        model_path=MT_MODEL_PATH,
        log_path=tmp_path / "p9t01-llama-server.log",
        health_timeout_s=120.0,
    )
    manager = LlamaServerManager(config)
    monitor = VramPeakMonitor(vram_budget_mb=1800.0, interval_s=0.05)
    translations: list[tuple[str, str]] = []
    stats = None
    try:
        with monitor:
            await manager.start()
            async with LlamaMtClient(server_manager=manager) as client:
                for source, source_lang, target_lang in _LIVE_CASES:
                    coalescer = SemanticFragmentCoalescer()
                    ready = coalescer.push(
                        _event(source, language=source_lang.value), source_lang
                    )
                    assert len(ready) == 1, (source, ready)
                    assert ready[0].text.endswith(("?", "？")), ready[0].text
                    result = await client.translate(ready[0].text, target_lang)
                    translations.append((result.text, target_lang.value))
                stats = client.stats()
        assert len(translations) == len(_LIVE_CASES)
        for text, target in translations:
            lowered = text.casefold()
            assert text.strip(), text
            assert text.strip().endswith(("?", "？")), (target, text)
            assert any(cue in lowered for cue in _QUESTION_CUES[target]), (target, text)
            for marker in _LEAK_MARKERS:
                assert marker not in lowered, (marker, text)
        assert stats is not None
        assert stats.requests_completed == len(_LIVE_CASES)
        assert stats.cache_hits >= len(_LIVE_CASES) - 1
        assert monitor.summary().within_budget is True
    finally:
        await manager.close()
    assert _llama_server_pids() == []


def test_coalescer_accepts_a_tighter_per_fragment_hold_budget() -> None:
    now = [0.0]
    coalescer = SemanticFragmentCoalescer(clock=lambda: now[0])
    coalescer.push(
        _event("Chúng ta cần chuẩn bị", commit_reason="max_duration"),
        VI,
        max_hold_s=0.20,
    )
    assert coalescer.remaining_hold_s() == pytest.approx(0.20)
    now[0] = 0.25
    assert coalescer.flush_if_expired() is not None
