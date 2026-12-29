"""Async SSE token-streaming machine-translation client for the MT stage.

:class:`LlamaMtClient` talks to the isolated ``llama-server.exe`` started by
:class:`app.pipeline.mt_server.LlamaServerManager` over ``POST
/v1/chat/completions`` with ``stream: true``. It yields one
:class:`MtTokenEvent` per non-empty ``choices[0].delta.content`` chunk, then a
final event carrying the trimmed translation, TTFT/total timings and the KV
prompt-cache counters reported in ``timings.cache_n``.

Two invariants come from ``ADR-004``/``ADR-006`` and matter for latency/quality:

* ``messages[0]`` is always the module-level :data:`STATIC_SYSTEM_PROMPT`, kept
  byte-for-byte identical between turns so ``llama.cpp`` can reuse the prompt
  KV cache (``cache_prompt: true``). Conversation context travels as native
  ``user``/``assistant`` history, never as meta prose inside the current user
  turn -- ``HY-MT1.5`` used to translate ``"Translate only the following
  sentence:"`` verbatim and speak it into the user's headphones.
* The client is cancellation-safe: barge-in cancels the consuming task, the
  HTTP stream is closed by the surrounding ``async with`` and the cancellation
  is counted and re-raised instead of being swallowed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final

import httpx

from app.core.schemas import LanguageCode
from app.pipeline.mt_server import LlamaServerManager
from app.pipeline.prosody import ensure_question_punctuation

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)
#: ``ADR-012`` Pillar 1: keep-alive pool so streamed turns reuse the warm TCP socket.
_CLIENT_LIMITS: Final[httpx.Limits] = httpx.Limits(
    max_keepalive_connections=4,
    max_connections=8,
    keepalive_expiry=60.0,
)

STATIC_SYSTEM_PROMPT: Final[str] = (
    "You are a professional simultaneous meeting interpreter. Translate faithfully in a "
    "natural spoken register. Preserve personal names, organization names, place names, "
    "and brand names verbatim—including foreign or third-language names (e.g., Thai, "
    "Japanese, Korean, Vietnamese, Chinese, or European names); never translate proper "
    "names literally by meaning. Keep translations concise and natural for spoken "
    "delivery. Prefer short everyday spoken words over wordy formal phrasing while "
    "preserving 100% of the original meaning. Follow the speaker's linear order for "
    "spoken clarity, converting heavy noun phrases into natural active clauses rather "
    "than stalling to invert syntax. Strictly preserve sentence modality and polarity: "
    "keep questions as questions with '?', affirmations as affirmations, and negations "
    "as negations. Output only the translation: no explanations, no quotes, no "
    "markdown, no notes."
)

_SUPPORTED_TARGETS: Final[frozenset[str]] = frozenset(
    {"vi", "en", "zh", "ja", "ko", "fr", "de", "es", "it", "ru"}
)
_TARGET_NAME_EN: Final[dict[str, str]] = {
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
_TARGET_NAME_ZH: Final[dict[str, str]] = {
    "vi": "越南语",
    "en": "英语",
    "zh": "中文",
    "ja": "日语",
    "ko": "韩语",
    "fr": "法语",
    "de": "德语",
    "es": "西班牙语",
    "it": "意大利语",
    "ru": "俄语",
}
_HY_PROMPT_EN: Final[str] = (
    "Translate the following segment into {target}, without additional explanation."
)
_HY_PROMPT_ZH: Final[str] = "将以下文本翻译为{target}，注意只需要输出翻译后的结果，不要额外解释："
_MAX_ERROR_DETAIL_CHARS: Final[int] = 300
_DONE_MARKER: Final[str] = "[DONE]"
#: ``ADR-007`` dynamic decode bounds: enough head-room for any clause, never a runaway tail.
MIN_DYNAMIC_MAX_TOKENS: Final[int] = 64
MAX_DYNAMIC_MAX_TOKENS: Final[int] = 192
_WORDS_TO_TOKENS: Final[int] = 5
_CJK_CHARS_TO_TOKENS: Final[int] = 2
#: Native multi-turn history stays tiny so ``HY-MT1.5`` prefill never slows down.
_MAX_CONTEXT_TURNS: Final[int] = 2
_MAX_CONTEXT_CHARS: Final[int] = 320
_CONTEXT_LINE_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*\[[^\]]*\]\s*(?P<source>.+?)\s*=>\s*\[[^\]]*\]\s*(?P<translated>.+?)\s*$"
)
#: Prefixes ``HY-MT`` has been observed to echo back as part of its answer.
_LEAK_LEADERS: Final[tuple[str, ...]] = (
    "chỉ cần dịch",
    "bản dịch",
    "dịch sang tiếng",
    "translation",
    "translate only",
    "翻译结果",
    "译文",
    "翻訳",
    "번역",
    "traduction",
    "übersetzung",
    "traducción",
    "traduzione",
    "перевод",
)
_LEAK_PREFIX_PATTERNS: Final[tuple[re.Pattern[str], ...]] = tuple(
    re.compile(rf"^{leader}[^:：\n]{{0,60}}[:：]\s*", re.IGNORECASE) for leader in _LEAK_LEADERS
)


def strip_prompt_leakage(text: str) -> str:
    """Remove leaked instruction prefixes (``"Chỉ cần dịch ...:"``) from an answer.

    ``HY-MT1.5-1.8B`` occasionally answers with a translated copy of a prompt
    instruction before the real translation. Only a *leading* ``<leader>:`` run
    is removed, so a legitimate translation that merely contains those words
    further inside the sentence is preserved byte-for-byte.
    """
    result = text.lstrip()
    for _ in range(3):
        for pattern in _LEAK_PREFIX_PATTERNS:
            match = pattern.match(result)
            if match is not None and match.end() > 0:
                result = result[match.end() :].lstrip()
                break
        else:
            return result
    return result


def _leak_prefix_pending(text: str) -> bool:
    """Whether ``text`` is still an unfinished leaked-instruction prefix.

    While the model streams ``"Chỉ cần dịch những câu sau thôi"`` the colon has
    not arrived yet, so :func:`strip_prompt_leakage` cannot match. Holding such
    a fragment back keeps it out of the live subtitles and the TTS queue.
    """
    lowered = text.lstrip().casefold()
    if not lowered or ":" in lowered or "：" in lowered:
        return False
    return any(
        leader.casefold().startswith(lowered) or lowered.startswith(leader.casefold())
        for leader in _LEAK_LEADERS
    )



class MtTranslationError(RuntimeError):
    """Raised when ``llama-server`` answers with an HTTP/SSE error for one turn."""


@dataclass(frozen=True, slots=True)
class MtTokenEvent:
    """One streamed MT chunk (final event carries ``delta=""``)."""

    delta: str
    accumulated_text: str
    is_final: bool
    ttft_ms: float
    total_ms: float
    tokens_received: int
    cache_n: int
    prompt_cache_hit: bool


@dataclass(frozen=True, slots=True)
class MtStreamResult:
    """Aggregated outcome of one completed translation turn."""

    text: str
    target_lang: str
    ttft_ms: float
    total_ms: float
    tokens_received: int
    cache_n: int
    prompt_cache_hit: bool


@dataclass(frozen=True, slots=True)
class MtClientStats:
    """Cumulative request counters of one :class:`LlamaMtClient`."""

    requests_started: int
    requests_completed: int
    requests_cancelled: int
    requests_failed: int
    cache_hits: int
    last_ttft_ms: float
    last_total_ms: float


@dataclass(slots=True)
class _StreamState:
    """Mutable per-turn accumulator shared by the (retried) stream attempts."""

    parts: list[str] = field(default_factory=list)
    ttft_ms: float | None = None
    tokens_received: int = 0
    cache_n: int = 0
    stable_text: str = ""
    leak_text: str = ""



def unmask_complete(text: str, replacements: Mapping[str, str]) -> str:
    """Replace every completed placeholder token with its verbatim value."""
    if not replacements:
        return text
    result = text
    for sentinel, value in replacements.items():
        result = result.replace(sentinel, value)
    return result


def stable_unmasked_prefix(text: str, replacements: Mapping[str, str]) -> str:
    """Unmask completed placeholders while holding back a split trailing one.

    SSE deltas can split an ASCII sentinel across several tokens. Only the prefix
    that cannot be the beginning of an unfinished sentinel is safe to speak, so a
    partial ``ZXQTERM...`` never leaks into the subtitles or TTS.
    """
    if not replacements:
        return text
    safe_end = 0
    for sentinel in replacements:
        index = text.rfind(sentinel)
        if index >= 0:
            safe_end = max(safe_end, index + len(sentinel))
    tail = text[safe_end:]
    cut = len(text)
    for sentinel in replacements:
        max_prefix = min(len(sentinel) - 1, len(tail))
        for size in range(max_prefix, 0, -1):
            if tail.endswith(sentinel[:size]):
                cut = min(cut, len(text) - size)
                break
    return unmask_complete(text[:cut], replacements)


async def _unmask_events(
    events: AsyncIterator[MtTokenEvent],
    replacements: Mapping[str, str],
    state: _StreamState,
) -> AsyncIterator[MtTokenEvent]:
    """Rewrite streamed deltas so placeholders are never visible downstream."""
    async for event in events:
        if not replacements:
            yield event
            continue
        stable = stable_unmasked_prefix(event.accumulated_text, replacements)
        if state.stable_text and not stable.startswith(state.stable_text):
            state.stable_text = ""
        delta = (
            stable[len(state.stable_text) :]
            if stable.startswith(state.stable_text)
            else stable
        )
        state.stable_text = stable
        if not delta:
            continue
        yield replace(event, delta=delta, accumulated_text=stable)


async def _strip_leakage_events(
    events: AsyncIterator[MtTokenEvent],
    state: _StreamState,
) -> AsyncIterator[MtTokenEvent]:
    """Hold back leaked prompt echoes so neither subtitles nor TTS ever show them."""
    async for event in events:
        cleaned = (
            ""
            if _leak_prefix_pending(event.accumulated_text)
            else strip_prompt_leakage(event.accumulated_text)
        )
        previous = state.leak_text
        if previous and not cleaned.startswith(previous):
            previous = ""
        delta = cleaned[len(previous) :] if cleaned.startswith(previous) else cleaned
        if not event.is_final and not delta:
            continue
        state.leak_text = cleaned
        yield replace(event, delta=delta, accumulated_text=cleaned)


def _tail_delta(previous: str, final_text: str) -> str:
    """Text to speak after ``previous``, tolerating a repunctuated final tail.

    ``ensure_question_punctuation`` may turn a streamed final ``"."`` into ``"?"``.
    Comparing the common prefix (instead of requiring ``final_text`` to start with
    the whole ``previous``) keeps the delta to the single changed character, so
    TTS never re-speaks the sentence.
    """
    if not previous:
        return final_text
    limit = min(len(previous), len(final_text))
    common = 0
    while common < limit and previous[common] == final_text[common]:
        common += 1
    delta = final_text[common:]
    if not any(char.isalnum() for char in delta):
        # ``ensure_question_punctuation`` only changed the final mark (``"."`` ->
        # ``"?"``): the corrected ``accumulated_text`` still updates subtitles and
        # export, but nothing is spoken again and no lone "?" chunk reaches TTS.
        return ""
    return delta


def _resolve_target(target_lang: LanguageCode | str) -> str:
    value = (
        target_lang.value if isinstance(target_lang, LanguageCode) else str(target_lang).strip()
    )
    value = value.lower()
    if value not in _SUPPORTED_TARGETS:
        raise ValueError(
            f"Unsupported target language {target_lang!r}; expected one of "
            f"{sorted(_SUPPORTED_TARGETS)}"
        )
    return value


def _is_cjk_char(char: str) -> bool:
    """True for Han/Kana/Hangul code points, so ZH sources use the char-based bound."""
    code = ord(char)
    return (
        0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0x3040 <= code <= 0x30FF
        or 0xAC00 <= code <= 0xD7AF
    )


def resolve_max_tokens(source_text: str) -> int:
    """Bound one translation turn's decode length from its source text (``ADR-007``).

    Latin-script VI/EN sources need roughly five tokens per word and Chinese
    needs roughly two tokens per character, so the estimate is clamped to
    ``[64, 192]``: short clauses always have head-room, while a degenerate
    repetition loop can no longer keep the 30 W GPU busy for seconds.
    """
    text = source_text.strip()
    if not text:
        return MIN_DYNAMIC_MAX_TOKENS
    cjk_chars = sum(1 for char in text if _is_cjk_char(char))
    if cjk_chars * 2 >= len(text):
        estimate = len(text) * _CJK_CHARS_TO_TOKENS
    else:
        estimate = len(text.split()) * _WORDS_TO_TOKENS
    return min(MAX_DYNAMIC_MAX_TOKENS, max(MIN_DYNAMIC_MAX_TOKENS, estimate))


def _parse_context_block(context_block: str) -> list[tuple[str, str]]:
    """Convert legacy ``[src] ... => [tr] ...`` lines into speaker turns."""
    pairs: list[tuple[str, str]] = []
    for line in context_block.splitlines():
        match = _CONTEXT_LINE_RE.match(line)
        if match is None:
            continue
        source = match.group("source").strip()
        translated = match.group("translated").strip()
        if source and translated:
            pairs.append((source, translated))
    return pairs


def _select_context_pairs(
    context_turns: Sequence[tuple[str, str]] | None,
    context_block: str | None,
    *,
    max_turns: int = _MAX_CONTEXT_TURNS,
    max_chars: int = _MAX_CONTEXT_CHARS,
) -> list[tuple[str, str]]:
    """Pick the newest ``<= max_turns`` turns that fit in ``max_chars``."""
    turn_limit = max(1, int(max_turns))
    char_limit = max(64, int(max_chars))
    raw_pairs = list(context_turns or ())
    if not raw_pairs:
        raw_pairs = _parse_context_block(context_block or "")
    selected: list[tuple[str, str]] = []
    used = 0
    for source, translated in reversed(raw_pairs[-turn_limit:]):
        source = source.strip()
        translated = translated.strip()
        if not source or not translated:
            continue
        cost = len(source) + len(translated)
        if used + cost > char_limit:
            break
        selected.append((source, translated))
        used += cost
    selected.reverse()
    return selected


def build_mt_messages(
    source_text: str,
    target_lang: LanguageCode | str,
    *,
    context_block: str | None = None,
    context_turns: Sequence[tuple[str, str]] | None = None,
    glossary_block: str | None = None,
    max_context_turns: int = _MAX_CONTEXT_TURNS,
    max_context_chars: int = _MAX_CONTEXT_CHARS,
) -> list[dict[str, str]]:
    """Build a native multi-turn prompt behind the frozen system-prompt KV anchor.

    Every turn is a plain HY-MT request (``instruction`` + source text); previous
    turns become real ``user``/``assistant`` pairs instead of meta prose, so the
    model never sees -- and never translates -- ``"Translate only the following
    sentence:"`` again.
    """
    text = source_text.strip()
    if not text:
        raise ValueError("source_text must not be empty")
    target = _resolve_target(target_lang)
    if target == "zh":
        instruction = _HY_PROMPT_ZH.format(target=_TARGET_NAME_ZH[target])
    else:
        instruction = _HY_PROMPT_EN.format(target=_TARGET_NAME_EN[target])
    messages: list[dict[str, str]] = [
        {"role": "system", "content": STATIC_SYSTEM_PROMPT},
    ]
    for previous_source, previous_translation in _select_context_pairs(
        context_turns,
        context_block,
        max_turns=max_context_turns,
        max_chars=max_context_chars,
    ):
        messages.append({"role": "user", "content": f"{instruction}\n\n{previous_source}"})
        messages.append({"role": "assistant", "content": previous_translation})
    sections = [instruction]
    glossary = (glossary_block or "").strip()
    if glossary:
        sections.append(f"Glossary (use these exact translations):\n{glossary}")
    sections.append(text)
    messages.append({"role": "user", "content": "\n\n".join(sections)})
    return messages



def _sse_payload(line: str) -> str | None:
    if not line.startswith("data:"):
        return None
    return line[len("data:") :].strip()


def _decode_chunk(raw: str) -> dict[str, Any]:
    try:
        chunk = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise MtTranslationError(f"malformed SSE chunk: {raw[:120]!r}") from exc
    if not isinstance(chunk, dict):
        raise MtTranslationError(f"malformed SSE chunk: {raw[:120]!r}")
    return chunk


class LlamaMtClient:
    """Async SSE client for the isolated MT server (``127.0.0.1:8081``)."""

    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:8081",
        temperature: float = 0.1,
        max_tokens: int = 160,
        timeout_s: float = 30.0,
        http_client: httpx.AsyncClient | None = None,
        server_manager: LlamaServerManager | None = None,
        dynamic_max_tokens: bool = False,
    ) -> None:
        if not base_url.strip():
            raise ValueError("base_url must not be empty")
        if not 0.0 <= temperature <= 2.0:
            raise ValueError(f"temperature must be within 0.0..2.0, got {temperature!r}")
        if max_tokens < 1:
            raise ValueError(f"max_tokens must be at least 1, got {max_tokens!r}")
        if timeout_s <= 0.0:
            raise ValueError(f"timeout_s must be positive, got {timeout_s!r}")
        self._base_url = base_url.rstrip("/")
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._dynamic_max_tokens = bool(dynamic_max_tokens)
        self._timeout_s = timeout_s
        self._http_client = http_client
        self._owns_http_client = http_client is None
        self._server_manager = server_manager
        self._requests_started = 0
        self._requests_completed = 0
        self._requests_cancelled = 0
        self._requests_failed = 0
        self._cache_hits = 0
        self._last_ttft_ms = 0.0
        self._last_total_ms = 0.0

    @property
    def base_url(self) -> str:
        """Root HTTP URL of the MT server, without a trailing slash."""
        return self._base_url

    def _build_payload(
        self,
        messages: list[dict[str, str]],
        *,
        source_text: str | None = None,
        temperature: float | None = None,
    ) -> dict[str, Any]:
        max_tokens = self._max_tokens
        if self._dynamic_max_tokens and source_text is not None:
            max_tokens = resolve_max_tokens(source_text)
        resolved_temperature = self._temperature if temperature is None else float(temperature)
        if not 0.0 <= resolved_temperature <= 2.0:
            raise ValueError(
                f"temperature must be within 0.0..2.0, got {resolved_temperature!r}"
            )
        return {
            "messages": messages,
            "stream": True,
            "temperature": resolved_temperature,
            "max_tokens": max_tokens,
            "cache_prompt": True,
        }

    def _client(self) -> httpx.AsyncClient:
        client = self._http_client
        if client is None:
            client = httpx.AsyncClient(timeout=self._timeout_s, limits=_CLIENT_LIMITS)
            self._http_client = client
            self._owns_http_client = True
        return client

    async def prewarm_prompt_cache(
        self, target_lang: LanguageCode | str = LanguageCode.VI
    ) -> bool:
        """Warm ``llama-server``'s KV cache with the frozen system prompt at startup.

        Sends one minimal non-streaming ``max_tokens=1`` greedy request so Turn #1
        already reports ``cache_prompt`` hits (``ADR-012``). Degraded startup is
        never fatal: any HTTP/transport/validation failure is logged and yields
        ``False`` so the Sidecar keeps serving.
        """
        try:
            messages = build_mt_messages("Hello.", target_lang)
            payload: dict[str, Any] = {
                "messages": messages,
                "stream": False,
                "temperature": 0.0,
                "max_tokens": 1,
                "cache_prompt": True,
            }
            response = await self._client().post(
                f"{self._base_url}/v1/chat/completions", json=payload
            )
            if response.status_code != 200:
                _LOGGER.warning(
                    "MT prompt-cache prewarm got HTTP %s; MT stays warm-on-demand",
                    response.status_code,
                )
                return False
            return True
        except (httpx.HTTPError, ValueError) as exc:
            _LOGGER.warning("MT prompt-cache prewarm skipped: %s", exc)
            return False

    async def stream_translate(
        self,
        source_text: str,
        target_lang: LanguageCode | str,
        *,
        context_block: str | None = None,
        context_turns: Sequence[tuple[str, str]] | None = None,
        glossary_block: str | None = None,
        replacements: Mapping[str, str] | None = None,
        is_continuation_from_previous: bool = False,
        max_context_turns: int = _MAX_CONTEXT_TURNS,
        max_context_chars: int = _MAX_CONTEXT_CHARS,
        temperature: float | None = None,
    ) -> AsyncIterator[MtTokenEvent]:
        """Stream one translation turn as :class:`MtTokenEvent` objects.

        ``context_turns`` carries previous ``(source, translation)`` pairs as
        native ``user``/``assistant`` history (capped to ``max_context_turns`` /
        ``max_context_chars``). ``replacements`` maps masked ASCII placeholders
        (already substituted into ``source_text``) back to their verbatim values.
        The client unmaskes and de-leaks each streamed delta, so neither a
        partial ``ZXQTERM...`` token nor a leaked instruction prefix ever reaches
        the subtitle/TTS stages. ``is_continuation_from_previous`` tells the
        prosody shield that a copula predicate chunk is a continuation, never a
        Yes/No question (``ADR-011``).
        """
        messages = build_mt_messages(
            source_text,
            target_lang,
            context_block=context_block,
            context_turns=context_turns,
            glossary_block=glossary_block,
            max_context_turns=max_context_turns,
            max_context_chars=max_context_chars,
        )
        payload = self._build_payload(
            messages, source_text=source_text, temperature=temperature
        )
        started = time.perf_counter()
        self._requests_started += 1
        state = _StreamState()
        replacement_map = dict(replacements or {})
        target = _resolve_target(target_lang)
        try:
            try:
                async for event in self._turn_events(
                    payload,
                    started,
                    state,
                    replacement_map,
                    source_text,
                    target,
                    is_continuation_from_previous=is_continuation_from_previous,
                ):
                    yield event
            except httpx.ConnectError:
                manager = self._server_manager
                if manager is None:
                    raise
                await manager.ensure_running()
                state.stable_text = ""
                state.leak_text = ""
                async for event in self._turn_events(
                    payload,
                    started,
                    state,
                    replacement_map,
                    source_text,
                    target,
                    is_continuation_from_previous=is_continuation_from_previous,
                ):
                    yield event
        except asyncio.CancelledError:
            self._requests_cancelled += 1
            raise
        except (httpx.HTTPError, MtTranslationError):
            self._requests_failed += 1
            raise
        else:
            total_ms = (time.perf_counter() - started) * 1000.0
            ttft_ms = total_ms if state.ttft_ms is None else state.ttft_ms
            prompt_cache_hit = state.cache_n > 0
            self._requests_completed += 1
            if prompt_cache_hit:
                self._cache_hits += 1
            self._last_ttft_ms = ttft_ms
            self._last_total_ms = total_ms

    async def _turn_events(
        self,
        payload: dict[str, Any],
        started: float,
        state: _StreamState,
        replacement_map: Mapping[str, str],
        source_text: str,
        target_lang: str,
        *,
        is_continuation_from_previous: bool = False,
    ) -> AsyncIterator[MtTokenEvent]:
        """Yield unmasked, de-leaked deltas followed by the aggregated final event."""
        async for event in _strip_leakage_events(
            _unmask_events(self._stream_once(payload, started, state), replacement_map, state),
            state,
        ):
            yield event
        total_ms = (time.perf_counter() - started) * 1000.0
        ttft_ms = total_ms if state.ttft_ms is None else state.ttft_ms
        final_text = ensure_question_punctuation(
            source_text,
            strip_prompt_leakage(unmask_complete("".join(state.parts).strip(), replacement_map)),
            target_lang,
            is_continuation_from_previous=is_continuation_from_previous,
        )
        previous = state.leak_text.rstrip()
        final_delta = _tail_delta(previous, final_text)
        state.leak_text = final_text
        yield MtTokenEvent(
            delta=final_delta,
            accumulated_text=final_text,
            is_final=True,
            ttft_ms=ttft_ms,
            total_ms=total_ms,
            tokens_received=state.tokens_received,
            cache_n=state.cache_n,
            prompt_cache_hit=state.cache_n > 0,
        )


    async def _stream_once(
        self,
        payload: dict[str, Any],
        started: float,
        state: _StreamState,
    ) -> AsyncIterator[MtTokenEvent]:
        client = self._client()
        async with client.stream(
            "POST", f"{self._base_url}/v1/chat/completions", json=payload
        ) as response:
            if response.status_code != 200:
                detail = (await response.aread()).decode("utf-8", errors="replace")
                raise MtTranslationError(
                    f"llama-server HTTP {response.status_code}: "
                    f"{detail[:_MAX_ERROR_DETAIL_CHARS]}"
                )
            async for line in response.aiter_lines():
                raw = _sse_payload(line)
                if raw is None or not raw or raw == _DONE_MARKER:
                    continue
                chunk = _decode_chunk(raw)
                timings = chunk.get("timings")
                if isinstance(timings, dict):
                    cache_n = timings.get("cache_n")
                    if isinstance(cache_n, int) and cache_n > state.cache_n:
                        state.cache_n = cache_n
                choices = chunk.get("choices")
                if not isinstance(choices, list):
                    continue
                for choice in choices:
                    if not isinstance(choice, dict):
                        continue
                    delta = choice.get("delta")
                    if not isinstance(delta, dict):
                        continue
                    content = delta.get("content")
                    if not isinstance(content, str) or not content:
                        continue
                    now = time.perf_counter()
                    if state.ttft_ms is None:
                        state.ttft_ms = (now - started) * 1000.0
                    state.parts.append(content)
                    state.tokens_received += 1
                    yield MtTokenEvent(
                        delta=content,
                        accumulated_text="".join(state.parts),
                        is_final=False,
                        ttft_ms=state.ttft_ms,
                        total_ms=(now - started) * 1000.0,
                        tokens_received=state.tokens_received,
                        cache_n=state.cache_n,
                        prompt_cache_hit=state.cache_n > 0,
                    )

    async def translate(
        self,
        source_text: str,
        target_lang: LanguageCode | str,
        *,
        context_block: str | None = None,
        context_turns: Sequence[tuple[str, str]] | None = None,
        glossary_block: str | None = None,
        replacements: Mapping[str, str] | None = None,
        is_continuation_from_previous: bool = False,
    ) -> MtStreamResult:
        """Consume :meth:`stream_translate` and return the aggregated result."""
        target = _resolve_target(target_lang)
        final: MtTokenEvent | None = None
        async for event in self.stream_translate(
            source_text,
            target,
            context_block=context_block,
            context_turns=context_turns,
            glossary_block=glossary_block,
            replacements=replacements,
            is_continuation_from_previous=is_continuation_from_previous,
        ):
            if event.is_final:
                final = event
        if final is None:
            raise MtTranslationError("stream ended without a final translation event")
        return MtStreamResult(
            text=final.accumulated_text,
            target_lang=target,
            ttft_ms=final.ttft_ms,
            total_ms=final.total_ms,
            tokens_received=final.tokens_received,
            cache_n=final.cache_n,
            prompt_cache_hit=final.prompt_cache_hit,
        )

    def stats(self) -> MtClientStats:
        """Cumulative counters of this client."""
        return MtClientStats(
            requests_started=self._requests_started,
            requests_completed=self._requests_completed,
            requests_cancelled=self._requests_cancelled,
            requests_failed=self._requests_failed,
            cache_hits=self._cache_hits,
            last_ttft_ms=self._last_ttft_ms,
            last_total_ms=self._last_total_ms,
        )

    async def close(self) -> None:
        """Close the internally created HTTP client; injected clients stay open."""
        client = self._http_client
        self._http_client = None
        if self._owns_http_client and client is not None:
            await client.aclose()
            self._owns_http_client = False

    async def __aenter__(self) -> LlamaMtClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()
