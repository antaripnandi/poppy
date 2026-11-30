"""Encrypted, bounded transcript history for explicitly enabled Live memory."""

import json

from pywintypes import error as WindowsError
import win32crypt

from poppy.core.storage import atomic_write, data_path


_MAX_EXCHANGES = 32
_MAX_TEXT_BYTES = 48 * 1024


class LiveHistory:
    def __init__(self):
        self.path = data_path("live-history.bin")
        self.exchanges = self._load()

    def _load(self):
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(2 * _MAX_TEXT_BYTES + 1)
            if len(raw) > 2 * _MAX_TEXT_BYTES:
                return []
            _, payload = win32crypt.CryptUnprotectData(raw, None, None, None, 1)
            exchanges = json.loads(payload)
        except (OSError, ValueError, WindowsError):
            return []
        if not isinstance(exchanges, list):
            return []
        return [tuple(pair) for pair in exchanges[-_MAX_EXCHANGES:]
                if isinstance(pair, list) and len(pair) == 2
                and all(isinstance(text, str) and 0 < len(text) <= 2400 for text in pair)]

    def record(self, question, answer, *, replace=False):
        if not question or not answer:
            return False
        exchanges = self.exchanges[:-1] if replace and self.exchanges else self.exchanges
        exchanges = [*exchanges, (question[-2400:], answer[-2400:])][-_MAX_EXCHANGES:]
        while len(encoded := json.dumps(exchanges, ensure_ascii=False).encode("utf-8", "replace")) > _MAX_TEXT_BYTES:
            exchanges.pop(0)
        if exchanges == self.exchanges:
            return True
        try:
            encrypted = win32crypt.CryptProtectData(encoded, "Poppy Live conversation", None, None, None, 1)
            atomic_write(self.path, encrypted)
        except (OSError, WindowsError):
            return False
        self.exchanges = exchanges
        return True

    def clear(self):
        self.path.unlink(missing_ok=True)
        self.exchanges.clear()
