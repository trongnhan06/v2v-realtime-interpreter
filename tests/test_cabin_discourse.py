"""Cabin-interpreting discourse engine tests for ``ADR-010`` (``P11-T01``).

The deterministic half pins the eight techniques of the neuro-symbolic cabin
interpreter: spoken-disfluency compression, Salami cohesive glue, structural
anticipation (EN/VI/ZH correlatives), stale-expectation expiry, zero-apology
seamless pivoting, continuation-vs-terminal prosody and tonal-safe audio
sustain. The live case proves the same three real scenarios end-to-end through
``DiscourseStateTracker`` + the real ``HY-MT1.5-1.8B`` on ``llama-server``.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_cabin_discourse.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import psutil
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.pipeline.discourse import (  # noqa: E402
    DiscourseDecision,
    DiscourseStateTracker,
    apply_discourse_bridge,
    clean_spoken_disfluencies,
)
from app.pipeline.mt_client import (  # noqa: E402
    STATIC_SYSTEM_PROMPT,
    LlamaMtClient,
    strip_prompt_leakage,
)
from app.pipeline.mt_server import LlamaServerConfig, LlamaServerManager  # noqa: E402
from app.pipeline.prosody import (  # noqa: E402
    CONTINUATION_PAUSE_FLOOR_MS,
    CONTINUATION_PAUSE_MS,
    SENTENCE_PAUSE_MS,
    apply_continuation_prosody,
    compute_boundary_pause_ms,
    prepare_tts_prosody_text,
)

from benchmarks.harness import VramPeakMonitor  # noqa: E402

LLAMA_SERVER_BIN = REPO_ROOT / "models" / "llama-bin" / "llama-server.exe"
MT_MODEL_PATH = REPO_ROOT / "models" / "mt" / "HY-MT1.5-1.8B-Q4_K_M.gguf"
_LIVE_READY = LLAMA_SERVER_BIN.is_file() and MT_MODEL_PATH.is_file()
_APOLOGIES = ("xin lỗi", "sorry", "抱歉")
_PROMPT_LEAKS = ("translate the following", "chỉ cần dịch", "bản dịch:", "translation:")
_VI_DIACRITICS = "ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụ"


# --------------------------------------------------------------------------------------
# Spoken disfluency compression (expert supplement 1)
# --------------------------------------------------------------------------------------


def test_clean_spoken_disfluencies_strips_english_fillers_and_stutters() -> None:
    cleaned = clean_spoken_disfluencies(
        "Um, uh, we we need to finalize the report.", "en"
    )
    assert cleaned == "we need to finalize the report."


def test_clean_spoken_disfluencies_preserves_real_words_and_reduplications() -> None:
    assert (
        clean_spoken_disfluencies("We had had the umbrella near the earth.", "en")
        == "We had had the umbrella near the earth."
    )
    assert (
        clean_spoken_disfluencies("Chúng ta từ từ đi nhỏ nhỏ.", "vi")
        == "Chúng ta từ từ đi nhỏ nhỏ."
    )


def test_clean_spoken_disfluencies_handles_vietnamese_and_chinese_fillers() -> None:
    assert (
        clean_spoken_disfluencies("Ờm, ừm, chúng ta bắt đầu cuộc họp.", "vi")
        == "chúng ta bắt đầu cuộc họp."
    )
    assert clean_spoken_disfluencies("嗯嗯，那个那个项目很好。", "zh") == "项目很好。"


def test_clean_spoken_disfluencies_never_erases_whole_speech() -> None:
    assert clean_spoken_disfluencies("um, uh", "en") == "um, uh"
    assert clean_spoken_disfluencies("   ", "en") == ""


# --------------------------------------------------------------------------------------
# Salami cohesive glue + structural anticipation
# --------------------------------------------------------------------------------------


def test_salami_heavy_subject_then_predicate_glues_naturally() -> None:
    tracker = DiscourseStateTracker()
    first = tracker.observe_source(
        "The committee, which has been reviewing the environmental impact reports "
        "submitted by regional agencies over the past six months,",
        "en",
        commit_reason="max_duration",
        now_s=1.0,
    )
    assert first.is_continuation_open is True
    assert first.open_expectation == "heavy_subject"

    second = tracker.observe_source(
        "decided to postpone the project.", "en", commit_reason="silence", now_s=2.0
    )
    assert second.is_continuation_from_previous is True
    assert second.bridge_kind == "salami_relative"
    assert second.preserve_context is True
    assert second.is_continuation_open is False
    assert (
        apply_discourse_bridge("quyết định hoãn dự án.", second, "vi")
        == "và trên cơ sở đó, quyết định hoãn dự án."
    )


def test_discourse_bridge_never_double_glues_or_lowercases_proper_nouns() -> None:
    decision = DiscourseDecision(
        cleaned_source="decided to postpone the project.",
        is_continuation_from_previous=True,
        is_continuation_open=False,
        open_expectation=None,
        bridge_kind="salami_relative",
        preserve_context=True,
    )
    assert (
        apply_discourse_bridge("và đã hoàn tất.", decision, "vi") == "và đã hoàn tất."
    )
    assert (
        apply_discourse_bridge("and accordingly, it closed.", decision, "en")
        == "and accordingly, it closed."
    )
    assert apply_discourse_bridge("而且项目很好。", decision, "zh") == "而且项目很好。"
    assert (
        apply_discourse_bridge("The report is ready.", decision, "en")
        == "and accordingly, the report is ready."
    )
    assert (
        apply_discourse_bridge("Acme Corp will review it.", decision, "en")
        == "and accordingly, Acme Corp will review it."
    )


@pytest.mark.parametrize(
    ("opener", "language", "partner", "expected_expectation", "expected_bridge"),
    (
        (
            "Not only did our team finish the audit early,",
            "en",
            "but we also cut cloud costs by thirty percent.",
            "but_also",
            "correlative_but_also",
        ),
        (
            "Although the plan looked good,",
            "en",
            "the costs doubled anyway.",
            "contrast_main",
            "correlative_contrast",
        ),
        (
            "If we ship today,",
            "en",
            "we will win the contract.",
            "consequence",
            "salami_relative",
        ),
        (
            "Không chỉ đội ngũ hoàn thành sớm,",
            "vi",
            "mà còn tiết kiệm chi phí.",
            "but_also",
            "correlative_but_also",
        ),
        (
            "虽然方案看起来不错，",
            "zh",
            "但是成本太高。",
            "contrast_main",
            "correlative_contrast",
        ),
        (
            "一方面成本低，",
            "zh",
            "另一方面质量好。",
            "other_hand",
            "correlative_contrast",
        ),
    ),
)
def test_structural_anticipation_tracks_correlatives(
    opener: str,
    language: str,
    partner: str,
    expected_expectation: str,
    expected_bridge: str,
) -> None:
    tracker = DiscourseStateTracker()
    first = tracker.observe_source(opener, language, commit_reason="max_duration", now_s=1.0)
    assert first.is_continuation_open is True
    assert first.open_expectation == expected_expectation

    second = tracker.observe_source(partner, language, commit_reason="silence", now_s=2.0)
    assert second.is_continuation_from_previous is True
    assert second.bridge_kind == expected_bridge


def test_open_expectation_expires_after_a_stale_speaker_pause() -> None:
    tracker = DiscourseStateTracker()
    tracker.observe_source(
        "Although the plan looked good,", "en", commit_reason="max_duration", now_s=1.0
    )
    stale = tracker.observe_source(
        "The weather is nice today.", "en", commit_reason="silence", now_s=6.0
    )
    assert stale.is_continuation_from_previous is False
    assert stale.bridge_kind == "none"
    assert tracker.open_expectation is None


def test_discourse_state_reset_forgets_the_open_expectation() -> None:
    tracker = DiscourseStateTracker()
    tracker.observe_source(
        "Although the plan looked good,", "en", commit_reason="max_duration", now_s=1.0
    )
    tracker.reset()
    decision = tracker.observe_source(
        "Costs doubled in May.", "en", commit_reason="silence", now_s=2.0
    )
    assert decision.is_continuation_from_previous is False
    assert decision.bridge_kind == "none"


# --------------------------------------------------------------------------------------
# Seamless pivoting without apologies
# --------------------------------------------------------------------------------------


def test_seamless_pivot_negation_is_zero_apology_and_natural() -> None:
    tracker = DiscourseStateTracker()
    tracker.observe_source(
        "This policy will cut costs immediately.", "en", commit_reason="silence", now_s=1.0
    )
    decision = tracker.observe_source(
        "is a complete myth.", "en", commit_reason="silence", now_s=2.0
    )
    assert decision.bridge_kind == "pivot_negation"

    vi_text = apply_discourse_bridge("đây chỉ là lầm tưởng.", decision, "vi")
    en_text = apply_discourse_bridge("that is simply false.", decision, "en")
    zh_text = apply_discourse_bridge("这只是误解。", decision, "zh")
    assert vi_text == "tuy nhiên, thực tế thì đây chỉ là lầm tưởng."
    assert en_text == "however, in reality, that is simply false."
    assert zh_text == "不过实际上，这只是误解。"
    for text in (vi_text, en_text, zh_text):
        assert not any(apology in text.casefold() for apology in _APOLOGIES)


def test_completed_sentences_are_never_marked_open() -> None:
    tracker = DiscourseStateTracker()
    assert tracker.observe_source("The report is ready.", "en").is_continuation_open is False
    assert tracker.observe_source("Bạn đã sẵn sàng?", "vi").is_continuation_open is False
    assert tracker.observe_source("报告已经完成。", "zh").is_continuation_open is False


# --------------------------------------------------------------------------------------
# Prosodic suspension ("treo giọng")
# --------------------------------------------------------------------------------------


def test_prepare_tts_prosody_text_conditions_piper_with_a_comma() -> None:
    assert (
        prepare_tts_prosody_text("Báo cáo đã xong.", "vi", is_continuation_open=True)
        == "Báo cáo đã xong,"
    )
    assert (
        prepare_tts_prosody_text("报告已经完成。", "zh", is_continuation_open=True)
        == "报告已经完成，"
    )
    assert (
        prepare_tts_prosody_text("Báo cáo đã xong.", "vi", is_continuation_open=False)
        == "Báo cáo đã xong."
    )
    assert (
        prepare_tts_prosody_text("Bạn đã xong?", "vi", is_continuation_open=True)
        == "Bạn đã xong?"
    )


def test_compute_boundary_pause_uses_continuation_breath_only_when_open() -> None:
    assert (
        compute_boundary_pause_ms(
            "Báo cáo đã xong.", is_utterance_final=True, is_continuation_open=True
        )
        == CONTINUATION_PAUSE_MS
    )
    assert (
        compute_boundary_pause_ms(
            "Báo cáo đã xong.", is_utterance_final=True, is_continuation_open=False
        )
        == SENTENCE_PAUSE_MS
    )
    fast_open = compute_boundary_pause_ms(
        "Báo cáo đã xong.", is_utterance_final=True, speed=1.35, is_continuation_open=True
    )
    assert CONTINUATION_PAUSE_FLOOR_MS <= fast_open < CONTINUATION_PAUSE_MS
    assert (
        compute_boundary_pause_ms(
            "Bạn đã xong?", is_utterance_final=True, is_continuation_open=True
        )
        == 320.0
    )


def _decaying_tone(frequency_hz: float, sample_rate_hz: int = 16_000) -> np.ndarray:
    """A steady tone with a decayed final 120 ms tail (realistic VITS edge)."""
    time_axis = np.arange(int(sample_rate_hz * 0.5)) / sample_rate_hz
    signal = 0.5 * np.sin(2.0 * np.pi * frequency_hz * time_axis)
    signal[-int(sample_rate_hz * 0.12) :] *= 0.25
    return signal.astype(np.float32)


def _zero_crossing_rate(samples: np.ndarray) -> float:
    return float(np.count_nonzero(np.diff(np.signbit(samples)))) / max(samples.size, 1)


def test_apply_continuation_prosody_never_pitch_shifts_tonal_languages() -> None:
    source = _decaying_tone(220.0)
    tail = int(16_000 * 0.12)
    for language in ("vi", "zh"):
        result = apply_continuation_prosody(
            source, 16_000, language, is_continuation_open=True
        )
        assert result.size == source.size
        assert np.all(np.isfinite(result))
        assert float(np.max(np.abs(result))) <= 0.98
        assert _zero_crossing_rate(result) == pytest.approx(_zero_crossing_rate(source))
        body_rms = float(np.sqrt(np.mean(source[:-tail].astype(np.float64) ** 2)))
        tail_before = float(np.sqrt(np.mean(source[-tail:].astype(np.float64) ** 2)))
        tail_after = float(np.sqrt(np.mean(result[-tail:].astype(np.float64) ** 2)))
        assert tail_before < 0.75 * body_rms
        assert tail_after > tail_before


def test_apply_continuation_prosody_raises_english_tail_pitch_only() -> None:
    source = _decaying_tone(220.0)
    result = apply_continuation_prosody(source, 16_000, "en", is_continuation_open=True)
    assert result.size < source.size
    assert np.all(np.isfinite(result))
    assert float(np.max(np.abs(result))) <= 0.98
    tail = int(16_000 * 0.04)
    before = _zero_crossing_rate(source[-tail:])
    after = _zero_crossing_rate(result[-tail:])
    assert after > before * 1.01


def test_apply_continuation_prosody_is_a_noop_for_closed_or_empty_audio() -> None:
    source = _decaying_tone(220.0)
    assert np.array_equal(
        apply_continuation_prosody(source, 16_000, "vi", is_continuation_open=False),
        source,
    )
    empty = np.zeros(0, dtype=np.float32)
    assert apply_continuation_prosody(empty, 16_000, "en", is_continuation_open=True).size == 0


def test_static_system_prompt_keeps_the_linear_spoken_order_directive() -> None:
    assert "linear order" in STATIC_SYSTEM_PROMPT
    assert "natural active clauses" in STATIC_SYSTEM_PROMPT


# --------------------------------------------------------------------------------------
# Live RTX 3050 proof: three real simultaneous-interpreting scenarios (EN -> VI)
# --------------------------------------------------------------------------------------

_SCENARIOS = (
    (
        (
            "The committee, which has been reviewing the environmental impact reports "
            "submitted by regional agencies over the past six months,",
            "max_duration",
        ),
        ("decided to postpone the project.", "silence"),
    ),
    (
        ("Not only did our team finish the audit early,", "max_duration"),
        ("but we also cut cloud costs by thirty percent.", "silence"),
    ),
    (
        ("Many people believe this policy will reduce costs immediately,", "max_duration"),
        ("however, in reality, that assumption is a complete myth.", "silence"),
    ),
)


def _llama_server_pids() -> list[int]:
    pids: list[int] = []
    for proc in psutil.process_iter(["pid", "name"]):
        if str(proc.info.get("name") or "").lower() == "llama-server.exe":
            pids.append(int(proc.info["pid"]))
    return pids


@pytest.mark.skipif(not _LIVE_READY, reason="llama-server binary or MT GGUF not found")
async def test_live_rtx3050_three_cabin_scenarios(tmp_path: Path) -> None:
    manager = LlamaServerManager(
        LlamaServerConfig(
            executable_path=LLAMA_SERVER_BIN,
            model_path=MT_MODEL_PATH,
            log_path=tmp_path / "live-cabin-discourse.log",
            health_timeout_s=120.0,
            cache_type_k="q8_0",
            cache_type_v="q8_0",
        )
    )
    monitor = VramPeakMonitor(vram_budget_mb=1800.0, interval_s=0.05)
    translated: list[str] = []
    cache_hits = 0
    try:
        with monitor:
            await manager.start()
            async with LlamaMtClient(server_manager=manager) as client:
                for scenario in _SCENARIOS:
                    tracker = DiscourseStateTracker()
                    for text, commit_reason in scenario:
                        decision = tracker.observe_source(
                            text, "en", commit_reason=commit_reason
                        )
                        result = await client.translate(decision.cleaned_source, "vi")
                        cache_hits += 1 if result.cache_n > 0 else 0
                        chunk = strip_prompt_leakage(result.text).strip()
                        if decision.bridge_kind != "none":
                            chunk = apply_discourse_bridge(chunk, decision, "vi").strip()
                        translated.append(chunk)
        summary = monitor.summary()
    finally:
        await manager.close()

    assert len(translated) == 6
    assert all(chunk for chunk in translated)
    assert cache_hits >= 3
    assert any(char in _VI_DIACRITICS for chunk in translated for char in chunk)
    for chunk in translated:
        lowered = chunk.casefold()
        assert not any(leak in lowered for leak in _PROMPT_LEAKS), chunk
        assert not any(apology in lowered for apology in _APOLOGIES), chunk
    assert summary.delta_vram_mb <= 1800.0
    assert _llama_server_pids() == []
