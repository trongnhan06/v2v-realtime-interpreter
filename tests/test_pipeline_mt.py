"""Unit, SSE/mock-transport, Job-Object and live-GPU tests for the MT layer (P3-T03).

The deterministic cases never touch the GPU: ``FakePopen`` + injected job and
health seams cover the full server lifecycle, and ``httpx.MockTransport``
covers SSE token parsing, cache counters, reconnect and cancellation. Two live
tests do use the real machine: one kills a real child through
``WindowsJobObject`` (zero-zombie proof without ``terminate()``), the other
launches the actual ``llama-server.exe`` + ``HY-MT1.5-1.8B-Q4_K_M.gguf`` under
``VramPeakMonitor(1800 MB)`` and translates ``en->vi`` then ``vi->en``.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_pipeline_mt.py -v
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import psutil
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.core.schemas import LanguageCode  # noqa: E402
from app.pipeline.mt_client import (  # noqa: E402
    STATIC_SYSTEM_PROMPT,
    LlamaMtClient,
    MtTranslationError,
    build_mt_messages,
    strip_prompt_leakage,
)
from app.pipeline.mt_server import (  # noqa: E402
    LlamaServerConfig,
    LlamaServerError,
    LlamaServerManager,
    WindowsJobObject,
)

LLAMA_SERVER_BIN = REPO_ROOT / "models" / "llama-bin" / "llama-server.exe"
MT_MODEL_PATH = REPO_ROOT / "models" / "mt" / "HY-MT1.5-1.8B-Q4_K_M.gguf"

EN_CLAUSE = "Good morning, everyone. Thanks for joining."
VI_CLAUSE = "Chào mọi người, chúng ta bắt đầu cuộc họp nhé."


class FakePopen:
    """Deterministic ``Popen`` double for the lifecycle tests."""

    def __init__(
        self, *, returncode: int | None = None, pid: int = 424_242, wait_times_out: bool = False
    ) -> None:
        self._returncode = returncode
        self.pid = pid
        self.terminate_calls = 0
        self.kill_calls = 0
        self.wait_calls: list[float | None] = []
        self._wait_times_out = wait_times_out

    def poll(self) -> int | None:
        return self._returncode

    def terminate(self) -> None:
        self.terminate_calls += 1
        if self._returncode is None:
            self._returncode = 0

    def kill(self) -> None:
        self.kill_calls += 1
        self._returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        self.wait_calls.append(timeout)
        if self._wait_times_out:
            self._wait_times_out = False
            raise subprocess.TimeoutExpired(cmd="llama-server", timeout=timeout)
        if self._returncode is None:
            self._returncode = 0
        return self._returncode

    def crash(self) -> None:
        self._returncode = 1


class FakeJob:
    """``WindowsJobObject`` double that records assignment and close order."""

    def __init__(self, *, assign_result: bool = True) -> None:
        self.assign_result = assign_result
        self.assign_calls: list[Any] = []
        self.close_calls = 0

    def assign(self, target: Any) -> bool:
        self.assign_calls.append(target)
        return self.assign_result

    def close(self) -> None:
        self.close_calls += 1


class StubServerManager:
    """Minimal ``ensure_running`` seam for the reconnect tests."""

    def __init__(self) -> None:
        self.ensure_calls = 0

    async def ensure_running(self) -> bool:
        self.ensure_calls += 1
        return True


def _make_config(tmp_path: Path, **overrides: Any) -> LlamaServerConfig:
    executable = tmp_path / "llama-server.exe"
    executable.write_bytes(b"MZ")
    model = tmp_path / "HY-MT1.5-1.8B-Q4_K_M.gguf"
    model.write_bytes(b"GGUF")
    params: dict[str, Any] = {
        "executable_path": executable,
        "model_path": model,
        "port": 18_081,
        "health_timeout_s": 0.5,
        "health_poll_s": 0.01,
        "log_path": tmp_path / "llama-server.log",
    }
    params.update(overrides)
    return LlamaServerConfig(**params)


def _health_client(status_code: int = 200) -> httpx.AsyncClient:
    transport = httpx.MockTransport(lambda request: httpx.Response(status_code))
    return httpx.AsyncClient(transport=transport, timeout=2.0)


def _sse_body(chunks: list[dict[str, Any]]) -> bytes:
    lines = [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode("utf-8")


def _sse_client(chunks: list[dict[str, Any]]) -> httpx.AsyncClient:
    body = _sse_body(chunks)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    return httpx.AsyncClient(transport=transport)


def _llama_server_pids() -> list[int]:
    pids: list[int] = []
    for proc in psutil.process_iter(["pid", "name"]):
        name = proc.info.get("name") or ""
        if name.lower() == "llama-server.exe":
            pids.append(int(proc.info["pid"]))
    return pids


# --------------------------------------------------------------------------------------
# Prompt construction
# --------------------------------------------------------------------------------------


def test_build_messages_static_system_prompt_and_english_instruction() -> None:
    messages = build_mt_messages("  Hello world.  ", "vi")
    assert len(messages) == 2
    assert messages[0] == {"role": "system", "content": STATIC_SYSTEM_PROMPT}
    assert messages[1]["role"] == "user"
    assert messages[1]["content"].startswith(
        "Translate the following segment into Vietnamese, without additional explanation."
    )
    assert messages[1]["content"].endswith("\nHello world.")

    enum_messages = build_mt_messages("Hello world.", LanguageCode.EN)
    assert enum_messages[0] == messages[0]
    assert "into English" in enum_messages[1]["content"]


def test_build_messages_uses_chinese_instruction_for_zh() -> None:
    messages = build_mt_messages("Hello world.", "zh")
    assert "将以下文本翻译为中文" in messages[1]["content"]
    assert messages[1]["content"].endswith("\nHello world.")


def test_build_messages_uses_native_multi_turn_context() -> None:
    instruction = (
        "Translate the following segment into Vietnamese, without additional explanation."
    )
    messages = build_mt_messages(
        "Please confirm the API gateway change.",
        "vi",
        context_turns=(
            ("We discussed SLA.", "Chúng tôi đã thảo luận về SLA."),
            ("The launch is Friday.", "Buổi ra mắt là vào thứ Sáu."),
        ),
        glossary_block="API gateway -> cổng API",
    )
    assert messages[0] == {"role": "system", "content": STATIC_SYSTEM_PROMPT}
    assert [message["role"] for message in messages] == [
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]
    assert messages[1]["content"] == f"{instruction}\n\nWe discussed SLA."
    assert messages[2]["content"] == "Chúng tôi đã thảo luận về SLA."
    assert messages[3]["content"] == f"{instruction}\n\nThe launch is Friday."
    assert messages[4]["content"] == "Buổi ra mắt là vào thứ Sáu."
    assert messages[5]["content"].startswith(instruction)
    assert "API gateway -> cổng API" in messages[5]["content"]
    assert messages[5]["content"].endswith("Please confirm the API gateway change.")
    combined = "\n".join(message["content"] for message in messages[1:])
    assert "Translate only the following sentence:" not in combined
    assert "Previous meeting context" not in combined
    assert "reference only, do not translate it" not in combined


def test_build_messages_keeps_only_the_two_newest_context_turns() -> None:
    messages = build_mt_messages(
        "Ship it.",
        "vi",
        context_turns=(
            ("turn one", "lượt một"),
            ("turn two", "lượt hai"),
            ("turn three", "lượt ba"),
        ),
    )
    assert [message["role"] for message in messages] == [
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]
    assert messages[1]["content"].endswith("turn two")
    assert messages[2]["content"] == "lượt hai"
    assert messages[3]["content"].endswith("turn three")


def test_build_messages_caps_native_context_chars() -> None:
    messages = build_mt_messages(
        "Ship it.",
        "vi",
        context_turns=(("a" * 400, "b" * 400), ("short source", "nguồn ngắn")),
    )
    history = messages[1:-1]
    assert len(history) == 2
    assert history[0]["content"].endswith("short source")
    assert history[1]["content"] == "nguồn ngắn"

    within_budget = build_mt_messages(
        "Ship it.",
        "vi",
        context_turns=(("x" * 80, "y" * 80), ("p" * 80, "q" * 80)),
    )
    assert [message["role"] for message in within_budget] == [
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]


def test_legacy_context_block_becomes_multi_turn_history() -> None:
    block = "[en] We agreed on the budget => [vi] Chúng tôi đã thống nhất ngân sách"
    messages = build_mt_messages("Ship it.", "vi", context_block=block)
    assert [message["role"] for message in messages] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    assert messages[1]["content"].endswith("We agreed on the budget")
    assert "=>" not in messages[1]["content"]
    assert messages[2]["content"] == "Chúng tôi đã thống nhất ngân sách"

    junk = build_mt_messages("Ship it.", "vi", context_block="not a context line")
    assert [message["role"] for message in junk] == ["system", "user"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Chỉ cần dịch những câu sau thôi: Xin chào các bạn", "Xin chào các bạn"),
        ("Bản dịch sang tiếng Việt: Chào bạn", "Chào bạn"),
        ("Dịch sang tiếng Anh: Good morning", "Good morning"),
        ("Translation: Hello everyone", "Hello everyone"),
        ("Translate only the following sentence: Good morning", "Good morning"),
        ("翻译结果：你好", "你好"),
        ("译文: 谢谢", "谢谢"),
        ("Hello, translation: is fine", "Hello, translation: is fine"),
        ("Chúng ta bắt đầu nhé", "Chúng ta bắt đầu nhé"),
    ],
)
def test_strip_prompt_leakage_removes_only_leading_instructions(
    text: str, expected: str
) -> None:
    assert strip_prompt_leakage(text) == expected


def test_build_messages_rejects_invalid_input() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        build_mt_messages("   ", "vi")
    with pytest.raises(ValueError, match="Unsupported target language"):
        build_mt_messages("Hello", "auto")
    with pytest.raises(ValueError, match="Unsupported target language"):
        build_mt_messages("Hello", "fr")



# --------------------------------------------------------------------------------------
# Server configuration and command line
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("port", 80),
        ("port", 70_000),
        ("ctx_size", 128),
        ("max_restarts", -1),
    ],
)
def test_server_config_validates_bounds(tmp_path: Path, field: str, value: int) -> None:
    with pytest.raises(ValueError):
        _make_config(tmp_path, **{field: value})


def test_build_command_matches_adr_004(tmp_path: Path) -> None:
    config = _make_config(tmp_path)
    manager = LlamaServerManager(config)
    assert manager.build_command() == [
        str(config.executable_path),
        "--model",
        str(config.model_path),
        "--host",
        "127.0.0.1",
        "--port",
        "18081",
        "--ctx-size",
        "1024",
        "--n-gpu-layers",
        "99",
        "--parallel",
        "1",
        "--cache-reuse",
        "256",
        "--batch-size",
        "512",
        "--ubatch-size",
        "256",
        "--flash-attn",
        "on",
        "--cache-type-k",
        "q8_0",
        "--cache-type-v",
        "q8_0",
    ]
    assert manager.base_url == "http://127.0.0.1:18081"


# --------------------------------------------------------------------------------------
# Server lifecycle (no GPU, injected seams)
# --------------------------------------------------------------------------------------


async def test_start_requires_existing_binary_and_model(tmp_path: Path) -> None:
    missing_binary = LlamaServerConfig(
        executable_path=tmp_path / "absent.exe", model_path=tmp_path / "absent.gguf"
    )
    with pytest.raises(LlamaServerError, match="binary not found"):
        await LlamaServerManager(missing_binary).start()

    executable = tmp_path / "llama-server.exe"
    executable.write_bytes(b"MZ")
    missing_model = LlamaServerConfig(
        executable_path=executable, model_path=tmp_path / "absent.gguf"
    )
    with pytest.raises(LlamaServerError, match="model not found"):
        await LlamaServerManager(missing_model).start()


async def test_start_reports_early_exit_with_log_tail(tmp_path: Path) -> None:
    log_path = tmp_path / "early-exit.log"
    sentinel = "CUDA error: out of memory while loading model"
    log_path.write_text(sentinel + "\n", encoding="utf-8")
    config = _make_config(tmp_path, log_path=log_path)
    job = FakeJob()
    manager = LlamaServerManager(
        config,
        popen_factory=lambda *args, **kwargs: FakePopen(returncode=1),
        job_factory=lambda: job,
    )
    with pytest.raises(LlamaServerError, match="exited with 1") as excinfo:
        await manager.start()
    assert sentinel in str(excinfo.value)
    assert manager.status().running is False
    assert job.close_calls == 1


async def test_start_times_out_when_health_never_ready(tmp_path: Path) -> None:
    config = _make_config(tmp_path, health_timeout_s=0.05, health_poll_s=0.01)
    proc = FakePopen()
    health = _health_client(503)
    job = FakeJob()
    manager = LlamaServerManager(
        config,
        popen_factory=lambda *args, **kwargs: proc,
        health_client=health,
        job_factory=lambda: job,
    )
    try:
        with pytest.raises(LlamaServerError, match="did not become healthy"):
            await manager.start()
    finally:
        await health.aclose()
    assert proc.terminate_calls == 1
    assert job.close_calls == 1


async def test_start_stop_lifecycle_status_and_idempotency(tmp_path: Path) -> None:
    proc = FakePopen()
    health = _health_client(200)
    job = FakeJob()
    manager = LlamaServerManager(
        _make_config(tmp_path),
        popen_factory=lambda *args, **kwargs: proc,
        health_client=health,
        job_factory=lambda: job,
    )
    try:
        await manager.start()
        status = manager.status()
        assert status.running is True
        assert status.ready is True
        assert status.pid == proc.pid
        assert status.job_assigned is True
        assert status.restart_count == 0
        assert status.uptime_s >= 0.0

        await manager.stop()
        stopped = manager.status()
        assert stopped.running is False
        assert stopped.pid is None
        assert proc.terminate_calls == 1
        assert job.close_calls == 1

        await manager.stop()
        assert proc.terminate_calls == 1
        assert job.close_calls == 1
    finally:
        await health.aclose()


async def test_ensure_running_restarts_then_stops_at_quota(tmp_path: Path) -> None:
    procs = [FakePopen(), FakePopen(), FakePopen()]
    jobs = [FakeJob(), FakeJob(), FakeJob()]
    health = _health_client(200)
    manager = LlamaServerManager(
        _make_config(tmp_path, max_restarts=2),
        popen_factory=lambda *args, **kwargs: procs.pop(0),
        health_client=health,
        job_factory=lambda: jobs.pop(0),
    )
    try:
        await manager.start()
        assert await manager.ensure_running() is True
        assert manager.status().restart_count == 0

        first_proc = manager._proc
        assert isinstance(first_proc, FakePopen)
        first_proc.crash()
        assert await manager.ensure_running() is True
        assert manager.status().restart_count == 1

        second_proc = manager._proc
        assert isinstance(second_proc, FakePopen)
        second_proc.crash()
        assert await manager.ensure_running() is True
        assert manager.status().restart_count == 2

        third_proc = manager._proc
        assert isinstance(third_proc, FakePopen)
        third_proc.crash()
        with pytest.raises(LlamaServerError, match="restart quota exhausted"):
            await manager.ensure_running()
    finally:
        await manager.stop()
        await health.aclose()


async def test_stop_kills_process_after_grace_timeout(tmp_path: Path) -> None:
    proc = FakePopen(wait_times_out=True)
    health = _health_client(200)
    job = FakeJob()
    manager = LlamaServerManager(
        _make_config(tmp_path, stop_grace_s=5.0),
        popen_factory=lambda *args, **kwargs: proc,
        health_client=health,
        job_factory=lambda: job,
    )
    try:
        await manager.start()
        await manager.stop()
    finally:
        await health.aclose()
    assert proc.terminate_calls == 1
    assert proc.kill_calls == 1
    assert proc.wait_calls == [5.0, 5.0]
    assert job.close_calls == 1


def test_windows_job_object_kills_child_on_close() -> None:
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
    )
    job = WindowsJobObject()
    try:
        assert job.assign(proc) is True
        assert job.is_open is True
        job.close()
        job.close()
        assert job.is_open is False
        deadline = time.monotonic() + 2.0
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(5.0)


# --------------------------------------------------------------------------------------
# SSE client (httpx.MockTransport)
# --------------------------------------------------------------------------------------


async def test_stream_translate_parses_tokens_and_cache_timings() -> None:
    chunks = [
        {"choices": [{"delta": {"role": "assistant"}}]},
        {"choices": [{"delta": {"content": "Xin "}}]},
        {"choices": [{"delta": {"content": "chào"}}]},
        {"choices": [{"delta": {}}], "timings": {"cache_n": 42, "prompt_n": 50}},
    ]
    http = _sse_client(chunks)
    try:
        client = LlamaMtClient(http_client=http)
        events = [event async for event in client.stream_translate("Hello", "vi")]
    finally:
        await http.aclose()
    tokens = [event for event in events if not event.is_final]
    final = events[-1]
    assert [event.delta for event in tokens] == ["Xin ", "chào"]
    assert [event.accumulated_text for event in tokens] == ["Xin ", "Xin chào"]
    assert [event.tokens_received for event in tokens] == [1, 2]
    assert final.is_final is True
    assert final.delta == ""
    assert final.accumulated_text == "Xin chào"
    assert final.tokens_received == 2
    assert final.cache_n == 42
    assert final.prompt_cache_hit is True
    assert final.total_ms >= final.ttft_ms > 0.0


async def test_stream_request_payload_matches_contract() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=_sse_body([{"choices": [{"delta": {"content": "ok"}}]}]))

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        client = LlamaMtClient(http_client=http)
        result = await client.translate("Hello world.", "en")
    finally:
        await http.aclose()
    assert len(captured) == 1
    request = captured[0]
    assert str(request.url) == "http://127.0.0.1:8081/v1/chat/completions"
    body = json.loads(request.content)
    assert body["stream"] is True
    assert body["temperature"] == 0.1
    assert body["max_tokens"] == 160
    assert body["cache_prompt"] is True
    assert body["messages"][0] == {"role": "system", "content": STATIC_SYSTEM_PROMPT}
    assert "into English" in body["messages"][1]["content"]
    assert result.text == "ok"
    assert result.target_lang == "en"


async def test_stream_without_timings_reports_cache_miss() -> None:
    http = _sse_client([{"choices": [{"delta": {"content": "Xin chào"}}]}])
    try:
        client = LlamaMtClient(http_client=http)
        result = await client.translate("Hello", "vi")
    finally:
        await http.aclose()
    assert result.cache_n == 0
    assert result.prompt_cache_hit is False
    assert result.tokens_received == 1


async def test_stream_payload_carries_native_context_turns() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=_sse_body([{"choices": [{"delta": {"content": "ok"}}]}]))

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        client = LlamaMtClient(http_client=http)
        await client.translate(
            "Ship it.",
            "vi",
            context_turns=(("Ready?", "Sẵn sàng chưa?"),),
        )
    finally:
        await http.aclose()
    body = json.loads(captured[0].content)
    assert [message["role"] for message in body["messages"]] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    assert body["messages"][2]["content"] == "Sẵn sàng chưa?"
    combined = "\n".join(message["content"] for message in body["messages"][1:])
    assert "Translate only the following sentence:" not in combined
    assert "Previous meeting context" not in combined


async def test_stream_holds_back_and_strips_leaked_prompt_prefix() -> None:
    chunks = [
        {"choices": [{"delta": {"content": "Chỉ cần "}}]},
        {"choices": [{"delta": {"content": "dịch những câu sau thôi"}}]},
        {"choices": [{"delta": {"content": ": "}}]},
        {"choices": [{"delta": {"content": "Xin chào"}}]},
        {"choices": [{"delta": {"content": " các bạn"}}]},
        {"choices": [{"delta": {}}], "timings": {"cache_n": 7}},
    ]
    http = _sse_client(chunks)
    try:
        client = LlamaMtClient(http_client=http)
        events = [event async for event in client.stream_translate("Hello everyone", "vi")]
    finally:
        await http.aclose()
    tokens = [event for event in events if not event.is_final]
    final = events[-1]
    assert "".join(event.delta for event in tokens) == "Xin chào các bạn"
    assert [event.delta for event in tokens] == ["Xin chào", " các bạn"]
    assert final.accumulated_text == "Xin chào các bạn"
    assert all("Chỉ cần" not in event.accumulated_text for event in events)
    assert all("dịch những câu" not in event.accumulated_text for event in events)

async def test_final_event_never_duplicates_an_already_streamed_tail() -> None:
    http = _sse_client([{"choices": [{"delta": {"content": "Chào bạn "}}]}])
    try:
        client = LlamaMtClient(http_client=http)
        events = [event async for event in client.stream_translate("Hello", "vi")]
    finally:
        await http.aclose()
    tokens = [event for event in events if not event.is_final]
    final = events[-1]
    assert [event.delta for event in tokens] == ["Chào bạn "]
    assert final.delta == ""
    assert final.accumulated_text == "Chào bạn"


async def test_stream_retries_once_after_connect_error() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200, content=_sse_body([{"choices": [{"delta": {"content": "ok"}}]}]))

    stub = StubServerManager()
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        client = LlamaMtClient(http_client=http, server_manager=stub)  # type: ignore[arg-type]
        result = await client.translate("Hello", "vi")
    finally:
        await http.aclose()
    assert attempts == 2
    assert stub.ensure_calls == 1
    assert result.text == "ok"
    stats = client.stats()
    assert stats.requests_started == 1
    assert stats.requests_completed == 1
    assert stats.requests_failed == 0


async def test_stream_raises_without_server_manager_on_connect_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        client = LlamaMtClient(http_client=http)
        with pytest.raises(httpx.ConnectError):
            await client.translate("Hello", "vi")
    finally:
        await http.aclose()
    assert client.stats().requests_failed == 1
    assert client.stats().requests_started == 1


async def test_stream_http_error_increments_failed_counter() -> None:
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(500, content=b"boom"))
    )
    try:
        client = LlamaMtClient(http_client=http)
        with pytest.raises(MtTranslationError, match="HTTP 500"):
            await client.translate("Hello", "vi")
    finally:
        await http.aclose()
    stats = client.stats()
    assert stats.requests_failed == 1
    assert stats.requests_completed == 0


async def test_stream_cancellation_increments_cancelled_counter() -> None:
    async def hanging_stream() -> Any:
        yield b'data: {"choices":[{"delta":{"content":"Xin"}}]}\n\n'
        await asyncio.Event().wait()

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=hanging_stream())
        )
    )
    client = LlamaMtClient(http_client=http)
    seen: list[Any] = []

    async def consume() -> None:
        async for event in client.stream_translate("Hello", "vi"):
            seen.append(event)

    task = asyncio.create_task(consume())
    try:
        deadline = time.monotonic() + 5.0
        while not seen and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert seen, "client did not yield the first token before cancellation"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        if not task.done():
            task.cancel()
        await http.aclose()
    stats = client.stats()
    assert stats.requests_cancelled == 1
    assert stats.requests_completed == 0


async def test_translate_returns_result_and_close_releases_owned_client() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            content=_sse_body(
                [
                    {"choices": [{"delta": {"content": "Chào "}}]},
                    {"choices": [{"delta": {"content": "bạn"}}]},
                ]
            ),
        )
    )
    injected = httpx.AsyncClient(transport=transport)
    client = LlamaMtClient(http_client=injected)
    result = await client.translate("Hello", "vi")
    assert result.text == "Chào bạn"
    assert result.target_lang == "vi"
    assert result.tokens_received == 2
    await client.close()
    assert injected.is_closed is False
    await injected.aclose()

    owned = LlamaMtClient()
    owned._http_client = httpx.AsyncClient(transport=transport)
    await owned.translate("Hello", "vi")
    http_owned = owned._http_client
    assert http_owned is not None
    await owned.close()
    assert http_owned.is_closed is True
    assert client.stats().requests_completed == 1


# --------------------------------------------------------------------------------------
# Live RTX 3050 smoke test
# --------------------------------------------------------------------------------------

_LIVE_READY = LLAMA_SERVER_BIN.is_file() and MT_MODEL_PATH.is_file()


@pytest.mark.skipif(not _LIVE_READY, reason="llama-server binary or MT GGUF not found")
async def test_live_llama_server_smoke_on_rtx_3050(tmp_path: Path) -> None:
    from benchmarks.harness import VramPeakMonitor

    config = LlamaServerConfig(
        executable_path=LLAMA_SERVER_BIN,
        model_path=MT_MODEL_PATH,
        log_path=tmp_path / "live-llama-server.log",
        health_timeout_s=120.0,
    )
    manager = LlamaServerManager(config)
    monitor = VramPeakMonitor(vram_budget_mb=1800.0, interval_s=0.05)
    try:
        with monitor:
            started = time.perf_counter()
            await manager.start()
            startup_ms = (time.perf_counter() - started) * 1000.0
            status = manager.status()
            assert status.running is True
            assert status.ready is True
            assert status.pid is not None
            assert status.job_assigned is True
            async with LlamaMtClient(server_manager=manager) as client:
                first = await client.translate(EN_CLAUSE, "vi")
                second = await client.translate(VI_CLAUSE, "en")
                stats = client.stats()
        summary = monitor.summary()
        assert startup_ms > 0.0
        assert first.text.strip()
        assert second.text.strip()
        assert first.prompt_cache_hit is False
        assert second.prompt_cache_hit is True
        assert second.cache_n > 0
        assert stats.requests_completed == 2
        assert summary.delta_vram_mb <= 1600.0
        assert summary.within_budget is True
    finally:
        await manager.close()
    assert _llama_server_pids() == []
