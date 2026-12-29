"""Unit and SSE-pipeline integration tests for the context layer (P3-T04).

Everything here is CPU-only and deterministic: the sliding context window, the
relevance-ranked glossary formatter and the dual-mode clause chunker are tested
against the frozen ``ADR-004`` thresholds, and one integration test wires the
whole seam -- ``SlidingContextManager`` + ``MtGlossaryFormatter`` ->
``build_mt_messages`` -> ``LlamaMtClient.stream_translate`` (``MockTransport``)
-> ``StreamingClauseChunker`` -- to prove that clause 0 leaves before the SSE
stream ends and that ``messages[0]`` stays the static KV anchor.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_pipeline_context.py -v
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.core.schemas import GlossaryEntryDto, LanguageCode, SpeedMode  # noqa: E402
from app.pipeline.context import (  # noqa: E402
    MtGlossaryFormatter,
    SlidingContextManager,
    StreamingClauseChunker,
)
from app.pipeline.mt_client import (  # noqa: E402
    STATIC_SYSTEM_PROMPT,
    LlamaMtClient,
)

VI = LanguageCode.VI
EN = LanguageCode.EN
ZH = LanguageCode.ZH
AUTO = LanguageCode.AUTO


def _entry(
    source_term: str,
    target_term: str,
    source_lang: LanguageCode = EN,
    target_lang: LanguageCode = VI,
    notes: str | None = None,
) -> GlossaryEntryDto:
    return GlossaryEntryDto(
        source_term=source_term,
        target_term=target_term,
        source_lang=source_lang,
        target_lang=target_lang,
        notes=notes,
    )


def _sse_body(chunks: list[dict[str, Any]]) -> bytes:
    lines = [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode("utf-8")


# --------------------------------------------------------------------------------------
# SlidingContextManager
# --------------------------------------------------------------------------------------


def test_context_keeps_three_most_recent_turns() -> None:
    context = SlidingContextManager()
    for index in range(4):
        context.add_turn(
            f"source {index}",
            f"translated {index}",
            source_lang="en",
            target_lang="vi",
        )
    assert len(context) == 3
    assert [turn.source_text for turn in context.turns()] == [
        "source 1",
        "source 2",
        "source 3",
    ]
    block = context.format_context_block()
    assert block is not None
    lines = block.splitlines()
    assert len(lines) == 3
    assert lines[0] == "[en] source 1 => [vi] translated 1"
    assert lines[2] == "[en] source 3 => [vi] translated 3"


def test_recent_turns_filters_target_language_and_limits() -> None:
    context = SlidingContextManager()
    context.add_turn("en one", "vi one", source_lang="en", target_lang="vi")
    context.add_turn("en two", "zh one", source_lang="en", target_lang="zh")
    context.add_turn("en three", "vi two", source_lang="en", target_lang="vi")
    assert [turn.source_text for turn in context.recent_turns()] == [
        "en two",
        "en three",
    ]
    assert [turn.source_text for turn in context.recent_turns(limit=3)] == [
        "en one",
        "en two",
        "en three",
    ]
    assert [turn.source_text for turn in context.recent_turns(limit=2)] == [
        "en two",
        "en three",
    ]
    vi_turns = context.recent_turns(target_lang="vi")
    assert [turn.source_text for turn in vi_turns] == ["en one", "en three"]
    assert vi_turns[0].translated_text == "vi one"
    assert context.recent_turns(target_lang=LanguageCode.VI, limit=1)[0].source_text == (
        "en three"
    )
    assert context.recent_turns(target_lang="en") == ()
    with pytest.raises(ValueError, match="limit"):
        context.recent_turns(limit=0)
    with pytest.raises(ValueError, match="Unsupported language"):
        context.recent_turns(target_lang="auto")


def test_context_skips_empty_and_normalizes_whitespace() -> None:
    context = SlidingContextManager()
    context.add_turn("  hello   world \n", "  xin   chào  ", source_lang="en", target_lang="vi")
    context.add_turn("   ", "ignored", source_lang="en", target_lang="vi")
    context.add_turn("ignored", "  ", source_lang="en", target_lang="vi")
    assert len(context) == 1
    turn = context.turns()[0]
    assert (turn.source_text, turn.translated_text) == ("hello world", "xin chào")


def test_context_respects_char_budget() -> None:
    context = SlidingContextManager(max_sentences=5, max_total_chars=120)
    for index in range(5):
        context.add_turn(
            f"Turn {index} " + "a" * 30,
            f"Lượt {index} " + "b" * 30,
            source_lang="en",
            target_lang="vi",
        )
    block = context.format_context_block()
    assert block is not None
    assert len(block) <= 120
    assert "Turn 4" in block
    assert "Turn 0" not in block


def test_context_truncates_single_oversized_turn() -> None:
    context = SlidingContextManager(max_sentences=3, max_total_chars=100)
    context.add_turn("a" * 200, "b" * 200, source_lang="en", target_lang="vi")
    block = context.format_context_block()
    assert block is not None
    assert len(block) == 100
    assert block.endswith("...")


def test_context_clear_and_validation() -> None:
    with pytest.raises(ValueError):
        SlidingContextManager(max_sentences=0)
    with pytest.raises(ValueError):
        SlidingContextManager(max_total_chars=32)
    context = SlidingContextManager()
    assert context.format_context_block() is None
    context.add_turn("hello", "xin chào", source_lang="en", target_lang="vi")
    assert len(context) == 1
    context.clear()
    assert len(context) == 0
    assert context.format_context_block() is None
    with pytest.raises(ValueError, match="Unsupported language"):
        context.add_turn("hello", "xin chào", source_lang="xx", target_lang="vi")


def test_context_and_glossary_are_thread_safe() -> None:
    context = SlidingContextManager()
    formatter = MtGlossaryFormatter()
    errors: list[BaseException] = []

    def worker(worker_index: int) -> None:
        try:
            for step in range(50):
                context.add_turn(
                    f"source {worker_index}-{step}",
                    f"translated {worker_index}-{step}",
                    source_lang="en",
                    target_lang="vi",
                )
                formatter.set_entries([_entry(f"k{worker_index}-{step}", "v")])
                formatter.get_entries()
                context.format_context_block()
        except BaseException as exc:  # pragma: no cover - failure reporting only
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(context) == 3
    assert len(formatter.get_entries()) == 1


# --------------------------------------------------------------------------------------
# MtGlossaryFormatter
# --------------------------------------------------------------------------------------


def test_glossary_filters_language_pair_and_dedupes() -> None:
    formatter = MtGlossaryFormatter(
        [
            _entry("SLA", "SLA"),
            _entry("sla", "SLA"),
            _entry("API gateway", "cổng API"),
            _entry("SLA", "SLA", EN, ZH),
            _entry("Kubernetes", "Kubernetes", AUTO, VI),
        ]
    )
    block = formatter.format_glossary_block(source_lang="en", target_lang="vi")
    assert block is not None
    lines = block.splitlines()
    assert lines == [
        "SLA -> SLA",
        "API gateway -> cổng API",
        "Kubernetes -> Kubernetes",
    ]
    auto_block = formatter.format_glossary_block(source_lang="auto", target_lang="vi")
    assert auto_block == block
    zh_block = formatter.format_glossary_block(source_lang="auto", target_lang="zh")
    assert zh_block == "SLA -> SLA"


def test_glossary_relevance_prioritizes_mentioned_terms() -> None:
    entries = [_entry(f"kw{index:02d}z", f"thuật ngữ {index}") for index in range(30)]
    formatter = MtGlossaryFormatter(entries)
    block = formatter.format_glossary_block(
        source_lang="en",
        target_lang="vi",
        source_text="We should revisit kw27z and kw15z before the launch.",
    )
    assert block is not None
    lines = block.splitlines()
    assert len(lines) == 12
    assert lines[0].startswith("kw15z ->")
    assert lines[1].startswith("kw27z ->")


def test_glossary_respects_entry_and_char_budgets() -> None:
    entries = [
        _entry("term one", "thuật ngữ một"),
        _entry("term two", "thuật ngữ hai"),
        _entry("term three", "thuật ngữ ba"),
    ]
    formatter = MtGlossaryFormatter(entries)
    two = formatter.format_glossary_block(source_lang="en", target_lang="vi", max_entries=2)
    assert two is not None
    assert len(two.splitlines()) == 2
    narrow = formatter.format_glossary_block(source_lang="en", target_lang="vi", max_chars=40)
    assert narrow is not None
    assert len(narrow) <= 40


def test_glossary_notes_auto_source_and_empty_result() -> None:
    formatter = MtGlossaryFormatter(
        [
            _entry("SLA", "SLA", AUTO, VI, notes="official term"),
            _entry("Kubernetes", "Kubernetes", EN, VI, notes="x" * 60),
        ]
    )
    block = formatter.format_glossary_block(source_lang="en", target_lang="vi")
    assert block is not None
    assert "SLA -> SLA (official term)" in block
    assert "Kubernetes -> Kubernetes" in block
    assert "(xxxx" not in block
    assert formatter.format_glossary_block(source_lang="en", target_lang="zh") is None


def test_glossary_rejects_auto_target() -> None:
    formatter = MtGlossaryFormatter([_entry("SLA", "SLA")])
    with pytest.raises(ValueError, match="Unsupported language"):
        formatter.format_glossary_block(source_lang="en", target_lang="auto")


# --------------------------------------------------------------------------------------
# StreamingClauseChunker
# --------------------------------------------------------------------------------------


def test_chunker_ultra_fast_punctuation_and_soft_limit_en() -> None:
    chunker = StreamingClauseChunker("en")
    punctuation_chunks = chunker.feed("one two three, four five six seven eight")
    assert len(punctuation_chunks) == 1
    chunk = punctuation_chunks[0]
    assert chunk.text == "one two three,"
    assert chunk.reason == "punctuation"
    assert chunk.is_first is True
    assert chunk.is_final is False

    chunker.reset()
    soft_chunks = chunker.feed("alpha beta gamma delta epsilon zeta eta theta")
    assert len(soft_chunks) == 1
    assert soft_chunks[0].text == "alpha beta gamma delta"
    assert soft_chunks[0].reason == "soft_limit"


def test_chunker_balanced_thresholds_en() -> None:
    chunker = StreamingClauseChunker("en", speed_mode=SpeedMode.BALANCED)
    assert chunker.feed("one two three four,") == []
    assert chunker.feed(" five six seven") == []
    assert chunker.feed(" eight nine ten") == []
    chunks = chunker.feed(" eleven")
    assert len(chunks) == 1
    assert chunks[0].text == "one two three four, five six seven eight nine ten"
    assert chunks[0].reason == "soft_limit"

    punctuation_chunker = StreamingClauseChunker("en", speed_mode=SpeedMode.BALANCED)
    punct_chunks = punctuation_chunker.feed("one two three four five six,")
    assert len(punct_chunks) == 1
    assert punct_chunks[0].reason == "punctuation"


def test_chunker_doubles_soft_limit_after_first_clause() -> None:
    chunker = StreamingClauseChunker("en")
    first = chunker.feed("alpha beta gamma delta, ")
    assert len(first) == 1
    assert first[0].text == "alpha beta gamma delta,"
    # ULTRA_FAST soft limit is 4 words -> doubled to 8 words after Clause 0.
    seven = " ".join(f"word{index}" for index in range(7)) + " "
    assert chunker.feed(seven) == []
    second = chunker.feed("word7 ")
    assert len(second) == 1
    assert second[0].reason == "soft_limit"
    assert second[0].text == seven + "word7"
    assert second[0].is_first is False


def test_chunker_never_splits_latin_words() -> None:
    sentence = (
        "The extraordinarily complicated internationalization configuration "
        "requires careful consideration and complete validation"
    )
    chunker = StreamingClauseChunker("en")
    chunks = []
    for char in sentence:
        chunks.extend(chunker.feed(char))
    tail = chunker.flush()
    if tail is not None:
        chunks.append(tail)
    assert len(chunks) > 1
    joined = " ".join(chunk.text for chunk in chunks)
    assert " ".join(joined.split()) == sentence
    assert all(chunk.text for chunk in chunks)
    assert chunks[0].reason == "soft_limit"


def test_chunker_chinese_cjk_thresholds() -> None:
    chunker = StreamingClauseChunker("zh")
    soft = chunker.feed("我们今天讨论新的服务架构")
    assert len(soft) == 1
    assert soft[0].text == "我们今天讨论新"
    assert soft[0].reason == "soft_limit"

    punct_chunker = StreamingClauseChunker("zh")
    punct = punct_chunker.feed("我们开始讨论，然后继续")
    assert len(punct) == 1
    assert punct[0].text == "我们开始讨论，"
    assert punct[0].reason == "punctuation"

    balanced = StreamingClauseChunker("zh", speed_mode=SpeedMode.BALANCED)
    assert balanced.feed("我们开始讨论新的服务") == []
    balanced_chunks = balanced.feed("架构。")
    assert len(balanced_chunks) == 1
    assert balanced_chunks[0].reason == "punctuation"
    assert balanced_chunks[0].text == "我们开始讨论新的服务架构。"


def test_chunker_flush_preserves_content_and_resets() -> None:
    chunker = StreamingClauseChunker("en")
    chunks = chunker.feed(
        "This is a complete sentence without punctuation that keeps going and going"
    )
    tail = chunker.flush()
    assert tail is not None
    assert tail.is_final is True
    assert tail.reason == "flush"
    assert tail.is_first is False
    chunks.append(tail)
    joined = " ".join(chunk.text for chunk in chunks)
    assert " ".join(joined.split()) == (
        "This is a complete sentence without punctuation that keeps going and going"
    )
    assert chunker.flush() is None

    chunker.feed("one two three, four")
    chunker.reset()
    restarted = chunker.feed("one two three, four")
    assert len(restarted) == 1
    assert restarted[0].is_first is True
    assert restarted[0].index == 0


def test_chunker_hot_speed_switch_and_validation() -> None:
    chunker = StreamingClauseChunker("en")
    assert chunker.speed_mode is SpeedMode.ULTRA_FAST
    chunker.set_speed_mode(SpeedMode.BALANCED)
    assert chunker.speed_mode is SpeedMode.BALANCED
    chunker.set_speed_mode(SpeedMode.STABLE_2_3S)
    assert chunker.speed_mode is SpeedMode.STABLE_2_3S
    chunker.set_speed_mode("ultraFast")
    assert chunker.speed_mode is SpeedMode.ULTRA_FAST
    with pytest.raises(ValueError, match="Unsupported language"):
        StreamingClauseChunker("auto")
    with pytest.raises(ValueError, match="Unsupported speed mode"):
        StreamingClauseChunker("en", speed_mode="turbo")  # type: ignore[arg-type]


def test_chunker_stable_2_3s_holds_longer_clauses_than_legacy_modes() -> None:
    stable_en = StreamingClauseChunker("en", speed_mode=SpeedMode.STABLE_2_3S)
    assert stable_en.feed("One two three four five,") == []
    released = stable_en.feed(" six seven eight.")
    assert len(released) == 1
    assert released[0].reason == "punctuation"

    stable_zh = StreamingClauseChunker("zh", speed_mode=SpeedMode.STABLE_2_3S)
    assert stable_zh.feed("我们今天讨论新的服务架构，") == []
    zh_released = stable_zh.feed("请大家注意。")
    assert len(zh_released) == 1
    assert zh_released[0].reason == "punctuation"


# --------------------------------------------------------------------------------------
# Context + glossary -> prompt -> SSE -> chunker integration
# --------------------------------------------------------------------------------------


async def test_context_glossary_sse_pipeline_releases_first_clause_before_stream_end() -> None:
    context = SlidingContextManager()
    context.add_turn(
        "We confirmed the SLA yesterday.",
        "Chúng tôi đã xác nhận SLA hôm qua.",
        source_lang="en",
        target_lang="vi",
    )
    formatter = MtGlossaryFormatter([_entry("SLA", "SLA")])
    source_text = "Please confirm the SLA before the launch."
    recent = context.recent_turns(target_lang="vi", limit=2)
    context_turns = tuple((turn.source_text, turn.translated_text) for turn in recent)
    glossary_block = formatter.format_glossary_block(
        source_lang="en", target_lang="vi", source_text=source_text
    )
    assert context_turns == (
        ("We confirmed the SLA yesterday.", "Chúng tôi đã xác nhận SLA hôm qua."),
    )
    assert glossary_block == "SLA -> SLA"

    stream_chunks = [
        {"choices": [{"delta": {"content": "Vui lòng xác nhận "}}]},
        {"choices": [{"delta": {"content": "SLA trước khi ra mắt, "}}]},
        {"choices": [{"delta": {"content": "cảm ơn."}}]},
        {"choices": [{"delta": {}}], "timings": {"cache_n": 11}},
    ]
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=_sse_body(stream_chunks))

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    chunker = StreamingClauseChunker("vi")
    emitted = []
    saw_final = False
    first_clause_before_stream_end = False
    try:
        client = LlamaMtClient(http_client=http)
        async for event in client.stream_translate(
            source_text,
            "vi",
            context_turns=context_turns,
            glossary_block=glossary_block,
        ):
            if event.is_final:
                saw_final = True
                tail = chunker.flush()
                if tail is not None:
                    emitted.append(tail)
                continue
            new_chunks = chunker.feed(event.delta)
            if new_chunks and not emitted:
                first_clause_before_stream_end = not saw_final
            emitted.extend(new_chunks)
    finally:
        await http.aclose()

    assert first_clause_before_stream_end is True
    assert emitted[0].is_first is True
    joined = " ".join(chunk.text for chunk in emitted)
    assert " ".join(joined.split()) == "Vui lòng xác nhận SLA trước khi ra mắt, cảm ơn."
    assert chunker.flush() is None

    body = json.loads(captured[0].content)
    assert body["messages"][0] == {"role": "system", "content": STATIC_SYSTEM_PROMPT}
    assert [message["role"] for message in body["messages"]] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    history_source = body["messages"][1]["content"]
    assert history_source.endswith("We confirmed the SLA yesterday.")
    assert body["messages"][2]["content"] == "Chúng tôi đã xác nhận SLA hôm qua."
    current = body["messages"][3]["content"]
    assert glossary_block in current
    assert source_text in current
    assert "SLA -> SLA" not in history_source

