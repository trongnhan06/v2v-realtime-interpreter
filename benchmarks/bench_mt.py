"""Empirical GPU machine-translation benchmark for the Phase 1 MT lock-in (P1-T03).

Candidates are the GGUF builds of ``HY-MT1.5-1.8B`` (Tencent) and ``TranslateGemma-4B``
(Google, community GGUF conversion). Each candidate runs sequentially inside one isolated
``llama-server.exe`` child process on ``127.0.0.1:8081``; the server is launched, health
polled, warmed up, benchmarked over every Golden-manifest translation pair, and shut down
before the next candidate starts. Nothing here is simulated: chrF comes from real character
n-gram matching, latencies from the streamed token arrivals, and VRAM from the live NVML
collector of :mod:`benchmarks.harness`.

Usage (project interpreter):

    D:\\BTL\\.venv\\Scripts\\python.exe D:\\BTL\\benchmarks\\bench_mt.py --candidate all
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import statistics
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final, Literal

import httpx
import psutil
from huggingface_hub import HfApi, hf_hub_download

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from benchmarks.harness import (  # noqa: E402
    GoldenClip,
    LatencyStats,
    ResourceSummary,
    VramPeakMonitor,
    compute_percentiles,
    load_golden_manifest,
    write_benchmark_report,
)

os.environ.setdefault("HF_HOME", str(_REPO_ROOT / "models" / "hf-cache"))

_LOGGER: Final[logging.Logger] = logging.getLogger("bench_mt")

LLAMA_SERVER_PATH: Final[Path] = _REPO_ROOT / "models" / "llama-bin" / "llama-server.exe"
MODELS_DIR: Final[Path] = _REPO_ROOT / "models" / "mt"
HF_CACHE_DIR: Final[Path] = _REPO_ROOT / "models" / "hf-cache"
MANIFEST_PATH: Final[Path] = _REPO_ROOT / "benchmarks" / "golden_manifest.json"
OUTPUT_PATH: Final[Path] = _REPO_ROOT / "benchmarks" / "mt_benchmark.json"
SCRIPT_PATH: Final[Path] = Path(__file__).resolve()

MT_VRAM_BUDGET_MB: Final[float] = 1800.0
SYSTEM_VRAM_BUDGET_MB: Final[float] = 4800.0
VRAM_SAMPLE_INTERVAL_S: Final[float] = 0.05
VRAM_RETURN_TOLERANCE_MB: Final[float] = 24.0
VRAM_RETURN_TIMEOUT_S: Final[float] = 20.0

HEALTH_TIMEOUT_S: Final[float] = 60.0
HEALTH_POLL_S: Final[float] = 0.2
STOP_GRACE_S: Final[float] = 5.0
STOP_KILL_WAIT_S: Final[float] = 5.0
HTTP_TIMEOUT_S: Final[float] = 180.0
LOG_TAIL_CHARS: Final[int] = 2_000

WARMUP_TURNS: Final[int] = 2
MAX_TOKENS: Final[int] = 160
TEMPERATURE: Final[float] = 0.1

_SHA256_CHUNK_BYTES: Final[int] = 1 << 20
_SUPPORTED_LANGS: Final[frozenset[str]] = frozenset({"vi", "en", "zh"})
_TARGET_ORDER: Final[tuple[str, ...]] = ("en", "zh", "vi")
DIRECTION_ORDER: Final[tuple[str, ...]] = (
    "vi->en",
    "vi->zh",
    "en->vi",
    "en->zh",
    "zh->vi",
    "zh->en",
)
GLOSSARY_CLIP_IDS: Final[tuple[str, ...]] = ("vi_05", "en_05", "zh_05")

PromptStyle = Literal["hy_mt", "translategemma"]
PromptEndpoint = Literal["chat", "completions"]

# --------------------------------------------------------------------------------------
# Prompt construction
# --------------------------------------------------------------------------------------

STATIC_SYSTEM_PROMPT: Final[str] = (
    "You are a professional simultaneous meeting interpreter. Translate faithfully in a "
    "natural spoken register. Output only the translation: no explanations, no quotes, "
    "no markdown, no notes."
)

_TARGET_NAME_EN: Final[dict[str, str]] = {
    "vi": "Vietnamese",
    "en": "English",
    "zh": "Chinese",
}
_TARGET_NAME_ZH: Final[dict[str, str]] = {
    "vi": "越南语",
    "en": "英语",
    "zh": "中文",
}

_HY_PROMPT_EN: Final[str] = (
    "Translate the following segment into {target_language}, without additional explanation."
)
_HY_PROMPT_ZH: Final[str] = (
    "将以下文本翻译为{target_language}，注意只需要输出翻译后的结果，不要额外解释："
)

#: ``Kubernetes``/``SLA`` stay verbatim, ``API gateway`` also accepts the Chinese rendering.
GLOSSARY_TERMS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("Kubernetes", ("kubernetes",)),
    ("API gateway", ("api gateway", "api 网关", "api 網關")),
    ("SLA", ("sla",)),
)


def _target_lang_key(lang: str) -> str:
    key = lang.split("-")[0].strip().lower()
    if key not in _SUPPORTED_LANGS:
        raise ValueError(
            f"Unsupported target language {lang!r}; expected one of {sorted(_SUPPORTED_LANGS)}"
        )
    return key


def build_hy_prompt(pair: PairRequest, glossary_hint: str | None = None) -> str:
    """Official ``HY-MT1.5`` prompt: Chinese template when ``zh`` is involved, else English."""
    target = _target_lang_key(pair.target_lang)
    if "zh" in (pair.source_lang, pair.target_lang):
        head = _HY_PROMPT_ZH.format(target_language=_TARGET_NAME_ZH[target])
    else:
        head = _HY_PROMPT_EN.format(target_language=_TARGET_NAME_EN[target])
    if glossary_hint:
        head = f"{glossary_hint}\n\n{head}"
    return f"{head}\n\n{pair.source_text}"


def build_glossary_hint(
    target_lang: str, source_lang: str = "en", style: str = "hy_mt"
) -> str:
    """Terminology-intervention hint in the language of the prompt template in use."""
    if style == "hy_mt" and "zh" in (source_lang, target_lang):
        lines = ["参考下面的翻译："]
        lines.extend(f"{term} 翻译成 {term}" for term, _ in GLOSSARY_TERMS)
        return "\n".join(lines)
    lines = ["Glossary:"]
    lines.extend(f"{term} -> {term}" for term, _ in GLOSSARY_TERMS)
    return "\n".join(lines)


def build_messages(pair: PairRequest, glossary_hint: str | None = None) -> list[dict[str, Any]]:
    """HY-MT chat messages (fixed system prompt keeps the KV prefix stable across turns)."""
    return [
        {"role": "system", "content": STATIC_SYSTEM_PROMPT},
        {"role": "user", "content": build_hy_prompt(pair, glossary_hint)},
    ]


#: The TranslateGemma-4B GGUF chat template, rendered client-side for one text turn. The
#: llama.cpp OpenAI message parser drops the template's ``source_lang_code``/
#: ``target_lang_code`` content fields (verified against the live ``/props`` template), so the
#: exact prompt the template produces is built here and streamed through ``/v1/completions``.
_TG_PROMPT_TEMPLATE: Final[str] = (
    "<start_of_turn>user\n"
    "You are a professional {source_name} ({source_lang}) to {target_name} ({target_lang}) "
    "translator. Your goal is to accurately convey the meaning and nuances of the original "
    "{source_name} text while adhering to {target_name} grammar, vocabulary, and cultural "
    "sensitivities.\n"
    "{glossary_block}"
    "Produce only the {target_name} translation, without any additional explanations or "
    "commentary. Please translate the following {source_name} text into {target_name}:"
    "\n\n\n{source_text}<end_of_turn>\n"
    "<start_of_turn>model\n"
)


def render_translategemma_prompt(pair: PairRequest, glossary_hint: str | None = None) -> str:
    source = _target_lang_key(pair.source_lang)
    target = _target_lang_key(pair.target_lang)
    glossary_block = f"{glossary_hint}\n" if glossary_hint else ""
    return _TG_PROMPT_TEMPLATE.format(
        source_name=_TARGET_NAME_EN[source],
        source_lang=source,
        target_name=_TARGET_NAME_EN[target],
        target_lang=target,
        glossary_block=glossary_block,
        source_text=pair.source_text,
    )


def build_request_body(
    spec: CandidateSpec, pair: PairRequest, glossary_hint: str | None = None
) -> dict[str, Any]:
    """Streaming request body for one turn on the candidate's native endpoint."""
    if spec.endpoint == "chat":
        return {
            "messages": build_messages(pair, glossary_hint),
            "stream": True,
            "temperature": TEMPERATURE,
            "max_tokens": MAX_TOKENS,
            "cache_prompt": True,
            "stream_options": {"include_usage": True},
        }
    return {
        "prompt": render_translategemma_prompt(pair, glossary_hint),
        "stream": True,
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
        "cache_prompt": True,
        "stream_options": {"include_usage": True},
    }


# --------------------------------------------------------------------------------------
# Streaming helpers
# --------------------------------------------------------------------------------------

_PUNCTUATION: Final[str] = ",.?!;:，。？！；："
_EN_VI_HARD_WORDS: Final[int] = 4
_EN_VI_SOFT_WORDS: Final[int] = 10
_ZH_HARD_CHARS: Final[int] = 6
_ZH_SOFT_CHARS: Final[int] = 14


class IncrementalClauseDetector:
    """Turns streamed MT deltas into the first speakable phrase of one turn.

    A boundary fires as soon as a clause is speakable, whichever comes first:

    * punctuation (``,.?!;:`` plus the full-width set) once the text before it holds
      ``4`` words for ``vi``/``en`` or ``6`` non-space characters for ``zh``;
    * a soft boundary at ``10`` words (``vi``/``en``) or ``14`` non-space characters (``zh``)
      without any punctuation;
    * end of stream via :meth:`finish`, so short utterances always resolve.
    """

    def __init__(self, target_lang: str) -> None:
        self._lang = _target_lang_key(target_lang)
        self._buffer = ""
        self._triggered = False

    @property
    def text(self) -> str:
        return self._buffer

    @property
    def triggered(self) -> bool:
        return self._triggered

    @property
    def _hard_limit(self) -> int:
        return _ZH_HARD_CHARS if self._lang == "zh" else _EN_VI_HARD_WORDS

    @property
    def _soft_limit(self) -> int:
        return _ZH_SOFT_CHARS if self._lang == "zh" else _EN_VI_SOFT_WORDS

    def feed(self, delta: str) -> bool:
        """Append ``delta``; return ``True`` exactly once, when the first phrase is ready."""
        self._buffer += delta
        if self._triggered:
            return False
        if self._has_boundary(self._buffer):
            self._triggered = True
            return True
        return False

    def finish(self) -> bool:
        """End-of-stream flush: a non-empty, not-yet-triggered buffer is speakable."""
        if self._triggered or not self._buffer.strip():
            return False
        self._triggered = True
        return True

    def _has_boundary(self, text: str) -> bool:
        if self._measure(text) >= self._soft_limit:
            return True
        for index, char in enumerate(text):
            if char in _PUNCTUATION and self._measure(text[:index]) >= self._hard_limit:
                return True
        return False

    def _measure(self, text: str) -> int:
        stripped = text.strip()
        if not stripped:
            return 0
        if self._lang == "zh":
            return len("".join(stripped.split()))
        return len(stripped.split())


def _character_ngrams(text: str, size: int) -> Counter[str]:
    return Counter(text[index : index + size] for index in range(len(text) - size + 1))


def _normalise_for_chrf(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).lower().split())


def compute_chrf(reference: str, hypothesis: str, max_n: int = 6, beta: float = 2.0) -> float:
    """Standard chrF (character n-gram F-beta) in ``[0.0, 100.0]``, language agnostic.

    Precision/recall are averaged over every n-gram order ``1..max_n`` that both sides can
    produce, then combined with ``beta = 2.0`` (recall weighted higher, as in sacreBLEU).
    An empty side scores ``0.0``; identical non-empty strings score ``100.0``.
    """
    if max_n < 1:
        raise ValueError(f"max_n must be at least 1, got {max_n}")
    if beta <= 0.0:
        raise ValueError(f"beta must be greater than 0, got {beta}")
    ref = _normalise_for_chrf(reference)
    hyp = _normalise_for_chrf(hypothesis)
    if not ref or not hyp:
        return 0.0
    precisions: list[float] = []
    recalls: list[float] = []
    for size in range(1, max_n + 1):
        ref_counts = _character_ngrams(ref, size)
        hyp_counts = _character_ngrams(hyp, size)
        ref_total = sum(ref_counts.values())
        hyp_total = sum(hyp_counts.values())
        if ref_total == 0 or hyp_total == 0:
            continue
        matches = sum((ref_counts & hyp_counts).values())
        precisions.append(matches / hyp_total)
        recalls.append(matches / ref_total)
    if not precisions:
        return 0.0
    precision = statistics.fmean(precisions)
    recall = statistics.fmean(recalls)
    if precision + recall <= 0.0:
        return 0.0
    beta_squared = beta * beta
    score = (1.0 + beta_squared) * precision * recall / (beta_squared * precision + recall)
    return round(100.0 * score, 4)


_THINK_MARKERS: Final[tuple[str, ...]] = ("<think", "</think", "＜think", "<|think")
_META_LEAK_MARKERS: Final[tuple[str, ...]] = (
    "here is",
    "translation:",
    "dưới đây là",
    "bản dịch:",
    "翻译如下",
    "译文如下",
    "以下是翻译",
)
_CJK_RANGES: Final[tuple[tuple[int, int], ...]] = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0x20000, 0x2FA1F),
)
_EN_VI_MAX_CJK_SHARE: Final[float] = 0.30


def _cjk_count(text: str) -> int:
    return sum(
        1 for char in text if any(low <= ord(char) <= high for low, high in _CJK_RANGES)
    )


def check_translation_cleanliness(text: str, target_lang: str) -> dict[str, bool]:
    """Meeting-grade output guards for one MT turn (no thinking blocks, no meta commentary)."""
    lang = _target_lang_key(target_lang)
    stripped = text.strip()
    lowered = stripped.lower()
    compact = "".join(stripped.split())
    cjk = _cjk_count(compact)
    if lang == "zh":
        script_ok = cjk > 0
    else:
        script_ok = bool(compact) and cjk / len(compact) <= _EN_VI_MAX_CJK_SHARE
    return {
        "non_empty": bool(stripped),
        "has_think_tag": any(marker in lowered for marker in _THINK_MARKERS),
        "has_meta_leak": any(marker in lowered for marker in _META_LEAK_MARKERS),
        "target_script_ok": script_ok,
    }


def is_clean(flags: dict[str, bool]) -> bool:
    """Meeting-grade pass: real text, no thinking block, no meta commentary, right script."""
    return (
        flags["non_empty"]
        and not flags["has_think_tag"]
        and not flags["has_meta_leak"]
        and flags["target_script_ok"]
    )


def preserved_terms(source_text: str, output_text: str) -> dict[str, bool]:
    """Glossary compliance: every term present in the source must survive in the output."""
    source = source_text.lower()
    output = output_text.lower()
    result: dict[str, bool] = {}
    for term, accepted in GLOSSARY_TERMS:
        if term.lower() not in source and not any(form in source for form in accepted):
            continue
        result[term] = any(form in output for form in accepted)
    return result


# --------------------------------------------------------------------------------------
# Candidate resolution
# --------------------------------------------------------------------------------------


class ModelUnavailableError(RuntimeError):
    """Raised when no public GGUF file can be resolved for a candidate."""

    def __init__(self, evidence: list[dict[str, str]]) -> None:
        super().__init__("no usable GGUF repository found")
        self.evidence = evidence


@dataclass(frozen=True, slots=True)
class CandidateSpec:
    key: str
    label: str
    repo_ids: tuple[str, ...]
    gguf_filenames: tuple[str, ...]
    prompt_style: PromptStyle
    endpoint: PromptEndpoint


@dataclass(frozen=True, slots=True)
class ResolvedModel:
    repo_id: str
    revision: str
    filename: str
    path: Path
    size_bytes: int
    sha256: str
    sha256_expected: str | None

    @property
    def sha256_verified(self) -> bool | None:
        if self.sha256_expected is None:
            return None
        return self.sha256_expected.lower() == self.sha256


HY_MT_SPEC: Final[CandidateSpec] = CandidateSpec(
    key="hy_mt_1_5_1_8b_q4",
    label="HY-MT1.5-1.8B (Q4_K_M)",
    repo_ids=("tencent/HY-MT1.5-1.8B-GGUF",),
    gguf_filenames=(
        "HY-MT1.5-1.8B-Q4_K_M.gguf",
        "HY-MT1.5-1.8B-Q5_K_M.gguf",
        "HY-MT1.5-1.8B-Q8_0.gguf",
    ),
    prompt_style="hy_mt",
    endpoint="chat",
)

TRANSLATEGEMMA_SPEC: Final[CandidateSpec] = CandidateSpec(
    key="translategemma_4b_q4",
    label="TranslateGemma-4B (Q4_K_M)",
    repo_ids=(
        "google/translategemma-4b-it-GGUF",
        "mradermacher/translategemma-4b-it-GGUF",
        "bullerwins/translategemma-4b-it-GGUF",
    ),
    gguf_filenames=(
        "translategemma-4b-it.Q4_K_M.gguf",
        "translategemma-4b-it-Q4_K_M.gguf",
        "translategemma-4b-it.Q4_K_S.gguf",
        "translategemma-4b-it-Q4_K_S.gguf",
    ),
    prompt_style="translategemma",
    endpoint="completions",
)

CANDIDATE_SPECS: Final[dict[str, CandidateSpec]] = {
    "hy-mt": HY_MT_SPEC,
    "translategemma": TRANSLATEGEMMA_SPEC,
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_SHA256_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_model(spec: CandidateSpec, models_dir: Path = MODELS_DIR) -> ResolvedModel:
    """Probe the candidate's repositories and return the pinned local GGUF description."""
    api = HfApi()
    evidence: list[dict[str, str]] = []
    models_dir.mkdir(parents=True, exist_ok=True)
    for repo_id in spec.repo_ids:
        try:
            info = api.model_info(repo_id, files_metadata=True)
        except Exception as exc:  # noqa: BLE001 - every probe outcome is recorded verbatim
            evidence.append({"repo_id": repo_id, "error": f"{type(exc).__name__}: {exc}"[:300]})
            continue
        if info.gated not in (False, None):
            evidence.append({"repo_id": repo_id, "error": f"gated={info.gated}"})
            continue
        siblings = {sibling.rfilename: sibling for sibling in info.siblings}
        for filename in spec.gguf_filenames:
            sibling = siblings.get(filename)
            if sibling is None:
                continue
            path = models_dir / filename
            if not path.is_file():
                _LOGGER.info("Downloading %s/%s into %s", repo_id, filename, models_dir)
                hf_hub_download(
                    repo_id=repo_id,
                    filename=filename,
                    local_dir=str(models_dir),
                    cache_dir=str(HF_CACHE_DIR),
                )
            expected = sibling.lfs.sha256 if sibling.lfs is not None else None
            resolved = ResolvedModel(
                repo_id=repo_id,
                revision=info.sha,
                filename=filename,
                path=path,
                size_bytes=path.stat().st_size,
                sha256=sha256_file(path),
                sha256_expected=expected,
            )
            if resolved.sha256_verified is False:
                raise RuntimeError(
                    f"{filename} checksum mismatch: expected {expected}, got {resolved.sha256}"
                )
            return resolved
        evidence.append(
            {"repo_id": repo_id, "error": f"no GGUF among {list(spec.gguf_filenames)}"}
        )
    raise ModelUnavailableError(evidence)


# --------------------------------------------------------------------------------------
# llama-server lifecycle
# --------------------------------------------------------------------------------------


def find_llama_server_pids() -> list[int]:
    """PIDs of every live ``llama-server.exe`` process on this machine."""
    pids: list[int] = []
    for process in psutil.process_iter(["name"]):
        try:
            name = process.info.get("name") or ""
            if name.lower() == "llama-server.exe":
                pids.append(process.pid)
        except psutil.Error:
            continue
    return sorted(pids)


class LlamaServer:
    """One isolated ``llama-server.exe`` process bound to ``127.0.0.1:<port>``."""

    def __init__(
        self,
        executable: Path,
        model_path: Path,
        port: int,
        ctx_size: int = 1024,
        n_gpu_layers: int = 99,
        parallel: int = 1,
        cache_reuse: int = 256,
        flash_attn: str = "on",
    ) -> None:
        self._executable = executable
        self._model_path = model_path
        self._port = port
        self._ctx_size = ctx_size
        self._n_gpu_layers = n_gpu_layers
        self._parallel = parallel
        self._cache_reuse = cache_reuse
        self._flash_attn = flash_attn
        self._process: subprocess.Popen[bytes] | None = None
        self._log_path: Path | None = None
        self._log_handle: Any = None

    @property
    def port(self) -> int:
        return self._port

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def command(self) -> list[str]:
        return [
            str(self._executable),
            "--model",
            str(self._model_path),
            "--host",
            "127.0.0.1",
            "--port",
            str(self._port),
            "--ctx-size",
            str(self._ctx_size),
            "--n-gpu-layers",
            str(self._n_gpu_layers),
            "--parallel",
            str(self._parallel),
            "--cache-reuse",
            str(self._cache_reuse),
            "--flash-attn",
            self._flash_attn,
        ]

    async def start(self, client: httpx.AsyncClient) -> None:
        """Launch the server and block until ``GET /health`` answers ``200``."""
        if not self._executable.is_file():
            raise FileNotFoundError(f"llama-server binary not found: {self._executable}")
        if await self._port_already_serving(client):
            raise RuntimeError(f"port {self._port} already answers /health before launch")
        handle = tempfile.NamedTemporaryFile(  # noqa: SIM115 - lifetime spans the server run
            prefix=f"v2v-mt-bench-{self._port}-",
            suffix=".log",
            delete=False,
        )
        self._log_path = Path(handle.name)
        self._log_handle = handle
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        self._process = subprocess.Popen(
            self.command(),
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
            creationflags=creation_flags,
        )
        deadline = time.monotonic() + HEALTH_TIMEOUT_S
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                raise RuntimeError(
                    f"llama-server exited with {self._process.returncode} during startup: "
                    f"{self._log_tail()}"
                )
            try:
                response = await client.get(f"{self.base_url}/health", timeout=2.0)
            except httpx.HTTPError:
                await asyncio.sleep(HEALTH_POLL_S)
                continue
            if response.status_code == 200:
                return
            await asyncio.sleep(HEALTH_POLL_S)
        raise RuntimeError(
            f"llama-server did not become healthy within {HEALTH_TIMEOUT_S:.0f} s: "
            f"{self._log_tail()}"
        )

    async def stop(self) -> dict[str, Any]:
        """Terminate the child (kill after the grace period), then verify it is gone."""
        process = self._process
        outcome: dict[str, Any] = {
            "stop_method": "not_started",
            "returncode": None,
            "residual_llama_server_pids": [],
        }
        try:
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                    try:
                        await asyncio.to_thread(process.wait, STOP_GRACE_S)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        await asyncio.to_thread(process.wait, STOP_KILL_WAIT_S)
                        outcome["stop_method"] = "kill"
                    else:
                        outcome["stop_method"] = "terminate"
                else:
                    outcome["stop_method"] = "already_exited"
                outcome["returncode"] = process.returncode
        finally:
            self._process = None
            handle = self._log_handle
            self._log_handle = None
            if handle is not None:
                handle.close()
            log_path = self._log_path
            self._log_path = None
            if log_path is not None:
                log_path.unlink(missing_ok=True)
        outcome["residual_llama_server_pids"] = find_llama_server_pids()
        return outcome

    async def _port_already_serving(self, client: httpx.AsyncClient) -> bool:
        try:
            response = await client.get(f"{self.base_url}/health", timeout=1.0)
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    def _log_tail(self) -> str:
        if self._log_path is None or not self._log_path.is_file():
            return "<no log>"
        text = self._log_path.read_text(encoding="utf-8", errors="replace")
        return text[-LOG_TAIL_CHARS:]


def measure_baseline_vram_mb() -> float:
    """Sample GPU memory once before any candidate process exists."""
    with VramPeakMonitor(
        vram_budget_mb=SYSTEM_VRAM_BUDGET_MB, interval_s=VRAM_SAMPLE_INTERVAL_S
    ) as monitor:
        time.sleep(0.1)
        return monitor.summary().baseline_vram_mb


async def wait_for_vram_release(
    baseline_mb: float, timeout_s: float = VRAM_RETURN_TIMEOUT_S
) -> dict[str, Any]:
    """Poll NVML until the freed VRAM returns to ``baseline + 24 MB``."""
    from app.core.telemetry import HardwareTelemetryCollector

    collector = HardwareTelemetryCollector(vram_budget_mb=SYSTEM_VRAM_BUDGET_MB)
    started = time.monotonic()
    final_mb = baseline_mb
    try:
        while True:
            final_mb = collector.snapshot().vram_used_mb
            elapsed = time.monotonic() - started
            if final_mb <= baseline_mb + VRAM_RETURN_TOLERANCE_MB:
                return {
                    "released": True,
                    "waited_ms": round(elapsed * 1000.0, 1),
                    "baseline_vram_mb": baseline_mb,
                    "final_vram_mb": final_mb,
                }
            if elapsed >= timeout_s:
                return {
                    "released": False,
                    "waited_ms": round(elapsed * 1000.0, 1),
                    "baseline_vram_mb": baseline_mb,
                    "final_vram_mb": final_mb,
                }
            await asyncio.sleep(0.25)
    finally:
        collector.close()


# --------------------------------------------------------------------------------------
# Pair matrix and per-turn measurement
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PairRequest:
    pair_id: str
    clip_id: str
    direction: str
    source_lang: str
    target_lang: str
    source_text: str
    reference: str


def build_pairs(clips: Sequence[GoldenClip]) -> list[PairRequest]:
    """All directed translation pairs of the Golden manifest, grouped by direction."""
    pairs: list[PairRequest] = []
    for clip in clips:
        if clip.category != "speech":
            continue
        for target_lang in _TARGET_ORDER:
            if target_lang == clip.source_lang:
                continue
            reference = clip.references.get(target_lang)
            if reference is None:
                raise ValueError(f"{clip.clip_id} has no '{target_lang}' reference translation")
            pairs.append(
                PairRequest(
                    pair_id=f"{clip.clip_id}->{target_lang}",
                    clip_id=clip.clip_id,
                    direction=f"{clip.source_lang}->{target_lang}",
                    source_lang=clip.source_lang,
                    target_lang=target_lang,
                    source_text=clip.text,
                    reference=reference,
                )
            )
    pairs.sort(key=lambda pair: (DIRECTION_ORDER.index(pair.direction), pair.clip_id))
    return pairs


@dataclass(slots=True)
class PairMeasurement:
    pair_id: str
    clip_id: str
    direction: str
    source_lang: str
    target_lang: str
    source_chars: int
    reference_chars: int
    output_text: str
    output_chars: int
    output_tokens: int
    prompt_tokens: int
    cache_n: int
    ttft_ms: float
    first_phrase_ms: float
    total_ms: float
    tokens_per_sec: float
    chrf: float
    first_phrase_from_flush: bool
    cleanliness: dict[str, bool]


def _sse_payload(line: str) -> str | None:
    if not line.startswith("data:"):
        return None
    return line[len("data:") :].strip()


async def translate_pair(
    client: httpx.AsyncClient,
    base_url: str,
    spec: CandidateSpec,
    pair: PairRequest,
    glossary_hint: str | None = None,
) -> PairMeasurement:
    """Stream one translation turn and measure TTFT, first speakable phrase and total time."""
    detector = IncrementalClauseDetector(pair.target_lang)
    body = build_request_body(spec, pair, glossary_hint)
    endpoint = "/v1/chat/completions" if spec.endpoint == "chat" else "/v1/completions"
    started = time.perf_counter()
    ttft_ms: float | None = None
    first_phrase_ms: float | None = None
    from_flush = False
    deltas: list[str] = []
    timings: dict[str, Any] = {}
    usage: dict[str, Any] = {}

    async with client.stream(
        "POST", f"{base_url}{endpoint}", json=body
    ) as response:
        if response.status_code != 200:
            detail = (await response.aread()).decode("utf-8", errors="replace")
            raise RuntimeError(
                f"{pair.pair_id}: HTTP {response.status_code} from llama-server: {detail[:500]}"
            )
        async for line in response.aiter_lines():
            payload = _sse_payload(line)
            if payload is None or payload == "[DONE]" or not payload:
                continue
            chunk = json.loads(payload)
            if chunk.get("timings"):
                timings = chunk["timings"]
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices", []):
                if spec.endpoint == "chat":
                    content = (choice.get("delta") or {}).get("content")
                else:
                    content = choice.get("text")
                if not content:
                    continue
                now = time.perf_counter()
                if ttft_ms is None:
                    ttft_ms = (now - started) * 1000.0
                deltas.append(content)
                if first_phrase_ms is None and detector.feed(content):
                    first_phrase_ms = (now - started) * 1000.0

    total_ms = (time.perf_counter() - started) * 1000.0
    if first_phrase_ms is None and detector.finish():
        first_phrase_ms = total_ms
        from_flush = True
    if ttft_ms is None:
        ttft_ms = total_ms

    output_text = "".join(deltas).strip()
    output_tokens = int(timings.get("predicted_n") or usage.get("completion_tokens") or 0)
    if timings.get("predicted_per_second"):
        tokens_per_sec = float(timings["predicted_per_second"])
    elif output_tokens > 0 and total_ms > ttft_ms:
        tokens_per_sec = output_tokens / ((total_ms - ttft_ms) / 1000.0)
    else:
        tokens_per_sec = 0.0

    return PairMeasurement(
        pair_id=pair.pair_id,
        clip_id=pair.clip_id,
        direction=pair.direction,
        source_lang=pair.source_lang,
        target_lang=pair.target_lang,
        source_chars=len(pair.source_text),
        reference_chars=len(pair.reference),
        output_text=output_text,
        output_chars=len(output_text),
        output_tokens=output_tokens,
        prompt_tokens=int(timings.get("prompt_n") or 0),
        cache_n=int(timings.get("cache_n") or 0),
        ttft_ms=round(ttft_ms, 2),
        first_phrase_ms=round(first_phrase_ms or total_ms, 2),
        total_ms=round(total_ms, 2),
        tokens_per_sec=round(tokens_per_sec, 2),
        chrf=compute_chrf(pair.reference, output_text),
        first_phrase_from_flush=from_flush,
        cleanliness=check_translation_cleanliness(output_text, pair.target_lang),
    )


# --------------------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------------------


def _latency_block(values: Sequence[float]) -> dict[str, Any]:
    stats: LatencyStats = compute_percentiles(values)
    block = asdict(stats)
    return {
        "count": block["count"],
        "min_ms": round(block["min_ms"], 3),
        "mean_ms": round(block["mean_ms"], 3),
        "p50_ms": round(block["p50_ms"], 3),
        "p95_ms": round(block["p95_ms"], 3),
        "max_ms": round(block["max_ms"], 3),
    }


def aggregate_measurements(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Summary block for a set of per-pair rows (overall or one direction)."""
    if not rows:
        raise ValueError("cannot aggregate an empty measurement set")
    ttft = [float(row["ttft_ms"]) for row in rows]
    first_phrase = [float(row["first_phrase_ms"]) for row in rows]
    total = [float(row["total_ms"]) for row in rows]
    tokens = [float(row["tokens_per_sec"]) for row in rows]
    cache_counts = [int(row["cache_n"]) for row in rows]
    clean = [is_clean(dict(row["cleanliness"])) for row in rows]
    return {
        "turns": len(rows),
        "ttft_ms": _latency_block(ttft),
        "first_phrase_ms": _latency_block(first_phrase),
        "total_ms": _latency_block(total),
        "tokens_per_sec": {
            "mean": round(statistics.fmean(tokens), 2),
            "p50": round(statistics.median(tokens), 2),
        },
        "mean_chrf": round(statistics.fmean(float(row["chrf"]) for row in rows), 4),
        "kv_cache_hit_rate": round(
            sum(1 for count in cache_counts if count > 0) / len(cache_counts), 4
        ),
        "mean_cache_n": round(statistics.fmean(cache_counts), 2),
        "clean_rate": round(sum(1 for flag in clean if flag) / len(clean), 4),
    }


def summarise_candidate(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    directions: dict[str, dict[str, Any]] = {}
    for direction in DIRECTION_ORDER:
        subset = [row for row in rows if row["direction"] == direction]
        if subset:
            directions[direction] = aggregate_measurements(subset)
    return {
        "overall": aggregate_measurements(rows),
        "per_direction": directions,
    }


def _glossary_probe(
    baseline_rows: Sequence[dict[str, Any]], probe_rows: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    baseline_by_pair = {row["pair_id"]: row for row in baseline_rows}
    entries: list[dict[str, Any]] = []
    all_terms: dict[str, bool] = {}
    deltas: list[float] = []
    for row in probe_rows:
        terms = preserved_terms(row["source_text"], row["output_text"])
        all_terms.update(terms)
        baseline = baseline_by_pair.get(row["pair_id"])
        delta = None if baseline is None else round(row["total_ms"] - baseline["total_ms"], 2)
        if delta is not None:
            deltas.append(delta)
        entries.append(
            {
                "pair_id": row["pair_id"],
                "target_lang": row["target_lang"],
                "output_text": row["output_text"],
                "terms_evaluated": terms,
                "terms_preserved": sum(1 for value in terms.values() if value),
                "term_preservation_rate": (
                    round(sum(1 for value in terms.values() if value) / len(terms), 4)
                    if terms
                    else 0.0
                ),
                "ttft_ms": row["ttft_ms"],
                "first_phrase_ms": row["first_phrase_ms"],
                "total_ms": row["total_ms"],
                "total_ms_delta_vs_plain": delta,
            }
        )
    preservation = [entry["term_preservation_rate"] for entry in entries]
    return {
        "pairs": entries,
        "terms": [term for term, _ in GLOSSARY_TERMS],
        "term_preservation_rate": round(statistics.fmean(preservation), 4) if entries else 0.0,
        "terms_all_preserved": all(all_terms.values()) if all_terms else False,
        "latency_delta_total_ms": {
            "mean": round(statistics.fmean(deltas), 2) if deltas else 0.0,
            "p50": round(statistics.median(deltas), 2) if deltas else 0.0,
        },
    }


def build_comparison(candidates: dict[str, dict[str, Any]]) -> dict[str, Any]:
    measured = {
        key: block for key, block in candidates.items() if block.get("status") == "ok"
    }
    if not measured:
        return {
            "recommended_candidate": None,
            "rationale": "No candidate reached status 'ok'; see per-candidate probe evidence.",
        }

    def rank(item: tuple[str, dict[str, Any]]) -> tuple[int, float, float]:
        key, block = item
        resources = block["resources"]
        fits_mt_budget = bool(resources["within_budget"])
        overall = block["overall"]
        return (
            0 if fits_mt_budget else 1,
            -float(overall["mean_chrf"]),
            float(overall["first_phrase_ms"]["p95_ms"]),
        )

    recommended_key = min(measured.items(), key=rank)[0]
    phrases = []
    for block in measured.values():
        resources = block["resources"]
        overall = block["overall"]
        phrases.append(
            f"{block['label']}: chrF {overall['mean_chrf']:.2f}, first-phrase p50/p95 "
            f"{overall['first_phrase_ms']['p50_ms']:.0f}/"
            f"{overall['first_phrase_ms']['p95_ms']:.0f} ms, "
            f"peak VRAM {resources['peak_vram_mb']:.0f} MB, "
            f"clean rate {overall['clean_rate']:.2f}"
        )
    return {
        "recommended_candidate": recommended_key,
        "rationale": (
            "Ranked by MT VRAM budget fit, then mean chrF, then first-phrase p95. "
            + " | ".join(phrases)
        ),
    }


# --------------------------------------------------------------------------------------
# Benchmark orchestration
# --------------------------------------------------------------------------------------


def _prompt_template_record(spec: CandidateSpec) -> dict[str, Any]:
    if spec.prompt_style == "hy_mt":
        return {
            "style": "hy_mt",
            "endpoint": "/v1/chat/completions",
            "system_prompt": STATIC_SYSTEM_PROMPT,
            "user_template_zh_pairs": _HY_PROMPT_ZH + "\n\n{source_text}",
            "user_template_other_pairs": _HY_PROMPT_EN + "\n\n{source_text}",
        }
    return {
        "style": "translategemma",
        "endpoint": "/v1/completions",
        "system_prompt": None,
        "prompt_template": _TG_PROMPT_TEMPLATE,
        "note": (
            "GGUF chat template rendered client-side: llama.cpp's OpenAI message parser drops "
            "the template's source_lang_code/target_lang_code content fields, so the exact "
            "rendered prompt is sent to /v1/completions instead."
        ),
    }


async def _collect_props(client: httpx.AsyncClient, base_url: str) -> dict[str, Any]:
    response = await client.get(f"{base_url}/props", timeout=10.0)
    response.raise_for_status()
    payload = response.json()
    template = payload.get("chat_template") or ""
    return {
        "chat_template": template,
        "chat_template_sha256": hashlib.sha256(template.encode("utf-8")).hexdigest(),
        "chat_template_chars": len(template),
        "n_ctx": payload.get("default_generation_settings", {}).get("n_ctx"),
        "total_slots": payload.get("total_slots"),
        "build_info": payload.get("build_info"),
    }


async def run_candidate(
    spec: CandidateSpec, clips: Sequence[GoldenClip], port: int, baseline_vram_mb: float
) -> dict[str, Any]:
    """Resolve, launch, warm up, measure and tear down one candidate (fully isolated)."""
    try:
        model = resolve_model(spec)
    except ModelUnavailableError as exc:
        _LOGGER.warning("%s unavailable: %s", spec.key, exc.evidence)
        return {
            "status": "skipped_unavailable",
            "label": spec.label,
            "prompt_style": spec.prompt_style,
            "probe_evidence": exc.evidence,
            "prompt_templates": _prompt_template_record(spec),
        }

    pairs = build_pairs(clips)
    if len(pairs) != 48:
        raise ValueError(f"expected 48 translation pairs, got {len(pairs)}")

    server = LlamaServer(LLAMA_SERVER_PATH, model.path, port)
    started_at = time.perf_counter()
    summary: ResourceSummary | None = None
    props: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    probe_rows: list[dict[str, Any]] = []
    glossary_hint: str | None = None
    warmup_texts: list[str] = []

    _LOGGER.info(
        "[%s] %s (%s, %s bytes) on port %d",
        spec.key,
        model.repo_id,
        model.filename,
        model.size_bytes,
        port,
    )
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_S) as client:
        try:
            with VramPeakMonitor(
                vram_budget_mb=MT_VRAM_BUDGET_MB, interval_s=VRAM_SAMPLE_INTERVAL_S
            ) as monitor:
                await server.start(client)
                props = await _collect_props(client, server.base_url)
                for pair in pairs[:WARMUP_TURNS]:
                    warmup = await translate_pair(client, server.base_url, spec, pair)
                    warmup_texts.append(warmup.output_text)
                for pair in pairs:
                    rows.append(
                        asdict(await translate_pair(client, server.base_url, spec, pair))
                    )
                probe_pairs = [pair for pair in pairs if pair.clip_id in GLOSSARY_CLIP_IDS]
                for pair in probe_pairs:
                    glossary_hint = build_glossary_hint(
                        pair.target_lang, pair.source_lang, spec.prompt_style
                    )
                    measurement = await translate_pair(
                        client, server.base_url, spec, pair, glossary_hint=glossary_hint
                    )
                    probe_row = asdict(measurement)
                    probe_row["source_text"] = pair.source_text
                    probe_rows.append(probe_row)
                summary = monitor.summary()
        finally:
            isolation = await server.stop()
            release = await wait_for_vram_release(baseline_vram_mb)

    if summary is None:
        raise RuntimeError(f"[{spec.key}] VRAM monitor summary missing")

    rows_for_glossary = [dict(row) for row in rows]
    for row, pair in zip(rows_for_glossary, pairs, strict=True):
        row["source_text"] = pair.source_text

    aggregates = summarise_candidate(rows)
    if glossary_hint is None and pairs:
        glossary_hint = build_glossary_hint(
            pairs[0].target_lang, pairs[0].source_lang, spec.prompt_style
        )

    return {
        "status": "ok",
        "label": spec.label,
        "prompt_style": spec.prompt_style,
        "model_repo": model.repo_id,
        "model_revision": model.revision,
        "gguf_filename": model.filename,
        "model_path": model.path,
        "size_bytes": model.size_bytes,
        "sha256": model.sha256,
        "sha256_verified": model.sha256_verified,
        "server": {
            "executable": LLAMA_SERVER_PATH,
            "command": server.command(),
            "props": props,
        },
        "prompt_templates": _prompt_template_record(spec),
        "generation": {
            "temperature": TEMPERATURE,
            "max_tokens": MAX_TOKENS,
            "cache_prompt": True,
            "stream": True,
        },
        "warmup_turns": WARMUP_TURNS,
        "warmup_outputs": warmup_texts,
        "resources": asdict(summary),
        "wall_time_s": round(time.perf_counter() - started_at, 2),
        "overall": aggregates["overall"],
        "per_direction": aggregates["per_direction"],
        "glossary_probe": {
            "clip_ids": list(GLOSSARY_CLIP_IDS),
            "injected_hint": glossary_hint,
            **_glossary_probe(rows_for_glossary, probe_rows),
        },
        "per_pair": rows,
        "process_isolation": {
            **isolation,
            "vram_release": release,
        },
    }


def _validate_clips(clips: Sequence[GoldenClip]) -> list[GoldenClip]:
    speech = [clip for clip in clips if clip.category == "speech"]
    counts = Counter(clip.source_lang for clip in speech)
    for lang in _SUPPORTED_LANGS:
        if counts[lang] != 8:
            raise ValueError(f"expected 8 '{lang}' speech clips, got {counts[lang]}")
    return speech


async def run_benchmark(args: argparse.Namespace) -> dict[str, Any]:
    manifest_path = Path(args.manifest)
    clips = _validate_clips(load_golden_manifest(manifest_path))
    specs = (
        [CANDIDATE_SPECS[args.candidate]]
        if args.candidate != "all"
        else [HY_MT_SPEC, TRANSLATEGEMMA_SPEC]
    )
    baseline_vram_mb = measure_baseline_vram_mb()
    _LOGGER.info("Baseline VRAM before candidates: %.2f MB", baseline_vram_mb)

    candidates: dict[str, dict[str, Any]] = {}
    for spec in specs:
        candidates[spec.key] = await run_candidate(spec, clips, args.port, baseline_vram_mb)

    payload: dict[str, Any] = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "gpu": "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
        "mt_vram_budget_mb": MT_VRAM_BUDGET_MB,
        "system_vram_budget_mb": SYSTEM_VRAM_BUDGET_MB,
        "manifest": manifest_path,
        "benchmark_script_sha256": sha256_file(SCRIPT_PATH),
        "parent_baseline_vram_mb": baseline_vram_mb,
        "llama_server_path": LLAMA_SERVER_PATH,
        "candidates": candidates,
        "comparison_summary": build_comparison(candidates),
    }
    output_path = Path(args.output)
    write_benchmark_report(output_path, payload)
    _LOGGER.info("Wrote %s", output_path)
    _print_summary(payload)
    return payload


def _print_summary(payload: dict[str, Any]) -> None:
    for key, block in payload["candidates"].items():
        if block.get("status") != "ok":
            print(f"[{key}] status={block.get('status')} candidate not measured")
            continue
        overall = block["overall"]
        resources = block["resources"]
        print(
            f"[{key}] turns={overall['turns']} peak_vram={resources['peak_vram_mb']:.0f}MB "
            f"delta={resources['delta_vram_mb']:.0f}MB "
            f"ttft p50/p95={overall['ttft_ms']['p50_ms']:.0f}/{overall['ttft_ms']['p95_ms']:.0f}ms "
            f"first_phrase p50/p95={overall['first_phrase_ms']['p50_ms']:.0f}/"
            f"{overall['first_phrase_ms']['p95_ms']:.0f}ms "
            f"chrF={overall['mean_chrf']:.2f} clean={overall['clean_rate']:.2f} "
            f"cache_hit={overall['kv_cache_hit_rate']:.2f}"
        )
    comparison = payload["comparison_summary"]
    print(f"recommended={comparison['recommended_candidate']}")
    pids = find_llama_server_pids()
    print(f"residual_llama_server_pids={pids}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="P1-T03 GPU machine-translation benchmark")
    parser.add_argument(
        "--candidate",
        choices=("hy-mt", "translategemma", "all"),
        default="all",
        help="candidate to benchmark (default: all)",
    )
    parser.add_argument("--manifest", type=Path, default=MANIFEST_PATH)
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    parser.add_argument("--port", type=int, default=8081)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    args = build_arg_parser().parse_args(argv)
    asyncio.run(run_benchmark(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
