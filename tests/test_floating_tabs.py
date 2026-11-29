"""Live content must remain visible and functional after moving between windows."""

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import QLabel, QPushButton

from poppy.core.window import DynamicNotchWindow, NotchState
from poppy.ui.components import CardFrame


@pytest.fixture
def window(audit_app, monkeypatch):
    window = DynamicNotchWindow()
    monkeypatch.setattr(window, "_get_current_screen_geometry", lambda: QRect(0, 0, 1440, 1000))
    monkeypatch.setattr(window.lyrics_manager, "request_lyrics", lambda *args: None)
    window._is_pinned = True
    window.show()
    window._transition_to(NotchState.EXPANDED)
    window.anim.setCurrentTime(window.anim.duration())
    window._anim_opacity.setCurrentTime(window._anim_opacity.duration())
    audit_app.processEvents()
    yield window
    window.close()


@pytest.mark.parametrize("name", ["Home", "Music", "Calendar", "Clipboard", "Docs", "Desktops", "Timer", "Shelf", "Notes"])
def test_float_shows_live_content_and_close_keeps_current_tab(window, audit_app, name):
    window._switch_to_tab_by_name(name, animate=False)
    view = window.tab_stack.currentWidget()
    index = window.tab_stack.currentIndex()
    window._pop_out_current_tab()
    audit_app.processEvents()
    dialog = window._floating_windows[0]
    assert dialog.windowFlags() & Qt.WindowType.FramelessWindowHint
    assert view.window() is dialog
    assert view.isVisible() and not view.isHidden()
    assert any(widget.isVisible() for widget in view.findChildren(QLabel) + view.findChildren(QPushButton))
    assert dialog.rect().contains(view.geometry())
    # Repeating the action raises the existing window rather than making a copy.
    window._pop_out_current_tab()
    assert window._floating_windows == [dialog]
    other = "Timer" if name == "Home" else "Home"
    window._switch_to_tab_by_name(other, animate=False)
    selected = window.tab_stack.currentWidget()
    dialog.close_button.click()
    audit_app.processEvents()
    assert window.tab_stack.widget(index) is view
    assert window.tab_stack.currentWidget() is selected
    assert window._floating_windows == []
    window._switch_to_tab_by_name(name, animate=False)
    assert view.isVisible()


def test_timer_readout_popout_uses_live_modes_without_detaching_the_tab(window, audit_app):
    window._switch_to_tab_by_name("Timer", animate=False)
    timer = window.tab_timer
    timer.btn_popout.click()
    popout = timer._popout
    audit_app.processEvents()
    assert popout.isVisible()
    assert popout.windowFlags() & Qt.WindowType.FramelessWindowHint
    assert timer.window() is window
    assert popout.skip.isVisible()
    popout.toggle.click()
    assert window.pomodoro.is_running and popout.toggle.accessibleName() == "Pause timer"
    timer.btn_toggle.click()
    assert not window.pomodoro.is_running and popout.toggle.accessibleName() == "Start timer"
    window._on_pomo_time_updated(89, 120, "01:29", .25)
    assert popout.readout.text() == "01:29"

    for index, mode, value, expected in (
        (1, timer.countdown, 35, "04:25"),
        (2, timer.stopwatch, 3700, "1:01:40"),
    ):
        timer.mode.setCurrentIndex(index)
        timer.btn_popout.click()
        assert timer._popout is popout
        assert popout.skip.isHidden()
        window._switch_to_tab_by_name("Home", animate=False)
        popout.toggle.click()
        assert mode.toggle.text() == "Pause" and popout.toggle.accessibleName() == "Pause timer"
        popout.toggle.click()
        assert mode.toggle.text() == "Resume" and popout.toggle.accessibleName() == "Resume timer"
        mode._elapsed = value
        mode._update_time()
        assert popout.isVisible() and popout.readout.text() == expected
        window._switch_to_tab_by_name("Timer", animate=False)

    popout.close_button.click()
    assert not popout.isVisible()
    assert timer.stopwatch.readout.text() == "1:01:40"
    timer.btn_popout.click()
    popout.reset.click()
    assert timer.stopwatch.readout.text() == popout.readout.text() == "00:00"


def test_floating_music_keeps_lyrics_and_notes_survive_round_trip(window, audit_app, monkeypatch):
    requested = []
    monkeypatch.setattr(window.lyrics_manager, "request_lyrics", lambda *args: requested.append(args))
    window._switch_to_tab_by_name("Music", animate=False)
    window._on_media_changed({"title": "First track", "artist": "Artist"})
    window._pop_out_current_tab()
    dialog = window._floating_windows[0]
    window._switch_to_tab_by_name("Home", animate=False)
    window._on_media_changed({"title": "Next track", "artist": "Another artist"})
    assert requested[-1] == ("Next track", "Another artist", "", 0)
    assert window.tab_music.lbl_title.toolTip() == "Next track"
    audit_app.processEvents()
    assert window.tab_music.lbl_title.width() >= window.tab_music.lbl_large_art.width()
    assert window.tab_music.lbl_title.text() == "Next track"
    assert window.tab_music.lbl_artist.text() == "Another artist"
    dialog.close()
    window._switch_to_tab_by_name("Notes", animate=False)
    editor = window.tab_notes.editor
    editor.setPlainText("Keep this note")
    window._pop_out_current_tab()
    audit_app.processEvents()
    assert editor.isVisible()
    window._floating_windows[0].close()
    assert window.tab_notes.editor is editor
    assert editor.toPlainText() == "Keep this note"


def test_floating_music_fits_short_screen_and_theme_changes(window, audit_app, monkeypatch):
    screen = QRect(0, 0, 800, 600)
    monkeypatch.setattr(window, "_get_current_screen_geometry", lambda: screen)
    window._switch_to_tab_by_name("Music", animate=False)
    window.tab_music.update_sessions_list([{"index": i, "display_name": f"Player {i}"} for i in range(4)], 0)
    window._pop_out_current_tab()
    dialog = window._floating_windows[0]
    for name in ("Classic", "Soft", "Instrument", "Paper"):
        window._apply_live_appearance({"layout": name, "mode": "Light", "layout_version": 3})
        audit_app.processEvents()
        assert screen.contains(dialog.geometry())
        assert window.tab_music.isVisible()
        for control in (window.tab_music.btn_play, window.tab_music.scrubber, window.tab_music.vol_slider):
            assert dialog.rect().contains(QRect(control.mapTo(dialog, control.rect().topLeft()), control.size()))
    dialog.close()
