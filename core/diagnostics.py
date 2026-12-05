"""Local app lifecycle and Live failure diagnostics without request contents."""

import faulthandler
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import threading
import traceback

from poppy.core.storage import data_dir


_LOG = logging.getLogger(__name__)
_crash_file = None


def start_diagnostics(version):
    global _crash_file

    folder = data_dir()
    log_path = (folder / "diagnostics.log").resolve()
    poppy_logger = logging.getLogger("poppy")
    poppy_logger.setLevel(logging.INFO)
    if not any(
        isinstance(existing, RotatingFileHandler) and Path(getattr(existing, "baseFilename", "")).resolve() == log_path
        for existing in poppy_logger.handlers
    ):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(log_path, maxBytes=512 * 1024, backupCount=2, encoding="utf-8")
        except OSError:
            return
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        poppy_logger.addHandler(handler)

    crash = folder / "crash.log"
    try:
        if crash.exists() and crash.stat().st_size:
            crash.replace(folder / "crash.previous.log")
        _crash_file = crash.open("wb")
        faulthandler.enable(_crash_file)
    except (OSError, RuntimeError):
        _LOG.warning("Could not start native crash logging")

    previous_hook = sys.excepthook
    previous_thread_hook = threading.excepthook

    def record(kind, value, trace):
        try:
            summary = " ".join(str(value or "").split())[:160]
        except Exception:
            summary = ""
        frames = " / ".join(f"{Path(frame.f_code.co_filename).name}:{line} {frame.f_code.co_name}"
                            for frame, line in traceback.walk_tb(trace))
        _LOG.error("Unhandled %s (%s) at %s", kind.__name__, summary, frames)

    def report(kind, value, trace):
        record(kind, value, trace)
        previous_hook(kind, value, trace)

    def report_thread(args):
        if args.exc_type is not SystemExit:
            record(args.exc_type, args.exc_value, args.exc_traceback)
        previous_thread_hook(args)

    sys.excepthook = report
    threading.excepthook = report_thread
    _LOG.info("Poppy %s started", version)


def log_shutdown():
    _LOG.info("Poppy shutting down")
