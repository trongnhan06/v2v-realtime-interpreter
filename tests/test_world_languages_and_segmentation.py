"""ADR-012 P13-T02 proofs: world-language segmentation, shield & 10-language engine.

Covers the VAD energy-valley smart cut + ``96 ms`` seam carry-over, the prosody
seam stitcher / leading-seam deduplicator / abbreviation-safe multi-sentence
splitter, the 10-language HallucinationShield and LocalAgreementTracker, the
10-language MT/context/discourse/chunker pipeline, and live CPU TTS + live
RTX 3050 MT smoke across the seven new world languages.
"""

from __future__ import annotations

import asyncio
import sys
import time
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _path in (REPO_ROOT, REPO_ROOT / "backend"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.core.schemas import LanguageCode, SpeedMode  # noqa: E402
from app.orchestrator.pipeline_orchestrator import (  # noqa: E402
    PipelineOrchestrator,
    _is_short_fragment,
    estimate_speaking_rate_factor,
)
from app.pipeline.asr import (  # noqa: E402
    AsrTranscriptEvent,
    HallucinationShield,
    LocalAgreementTracker,
)
from app.pipeline.context import (  # noqa: E402
    MtGlossaryFormatter,
    SlidingContextManager,
    StreamingClauseChunker,
)
from app.pipeline.discourse import (  # noqa: E402
    DiscourseDecision,
    DiscourseStateTracker,
    apply_discourse_bridge,
    clean_spoken_disfluencies,
    condense_spoken_translation,
    strip_context_replay,
)
from app.pipeline.mt_client import (  # noqa: E402
    LlamaMtClient,
    build_mt_messages,
    strip_prompt_leakage,
)
from app.pipeline.mt_server import (  # noqa: E402
    LlamaServerConfig,
    LlamaServerManager,
)
from app.pipeline.prosody import (  # noqa: E402
    SemanticFragmentCoalescer,
    analyze_fragment,
    deduplicate_leading_seam,
    ensure_question_punctuation,
    prepare_tts_prosody_text,
    split_complete_sentences,
    stitch_boundary_seam,
)
from app.pipeline.tts import (  # noqa: E402
    CORE_TTS_LANGS,
    SUPPORTED_TTS_LANGS,
    CpuTtsRouter,
    catalog_voices,
)
from app.pipeline.vad import (  # noqa: E402
    VAD_FRAME_SAMPLES,
    VAD_PROFILES,
    DualModeVadEndpointing,
    VadModeProfile,
    VadSpeechSegment,
)

MODELS_DIR = REPO_ROOT / "models"
LLAMA_SERVER_BIN = MODELS_DIR / "llama-bin" / "llama-server.exe"
MT_MODEL_PATH = MODELS_DIR / "mt" / "HY-MT1.5-1.8B-Q4_K_M.gguf"
ZERO_VRAM_DELTA_MB = 25.0
_LIVE_MT_READY = LLAMA_SERVER_BIN.is_file() and MT_MODEL_PATH.is_file()
_WORLD_TTS_MODELS = (
    "vits-mimic3-ko_KO-kss_low",
    "vits-piper-fr_FR-siwis-medium",
    "vits-piper-de_DE-thorsten-medium",
    "vits-piper-es_ES-davefx-medium",
    "vits-piper-it_IT-paola-medium",
    "vits-piper-ru_RU-irina-medium",
    "kokoro-multi-lang-v1_0",
)
_LIVE_TTS_READY = all((MODELS_DIR / "tts" / name).is_dir() for name in _WORLD_TTS_MODELS)


# --------------------------------------------------------------------------------------
# Pillar 2A: VAD energy-valley smart cut + 96 ms seam overlap
# --------------------------------------------------------------------------------------


class _ScriptedScorer:
    def __init__(self, probabilities: list[float]) -> None:
        self._probabilities = list(probabilities)
        self._index = 0

    def score_frame(self, samples: np.ndarray) -> float:
        probability = self._probabilities[min(self._index, len(self._probabilities) - 1)]
        self._index += 1
        return probability

    def reset(self) -> None:
        self._index = 0


def _valley_profile() -> VadModeProfile:
    return VadModeProfile(
        mode=SpeedMode.ULTRA_FAST,
        min_speech_frames=4,
        min_silence_frames=20,
        max_speech_frames=20,
        partial_interval_frames=100,
        valley_search_frames=6,
        max_duration_overlap_frames=3,
    )


def test_vad_profile_validates_valley_and_overlap_fields() -> None:
    with pytest.raises(ValueError, match="valley_search_frames"):
        replace(VAD_PROFILES[SpeedMode.ULTRA_FAST], valley_search_frames=-1)
    with pytest.raises(ValueError, match="max_duration_overlap_frames"):
        replace(VAD_PROFILES[SpeedMode.ULTRA_FAST], max_duration_overlap_frames=-1)
    with pytest.raises(ValueError, match="valley_search_frames"):
        replace(VAD_PROFILES[SpeedMode.ULTRA_FAST], valley_search_frames=True)  # type: ignore[arg-type]
    profile = VAD_PROFILES[SpeedMode.ULTRA_FAST]
    assert (profile.valley_search_frames, profile.max_duration_overlap_frames) == (6, 3)


def test_vad_energy_valley_cuts_at_inter_word_dip_and_carries_overlap() -> None:
    loud = np.full(VAD_FRAME_SAMPLES, 0.5, dtype=np.float32)
    quiet = np.full(VAD_FRAME_SAMPLES, 0.02, dtype=np.float32)
    frames: list[np.ndarray] = []
    for index in range(40):
        # Loud bursts interrupted by a deep 3-frame inter-word valley at 16..18.
        frames.append(quiet if index in (16, 17, 18) else loud)
    probabilities = [0.95] * len(frames)
    profile = _valley_profile()
    engine = DualModeVadEndpointing(
        mode=SpeedMode.ULTRA_FAST,
        scorer=_ScriptedScorer(probabilities),
        profiles={SpeedMode.ULTRA_FAST: profile},
    )
    committed: list[tuple[int, VadSpeechSegment]] = []
    for index, frame in enumerate(frames[:26]):
        decision = engine.process_frame(frame)
        if decision.final_segment is not None:
            committed.append((index, decision.final_segment))
    assert len(committed) == 1
    commit_index, segment = committed[0]
    # The cut happens inside the inter-word valley (not mid-burst at frame 19).
    assert commit_index == 25  # grace window exhausted at max 20 + valley 6 - 1
    assert segment.commit_reason == "max_duration"
    assert segment.speech_frames == 17  # best_cut lands on the quiet valley frame
    tail = segment.audio[-VAD_FRAME_SAMPLES:]
    assert float(np.max(np.abs(tail))) <= 0.05

    # The seam (frames from overlap_start onward) is carried as pre-speech.
    for frame in frames[26:30]:
        engine.process_frame(frame)
    flushed = engine.flush()
    assert flushed is not None
    assert flushed.commit_reason == "flush"
    # Carry-over + pre-speech frames prepend the new utterance; the first
    # carried frame is the quiet valley frame (index 18), proving the overlap.
    assert flushed.audio.size == (flushed.speech_frames + profile.pre_speech_frames) * (
        VAD_FRAME_SAMPLES
    )
    assert float(np.max(np.abs(flushed.audio[:VAD_FRAME_SAMPLES]))) <= 0.05


def test_vad_legacy_profile_with_zero_valley_and_overlap_matches_hard_cut() -> None:
    legacy = replace(
        VAD_PROFILES[SpeedMode.ULTRA_FAST],
        valley_search_frames=0,
        max_duration_overlap_frames=0,
    )
    engine = DualModeVadEndpointing(
        mode=SpeedMode.ULTRA_FAST,
        scorer=_ScriptedScorer([0.9] * 70),
        profiles={SpeedMode.ULTRA_FAST: legacy},
    )
    finals = []
    for _ in range(70):
        decision = engine.process_frame(np.full(VAD_FRAME_SAMPLES, 0.5, dtype=np.float32))
        if decision.final_segment is not None:
            finals.append(decision.final_segment)
    assert len(finals) == 1
    assert finals[0].commit_reason == "max_duration"
    assert finals[0].speech_frames == legacy.max_speech_frames
    assert engine._pre_speech == deque(maxlen=legacy.pre_speech_frames)


# --------------------------------------------------------------------------------------
# Pillar 2B: seam stitcher, leading-seam dedup & multi-sentence splitter
# --------------------------------------------------------------------------------------


def test_stitch_boundary_seam_repairs_truncated_word_endings() -> None:
    assert (
        stitch_boundary_seam("with latency under 1 second for most r..", "requests.", "en")
        == "with latency under 1 second for most requests."
    )
    assert stitch_boundary_seam("for most r...", "requests.", "en") == "for most requests."
    assert stitch_boundary_seam("the dep-", "deployment failed.", "en") == (
        "the deployment failed."
    )
    # No false repair when the next word does not continue the partial token.
    assert stitch_boundary_seam("for most r..", "systems.", "en") == "for most r.. systems."


def test_stitch_boundary_seam_deduplicates_word_and_cjk_overlaps() -> None:
    assert stitch_boundary_seam(
        "Last night's production deployment failed because",
        "Because the Kubernetes cluster ran out of memory.",
        "en",
    ) == (
        "Last night's production deployment failed because the Kubernetes cluster "
        "ran out of memory."
    )
    assert (
        stitch_boundary_seam("we should ship it", "ship it today", "en")
        == "we should ship it today"
    )
    assert stitch_boundary_seam("我们今天讨论", "讨论新的服务架构", "zh") == (
        "我们今天讨论新的服务架构"
    )
    assert stitch_boundary_seam("会議を", "を始めましょう", "ja") == "会議を始めましょう"


def test_semantic_coalescer_stitches_seam_across_held_fragments() -> None:
    coalescer = SemanticFragmentCoalescer()

    def event(segment_id: int, text: str) -> AsrTranscriptEvent:
        return AsrTranscriptEvent(
            segment_id=segment_id,
            text=text,
            stable_text=text,
            unstable_text="",
            language="en",
            language_probability=0.98,
            is_final=True,
            commit_timestamp_s=time.perf_counter(),
            asr_latency_ms=100.0,
            mean_logprob=-0.2,
            max_no_speech_prob=0.01,
            commit_reason="max_duration",
        )

    assert coalescer.push(event(1, "last night's deployment failed because"), "en") == []
    released = coalescer.push(
        event(2, "Because the cluster ran out of memory."), "en"
    )
    assert len(released) == 1
    assert released[0].text == (
        "last night's deployment failed because the cluster ran out of memory."
    )

    coalescer2 = SemanticFragmentCoalescer()
    first = event(3, "we should ship it to")
    first = replace(first, commit_reason="silence")
    assert coalescer2.push(first, "en") == []
    merged = coalescer2.push(event(4, "to the team."), "en")
    assert len(merged) == 1
    assert merged[0].text == "we should ship it to the team."


def test_deduplicate_leading_seam_strips_word_and_cjk_overlap_never_empty() -> None:
    assert (
        deduplicate_leading_seam(
            "Last night's production deployment failed because",
            "Because the cluster ran out of memory.",
            "en",
        )
        == "The cluster ran out of memory."
    )
    assert (
        deduplicate_leading_seam("we should ship it", "ship it today.", "en")
        == "Today."
    )
    assert deduplicate_leading_seam("我们今天讨论", "讨论新的服务。", "zh") == "新的服务。"
    assert deduplicate_leading_seam("会議を始め", "始めましょう。", "ja") == "ましょう。"
    # Never returns empty text even when the whole current source duplicates.
    assert deduplicate_leading_seam("hello world", "world", "en") == "world"
    assert deduplicate_leading_seam(None, "Bonjour tout le monde.", "fr") == (
        "Bonjour tout le monde."
    )


def test_split_complete_sentences_protects_abbreviations_numbers_and_ellipses() -> None:
    text = (
        "We shipped v1.6 at 99.9% uptime. Mr. Smith approved it after 3.5 days, "
        "see e.g. the U.S. team report. It works!"
    )
    assert split_complete_sentences(text, "en") == [
        "We shipped v1.6 at 99.9% uptime.",
        "Mr. Smith approved it after 3.5 days, see e.g. the U.S. team report.",
        "It works!",
    ]
    # Ellipses are protected and a 1-word orphan stays attached.
    assert split_complete_sentences("Wait... really? Yes.", "en") == [
        "Wait... really? Yes."
    ]
    assert split_complete_sentences("This works. Ok.", "en") == ["This works. Ok."]
    # CJK/Kana strong terminals split without requiring whitespace.
    assert split_complete_sentences("我们开始讨论。然后继续下一步。这样做可以吗？", "zh") == [
        "我们开始讨论。",
        "然后继续下一步。",
        "这样做可以吗？",
    ]
    assert split_complete_sentences("会議を始めます。準備はいいですか？", "ja") == [
        "会議を始めます。",
        "準備はいいですか？",
    ]
    assert split_complete_sentences("   ", "en") == []


def test_ten_language_prosody_questions_and_tonal_safe_f0_guard() -> None:
    # Non-tonal languages accept a rising-F0 question without punctuation.
    for language in ("fr", "de", "es", "it", "ru", "ko"):
        analysis = analyze_fragment(
            "vous venez demain" if language == "fr" else "kommt ihr morgen",
            language,
            rising_intonation=True,
        )
        assert analysis.is_question is True, language
    # Tonal / pitch-accent languages NEVER become questions from F0 alone.
    for language, text in (
        ("vi", "bạn đến hôm nay"),
        ("zh", "你今天来"),
        ("ja", "あなたは今日来ます"),
    ):
        analysis = analyze_fragment(text, language, rising_intonation=True)
        assert analysis.is_question is False, language

    # World-language question endings/particles are recognised.
    for language, text in (
        ("ja", "行きますか"),
        ("ko", "지금 갈까요"),
        ("fr", "Tu viens, n'est-ce pas"),
        ("de", "Das ist gut, oder"),
        ("es", "Eso es verdad"),
        ("it", "È vero"),
        ("ru", "Это правда"),
    ):
        assert analyze_fragment(text, language).is_question is True, language

    # Target-aware punctuation: ？ for zh/ja, ? for the other eight.
    assert ensure_question_punctuation("Is it ready?", "準備完了", "ja") == "準備完了？"
    assert ensure_question_punctuation("Is it ready?", "准备好了", "zh") == "准备好了？"
    assert ensure_question_punctuation("Is it ready?", "C'est prêt", "fr") == "C'est prêt?"
    assert (
        prepare_tts_prosody_text("これは途中です.", "ja", is_continuation_open=True)
        == "これは途中です、"
    )
    assert (
        prepare_tts_prosody_text("这是中间部分.", "zh", is_continuation_open=True)
        == "这是中间部分，"
    )
    assert (
        prepare_tts_prosody_text("Ceci est partiel.", "fr", is_continuation_open=True)
        == "Ceci est partiel,"
    )


# --------------------------------------------------------------------------------------
# Pillar 2C: 10-language HallucinationShield + LocalAgreementTracker
# --------------------------------------------------------------------------------------


def _dummy_segment() -> VadSpeechSegment:
    return VadSpeechSegment(
        segment_id=1,
        audio=np.zeros(VAD_FRAME_SAMPLES, dtype=np.float32),
        sample_rate_hz=16000,
        is_final=True,
        commit_reason="silence",
        duration_ms=2000.0,
        speech_frames=10,
        mean_speech_prob=0.9,
        max_speech_prob=0.95,
        rms_dbfs=-18.0,
        commit_timestamp_s=1.0,
    )


def test_hallucination_shield_blocks_vietnamese_youtube_and_world_outros() -> None:
    shield = HallucinationShield()
    segment = _dummy_segment()
    phantoms = (
        "Hãy subscribe cho kênh Ghiền Mì Gõ để theo dõi các video mới nhất nhé.",
        "Cảm ơn các bạn đã xem video và đừng quên đăng ký kênh.",
        "ご視聴ありがとうございました。チャンネル登録お願いします。",
        "시청해주셔서 감사합니다. 구독과 좋아요 부탁드립니다.",
        "Merci d'avoir regardé, abonnez-vous à la chaîne.",
        "Vielen Dank fürs Zuschauen, abonniert meinen Kanal.",
        "Gracias por ver el video y suscríbete al canal.",
        "Grazie per la visione, iscriviti al canale.",
        "Спасибо за просмотр, подписывайтесь на канал.",
    )
    for phantom in phantoms:
        verdict = shield.check_phantom(
            phantom, segment, mean_logprob=-0.2, max_no_speech_prob=0.05
        )
        assert verdict.accepted is False, phantom
        assert verdict.rejected_layer == 4, phantom
        assert verdict.reason == "hard_phantom_phrase", phantom
    # Real speech still passes the shield.
    accepted = shield.check_phantom(
        "Let's review the deployment timeline for the new cluster.",
        segment,
        mean_logprob=-0.2,
        max_no_speech_prob=0.05,
    )
    assert accepted.accepted is True


def test_local_agreement_tracker_is_char_based_for_zh_and_ja() -> None:
    tracker = LocalAgreementTracker()
    tracker.update(1, "会議を", "ja", is_final=False)
    stable, unstable = tracker.update(1, "会議を始めましょう", "ja", is_final=False)
    assert stable == "会議を"
    assert unstable == "始めましょう"

    tracker_zh = LocalAgreementTracker()
    tracker_zh.update(2, "我们今天", "zh", is_final=False)
    stable_zh, unstable_zh = tracker_zh.update(2, "我们今天讨论服务", "zh", is_final=False)
    assert stable_zh == "我们今天"
    assert unstable_zh == "讨论服务"

    tracker_ko = LocalAgreementTracker()
    tracker_ko.update(3, "회의를", "ko", is_final=False)
    stable_ko, unstable_ko = tracker_ko.update(3, "회의를 시작합니다", "ko", is_final=False)
    assert stable_ko == "회의를"
    assert unstable_ko == "시작합니다"


# --------------------------------------------------------------------------------------
# Pillar 4: 10-language MT / context / discourse / orchestrator
# --------------------------------------------------------------------------------------


def test_mt_client_builds_prompts_for_all_ten_languages_and_strips_world_leaks() -> None:
    expected_names = {
        "vi": "Vietnamese",
        "en": "English",
        "zh": "Chinese",
        "ja": "Japanese",
        "ko": "Korean",
        "fr": "French",
        "de": "German",
        "es": "Spanish",
        "it": "Italian",
        "ru": "Russian",
    }
    for language, name in expected_names.items():
        messages = build_mt_messages("Hello world.", language)
        prompt = messages[-1]["content"]
        if language == "zh":
            assert "中文" in prompt
        else:
            assert f"into {name}" in prompt, language

    leaks = {
        "Traduction: Bonjour": "Bonjour",
        "Übersetzung: Hallo": "Hallo",
        "Traducción: Hola": "Hola",
        "Traduzione: Ciao": "Ciao",
        "Перевод: Привет": "Привет",
        "翻訳：こんにちは": "こんにちは",
        "번역: 안녕하세요": "안녕하세요",
    }
    for raw, expected in leaks.items():
        assert strip_prompt_leakage(raw) == expected


def test_context_and_glossary_support_ten_languages_with_ja_cjk_chunker() -> None:
    context = SlidingContextManager()
    context.add_turn(
        "会議を始めましょう。",
        "회의를 시작합시다.",
        source_lang="ja",
        target_lang="ko",
    )
    turns = context.recent_turns(target_lang="ko")
    assert len(turns) == 1
    assert turns[0].target_lang == "ko"

    formatter = MtGlossaryFormatter()
    from app.core.schemas import GlossaryEntryDto

    formatter.set_entries(
        [
            GlossaryEntryDto(
                source_term="Kubernetes",
                target_term="Kubernetes",
                source_lang=LanguageCode.EN,
                target_lang=LanguageCode.RU,
            )
        ]
    )
    block = formatter.format_glossary_block(source_lang="en", target_lang="ru")
    assert block is not None and "Kubernetes" in block

    ja_chunker = StreamingClauseChunker("ja")
    chunks = ja_chunker.feed("これは会議のためのテストです")
    assert len(chunks) == 1
    assert chunks[0].text == "これは会議のた"
    assert chunks[0].reason == "soft_limit"
    ja_punct = StreamingClauseChunker("ja").feed("これは会議、始めましょう。")
    assert ja_punct[0].reason == "punctuation"
    assert ja_punct[0].text == "これは会議、"

    ko_chunker = StreamingClauseChunker("ko")
    ko_chunks = ko_chunker.feed("우리는 오늘 회의를 시작합니다 그리고 계속")
    assert len(ko_chunks) == 1
    assert ko_chunks[0].text == "우리는 오늘 회의를 시작합니다"
    assert ko_chunks[0].reason == "soft_limit"

    # Japanese question tail merges back into its clause.
    ja_question = StreamingClauseChunker("ja").feed("今日は会議がありますか？")
    assert len(ja_question) == 1
    assert ja_question[0].text.endswith("か？")


def test_discourse_supports_world_languages_and_safe_condensation_passthrough() -> None:
    assert clean_spoken_disfluencies("euh bonjour tout le monde", "fr") == (
        "bonjour tout le monde"
    )
    assert clean_spoken_disfluencies("äh hallo zusammen", "de") == "hallo zusammen"
    assert clean_spoken_disfluencies("えーと会議を始めます", "ja") == "会議を始めます"
    assert clean_spoken_disfluencies("эм привет всем", "ru") == "привет всем"

    decision = DiscourseDecision(
        cleaned_source="x",
        is_continuation_from_previous=True,
        is_continuation_open=False,
        open_expectation=None,
        bridge_kind="pivot_contrast",
        preserve_context=True,
    )
    assert apply_discourse_bridge("le rapport est prêt", decision, "fr") == (
        "cependant, le rapport est prêt"
    )
    assert apply_discourse_bridge("отчёт готов", decision, "ru") == "однако отчёт готов"

    tracker = DiscourseStateTracker()
    state = tracker.observe_source(
        "Bien que le plan soit bon,", "fr", commit_reason="max_duration", now_s=1.0
    )
    assert state.is_continuation_open is True
    assert state.open_expectation == "contrast_main"

    # Safe passthrough for languages without curated condensation entries.
    assert condense_spoken_translation("In order to ship", "fr") == "In order to ship"
    assert condense_spoken_translation("In order to ship", "en") == "To ship"
    assert strip_context_replay(
        "会議を始めましょう。続けます", "会議を始めましょう。", "ja"
    ) == "続けます"


def test_orchestrator_ten_language_rates_and_max_duration_seam_split() -> None:
    # Japanese uses CJK characters per second for the speaking-rate factor.
    ja_text = "これは会議のためのテストです"
    assert estimate_speaking_rate_factor(ja_text, 1000.0, LanguageCode.JA) == 1.48
    assert estimate_speaking_rate_factor(ja_text, 1000.0, LanguageCode.VI) == 1.0
    assert _is_short_fragment("短い文です") is True
    assert _is_short_fragment("これは少し長めの日本語の文章になりました") is False
    # Korean is word-based (spaces), so <= 5 words is a short fragment.
    assert _is_short_fragment("회의를 시작합니다") is True

    orchestrator = PipelineOrchestrator(
        vad=object(),  # type: ignore[arg-type]
        asr_worker=object(),  # type: ignore[arg-type]
        mt_client=object(),  # type: ignore[arg-type]
        tts_router=object(),  # type: ignore[arg-type]
    )
    orchestrator._config = orchestrator._config.model_copy(
        update={"speed_mode": SpeedMode.BALANCED}
    )
    orchestrator._mt_queue = asyncio.Queue(maxsize=10)

    def event(segment_id: int, text: str, *, commit_reason: str = "silence") -> AsrTranscriptEvent:
        return AsrTranscriptEvent(
            segment_id=segment_id,
            text=text,
            stable_text=text,
            unstable_text="",
            language="en",
            language_probability=0.98,
            is_final=True,
            commit_timestamp_s=time.perf_counter(),
            asr_latency_ms=90.0,
            mean_logprob=-0.2,
            max_no_speech_prob=0.01,
            commit_reason=commit_reason,
        )

    orchestrator._handle_final_event(
        event(1, "Last night's deployment failed because", commit_reason="max_duration")
    )
    orchestrator._handle_final_event(
        event(2, "Because the cluster ran out of memory. It recovered quickly.")
    )
    queued = [orchestrator._mt_queue.get_nowait() for _ in range(3)]
    assert orchestrator._mt_queue.empty()
    assert [item.text for item in queued] == [
        "Last night's deployment failed because",
        "The cluster ran out of memory.",
        "It recovered quickly.",
    ]
    assert [item.utterance_suffix for item in queued] == ["", "-1", "-2"]


# --------------------------------------------------------------------------------------
# Pillar 4: CPU TTS catalog, Kokoro fixes & lazy loading (deterministic)
# --------------------------------------------------------------------------------------


def test_tts_catalog_has_ten_languages_and_fixed_kokoro_speaker_ids() -> None:
    assert SUPPORTED_TTS_LANGS == (
        "vi", "en", "zh", "ja", "ko", "fr", "de", "es", "it", "ru",
    )
    assert CORE_TTS_LANGS == ("vi", "en", "zh")
    voices = catalog_voices()
    assert len(voices) == 26
    by_language: dict[str, list[str]] = {}
    for voice in voices:
        by_language.setdefault(voice.language.value, []).append(voice.id)
    assert sorted(by_language) == sorted(SUPPORTED_TTS_LANGS)

    from app.pipeline.tts import _VOICE_SPECS_BY_ID

    assert _VOICE_SPECS_BY_ID["en_kokoro_michael"].sid == 16
    assert _VOICE_SPECS_BY_ID["zh_kokoro_xiaobei"].sid == 45
    assert _VOICE_SPECS_BY_ID["ja_kokoro_alpha"].sid == 37
    assert _VOICE_SPECS_BY_ID["ja_kokoro_alpha"].kokoro_lang == "ja"
    assert _VOICE_SPECS_BY_ID["fr_kokoro_siwis"].sid == 30
    assert _VOICE_SPECS_BY_ID["es_kokoro_dora"].sid == 28

    router = CpuTtsRouter()
    assert router.active_voice_id("ja") == "ja_kokoro_alpha"
    assert router.active_voice_id("ko") == "ko_mimic3_kss"
    assert router.active_voice_id("fr") == "fr_piper_siwis"
    assert router.active_voice_id("de") == "de_piper_thorsten"
    assert router.active_voice_id("es") == "es_piper_davefx"
    assert router.active_voice_id("it") == "it_piper_paola"
    assert router.active_voice_id("ru") == "ru_piper_irina"
    router.set_voice("fr_kokoro_siwis", "fr")
    assert router.active_voice_id("fr") == "fr_kokoro_siwis"
    with pytest.raises(ValueError, match="does not match"):
        router.set_voice("ja_kokoro_alpha", "fr")


# --------------------------------------------------------------------------------------
# Live CPU TTS: all 7 new world languages (0.00 MB GPU VRAM delta)
# --------------------------------------------------------------------------------------


@pytest.mark.skipif(not _LIVE_TTS_READY, reason="world TTS models not present on disk")
def test_live_cpu_tts_all_seven_world_languages_zero_vram() -> None:
    from benchmarks.harness import VramPeakMonitor

    router = CpuTtsRouter(num_threads=4)
    monitor = VramPeakMonitor(vram_budget_mb=4800.0, interval_s=0.05)
    samples = (
        ("ja", "こんにちは、会議を始めましょう。"),
        ("ko", "안녕하세요. 회의를 시작하겠습니다."),
        ("fr", "Bonjour, commençons la réunion."),
        ("de", "Guten Tag, beginnen wir die Besprechung."),
        ("es", "Hola, empecemos la reunión."),
        ("it", "Ciao, iniziamo la riunione."),
        ("ru", "Здравствуйте, начнём совещание."),
    )
    results: list[tuple[str, Any]] = []
    try:
        with monitor:
            router.load()
            # Lazy loading: only the core VI/EN/ZH Piper voices are preloaded.
            assert router.stats().loaded_languages == ("en", "vi", "zh")
            started = time.perf_counter()
            for language, text in samples:
                result = router.synthesize(text, language)
                results.append((language, result))
                assert language in router.stats().loaded_languages
            # Validate multi-lang Kokoro studio voices on the two new families.
            for voice_id, language, text in (
                ("ja_kokoro_kumo", "ja", "こんにちは。"),
                ("fr_kokoro_siwis", "fr", "Bonjour tout le monde."),
            ):
                router.set_voice(voice_id, language)
                studio = router.synthesize(text, language)
                assert studio.engine_name == "sherpa_kokoro"
                assert studio.samples.size > 0
                assert np.all(np.isfinite(studio.samples))
            elapsed = time.perf_counter() - started
    finally:
        router.unload()
    summary = monitor.summary()

    for language, result in results:
        print(
            f"TTS {language}: engine={result.engine_name} voice={result.voice_name} "
            f"sr={result.sample_rate_hz} ttfa={result.ttfa_ms:.1f}ms "
            f"audio={result.audio_duration_sec:.2f}s rtf={result.rtf:.3f}"
        )
        assert result.samples.size > 0, language
        assert np.all(np.isfinite(result.samples)), language
        assert result.samples.dtype == np.float32
        assert float(np.max(np.abs(result.samples))) <= 1.0
        assert result.already_speed_adjusted is True
        assert result.audio_duration_sec > 0.2, language
        assert result.rms_dbfs > -40.0, language
        assert result.clipped_fraction < 0.02, language
    print(f"TTS all-7 world elapsed={elapsed:.2f}s delta_vram={summary.delta_vram_mb:.2f}MB")
    assert summary.delta_vram_mb <= ZERO_VRAM_DELTA_MB, (
        f"CPU world TTS raised VRAM by {summary.delta_vram_mb:.2f} MB"
    )


# --------------------------------------------------------------------------------------
# Live RTX 3050 MT: HY-MT1.5-1.8B across world-language pairs
# --------------------------------------------------------------------------------------


def _llama_server_pids() -> list[int]:
    import psutil

    pids: list[int] = []
    for proc in psutil.process_iter(["pid", "name"]):
        if str(proc.info.get("name") or "").lower() == "llama-server.exe":
            pids.append(int(proc.info["pid"]))
    return pids


@pytest.mark.skipif(not _LIVE_MT_READY, reason="llama-server or MT GGUF not found")
async def test_live_rtx3050_mt_world_language_pairs_smoke(tmp_path: Path) -> None:
    from benchmarks.harness import VramPeakMonitor

    cases: tuple[tuple[str, str, str], ...] = (
        ("Good morning, the meeting starts now.", "en", "ja"),
        ("Good morning, the meeting starts now.", "en", "ko"),
        ("Good morning, the meeting starts now.", "en", "fr"),
        ("Good morning, the meeting starts now.", "en", "de"),
        ("Good morning, the meeting starts now.", "en", "es"),
        ("Good morning, the meeting starts now.", "en", "it"),
        ("Good morning, the meeting starts now.", "en", "ru"),
        ("会議を始めましょう。", "ja", "vi"),
        ("회의를 시작합시다.", "ko", "vi"),
        ("Commençons la réunion.", "fr", "vi"),
    )
    config = LlamaServerConfig(
        executable_path=LLAMA_SERVER_BIN,
        model_path=MT_MODEL_PATH,
        log_path=tmp_path / "live-world-mt.log",
        health_timeout_s=120.0,
    )
    manager = LlamaServerManager(config)
    monitor = VramPeakMonitor(vram_budget_mb=4800.0, interval_s=0.05)
    try:
        with monitor:
            await manager.start()
            async with LlamaMtClient(server_manager=manager) as client:
                for source, source_lang, target_lang in cases:
                    result = await client.translate(source, target_lang)
                    print(
                        f"MT {source_lang}->{target_lang}: ttft={result.ttft_ms:.1f}ms "
                        f"text={ascii(result.text)}"
                    )
                    assert result.text.strip(), (source_lang, target_lang)
                    assert "Translate the following" not in result.text
                    assert "into " + target_lang not in result.text.lower()
                stats = client.stats()
    finally:
        await manager.close()
    summary = monitor.summary()

    assert stats.requests_completed == len(cases)
    assert summary.delta_vram_mb <= 1800.0, (
        f"world MT raised VRAM by {summary.delta_vram_mb:.2f} MB"
    )
    assert _llama_server_pids() == []
