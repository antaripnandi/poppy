"""
Poppy Pomodoro Engine
Manages focus sessions, breaks, cycles, and completion chimes.
"""

import datetime
import json
import math
import threading
import time
import winsound
from enum import Enum
from pathlib import Path
from PySide6.QtCore import QObject, QTimer, Signal
from poppy.core.storage import data_path, resource_path, write_json


class PomoState(Enum):
    STOPPED = "stopped"
    WORKING = "focus"
    SHORT_BREAK = "short_break"
    LONG_BREAK = "long_break"


class PomodoroManager(QObject):
    time_updated = Signal(int, int, str, float)  # remaining_sec, total_sec, "MM:SS", ratio 0.0-1.0
    state_changed = Signal(str, str)             # state_value, display_label
    cycle_completed = Signal(int, str)           # completed_cycles, just_finished_state

    def __init__(self, work_duration=1500, break_duration=300, long_break_duration=900, cycles_before_long=4, parent=None, clock=None, store_path=None, today_fn=None):
        super().__init__(parent)
        self.work_duration = work_duration
        self.break_duration = break_duration
        self.long_break_duration = long_break_duration
        self.cycles_before_long = cycles_before_long

        self.state = PomoState.STOPPED
        self.remaining_seconds = self.work_duration
        self.total_seconds = self.work_duration
        self.completed_cycles = 0
        self.is_running = False
        self.sound_enabled = True
        self._clock = clock or time.monotonic
        self._today_fn = today_fn or datetime.date.today
        self._store_path = Path(store_path) if store_path is not None else data_path("pomodoro.json")
        self._today_str = self._today_fn().isoformat()
        self._days: dict[str, dict] = {}
        self._totals: dict[str, int] = {
            "completed_cycles": 0,
            "focus_seconds": 0,
            "break_seconds": 0,
        }
        self._sessions: list[dict] = []
        self._tick_save_counter = 0
        self._deadline = None
        self._paused_remaining = None
        self.completed_focus_seconds = 0

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._load_state()

    def start(self):
        """Start or resume the timer."""
        if self.is_running:
            return
        if self.state == PomoState.STOPPED:
            self.state = PomoState.WORKING
            self.remaining_seconds = self.work_duration
            self.total_seconds = self.work_duration
        self.is_running = True
        remaining = self._paused_remaining if self._paused_remaining is not None else self.remaining_seconds
        self._deadline = self._clock() + remaining
        self._paused_remaining = None
        self._timer.start()
        self._tick_save_counter = 0
        self._save_state()
        self.state_changed.emit(self.state.value, self._get_label())
        self._emit_update()

    def pause(self):
        """Pause the timer."""
        if not self.is_running:
            return
        self._tick()
        self._paused_remaining = max(0.0, self._deadline - self._clock())
        self.remaining_seconds = max(0, math.ceil(self._paused_remaining))
        self.is_running = False
        self._deadline = None
        self._timer.stop()
        self._save_state()
        self.state_changed.emit(self.state.value, f"Paused ({self._get_label()})")
        self._emit_update()

    def resume(self):
        """Resume the paused timer."""
        if self.state != PomoState.STOPPED:
            self.start()

    def toggle(self):
        """Toggle play/pause."""
        if self.is_running:
            self.pause()
        else:
            if self.state == PomoState.STOPPED:
                self.start()
            else:
                self.resume()

    def set_phase_focus(self):
        """Manually switch to Focus session."""
        self._paused_remaining = None
        self.state = PomoState.WORKING
        self.total_seconds = self.work_duration
        self.remaining_seconds = self.work_duration
        self._deadline = self._clock() + self.remaining_seconds if self.is_running else None
        self._save_state()
        self.state_changed.emit(self.state.value, "Focus Sprint")
        self._emit_update()

    def set_phase_break(self, is_long=False):
        """Manually switch to Break session."""
        self._paused_remaining = None
        self.state = PomoState.LONG_BREAK if is_long else PomoState.SHORT_BREAK
        self.total_seconds = self.long_break_duration if is_long else self.break_duration
        self.remaining_seconds = self.total_seconds
        self._deadline = self._clock() + self.remaining_seconds if self.is_running else None
        self._save_state()
        self.state_changed.emit(self.state.value, "Taking a Break" if not is_long else "Long Break")
        self._emit_update()

    def reset(self):
        """Reset back to stopped focus state."""
        self._paused_remaining = None
        self.is_running = False
        self._deadline = None
        self._timer.stop()
        self.state = PomoState.STOPPED
        self.remaining_seconds = self.work_duration
        self.total_seconds = self.work_duration
        self._save_state()
        self.state_changed.emit(self.state.value, "Ready to Focus")
        self._emit_update()

    def skip(self):
        """Skip to next phase."""
        if self.state != PomoState.STOPPED:
            self._transition_next_phase(completed=False)

    def _tick(self):
        if not self.is_running or self._deadline is None:
            return
        self.remaining_seconds = max(0, math.ceil(self._deadline - self._clock()))
        self._emit_update()

        if self.remaining_seconds <= 0:
            self._play_chime()
            self._transition_next_phase()
        else:
            self._tick_save_counter += 1
            if self._tick_save_counter >= 15:
                self._tick_save_counter = 0
                self._save_state()

    def _transition_next_phase(self, completed=True):
        self._paused_remaining = None
        old_state = self.state.value
        finished_seconds = self.total_seconds
        if self.state == PomoState.WORKING:
            if completed:
                self._ensure_today()
                self.completed_cycles += 1
                self.completed_focus_seconds += finished_seconds
                self._record_session(old_state, finished_seconds, completed=True)
                self.cycle_completed.emit(self.completed_cycles, old_state)

            if completed and self.completed_cycles % self.cycles_before_long == 0:
                self.state = PomoState.LONG_BREAK
                self.total_seconds = self.long_break_duration
            else:
                self.state = PomoState.SHORT_BREAK
                self.total_seconds = self.break_duration
        else:
            # Completed break, back to work
            if completed:
                self._record_session(old_state, finished_seconds, completed=True)
                self.cycle_completed.emit(self.completed_cycles, old_state)
            self.state = PomoState.WORKING
            self.total_seconds = self.work_duration

        self.remaining_seconds = self.total_seconds
        self._deadline = self._clock() + self.remaining_seconds if self.is_running else None
        self._save_state()
        self.state_changed.emit(self.state.value, self._get_label())
        self._emit_update()

    def emit_state(self):
        """Emit current phase, counts, and readout (e.g. after startup restore)."""
        label = self._get_label()
        if not self.is_running and self.state != PomoState.STOPPED:
            label = f"Paused ({label})"
        self.state_changed.emit(self.state.value, label)
        self._emit_update()

    def get_stats(self) -> dict:
        """Return persisted daily, all-time, and session-level focus metrics."""
        self._ensure_today()
        today = dict(self._days.get(self._today_str, {
            "completed_cycles": self.completed_cycles,
            "focus_seconds": self.completed_focus_seconds,
            "break_seconds": 0,
        }))
        return {
            "today_date": self._today_str,
            "today": today,
            "totals": dict(self._totals),
            "days": {k: dict(v) for k, v in self._days.items()},
            "sessions": [dict(entry) for entry in self._sessions],
        }

    def close(self):
        """Flush active timer state and stats cleanly to local storage."""
        if self.is_running and self._deadline is not None:
            self.remaining_seconds = max(0, math.ceil(self._deadline - self._clock()))
        self._timer.stop()
        self._save_state()

    def _ensure_today(self):
        today = self._today_fn().isoformat()
        if today == self._today_str:
            return
        self._today_str = today
        day = self._days.get(today, {})
        self.completed_cycles = int(day.get("completed_cycles", 0))
        self.completed_focus_seconds = int(day.get("focus_seconds", 0))

    def _record_session(self, phase_value: str, duration_seconds: int, completed: bool):
        self._ensure_today()
        day = self._days.setdefault(self._today_str, {
            "completed_cycles": 0,
            "focus_seconds": 0,
            "break_seconds": 0,
        })
        if completed:
            if phase_value == PomoState.WORKING.value:
                day["completed_cycles"] = int(day.get("completed_cycles", 0)) + 1
                day["focus_seconds"] = int(day.get("focus_seconds", 0)) + int(duration_seconds)
                self._totals["completed_cycles"] = int(self._totals.get("completed_cycles", 0)) + 1
                self._totals["focus_seconds"] = int(self._totals.get("focus_seconds", 0)) + int(duration_seconds)
            elif phase_value in (PomoState.SHORT_BREAK.value, PomoState.LONG_BREAK.value):
                day["break_seconds"] = int(day.get("break_seconds", 0)) + int(duration_seconds)
                self._totals["break_seconds"] = int(self._totals.get("break_seconds", 0)) + int(duration_seconds)
        day["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        self._sessions.append({
            "date": self._today_str,
            "ended_at": day["updated_at"],
            "phase": phase_value,
            "duration_seconds": int(duration_seconds),
            "completed": bool(completed),
        })
        if len(self._sessions) > 500:
            self._sessions = self._sessions[-500:]

    def _load_state(self):
        try:
            if not self._store_path.exists():
                return
            data = json.loads(self._store_path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, dict):
            return

        days = data.get("days")
        if isinstance(days, dict):
            self._days = {
                str(k): dict(v) for k, v in days.items() if isinstance(v, dict)
            }
        totals = data.get("totals")
        if isinstance(totals, dict):
            for key in ("completed_cycles", "focus_seconds", "break_seconds"):
                self._totals[key] = max(0, int(totals.get(key, 0)))
        sessions = data.get("sessions")
        if isinstance(sessions, list):
            self._sessions = [dict(s) for s in sessions[-500:] if isinstance(s, dict)]

        today_entry = self._days.get(self._today_str, {})
        self.completed_cycles = max(0, int(today_entry.get("completed_cycles", 0)))
        self.completed_focus_seconds = max(0, int(today_entry.get("focus_seconds", 0)))

        current = data.get("current")
        if isinstance(current, dict):
            state_val = current.get("state")
            valid_states = {s.value: s for s in PomoState if s != PomoState.STOPPED}
            if state_val in valid_states:
                total = max(1, int(current.get("total_seconds", self.work_duration)))
                remaining = max(1, min(total, int(current.get("remaining_seconds", total))))
                self.state = valid_states[state_val]
                self.total_seconds = total
                self.remaining_seconds = remaining
                # Restore paused so restarts never fire an unexpected chime immediately.
                self._paused_remaining = float(remaining)

    def _save_state(self):
        try:
            self._ensure_today()
            if self.completed_cycles or self.completed_focus_seconds or self._today_str in self._days:
                day = self._days.setdefault(self._today_str, {
                    "completed_cycles": 0,
                    "focus_seconds": 0,
                    "break_seconds": 0,
                })
                day["completed_cycles"] = max(int(day.get("completed_cycles", 0)), int(self.completed_cycles))
                day["focus_seconds"] = max(int(day.get("focus_seconds", 0)), int(self.completed_focus_seconds))
                day.setdefault("break_seconds", 0)
                day["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")

            payload = {
                "version": 1,
                "days": self._days,
                "totals": self._totals,
                "sessions": self._sessions[-500:],
                "current": {
                    "state": self.state.value,
                    "remaining_seconds": int(self.remaining_seconds),
                    "total_seconds": int(self.total_seconds),
                    "was_running": bool(self.is_running),
                    "saved_at": datetime.datetime.now().isoformat(timespec="seconds"),
                },
            }
            write_json(self._store_path, payload)
        except Exception:
            pass

    def _get_label(self) -> str:
        if self.state == PomoState.WORKING:
            return f"Focus Sprint #{self.completed_cycles + 1}"
        elif self.state == PomoState.SHORT_BREAK:
            return "Short Break"
        elif self.state == PomoState.LONG_BREAK:
            return "Long Break"
        return "Pomodoro Idle"

    def _emit_update(self):
        mins = max(0, self.remaining_seconds) // 60
        secs = max(0, self.remaining_seconds) % 60
        formatted = f"{mins:02d}:{secs:02d}"
        progress = 1.0 - (max(0, self.remaining_seconds) / max(1, self.total_seconds))
        self.time_updated.emit(self.remaining_seconds, self.total_seconds, formatted, progress)

    def _play_chime(self):
        """Soft harmonic chime on Windows without blocking Qt event loop."""
        if not self.sound_enabled:
            return

        def _sound_worker():
            try:
                sound_path = resource_path("assets/sounds/chime.wav")
                if sound_path.exists():
                    winsound.PlaySound(str(sound_path), winsound.SND_ASYNC | winsound.SND_FILENAME)
                    return
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            except Exception:
                pass

        threading.Thread(target=_sound_worker, daemon=True).start()

    def get_discord_status(self):
        """Returns details suitable for Discord RPC."""
        if not self.is_running or self.state == PomoState.STOPPED:
            return None
        now = int(time.time())
        end_time = now + self.remaining_seconds
        return {
            "state": self._get_label(),
            "details": f"Cycle {self.completed_cycles + 1} | Productivity Notch",
            "end": end_time
        }
