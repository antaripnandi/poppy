"""Offline wake-word listener using Windows WinRT continuous speech recognition."""

import asyncio
import logging
import re
from threading import Event, Thread
import time

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

_LOG = logging.getLogger(__name__)
WAKE_PHRASES = ("hey poppy", "okay poppy")
_COOLDOWN_S = 2.5


def matches_wake_phrase(text: str, phrases=WAKE_PHRASES) -> bool:
    """Return True when recognized text matches a supported wake phrase."""
    normalized = " ".join(re.sub(r"[^\w\s]", " ", (text or "").casefold()).split())
    return normalized in phrases


class WakeWordListener(QObject):
    """Background WinRT listener that emits ``detected`` on offline wake phrases."""

    detected = Signal(str)

    def __init__(self, parent=None, phrases=WAKE_PHRASES):
        super().__init__(parent)
        self._phrases = tuple(phrases)
        self._enabled = False
        self._paused = False
        self._thread = None
        self._loop = None
        self._wake_event = None
        self._stop_event = Event()
        self._last_trigger = 0.0

    def _platform_supported(self) -> bool:
        return QApplication.platformName() == "windows"

    def set_enabled(self, enabled: bool) -> None:
        want = bool(enabled) and self._platform_supported()
        if want == (self._enabled and self._thread is not None and self._thread.is_alive()):
            return
        if not want:
            self.stop()
            return
        self._enabled = True
        self._stop_event.clear()
        self._thread = Thread(target=self._run, name="Poppy WakeWord", daemon=True)
        self._thread.start()

    def set_paused(self, paused: bool) -> None:
        paused = bool(paused)
        if paused == self._paused:
            return
        self._paused = paused
        self._notify_loop()

    def stop(self) -> None:
        self._enabled = False
        self._stop_event.set()
        self._notify_loop()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)

    def _notify_loop(self) -> None:
        loop, wake = self._loop, self._wake_event
        if loop is not None and wake is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                pass

    def _run(self) -> None:
        try:
            import pythoncom
        except ImportError:
            pythoncom = None

        initialized = False
        try:
            if pythoncom is not None:
                try:
                    pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
                    initialized = True
                except pythoncom.com_error as exc:
                    if exc.hresult != -2147417850:  # RPC_E_CHANGED_MODE
                        raise
            asyncio.run(self._listen_loop())
        except Exception as exc:
            _LOG.warning("Wake-word listener exited: %s", exc)
        finally:
            if initialized and pythoncom is not None:
                pythoncom.CoUninitialize()

    async def _listen_loop(self) -> None:
        import winsdk.windows.media.speechrecognition as sr

        self._loop = asyncio.get_running_loop()
        self._wake_event = asyncio.Event()
        recognizer = None
        session_running = False
        backoff = 0.4

        def on_result(_sender, args) -> None:
            result = getattr(args, "result", None)
            if result is None or self._paused or not self._enabled or self._stop_event.is_set():
                return
            if result.confidence not in (
                sr.SpeechRecognitionConfidence.HIGH,
                sr.SpeechRecognitionConfidence.MEDIUM,
            ):
                return
            text = (result.text or "").strip()
            if not matches_wake_phrase(text, self._phrases):
                return
            now = time.monotonic()
            if now - self._last_trigger < _COOLDOWN_S:
                return
            self._last_trigger = now
            self.detected.emit(text)

        def on_completed(_sender, _args) -> None:
            nonlocal session_running
            session_running = False
            self._notify_loop()

        try:
            while self._enabled and not self._stop_event.is_set():
                if self._paused:
                    if session_running and recognizer is not None:
                        try:
                            await recognizer.continuous_recognition_session.stop_async()
                        except Exception:
                            pass
                        session_running = False
                    await self._wait_event()
                    continue

                if recognizer is None:
                    recognizer = sr.SpeechRecognizer()
                    recognizer.constraints.append(
                        sr.SpeechRecognitionListConstraint(list(self._phrases), "wake")
                    )
                    compiled = await recognizer.compile_constraints_async()
                    if compiled.status != sr.SpeechRecognitionResultStatus.SUCCESS:
                        _LOG.warning("Wake-word constraint compile failed: %s", compiled.status)
                        recognizer.close()
                        recognizer = None
                        await self._sleep_or_stop(backoff)
                        backoff = min(3.0, backoff * 2)
                        continue
                    session = recognizer.continuous_recognition_session
                    session.add_result_generated(on_result)
                    session.add_completed(on_completed)

                if not session_running:
                    try:
                        await recognizer.continuous_recognition_session.start_async()
                        session_running = True
                        backoff = 0.4
                    except Exception as exc:
                        _LOG.warning("Wake-word session start failed: %s", exc)
                        session_running = False
                        try:
                            recognizer.close()
                        except Exception:
                            pass
                        recognizer = None
                        await self._sleep_or_stop(backoff)
                        backoff = min(3.0, backoff * 2)
                        continue

                await self._wait_event()
        finally:
            if recognizer is not None:
                if session_running:
                    try:
                        await recognizer.continuous_recognition_session.stop_async()
                    except Exception:
                        pass
                try:
                    recognizer.close()
                except Exception:
                    pass
            self._wake_event = None
            self._loop = None

    async def _wait_event(self) -> None:
        self._wake_event.clear()
        if not self._enabled or self._stop_event.is_set():
            return
        await self._wake_event.wait()

    async def _sleep_or_stop(self, seconds: float) -> None:
        self._wake_event.clear()
        if not self._enabled or self._stop_event.is_set():
            return
        try:
            await asyncio.wait_for(self._wake_event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
