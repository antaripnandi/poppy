"""Manual Windows smoke test. Run python -m poppy.tests.desktop_smoke from the parent directory."""
import os
import subprocess
import sys
import time
from threading import Event

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget


def fixture(app):
    panel = QWidget()
    panel.setWindowTitle("Poppy disposable desktop check")
    layout = QVBoxLayout(panel)
    field = QLineEdit()
    field.setAccessibleName("Sample field")
    button = QPushButton("Test result")
    status = QLabel("Waiting")
    status.setStyleSheet("background: #aa2222")

    def check_text():
        if field.text() == "Jarvis sample":
            status.setText("Matched")
            status.setStyleSheet("background: #22aa44")

    button.clicked.connect(check_text)
    for widget in (field, button, status):
        layout.addWidget(widget)
    panel.resize(420, 200)
    panel.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    panel.show()
    panel.activateWindow()
    QTimer.singleShot(45000, app.quit)
    print(int(panel.winId()), flush=True)
    app.exec()


def smoke(app):
    from poppy.core import computer_use
    from poppy.ui.live_assistant import LiveAssistant

    with subprocess.Popen([sys.executable, "-m", "poppy.tests.desktop_smoke", "fixture"],
                          stdout=subprocess.PIPE, text=True) as child:
        try:
            hwnd = int(child.stdout.readline())
            import psutil
            import win32process
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            assert pid == child.pid or psutil.Process(pid).ppid() == child.pid
            target = (hwnd, pid)
            import win32gui
            time.sleep(0.5)
            if computer_use.foreground_window() != target:
                x, y = win32gui.ClientToScreen(hwnd, (10, 10))
                owner = computer_use.pointer_window(x, y)
                if not owner or (owner[0], owner[2]) != target:
                    raise RuntimeError(f"Test window is obscured {owner=} {target=}")
                computer_use.send_pointer_action("click", x, y, expected_window=owner)
            for _ in range(20):
                if computer_use.foreground_window() == target:
                    break
                time.sleep(0.1)
            time.sleep(0.3)
            captures = []
            colors = []

            def capture():
                if computer_use.foreground_window() != target:
                    raise RuntimeError("Test window lost focus")
                box = {"event": Event()}
                LiveAssistant._capture_monitor_for_agent(None, box)
                jpeg, bounds = box["result"]
                image = QImage.fromData(jpeg)
                assert not image.isNull() and bounds
                left, top, right, bottom = bounds
                _, _, width, height = win32gui.GetClientRect(hwnd)
                x, y = win32gui.ClientToScreen(hwnd, (width // 2, height - 20))
                colors.append(image.pixelColor((x - left) * image.width() // (right - left),
                                               (y - top) * image.height() // (bottom - top)))
                captures.append(bounds)
                return jpeg, bounds

            def decide(_key, state, jpeg):
                assert computer_use.foreground_window() == target
                left, top, right, bottom = captures[-1]
                controls = state["controls"]
                print("Fixture controls", [(c["role"], c["label"]) for c in controls], flush=True)
                if state.get("verify"):
                    observed = computer_use.access.read_window(target, "all", Event())
                    assert any(c["label"] == "Matched" for c in observed["controls"]), observed
                    return {"action": "confirmed", "evidence": "Matched"}
                if state["step"] == 1:
                    item = next(c for c in controls if c["role"] == "edit")
                    x, y, r, b = item["bounds"]
                    return {"action": "click", "x": 500 * (x + r - 2 * left) / (right - left),
                            "y": 500 * (y + b - 2 * top) / (bottom - top)}
                if state["step"] == 2:
                    assert state["editable"]
                    return {"action": "type_text", "text": "Jarvis sample"}
                if state["step"] == 3:
                    idx = next(i for i, c in enumerate(controls) if c["label"] == "Test result")
                    return {"action": "control", "id": idx, "label": "Test result"}
                return {"action": "done", "summary": "Matched"}

            result = computer_use.run_computer_task("Check the fixture", "offline", Event(),
                                                    capture_fn=capture, model_fn=decide)
            print(result, "frames", len(captures))
            assert result.get("verified")
            assert colors[0].red() > colors[0].green() and colors[-1].green() > colors[-1].red()
        finally:
            if child.poll() is None:
                child.terminate()


if __name__ == "__main__":
    os.environ["QT_QPA_PLATFORM"] = "windows"
    application = QApplication([])
    if sys.argv[1:] == ["fixture"]:
        fixture(application)
    else:
        smoke(application)
