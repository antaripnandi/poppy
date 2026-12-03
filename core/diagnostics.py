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
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(folder / "diagnostics.log", maxBytes=256 * 1024, backupCount=1, encoding="utf-8")
    except OSError:
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    for name in (__name__, "poppy.core.live_conversation", "poppy.ui.live_assistant"):
        logger = logging.getLogger(name)
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)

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

    def record(kind, trace):
        frames = " / ".join(f"{Path(frame.f_code.co_filename).name}:{line} {frame.f_code.co_name}"
                            for frame, line in traceback.walk_tb(trace))
        _LOG.error("Unhandled %s at %s", kind.__name__, frames)

    def report(kind, value, trace):
        record(kind, trace)
        previous_hook(kind, value, trace)

    def report_thread(args):
        if args.exc_type is not SystemExit:
            record(args.exc_type, args.exc_traceback)
        previous_thread_hook(args)

    sys.excepthook = report
    threading.excepthook = report_thread
    _LOG.info("Poppy %s started", version)


def log_shutdown():
    _LOG.info("Poppy shutting down")
