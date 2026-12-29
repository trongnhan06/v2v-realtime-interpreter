"""ADR-012 P13-T01 proofs: Contract v1.5 parity, world model setup & Pillar 1 turbo speed.

Each test is sharp and deterministic: it pins the v1.5 camelCase wire contract
(Python + C# source parity), the dynamic ASR token budget, ``llama-server``
batch/ubatch flags, greedy ``ULTRA_FAST`` MT + prompt-cache prewarm, 4-word /
7-CJK clause chunking with a dangling-function-word guard, zero-stall partial
ASR throttling, and parallel startup preload with 6-thread CPU TTS.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import types
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest
from app.core.schemas import (
    LanguageCode,
    SessionConfigDto,
    SidecarEventDto,
    SidecarEventType,
    SpeakerSeparationMode,
    SpeedMode,
    dump_camel_json,
)
from app.orchestrator.pipeline_orchestrator import PipelineOrchestrator, _AsrPriorityInbox
from app.pipeline import mt_client as mt_client_module
from app.pipeline.asr import (
    MAX_NEW_TOKENS,
    AsrTranscriptEvent,
    FasterWhisperBackend,
    compute_asr_max_new_tokens,
)
from app.pipeline.context import (
    _CJK_LIMITS,
    _LATIN_LIMITS,
    StreamingClauseChunker,
)
from app.pipeline.mt_client import STATIC_SYSTEM_PROMPT, LlamaMtClient
from app.pipeline.mt_server import LlamaServerConfig, LlamaServerManager
from app.pipeline.vad import VadSpeechSegment

REPO_ROOT = Path(__file__).resolve().parents[1]
CSHARP_CONTRACT = REPO_ROOT / "web" / "V2VInterpreter.Contracts" / "SidecarContracts.cs"
WORLD_SETUP_SCRIPT = REPO_ROOT / "scripts" / "setup_world_models.ps1"
MODELS_DIR = REPO_ROOT / "models"

WORLD_LANGUAGES = ("vi", "en", "zh", "ja", "ko", "fr", "de", "es", "it", "ru")


def _session_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "sourceMode": "microphone",
        "inputDeviceId": None,
        "outputDeviceId": None,
        "sourceLang": "en",
        "targetLang": "vi",
        "speedMode": "ultraFast",
        "autoDuckingEnabled": True,
        "duckingLevel": 0.3,
        "adaptiveSpeedEnabled": True,
    }
    payload.update(overrides)
    return payload


def _llama_config(tmp_path: Path, **overrides: Any) -> LlamaServerConfig:
    params: dict[str, Any] = {
        "executable_path": tmp_path / "llama-server.exe",
        "model_path": tmp_path / "model.gguf",
    }
    params.update(overrides)
    return LlamaServerConfig(**params)


def _sse_body(chunks: list[dict[str, Any]]) -> bytes:
    lines = [f"data: {json.dumps(chunk)}" for chunk in chunks]
    lines.append("data: [DONE]")
    return ("\n\n".join(lines) + "\n\n").encode("utf-8")


def _asr_event(segment_id: int, text: str, *, asr_latency_ms: float = 120.0) -> AsrTranscriptEvent:
    return AsrTranscriptEvent(
        segment_id=segment_id,
        text=text,
        stable_text=text,
        unstable_text="",
        language="en",
        language_probability=0.98,
        is_final=True,
        commit_timestamp_s=time.perf_counter(),
        asr_latency_ms=asr_latency_ms,
        mean_logprob=-0.2,
        max_no_speech_prob=0.01,
    )


def _segment(segment_id: int, *, is_final: bool) -> VadSpeechSegment:
    return VadSpeechSegment(
        segment_id=segment_id,
        audio=np.zeros(512, dtype=np.float32),
        sample_rate_hz=16000,
        is_final=is_final,
        commit_reason="silence" if is_final else "partial",
        duration_ms=32.0,
        speech_frames=1,
        mean_speech_prob=0.9,
        max_speech_prob=0.95,
        rms_dbfs=-18.0,
        commit_timestamp_s=time.perf_counter(),
    )


# --------------------------------------------------------------------------------------
# Contract v1.5
# --------------------------------------------------------------------------------------


def test_contract_v15_language_and_speaker_enums_match_wire_values() -> None:
    assert [member.value for member in LanguageCode] == [
        "vi",
        "en",
        "zh",
        "ja",
        "ko",
        "fr",
        "de",
        "es",
        "it",
        "ru",
        "auto",
    ]
    assert [member.value for member in SpeakerSeparationMode] == [
        "off",
        "diarize",
        "focusDominant",
    ]


def test_contract_v15_session_config_round_trips_speaker_fields_and_legacy_defaults() -> None:
    legacy = SessionConfigDto.model_validate(_session_payload())
    assert legacy.speaker_separation_mode is None
    assert legacy.focused_speaker_id is None

    config = SessionConfigDto.model_validate(
        _session_payload(
            sourceLang="ja",
            targetLang="ko",
            speakerSeparationMode="focusDominant",
            focusedSpeakerId="spk-2",
        )
    )
    assert config.source_lang is LanguageCode.JA
    assert config.target_lang is LanguageCode.KO
    assert config.speaker_separation_mode is SpeakerSeparationMode.FOCUS_DOMINANT
    assert config.focused_speaker_id == "spk-2"

    wire = json.loads(dump_camel_json(config))
    assert wire["speakerSeparationMode"] == "focusDominant"
    assert wire["focusedSpeakerId"] == "spk-2"
    assert list(wire)[-2:] == ["speakerSeparationMode", "focusedSpeakerId"]

    legacy_wire = json.loads(dump_camel_json(legacy))
    assert legacy_wire["speakerSeparationMode"] is None
    assert legacy_wire["focusedSpeakerId"] is None


def test_contract_v15_sidecar_event_speaker_fields_and_legacy_defaults() -> None:
    legacy = SidecarEventDto.model_validate(
        {
            "eventType": "finalMt",
            "timestamp": "2026-12-12T12:30:01+07:00",
            "sequence": 1,
            "sourceLang": "en",
            "targetLang": "vi",
            "sourceText": "Hello",
            "translatedText": "Xin chào",
            "isFinal": True,
        }
    )
    assert legacy.speaker_id is None
    assert legacy.speaker_label is None
    assert legacy.is_overlapping_speech is None
    legacy_wire = json.loads(dump_camel_json(legacy))
    assert list(legacy_wire)[-3:] == ["speakerId", "speakerLabel", "isOverlappingSpeech"]
    assert legacy_wire["isOverlappingSpeech"] is None

    event = SidecarEventDto(
        event_type=SidecarEventType.FINAL_MT,
        timestamp=datetime(2026, 12, 12, 12, 30, 1, tzinfo=UTC),
        sequence=2,
        source_lang=LanguageCode.RU,
        target_lang=LanguageCode.DE,
        speaker_id="spk-1",
        speaker_label="Người nói 1",
        is_overlapping_speech=False,
    )
    wire = json.loads(dump_camel_json(event))
    assert wire["speakerId"] == "spk-1"
    assert wire["speakerLabel"] == "Người nói 1"
    assert wire["isOverlappingSpeech"] is False
    assert wire["sourceLang"] == "ru"
    assert wire["targetLang"] == "de"


def test_contract_v15_all_ninety_directed_pairs_validate_and_auto_target_is_rejected() -> None:
    for source in WORLD_LANGUAGES:
        for target in WORLD_LANGUAGES:
            if source == target:
                with pytest.raises(ValueError):
                    SessionConfigDto.model_validate(
                        _session_payload(sourceLang=source, targetLang=target)
                    )
            else:
                config = SessionConfigDto.model_validate(
                    _session_payload(sourceLang=source, targetLang=target)
                )
                assert config.target_lang.value == target
    auto_source = SessionConfigDto.model_validate(
        _session_payload(sourceLang="auto", targetLang="fr")
    )
    assert auto_source.source_lang is LanguageCode.AUTO
    with pytest.raises(ValueError):
        SessionConfigDto.model_validate(_session_payload(sourceLang="auto", targetLang="auto"))


def test_contract_v15_csharp_contract_source_exposes_matching_members() -> None:
    source = CSHARP_CONTRACT.read_text(encoding="utf-8")
    for member in ("Ja", "Ko", "Fr", "De", "Es", "It", "Ru"):
        assert f"    {member},\n" in source
    assert "public enum SpeakerSeparationMode" in source
    for member in ("Off", "Diarize", "FocusDominant"):
        assert f"    {member},\n" in source
    for prop in (
        "public SpeakerSeparationMode? SpeakerSeparationMode { get; init; }",
        "public string? FocusedSpeakerId { get; init; }",
        "public string? SpeakerId { get; init; }",
        "public string? SpeakerLabel { get; init; }",
        "public bool? IsOverlappingSpeech { get; init; }",
    ):
        assert prop in source


# --------------------------------------------------------------------------------------
# Dynamic ASR max_new_tokens
# --------------------------------------------------------------------------------------


def test_dynamic_asr_max_new_tokens_scales_with_duration_and_rejects_bad_input() -> None:
    assert compute_asr_max_new_tokens(0) == 24
    assert compute_asr_max_new_tokens(16000 * 1) == 24
    assert compute_asr_max_new_tokens(16000 * 2) == 32
    assert compute_asr_max_new_tokens(16000 * 3) == 48
    assert compute_asr_max_new_tokens(16000 * 6) == MAX_NEW_TOKENS
    assert compute_asr_max_new_tokens(16000 * 30) == MAX_NEW_TOKENS
    assert compute_asr_max_new_tokens(8000 * 2, 8000) == 32
    with pytest.raises(ValueError):
        compute_asr_max_new_tokens(-1)
    with pytest.raises(ValueError):
        compute_asr_max_new_tokens(16000, 0)


def test_faster_whisper_backend_passes_duration_scaled_max_new_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app as app_package

    monkeypatch.setattr(app_package, "register_cuda_dll_dirs", lambda: [])
    captured: list[int] = []

    class FakeWhisperModel:
        def __init__(self, model_path: str, *, device: str, compute_type: str) -> None:
            self.path = model_path

        def transcribe(
            self, audio: np.ndarray, *, max_new_tokens: int, **kwargs: Any
        ) -> tuple[Any, Any]:
            captured.append(int(max_new_tokens))
            info = types.SimpleNamespace(language="en", language_probability=0.97)
            segment = types.SimpleNamespace(
                text="Hello world", avg_logprob=-0.2, no_speech_prob=0.0, compression_ratio=1.1
            )
            return iter([segment]), info

    fake_module = types.ModuleType("faster_whisper")
    fake_module.WhisperModel = FakeWhisperModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_module)

    backend = FasterWhisperBackend("D:/BTL/models/fake")
    backend.load()
    try:
        for seconds in (2, 8):
            backend.transcribe(
                np.zeros(16000 * seconds, dtype=np.float32),
                language="en",
                initial_prompt=None,
                hotwords=None,
            )
    finally:
        backend.unload()
    assert captured == [32, 96]


# --------------------------------------------------------------------------------------
# llama-server batch/ubatch tuning
# --------------------------------------------------------------------------------------


def test_llama_server_config_batch_and_ubatch_flags(tmp_path: Path) -> None:
    defaults = _llama_config(tmp_path)
    assert (defaults.batch_size, defaults.ubatch_size) == (512, 256)
    command = LlamaServerManager(defaults).build_command()
    assert command[command.index("--batch-size") + 1] == "512"
    assert command[command.index("--ubatch-size") + 1] == "256"
    assert command[command.index("--flash-attn") + 1] == "on"
    assert command[command.index("--cache-type-k") + 1] == "q8_0"

    custom = LlamaServerManager(
        _llama_config(tmp_path, batch_size=1024, ubatch_size=128)
    ).build_command()
    assert custom[custom.index("--batch-size") + 1] == "1024"
    assert custom[custom.index("--ubatch-size") + 1] == "128"

    for bad in ({"batch_size": 0}, {"ubatch_size": 0}, {"batch_size": -5}):
        with pytest.raises(ValueError):
            _llama_config(tmp_path, **bad)


# --------------------------------------------------------------------------------------
# LlamaMtClient: greedy temperature, keep-alive pool, startup prewarm
# --------------------------------------------------------------------------------------


async def test_mt_client_greedy_temperature_override_payload() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=_sse_body([{"choices": [{"delta": {"content": "ok"}}]}]))

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        client = LlamaMtClient(http_client=http)
        default_result = await client.translate("Hello.", "vi")
        greedy_events = [
            event async for event in client.stream_translate("Hello.", "vi", temperature=0.0)
        ]
    finally:
        await http.aclose()

    assert default_result.text == "ok"
    assert json.loads(captured[0].content)["temperature"] == 0.1
    assert json.loads(captured[1].content)["temperature"] == 0.0
    assert greedy_events[-1].is_final is True
    with pytest.raises(ValueError):
        _ = [event async for event in client.stream_translate("Hi", "vi", temperature=3.0)]


async def test_mt_client_default_http_client_uses_keepalive_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[dict[str, Any]] = []
    original = httpx.AsyncClient

    def _factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        created.append(dict(kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(mt_client_module.httpx, "AsyncClient", _factory)
    client = LlamaMtClient(timeout_s=12.5)
    http = client._client()
    try:
        assert len(created) == 1
        kwargs = created[0]
        assert kwargs["timeout"] == 12.5
        limits = kwargs["limits"]
        assert isinstance(limits, httpx.Limits)
        assert limits.max_keepalive_connections == 4
        assert limits.max_connections == 8
        assert limits.keepalive_expiry == 60.0
        assert client._client() is http
    finally:
        await client.close()


async def test_prewarm_prompt_cache_sends_minimal_greedy_request() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "Xin"}}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        client = LlamaMtClient(http_client=http)
        assert await client.prewarm_prompt_cache() is True
        assert await client.prewarm_prompt_cache(LanguageCode.ZH) is True
    finally:
        await http.aclose()

    first = json.loads(captured[0].content)
    assert first["max_tokens"] == 1
    assert first["temperature"] == 0.0
    assert first["cache_prompt"] is True
    assert first["stream"] is False
    assert first["messages"][0] == {"role": "system", "content": STATIC_SYSTEM_PROMPT}
    assert "into Vietnamese" in first["messages"][1]["content"]
    assert "中文" in json.loads(captured[1].content)["messages"][1]["content"]


async def test_prewarm_prompt_cache_degrades_without_raising() -> None:
    def failing_status(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="warming up")

    def raising_transport(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    for handler in (failing_status, raising_transport):
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            client = LlamaMtClient(http_client=http)
            assert await client.prewarm_prompt_cache() is False
        finally:
            await http.aclose()

    http = httpx.AsyncClient(transport=httpx.MockTransport(failing_status))
    try:
        client = LlamaMtClient(http_client=http)
        assert await client.prewarm_prompt_cache("unsupported-lang") is False
    finally:
        await http.aclose()


# --------------------------------------------------------------------------------------
# ULTRA_FAST clause chunker 4 words / 7 CJK + dangling function word guard
# --------------------------------------------------------------------------------------


def test_ultra_fast_chunker_releases_at_four_words_and_seven_cjk() -> None:
    latin = StreamingClauseChunker("en")
    latin_chunks = latin.feed("alpha beta gamma delta epsilon zeta")
    assert len(latin_chunks) == 1
    assert latin_chunks[0].text == "alpha beta gamma delta"
    assert latin_chunks[0].reason == "soft_limit"
    assert latin.flush() is not None

    cjk = StreamingClauseChunker("zh")
    cjk_chunks = cjk.feed("我们今天讨论新的服务架构")
    assert len(cjk_chunks) == 1
    assert cjk_chunks[0].text == "我们今天讨论新"
    assert cjk_chunks[0].reason == "soft_limit"


def test_balanced_and_stable_chunker_limits_are_unchanged() -> None:
    assert _LATIN_LIMITS[SpeedMode.BALANCED] == (5, 10)
    assert _LATIN_LIMITS[SpeedMode.STABLE_2_3S] == (8, 14)
    assert _CJK_LIMITS[SpeedMode.BALANCED] == (9, 18)
    assert _CJK_LIMITS[SpeedMode.STABLE_2_3S] == (14, 24)

    balanced = StreamingClauseChunker("en", speed_mode=SpeedMode.BALANCED)
    assert balanced.feed("one two three four five six seven eight nine") == []
    assert balanced.feed(" ten") == []
    ten = balanced.feed(" eleven")
    assert len(ten) == 1 and ten[0].text.endswith("ten")

    stable = StreamingClauseChunker("en", speed_mode=SpeedMode.STABLE_2_3S)
    assert stable.feed("one two three four five six seven") == []

    cjk_balanced = StreamingClauseChunker("zh", speed_mode=SpeedMode.BALANCED)
    assert cjk_balanced.feed("我们今天讨论新的服务架构设计") == []
    cjk_stable = StreamingClauseChunker("zh", speed_mode=SpeedMode.STABLE_2_3S)
    assert cjk_stable.feed("我们今天讨论新的服务架构设计") == []


def test_ultra_fast_chunker_never_leaves_dangling_function_word_in_clause_zero() -> None:
    english = StreamingClauseChunker("en")
    chunks = english.feed("please send it to the team")
    assert len(chunks) == 1
    assert chunks[0].text == "please send it"
    assert chunks[0].is_first is True
    assert english._buffer.strip().startswith("to the team")

    vietnamese = StreamingClauseChunker("vi")
    vi_chunks = vietnamese.feed("báo cáo này của các bạn")
    assert len(vi_chunks) == 1
    assert vi_chunks[0].text == "báo cáo này"

    all_chunks = StreamingClauseChunker("en")
    parts = list(all_chunks.feed("please send it to the team"))
    tail = all_chunks.flush()
    if tail is not None:
        parts.append(tail)
    assert " ".join(part.text for part in parts) == "please send it to the team"


# --------------------------------------------------------------------------------------
# Orchestrator: zero-stall partial throttling + greedy ULTRA_FAST MT
# --------------------------------------------------------------------------------------


def _orchestrator(mt_client: Any) -> PipelineOrchestrator:
    return PipelineOrchestrator(
        vad=SimpleNamespace(),
        asr_worker=SimpleNamespace(),
        mt_client=mt_client,
        tts_router=SimpleNamespace(),
    )


def test_asr_inbox_reports_pending_finals() -> None:
    inbox = _AsrPriorityInbox(maxsize=4)
    assert inbox.has_pending_finals is False
    inbox.put_nowait(_segment(1, is_final=False))
    assert inbox.has_pending_finals is False
    inbox.put_nowait(_segment(1, is_final=True))
    assert inbox.has_pending_finals is True
    inbox.get_nowait()
    assert inbox.has_pending_finals is False


def test_enqueue_asr_skips_partials_when_a_final_is_pending_or_asr_is_slow() -> None:
    orchestrator = _orchestrator(SimpleNamespace())
    inbox = _AsrPriorityInbox(maxsize=4)
    orchestrator._asr_queue = inbox
    orchestrator._config = SessionConfigDto.model_validate(_session_payload())

    orchestrator._enqueue_asr(_segment(1, is_final=True))
    orchestrator._enqueue_asr(_segment(1, is_final=False))
    assert orchestrator.stats().dropped_partials == 1
    assert inbox.has_pending_finals is True
    assert len(inbox) == 1

    orchestrator._enqueue_asr(_segment(2, is_final=True))
    orchestrator._enqueue_asr(_segment(3, is_final=True))
    inbox.discard()
    orchestrator._last_asr_ms = 250.0
    orchestrator._enqueue_asr(_segment(4, is_final=False))
    assert orchestrator.stats().dropped_partials == 2
    assert len(inbox) == 0

    orchestrator._last_asr_ms = 120.0
    orchestrator._enqueue_asr(_segment(5, is_final=False))
    assert len(inbox) == 1

    balanced = _orchestrator(SimpleNamespace())
    balanced._asr_queue = _AsrPriorityInbox(maxsize=4)
    balanced._config = SessionConfigDto.model_validate(
        _session_payload(speedMode="balanced")
    )
    balanced._last_asr_ms = 250.0
    balanced._enqueue_asr(_segment(6, is_final=False))
    assert balanced.stats().dropped_partials == 0
    assert len(balanced._asr_queue) == 1


class _RecordingMtClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def stream_translate(
        self,
        source_text: str,
        target_lang: LanguageCode,
        *,
        temperature: float | None = None,
        **extra: Any,
    ) -> Any:
        self.calls.append({"text": source_text, "extra": extra, "temperature": temperature})
        text = "Xin chào."
        yield SimpleNamespace(
            delta=text,
            accumulated_text=text,
            is_final=False,
            ttft_ms=10.0,
            total_ms=11.0,
            tokens_received=1,
            cache_n=41,
            prompt_cache_hit=True,
        )
        yield SimpleNamespace(
            delta="",
            accumulated_text=text,
            is_final=True,
            ttft_ms=10.0,
            total_ms=12.0,
            tokens_received=1,
            cache_n=41,
            prompt_cache_hit=True,
        )


async def test_mt_turn_passes_greedy_temperature_only_in_ultra_fast() -> None:
    mt = _RecordingMtClient()
    orchestrator = _orchestrator(mt)

    orchestrator._config = SessionConfigDto.model_validate(_session_payload())
    await orchestrator._run_mt_turn(_asr_event(1, "Hello there."))
    assert mt.calls[-1]["temperature"] == 0.0

    orchestrator._config = SessionConfigDto.model_validate(_session_payload(speedMode="balanced"))
    await orchestrator._run_mt_turn(_asr_event(2, "Hello there."))
    assert mt.calls[-1]["temperature"] is None

    class _LegacyMtClient:
        def __init__(self) -> None:
            self.extras: list[dict[str, Any]] = []

        async def stream_translate(
            self, source_text: str, target_lang: LanguageCode, **extra: Any
        ) -> Any:
            self.extras.append(extra)
            text = "Xin chào."
            yield SimpleNamespace(
                delta=text,
                accumulated_text=text,
                is_final=True,
                ttft_ms=10.0,
                total_ms=12.0,
                tokens_received=1,
                cache_n=0,
                prompt_cache_hit=False,
            )

    legacy = _LegacyMtClient()
    legacy_orchestrator = _orchestrator(legacy)
    legacy_orchestrator._config = SessionConfigDto.model_validate(_session_payload())
    await legacy_orchestrator._run_mt_turn(_asr_event(3, "Hello there."))
    assert "temperature" not in legacy.extras[-1]


# --------------------------------------------------------------------------------------
# Parallel startup preload, prewarm and 6-thread CPU TTS wiring
# --------------------------------------------------------------------------------------


async def test_preload_models_runs_parallel_and_prewarms_mt_cache_after_llama() -> None:
    from app.main import _preload_models

    order: list[str] = []
    started = {"asr": False, "tts": False}
    release = threading.Event()

    class _Asr:
        def load(self) -> None:
            order.append("asr.enter")
            started["asr"] = True
            if not release.wait(timeout=3.0):
                raise RuntimeError("ASR load was not overlapped")
            order.append("asr.done")

    class _Tts:
        def load(self) -> None:
            order.append("tts.enter")
            started["tts"] = True
            if not release.wait(timeout=3.0):
                raise RuntimeError("TTS load was not overlapped")
            order.append("tts.done")

        def prewarm(self) -> None:
            order.append("tts.prewarm")

    class _Llama:
        base_url = "http://127.0.0.1:8081"

        async def start(self) -> None:
            deadline = time.perf_counter() + 3.0
            while not (started["asr"] and started["tts"]):
                if time.perf_counter() > deadline:
                    raise RuntimeError("ASR/TTS never started concurrently with llama")
                await asyncio.sleep(0.005)
            order.append("llama.start")
            release.set()

    class _Mt:
        async def prewarm_prompt_cache(self) -> bool:
            order.append("mt.prewarm")
            return True

    runtime = SimpleNamespace(
        asr_worker=_Asr(), tts_router=_Tts(), llama_server=_Llama(), mt_client=_Mt()
    )
    await asyncio.wait_for(_preload_models(runtime), timeout=5.0)

    assert {"asr.enter", "tts.enter", "llama.start"} <= set(order)
    assert order.index("llama.start") < order.index("asr.done")
    assert order.index("llama.start") < order.index("tts.done")
    assert order.index("llama.start") < order.index("mt.prewarm")
    assert order.index("tts.done") < order.index("tts.prewarm")


async def test_preload_models_degrades_gracefully_when_stages_fail() -> None:
    from app.main import _preload_models

    order: list[str] = []

    class _Asr:
        def load(self) -> None:
            order.append("asr.load")
            raise RuntimeError("missing weights")

    class _Tts:
        def load(self) -> None:
            order.append("tts.load")

        def prewarm(self) -> None:
            order.append("tts.prewarm")
            raise RuntimeError("prewarm synthesis failed")

    class _Llama:
        base_url = "http://127.0.0.1:8081"
        fails = False

        async def start(self) -> None:
            order.append("llama.start")
            if self.fails:
                raise RuntimeError("binary missing")

    class _Mt:
        def __init__(self) -> None:
            self.prewarm_calls = 0

        async def prewarm_prompt_cache(self) -> bool:
            self.prewarm_calls += 1
            raise RuntimeError("llama degraded")

    mt = _Mt()
    runtime = SimpleNamespace(
        asr_worker=_Asr(), tts_router=_Tts(), llama_server=_Llama(), mt_client=mt
    )
    await _preload_models(runtime)
    assert order == ["asr.load", "tts.load", "tts.prewarm", "llama.start"]
    assert mt.prewarm_calls == 1

    failing_llama = _Llama()
    failing_llama.fails = True
    mt_failing = _Mt()
    failing_runtime = SimpleNamespace(
        asr_worker=None, tts_router=None, llama_server=failing_llama, mt_client=mt_failing
    )
    await _preload_models(failing_runtime)
    assert mt_failing.prewarm_calls == 0


def test_build_production_runtime_wires_six_thread_tts_on_gpu_tier(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app.main as main_module
    from app.core.config import AppSettings
    from app.core.telemetry import HardwareTelemetryCollector

    monkeypatch.setattr(
        main_module,
        "query_power_status",
        lambda: SimpleNamespace(on_ac_power=False, battery_percent=55, power_saver=False),
    )
    monkeypatch.setattr(main_module, "detect_p_core_count", lambda: 6)
    monkeypatch.setattr(main_module, "detect_hardware_tier", lambda **_: "gpu_battery")
    monkeypatch.setattr(main_module, "disable_process_eco_qos", lambda: True)
    monkeypatch.setattr(
        HardwareTelemetryCollector,
        "snapshot",
        lambda self: SimpleNamespace(vram_total_mb=6144.0),
    )
    settings = AppSettings(
        repo_root=tmp_path,
        models_dir=tmp_path / "models",
        power_profile="auto",
    )
    runtime = main_module.build_production_runtime(settings)
    try:
        assert runtime.tts_router.num_threads == 6
    finally:
        runtime.telemetry.close()


def test_world_setup_script_is_ascii_ps51_and_assets_are_on_disk() -> None:
    raw = WORLD_SETUP_SCRIPT.read_bytes()
    assert all(byte < 128 for byte in raw), "setup_world_models.ps1 must stay ASCII-clean"
    source = raw.decode("ascii")
    assert '$ErrorActionPreference = "Stop"' in source
    assert "[switch]$Force" in source
    for token in (
        "sherpa-onnx-pyannote-segmentation-3-0",
        "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx",
        "vits-piper-fr_FR-siwis-medium.tar.bz2",
        "vits-piper-de_DE-thorsten-medium.tar.bz2",
        "vits-piper-es_ES-davefx-medium.tar.bz2",
        "vits-piper-it_IT-paola-medium.tar.bz2",
        "vits-piper-ru_RU-irina-medium.tar.bz2",
        "vits-mimic3-ko_KO-kss_low.tar.bz2",
        "kokoro-multi-lang-v1_0",
        "OfflineTts",
    ):
        assert token in source

    pyannote = MODELS_DIR / "diarization" / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
    embedding = (
        MODELS_DIR
        / "diarization"
        / "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"
    )
    if not pyannote.is_file() and not embedding.is_file():
        pytest.skip("world models have not been downloaded on this machine")
    assert pyannote.stat().st_size > 1_000_000
    assert embedding.stat().st_size > 10_000_000
    for name in (
        "vits-piper-fr_FR-siwis-medium",
        "vits-piper-de_DE-thorsten-medium",
        "vits-piper-es_ES-davefx-medium",
        "vits-piper-it_IT-paola-medium",
        "vits-piper-ru_RU-irina-medium",
        "vits-mimic3-ko_KO-kss_low",
    ):
        directory = MODELS_DIR / "tts" / name
        assert list(directory.glob("*.onnx")), name
        assert (directory / "tokens.txt").is_file(), name
        assert (directory / "espeak-ng-data").is_dir() or (directory / "lexicon.txt").is_file()
    assert (MODELS_DIR / "tts" / "kokoro-multi-lang-v1_0" / "model.onnx").is_file()
