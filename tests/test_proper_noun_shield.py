"""Tests for the ``ADR-005`` three-layer cross-lingual proper-noun shield (``P7-T02``).

Layer 1 is the byte-stable system prompt, layer 2 the :class:`SessionProperNounTracker`
that turns "My name is Somchai" into a live glossary anchor, and layer 3 the
orchestrator answering ``GET /api/glossary`` with the user's manual list only.

The deterministic tests pin EN/VI/ZH extraction (including the false-positive
traps from the Work Order), the orchestrator's first-turn prompt anchoring, and
the new-session reset. The final test starts the real ``llama-server.exe`` +
``HY-MT1.5-1.8B-Q4_K_M`` on the RTX 3050 and proves Thai names survive EN->VI and
VI->EN translation with a real KV-cache hit on turns 2+.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_proper_noun_shield.py -v
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.audio.ducking import DuckingStats  # noqa: E402
from app.core.schemas import (  # noqa: E402
    AudioSourceMode,
    GlossaryEntryDto,
    LanguageCode,
    SessionConfigDto,
    SpeedMode,
)
from app.orchestrator import PipelineOrchestrator  # noqa: E402
from app.pipeline import (  # noqa: E402
    STATIC_SYSTEM_PROMPT,
    AsrTranscriptEvent,
    LlamaMtClient,
    LlamaServerConfig,
    LlamaServerManager,
    MtTokenEvent,
    SessionProperNounTracker,
)
from app.pipeline.vad import VadFrameDecision, VadSpeechSegment  # noqa: E402

LLAMA_SERVER_BIN = REPO_ROOT / "models" / "llama-bin" / "llama-server.exe"
MT_MODEL_PATH = REPO_ROOT / "models" / "mt" / "HY-MT1.5-1.8B-Q4_K_M.gguf"
_VI = LanguageCode.VI
_EN = LanguageCode.EN


def _tracker_terms(text: str, language: LanguageCode | str = "auto") -> tuple[str, ...]:
    tracker = SessionProperNounTracker()
    tracker.extract_and_remember(text, language)
    return tracker.terms()


# ------------------------------------------------------------------ tracker units


def test_english_introductions_extract_thai_names() -> None:
    assert _tracker_terms("My name is Somchai Kittisak.") == ("Somchai Kittisak",)
    assert _tracker_terms("Hi, I'm Nattapong from Bangkok.", "en") == (
        "Nattapong",
        "Bangkok",
    )
    assert _tracker_terms("This is Pichaya, our new engineer.", "en") == ("Pichaya",)


def test_khun_honorific_is_kept_with_the_name() -> None:
    assert _tracker_terms("Khun Ananda will join the call.", "en") == ("Khun Ananda",)
    assert _tracker_terms("Khun Nattapong leads the Bangkok team.", "en") == (
        "Khun Nattapong",
    )


def test_english_false_positive_traps_are_rejected() -> None:
    for text in (
        "I'm fine.",
        "I'm sorry.",
        "This is good.",
        "I am calling from the office.",
        "This is the best option.",
        "We are ready today.",
        "I am working here.",
    ):
        assert _tracker_terms(text, "en") == (), text


def test_vietnamese_introductions_extract_names() -> None:
    assert _tracker_terms("Tên tôi là Nguyễn Văn An.", "vi") == ("Nguyễn Văn An",)
    assert _tracker_terms("Tôi là Minh, rất vui được gặp.", "vi") == ("Minh",)
    assert _tracker_terms("Mình tên là Trần Thị Hoa.", "vi") == ("Trần Thị Hoa",)


def test_chinese_introductions_extract_cjk_and_latin_names() -> None:
    assert _tracker_terms("我叫李明。", "zh") == ("李明",)
    assert _tracker_terms("我的名字是 Somchai。", "zh") == ("Somchai",)
    assert _tracker_terms("我是学生。", "zh") == ()
    assert _tracker_terms("我是越南人。", "zh") == ()


def test_dedupe_keeps_first_spelling_and_caps_terms() -> None:
    tracker = SessionProperNounTracker(max_terms=2)
    assert tracker.extract_and_remember("My name is Somchai.", "en") == ("Somchai",)
    assert tracker.extract_and_remember("My name is Somchai again.", "en") == ()
    assert tracker.extract_and_remember("I'm Nattapong.", "en") == ("Nattapong",)
    assert tracker.extract_and_remember("This is Pichaya.", "en") == ("Pichaya",)
    assert tracker.terms() == ("Nattapong", "Pichaya")
    tracker.clear()
    assert tracker.terms() == ()


def test_entries_for_target_pin_names_verbatim() -> None:
    tracker = SessionProperNounTracker()
    tracker.extract_and_remember("My name is Somchai Kittisak.", "en")
    entries = tracker.entries_for_target(LanguageCode.VI)
    assert len(entries) == 1
    entry = entries[0]
    assert isinstance(entry, GlossaryEntryDto)
    assert entry.source_term == "Somchai Kittisak"
    assert entry.target_term == "Somchai Kittisak"
    assert entry.source_lang is LanguageCode.AUTO
    assert entry.target_lang is LanguageCode.VI
    assert entry.notes == "Proper name"
    assert tracker.entries_for_target(LanguageCode.AUTO) == ()
    with pytest.raises(ValueError, match="max_terms"):
        SessionProperNounTracker(max_terms=0)


def test_system_prompt_is_a_single_static_kv_anchor() -> None:
    assert STATIC_SYSTEM_PROMPT.startswith("You are a professional simultaneous")
    assert "never translate proper names literally" in STATIC_SYSTEM_PROMPT
    assert "{" not in STATIC_SYSTEM_PROMPT  # no formatting holes -> byte-stable


# --------------------------------------------------------- orchestrator integration


class _FakeRing:
    def __init__(self) -> None:
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def read_frame(self, timeout_s: float = 0.05) -> None:
        time.sleep(min(timeout_s, 0.002))
        return None

    def close(self) -> None:
        self._closed = True


class _FakeVad:
    def reset(self) -> None:
        return None

    def set_speed_mode(self, mode: SpeedMode) -> None:
        self.mode = mode

    def process_frame(self, frame: Any) -> VadFrameDecision:
        return VadFrameDecision(speech_prob=0.0, is_speech=False, state="idle")


class _FakeAsr:
    def __init__(self) -> None:
        self.glossary: list[GlossaryEntryDto] = []
        self.language: LanguageCode | None = None

    def set_source_language(self, language: LanguageCode) -> None:
        self.language = language

    def reset_stream(self) -> None:
        return None

    def set_glossary(self, entries: Any) -> None:
        self.glossary = list(entries)

    def transcribe_segment(self, segment: VadSpeechSegment) -> None:
        return None


class _FakeMt:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def stream_translate(
        self,
        source_text: str,
        target_lang: LanguageCode,
        *,
        context_block: str | None = None,
        glossary_block: str | None = None,
        replacements: Any = None,
    ) -> Any:
        self.calls.append(
            {
                "text": source_text,
                "target": target_lang,
                "context": context_block,
                "glossary": glossary_block,
                "replacements": dict(replacements or {}),
            }
        )
        yield MtTokenEvent(
            delta="Xin chào",
            accumulated_text="Xin chào",
            is_final=False,
            ttft_ms=35.0,
            total_ms=40.0,
            tokens_received=1,
            cache_n=0,
            prompt_cache_hit=False,
        )
        yield MtTokenEvent(
            delta="",
            accumulated_text="Xin chào Somchai Kittisak",
            is_final=True,
            ttft_ms=35.0,
            total_ms=45.0,
            tokens_received=2,
            cache_n=0,
            prompt_cache_hit=False,
        )


class _FakeTts:
    def synthesize(self, text: str, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("TTS must not synthesize when no tts_queue exists")


class _FakePlayback:
    def __init__(self) -> None:
        self.device_switches: list[int | None] = []

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def set_adaptive_speed(self, enabled: bool) -> None:
        return None

    def set_max_queue_seconds(self, seconds: float) -> None:
        return None

    def set_output_device(self, device_id: int | None) -> None:
        self.device_switches.append(device_id)

    def set_playback_state_callback(self, callback: Any) -> None:
        return None

    def recommended_tts_speed(self) -> float:
        return 1.0

    def queued_seconds(self) -> float:
        return 0.0

    def enqueue(self, samples: np.ndarray, **kwargs: Any) -> float:
        return 1.0

    def flush(self) -> int:
        return 0


class _FakeCapture:
    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def ingest_pcm16(self, data: bytes | bytearray | memoryview) -> int:
        return 0


class _FakeDucker:
    def __init__(self, on_state_change: Any) -> None:
        self.on_state_change = on_state_change

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def set_enabled(self, enabled: bool) -> None:
        return None

    def set_ducking_level(self, level: float) -> None:
        return None

    def set_target_pid(self, pid: int | None) -> None:
        return None

    def on_speaking_changed(self, speaking: bool) -> None:
        return None

    def emit(self, stats: DuckingStats) -> None:
        self.on_state_change(stats)


def _config(
    source_lang: LanguageCode = _EN,
    target_lang: LanguageCode = _VI,
    output_device_id: int | None = None,
) -> SessionConfigDto:
    return SessionConfigDto(
        source_mode=AudioSourceMode.MICROPHONE,
        target_process_pid=None,
        input_device_id=None,
        output_device_id=output_device_id,
        source_lang=source_lang,
        target_lang=target_lang,
        speed_mode=SpeedMode.ULTRA_FAST,
        auto_ducking_enabled=False,
        ducking_level=0.3,
        adaptive_speed_enabled=True,
    )


def _orchestrator() -> tuple[PipelineOrchestrator, _FakeAsr, _FakeMt]:
    asr = _FakeAsr()
    mt = _FakeMt()
    orchestrator = PipelineOrchestrator(
        vad=_FakeVad(),
        asr_worker=asr,
        mt_client=mt,
        tts_router=_FakeTts(),
        capture_factory=lambda config, ring, on_error: _FakeCapture(),
        playback_factory=lambda config: _FakePlayback(),
        ducking_factory=lambda config, callback: _FakeDucker(callback),
        ring_buffer_factory=_FakeRing,
    )
    orchestrator._config = _config()
    return orchestrator, asr, mt


def _final_event(text: str, language: str = "en") -> AsrTranscriptEvent:
    return AsrTranscriptEvent(
        segment_id=1,
        text=text,
        stable_text=text,
        unstable_text="",
        language=language,
        language_probability=0.99,
        is_final=True,
        commit_timestamp_s=time.perf_counter(),
        asr_latency_ms=120.0,
        mean_logprob=-0.2,
        max_no_speech_prob=0.01,
    )


async def test_first_turn_prompt_is_masked_without_polluting_manual_glossary() -> None:
    orchestrator, asr, mt = _orchestrator()
    manual = GlossaryEntryDto(
        source_term="Kubernetes",
        target_term="K8s",
        source_lang=_EN,
        target_lang=_VI,
    )
    orchestrator.set_glossary([manual])

    await orchestrator._run_mt_turn(
        _final_event("My name is Somchai Kittisak and we use Kubernetes.")
    )

    assert orchestrator.get_glossary() == [manual]
    call = mt.calls[0]
    masked_text = call["text"]
    replacements = call["replacements"]
    assert "Somchai Kittisak" not in masked_text
    assert "Kubernetes" not in masked_text
    assert all(sentinel in masked_text for sentinel in replacements)
    assert set(replacements.values()) == {"Somchai Kittisak", "K8s"}
    assert call["glossary"] is None
    assert orchestrator._proper_nouns.terms() == ("Somchai Kittisak",)
    assert any(entry.source_term == "Somchai Kittisak" for entry in asr.glossary)
    assert any(entry.source_term == "Kubernetes" for entry in asr.glossary)


async def test_manual_glossary_wins_over_an_auto_name_duplicate() -> None:
    orchestrator, _, mt = _orchestrator()
    manual = GlossaryEntryDto(
        source_term="Somchai",
        target_term="Somchai (CEO)",
        source_lang=_EN,
        target_lang=_VI,
    )
    orchestrator.set_glossary([manual])
    await orchestrator._run_mt_turn(_final_event("My name is Somchai."))

    replacements = mt.calls[0]["replacements"]
    assert set(replacements.values()) == {"Somchai (CEO)"}
    assert orchestrator.get_glossary() == [manual]


def test_masking_uses_word_boundaries_and_restores_terms() -> None:
    orchestrator, _, _ = _orchestrator()
    manual = GlossaryEntryDto(
        source_term="IT",
        target_term="CNTT",
        source_lang=_EN,
        target_lang=_VI,
    )
    orchestrator.set_glossary([manual])
    masked, replacements = orchestrator._masked_source_text(
        "with IT we win", _EN, _VI
    )
    assert masked.startswith("with ")
    assert "IT" not in masked
    assert set(replacements.values()) == {"CNTT"}


def test_stable_unmask_never_leaks_a_split_placeholder() -> None:
    from app.pipeline.mt_client import stable_unmasked_prefix, unmask_complete

    replacements = {"ZXQTERM1QXZ": "Somchai Kittisak"}
    assert stable_unmasked_prefix("Hi ZXQTERM1", replacements) == "Hi "
    assert stable_unmasked_prefix("Hi ZXQTERM1QXZ", replacements) == "Hi Somchai Kittisak"
    assert stable_unmasked_prefix("Hi ZXQTERM1QXZ and", replacements) == (
        "Hi Somchai Kittisak and"
    )
    assert unmask_complete("Hi ZXQTERM1QXZ.", replacements) == "Hi Somchai Kittisak."
    assert stable_unmasked_prefix("plain text", {}) == "plain text"


async def test_hot_output_device_switch_is_forwarded_to_playback() -> None:
    orchestrator, _, _ = _orchestrator()
    await orchestrator.start_session(_config())
    try:
        playback = orchestrator._playback
        assert isinstance(playback, _FakePlayback)
        status = await orchestrator.update_config(_config(output_device_id=5))
        assert status.config.output_device_id == 5
        assert playback.device_switches == [5]

        status = await orchestrator.update_config(_config(output_device_id=None))
        assert status.config.output_device_id is None
        assert playback.device_switches == [5, None]
    finally:
        await orchestrator.stop_session()


async def test_new_session_clears_auto_names_but_keeps_manual_glossary() -> None:
    orchestrator, asr, _ = _orchestrator()
    manual = GlossaryEntryDto(
        source_term="latency",
        target_term="độ trễ",
        source_lang=_EN,
        target_lang=_VI,
    )
    orchestrator.set_glossary([manual])
    orchestrator._proper_nouns.extract_and_remember("My name is Somchai.", "en")
    orchestrator._sync_effective_glossary(_VI)
    assert any(entry.source_term == "Somchai" for entry in asr.glossary)

    await orchestrator.start_session(_config())
    try:
        assert orchestrator._proper_nouns.terms() == ()
        assert orchestrator.get_glossary() == [manual]
        assert [entry.source_term for entry in asr.glossary] == ["latency"]
    finally:
        await orchestrator.stop_session()


# --------------------------------------------------------------- live RTX 3050

_LIVE_READY = LLAMA_SERVER_BIN.is_file() and MT_MODEL_PATH.is_file()


def _llama_server_pids() -> list[int]:
    import psutil

    return [
        process.pid
        for process in psutil.process_iter(["name"])
        if (process.info.get("name") or "").casefold() == "llama-server.exe"
    ]


@pytest.mark.skipif(not _LIVE_READY, reason="llama-server binary or MT GGUF not found")
async def test_live_hymt_multi_turn_has_no_prompt_leak_on_rtx_3050(tmp_path: Path) -> None:
    from benchmarks.harness import VramPeakMonitor

    config = LlamaServerConfig(
        executable_path=LLAMA_SERVER_BIN,
        model_path=MT_MODEL_PATH,
        log_path=tmp_path / "p8t01-llama-server.log",
        health_timeout_s=120.0,
    )
    manager = LlamaServerManager(config)
    orchestrator, _asr, _fake_mt = _orchestrator()
    monitor = VramPeakMonitor(vram_budget_mb=1800.0, interval_s=0.05)
    cases = (
        ("My name is Somchai Kittisak and I lead the Bangkok office.", _EN, _VI),
        ("Khun Nattapong will present the roadmap today.", _EN, _VI),
        ("Tên tôi là Pichaya. Tôi phụ trách nhóm thiết kế.", _VI, _EN),
        ("This is Ananda, our finance lead, who will review the budget.", _EN, LanguageCode.ZH),
        ("Khun Nattapong và Somchai Kittisak sẽ họp vào thứ Sáu.", _VI, _EN),
        ("Pichaya will share the design update tomorrow morning.", _EN, LanguageCode.ZH),
    )
    expected_names = ("Somchai Kittisak", "Nattapong", "Pichaya", "Ananda")
    leaked_markers = (
        "chỉ cần dịch",
        "translate only",
        "previous meeting",
        "đoạn sau",
        "bản dịch:",
        "translation:",
        "翻译结果",
        "译文",
        "reference only",
    )
    translations: list[str] = []
    try:
        with monitor:
            await manager.start()
            async with LlamaMtClient(server_manager=manager) as client:
                orchestrator._mt_client = client
                for text, source, target in cases:
                    orchestrator._config = _config(source, target)
                    await orchestrator._run_mt_turn(
                        _final_event(text, language=source.value)
                    )
                    translations.append(
                        orchestrator.get_transcript_history()[-1].translated_text
                    )
                stats = client.stats()
        assert len(translations) == len(cases)
        for translation in translations:
            lowered = translation.casefold()
            for marker in leaked_markers:
                assert marker.casefold() not in lowered, (marker, translation)
        for index, expected in (
            (0, "Somchai Kittisak"),
            (1, "Nattapong"),
            (2, "Pichaya"),
            (3, "Ananda"),
            (5, "Pichaya"),
        ):
            assert expected.casefold() in translations[index].casefold(), translations[index]
        assert "nattapong" in translations[4].casefold()
        assert "somchai kittisak" in translations[4].casefold()
        preserved = [
            name
            for name in expected_names
            if any(name.casefold() in translation.casefold() for translation in translations)
        ]
        assert preserved == list(expected_names)
        assert stats.requests_completed == len(cases)
        assert stats.cache_hits >= len(cases) - 1
        assert monitor.summary().within_budget is True
    finally:
        await manager.close()
    assert _llama_server_pids() == []

