"""Windows audio capture sources feeding the shared 16 kHz ring buffer.

Three interchangeable sources cover every supported meeting setup:

* :class:`ProcessLoopbackCapture` — Windows 11 WASAPI **per-process loopback**:
  captures only the meeting application (Zoom, Teams, Chrome, ...) and never the
  interpreter's own TTS playback, which is what guarantees a 0% echo loop.
* :class:`MicrophoneCapture` — a physical microphone through
  ``sounddevice.InputStream``, adapting to the device's native rate when WASAPI
  rejects 16 kHz.
* :class:`BrowserTabAudioIngestor` — PCM16LE packets pushed by the Blazor page
  through ``/ws/audio-in``.

:func:`create_capture_source` is the single factory the orchestrator uses.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Protocol, Self

import numpy as np

from app.audio.ring_buffer import FRAME_SAMPLES, TARGET_SAMPLE_RATE_HZ, AudioRingBuffer
from app.core.schemas import AudioSourceMode, SessionConfigDto

_LOGGER = logging.getLogger(__name__)

MIN_CAPTURABLE_PID: Final[int] = 4
_DEFAULT_READ_TIMEOUT_MS: Final[int] = 100
_STOP_JOIN_TIMEOUT_S: Final[float] = 2.5
_CLEANUP_TIMEOUT_MS: Final[int] = 2000
_MIC_BLOCK_SECONDS: Final[float] = 0.032
_MIN_MIC_BLOCKSIZE: Final[int] = 128
_VALID_SCOPES: Final[frozenset[str]] = frozenset({"tree", "exact"})


class AudioCaptureError(RuntimeError):
    """Raised when a Windows audio capture source cannot be opened or configured."""


def _enum_value(value: Any) -> str:
    """Return the lowercase string value of an enum member (or of a plain string)."""
    return str(getattr(value, "value", value)).strip().lower()


def _blocksize_for_rate(sample_rate_hz: int) -> int:
    """Return a ~32 ms block size for ``sample_rate_hz``, never below 128 frames."""
    return max(_MIN_MIC_BLOCKSIZE, round(sample_rate_hz * _MIC_BLOCK_SECONDS))


@dataclass(frozen=True, slots=True)
class CaptureStats:
    """Snapshot of one capture source's health and throughput counters."""

    source_mode: AudioSourceMode
    running: bool
    samples_pushed: int
    blocks_received: int
    dropped_or_malformed: int
    input_overflows: int
    sample_rate_hz: int
    channels: int
    last_error: str | None


class AudioCaptureSource(Protocol):
    """Common lifecycle contract implemented by every capture source."""

    source_mode: AudioSourceMode

    @property
    def is_running(self) -> bool: ...

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def stats(self) -> CaptureStats: ...

    def __enter__(self) -> Self: ...

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool: ...


class ProcessLoopbackCapture:
    """Capture only one Windows process tree through WASAPI per-process loopback.

    The target PID is validated in the constructor: a PID of ``<= 4`` or the
    Sidecar's own PID is rejected, which makes an echo loop impossible even if a
    misconfigured session asks for it.
    """

    source_mode = AudioSourceMode.PROCESS_LOOPBACK

    def __init__(
        self,
        target_pid: int,
        ring_buffer: AudioRingBuffer,
        *,
        scope: str = "tree",
        silence_on_idle: bool = True,
        read_timeout_ms: int = _DEFAULT_READ_TIMEOUT_MS,
        on_error: Callable[[str], None] | None = None,
        self_pid: int | None = None,
        stream_factory: Callable[..., Any] | None = None,
        cancellation_factory: Callable[[], Any] | None = None,
    ) -> None:
        if target_pid <= MIN_CAPTURABLE_PID:
            raise ValueError(
                f"target_pid must be greater than {MIN_CAPTURABLE_PID}, got {target_pid}"
            )
        own_pid = os.getpid() if self_pid is None else self_pid
        if target_pid == own_pid:
            raise ValueError("Cannot capture own Sidecar PID (echo-loop prevention)")
        normalized_scope = scope.strip().lower()
        if normalized_scope not in _VALID_SCOPES:
            raise ValueError(
                f"scope must be one of {sorted(_VALID_SCOPES)}, got {scope!r}"
            )

        self.target_pid = target_pid
        self._ring = ring_buffer
        self._scope = normalized_scope
        self._silence_on_idle = silence_on_idle
        self._read_timeout_ms = read_timeout_ms
        self._on_error = on_error
        self._stream_factory = stream_factory or self._default_stream_factory
        self._cancellation_factory = cancellation_factory or self._default_cancellation_factory

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._stream: Any | None = None
        self._cancel: Any | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._cleanup_done = False
        self._stop_requested = False
        self._samples_pushed = 0
        self._blocks_received = 0
        self._dropped_or_malformed = 0
        self._input_overflows = 0
        self._sample_rate_hz = TARGET_SAMPLE_RATE_HZ
        self._channels = 1
        self._last_error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        """Open the WASAPI loopback stream and start the reader thread (idempotent)."""
        if self._running:
            return
        self._stop_event.clear()
        self._cleanup_done = False
        self._stop_requested = False
        cancel = self._cancellation_factory()
        try:
            stream = self._stream_factory(
                target_pid=self.target_pid,
                scope=self._scope,
                silence_on_idle=self._silence_on_idle,
            )
        except Exception as exc:
            self._safe_cancel(cancel)
            raise AudioCaptureError(
                f"Failed to open WASAPI loopback for PID {self.target_pid}: {exc}"
            ) from exc

        self._cancel = cancel
        self._stream = stream
        self._running = True
        thread = threading.Thread(
            target=self._reader_loop,
            name=f"wasapi-loopback-pid-{self.target_pid}",
            daemon=True,
        )
        self._thread = thread
        thread.start()

    def stop(self) -> None:
        """Cancel the read, stop the stream and join the reader thread (idempotent)."""
        self._stop_event.set()
        self._request_stop()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=_STOP_JOIN_TIMEOUT_S)
        self._wait_cleanup()
        self._thread = None
        self._running = False

    def stats(self) -> CaptureStats:
        with self._lock:
            return CaptureStats(
                source_mode=self.source_mode,
                running=self._running,
                samples_pushed=self._samples_pushed,
                blocks_received=self._blocks_received,
                dropped_or_malformed=self._dropped_or_malformed,
                input_overflows=self._input_overflows,
                sample_rate_hz=self._sample_rate_hz,
                channels=self._channels,
                last_error=self._last_error,
            )

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        self.stop()
        return False

    def _reader_loop(self) -> None:
        stream = self._stream
        cancel = self._cancel
        try:
            while not self._stop_event.is_set():
                if stream is None:
                    break
                try:
                    outcome = stream.read(
                        frames=FRAME_SAMPLES,
                        timeout_ms=self._read_timeout_ms,
                        cancel=cancel,
                    )
                except Exception as exc:
                    self._record_error(
                        f"WASAPI loopback read failed for PID {self.target_pid}: {exc}"
                    )
                    break
                self._consume_blocks(getattr(outcome, "blocks", None))
                reason = _enum_value(getattr(outcome, "reason", "timeout"))
                if reason == "cancelled":
                    break
                if reason == "eof":
                    self._record_error(
                        f"Target process {self.target_pid} exited (EOF)"
                    )
                    break
                if reason == "failure":
                    failure = _enum_value(getattr(outcome, "failure", "unknown"))
                    self._record_error(
                        f"WASAPI loopback failure for PID {self.target_pid}: {failure}"
                    )
                    break
        except BaseException as exc:  # keep the reader thread from dying silently
            self._record_error(f"WASAPI loopback reader crashed for PID {self.target_pid}: {exc}")
        finally:
            self._request_stop()
            self._wait_cleanup()
            with self._lock:
                self._running = False

    def _consume_blocks(self, blocks: Any) -> None:
        if not blocks:
            return
        for block in blocks:
            try:
                samples = block.to_numpy(copy=True)
            except Exception as exc:
                with self._lock:
                    self._dropped_or_malformed += 1
                self._record_error(f"WASAPI block conversion failed: {exc}")
                continue
            array = np.asarray(samples)
            if array.size == 0:
                continue
            rate = int(getattr(block, "rate", TARGET_SAMPLE_RATE_HZ))
            channels = int(getattr(block, "channels", 1))
            pushed = self._ring.push_float32(
                array,
                input_sample_rate=rate,
                input_channels=channels,
            )
            with self._lock:
                self._blocks_received += 1
                self._samples_pushed += pushed
                self._sample_rate_hz = rate
                self._channels = channels

    def _record_error(self, message: str) -> None:
        with self._lock:
            self._last_error = message
        self._notify_error(message)

    def _notify_error(self, message: str) -> None:
        _LOGGER.warning("%s", message)
        if self._on_error is None:
            return
        try:
            self._on_error(message)
        except Exception as exc:
            _LOGGER.debug("on_error callback failed: %s", exc)

    def _request_stop(self) -> None:
        with self._lock:
            if self._stop_requested:
                return
            self._stop_requested = True
            cancel = self._cancel
            stream = self._stream
        if cancel is not None:
            self._safe_cancel(cancel)
        if stream is not None:
            try:
                import capture_system_or_process_audio as cspa

                stream.stop(cspa.StopMode.ABORT)
            except Exception as exc:
                _LOGGER.debug("WASAPI stream stop failed for PID %s: %s", self.target_pid, exc)

    def _wait_cleanup(self) -> None:
        with self._lock:
            if self._cleanup_done:
                return
            self._cleanup_done = True
            stream = self._stream
            self._stream = None
            self._cancel = None
        if stream is None:
            return
        try:
            stream.wait_cleanup()
        except Exception as exc:
            _LOGGER.debug("WASAPI cleanup wait failed for PID %s: %s", self.target_pid, exc)

    @staticmethod
    def _safe_cancel(cancel: Any) -> None:
        try:
            cancel.cancel()
        except Exception as exc:
            _LOGGER.debug("WASAPI cancellation failed: %s", exc)

    @staticmethod
    def _default_cancellation_factory() -> Any:
        import capture_system_or_process_audio as cspa

        return cspa.Cancellation()

    @staticmethod
    def _default_stream_factory(
        *, target_pid: int, scope: str, silence_on_idle: bool
    ) -> Any:
        import capture_system_or_process_audio as cspa

        target = cspa.process(
            pid=target_pid,
            scope=cspa.ProcessScope(scope),
            on_root_exit=cspa.RootExitPolicy.STOP,
            backend=cspa.BackendId.WASAPI,
        )
        converter = cspa.OutputConverter(
            rate=TARGET_SAMPLE_RATE_HZ,
            channels=1,
            sample_format=cspa.SampleType.F32,
        )
        return cspa.capture(
            target,
            backends=cspa.Backends(windows=[cspa.BackendId.WASAPI]),
            output_converter=converter,
            overflow=cspa.Overflow.DROP_OLDEST,
            on_format_change=cspa.OnFormatChange.ADAPT,
            silence_on_idle=silence_on_idle,
            cleanup_timeout_ms=_CLEANUP_TIMEOUT_MS,
        )


class MicrophoneCapture:
    """Capture a physical microphone and adapt to the device's native sample rate.

    WASAPI endpoints frequently reject ``16 000 Hz``; the source then reopens at
    the device's ``default_samplerate`` (48 kHz / 44.1 kHz) with a ~32 ms block
    size, and the ring buffer polyphase-resamples everything to 16 kHz.
    """

    source_mode = AudioSourceMode.MICROPHONE

    def __init__(
        self,
        ring_buffer: AudioRingBuffer,
        *,
        device_id: int | None = None,
        preferred_sample_rate: int = TARGET_SAMPLE_RATE_HZ,
        channels: int = 1,
        blocksize: int = FRAME_SAMPLES,
        on_error: Callable[[str], None] | None = None,
        device_info_fn: Callable[[int | None], Mapping[str, Any]] | None = None,
        stream_factory: Callable[..., Any] | None = None,
    ) -> None:
        if preferred_sample_rate <= 0:
            raise ValueError(f"preferred_sample_rate must be positive, got {preferred_sample_rate}")
        if channels < 1:
            raise ValueError(f"channels must be >= 1, got {channels}")
        if blocksize < _MIN_MIC_BLOCKSIZE:
            raise ValueError(f"blocksize must be >= {_MIN_MIC_BLOCKSIZE}, got {blocksize}")

        self._ring = ring_buffer
        self._device_id = device_id
        self._preferred_sample_rate = preferred_sample_rate
        self._channels = channels
        self._blocksize = blocksize
        self._on_error = on_error
        self._device_info_fn = device_info_fn or self._default_device_info
        self._stream_factory = stream_factory or self._default_stream_factory

        self._lock = threading.Lock()
        self._stream: Any | None = None
        self._running = False
        self._active_sr = preferred_sample_rate
        self._samples_pushed = 0
        self._blocks_received = 0
        self._dropped_or_malformed = 0
        self._input_overflows = 0
        self._last_error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def active_sample_rate(self) -> int:
        """Sample rate the microphone stream is actually running at."""
        return self._active_sr

    def start(self) -> None:
        """Open the input stream, falling back to the native rate if 16 kHz fails."""
        if self._running:
            return

        rate = self._preferred_sample_rate
        blocksize = self._blocksize
        try:
            stream = self._open_stream(rate, blocksize)
        except Exception as preferred_exc:
            native_rate = self._native_sample_rate()
            if native_rate <= 0 or native_rate == rate:
                raise AudioCaptureError(
                    f"Microphone cannot be opened at {rate} Hz: {preferred_exc}"
                ) from preferred_exc
            rate = native_rate
            blocksize = _blocksize_for_rate(rate)
            try:
                stream = self._open_stream(rate, blocksize)
            except Exception as fallback_exc:
                raise AudioCaptureError(
                    f"Microphone cannot be opened at {rate} Hz either: {fallback_exc}"
                ) from fallback_exc

        self._active_sr = rate
        self._blocksize = blocksize
        self._stream = stream
        self._running = True

    def stop(self) -> None:
        """Stop and close the input stream (idempotent, exception-safe)."""
        stream = self._stream
        self._stream = None
        self._running = False
        if stream is None:
            return
        try:
            stream.stop()
        except Exception as exc:
            self._record_error(f"Microphone stop failed: {exc}")
        finally:
            try:
                stream.close()
            except Exception as exc:
                self._record_error(f"Microphone close failed: {exc}")

    def stats(self) -> CaptureStats:
        with self._lock:
            return CaptureStats(
                source_mode=self.source_mode,
                running=self._running,
                samples_pushed=self._samples_pushed,
                blocks_received=self._blocks_received,
                dropped_or_malformed=self._dropped_or_malformed,
                input_overflows=self._input_overflows,
                sample_rate_hz=self._active_sr,
                channels=self._channels,
                last_error=self._last_error,
            )

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        self.stop()
        return False

    def _open_stream(self, sample_rate: int, blocksize: int) -> Any:
        stream = self._stream_factory(
            device=self._device_id,
            samplerate=sample_rate,
            channels=self._channels,
            dtype="float32",
            blocksize=blocksize,
            callback=self._callback,
        )
        try:
            stream.start()
        except Exception:
            try:
                stream.close()
            except Exception as close_exc:
                _LOGGER.debug("Microphone stream close after failed start: %s", close_exc)
            raise
        return stream

    def _callback(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        try:
            if status and getattr(status, "input_overflow", False):
                with self._lock:
                    self._input_overflows += 1
            block = np.array(indata, dtype=np.float32, copy=True)
            if self._channels == 1 and block.ndim == 2:
                block = block[:, 0]
            pushed = self._ring.push_float32(
                block,
                input_sample_rate=self._active_sr,
                input_channels=self._channels,
            )
            with self._lock:
                self._blocks_received += 1
                self._samples_pushed += pushed
        except Exception as exc:
            with self._lock:
                self._dropped_or_malformed += 1
                self._last_error = f"Microphone callback failed: {exc}"
            self._notify_error(f"Microphone callback failed: {exc}")

    def _native_sample_rate(self) -> int:
        try:
            info = self._device_info_fn(self._device_id)
            raw_rate = info.get("default_samplerate")
        except Exception as exc:
            _LOGGER.debug("Microphone device query failed: %s", exc)
            return 0
        try:
            return int(round(float(raw_rate)))
        except (TypeError, ValueError):
            return 0

    def _record_error(self, message: str) -> None:
        with self._lock:
            self._last_error = message
        self._notify_error(message)

    def _notify_error(self, message: str) -> None:
        _LOGGER.warning("%s", message)
        if self._on_error is None:
            return
        try:
            self._on_error(message)
        except Exception as exc:
            _LOGGER.debug("on_error callback failed: %s", exc)

    @staticmethod
    def _default_device_info(device_id: int | None) -> Mapping[str, Any]:
        import sounddevice

        return dict(sounddevice.query_devices(device_id, kind="input"))

    @staticmethod
    def _default_stream_factory(**kwargs: Any) -> Any:
        import sounddevice

        return sounddevice.InputStream(**kwargs)


class BrowserTabAudioIngestor:
    """Receive PCM16LE packets pushed by the Blazor page over ``/ws/audio-in``."""

    source_mode = AudioSourceMode.BROWSER_TAB

    def __init__(
        self,
        ring_buffer: AudioRingBuffer,
        *,
        sample_rate_hz: int = TARGET_SAMPLE_RATE_HZ,
        channels: int = 1,
    ) -> None:
        if sample_rate_hz <= 0:
            raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz}")
        if channels < 1:
            raise ValueError(f"channels must be >= 1, got {channels}")
        self._ring = ring_buffer
        self._sample_rate_hz = sample_rate_hz
        self._channels = channels
        self._lock = threading.Lock()
        self._running = False
        self._samples_pushed = 0
        self._blocks_received = 0
        self._dropped_or_malformed = 0
        self._last_error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        with self._lock:
            self._running = True

    def stop(self) -> None:
        with self._lock:
            self._running = False

    def ingest_pcm16(self, data: bytes | bytearray | memoryview) -> int:
        """Push one PCM16LE packet; return the number of 16 kHz samples stored.

        Malformed, empty or pre-start packets are counted and dropped instead of
        raising, so a bad browser frame can never close the WebSocket.
        """
        with self._lock:
            if not self._running:
                self._dropped_or_malformed += 1
                return 0
            expected_stride = 2 * self._channels
            byte_length = len(data)
            if byte_length == 0:
                return 0
            if byte_length % expected_stride != 0:
                self._dropped_or_malformed += 1
                self._last_error = (
                    f"Malformed PCM16 packet: {byte_length} bytes is not divisible by "
                    f"{expected_stride} (channels={self._channels})"
                )
                return 0

            pushed = self._ring.push_pcm16_bytes(
                data,
                input_sample_rate=self._sample_rate_hz,
                input_channels=self._channels,
            )
            self._blocks_received += 1
            self._samples_pushed += pushed
            return pushed

    def stats(self) -> CaptureStats:
        with self._lock:
            return CaptureStats(
                source_mode=self.source_mode,
                running=self._running,
                samples_pushed=self._samples_pushed,
                blocks_received=self._blocks_received,
                dropped_or_malformed=self._dropped_or_malformed,
                input_overflows=0,
                sample_rate_hz=self._sample_rate_hz,
                channels=self._channels,
                last_error=self._last_error,
            )

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        self.stop()
        return False


def create_capture_source(
    config: SessionConfigDto,
    ring_buffer: AudioRingBuffer,
    *,
    on_error: Callable[[str], None] | None = None,
) -> ProcessLoopbackCapture | MicrophoneCapture | BrowserTabAudioIngestor:
    """Build the capture source selected by ``config.source_mode``."""
    if config.source_mode == AudioSourceMode.PROCESS_LOOPBACK:
        if config.target_process_pid is None:
            raise ValueError("source_mode=processLoopback requires target_process_pid")
        return ProcessLoopbackCapture(
            config.target_process_pid,
            ring_buffer,
            on_error=on_error,
        )
    if config.source_mode == AudioSourceMode.MICROPHONE:
        return MicrophoneCapture(
            ring_buffer,
            device_id=config.input_device_id,
            on_error=on_error,
        )
    if config.source_mode == AudioSourceMode.BROWSER_TAB:
        return BrowserTabAudioIngestor(ring_buffer)
    raise ValueError(f"Unsupported source_mode: {config.source_mode!r}")
