"""
Tests for Synchronized Lyrics, Timeline Scrubber, and Auto-Dismiss features.
"""

import pytest
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from poppy.core.lyrics_manager import parse_lrc, LyricsManager
from poppy.ui.components import ClickableSlider, SpotifyLyricsWidget
from poppy.ui.views import MusicTabView


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if not app:
        app = QApplication([])
    return app


def test_parse_lrc_basic():
    sample_lrc = """
[00:12.50]Line 1
[00:15.00]Line 2
[01:02.30]Line 3
"""
    parsed = parse_lrc(sample_lrc)
    assert len(parsed) == 3
    assert parsed[0] == (12.5, "Line 1")
    assert parsed[1] == (15.0, "Line 2")
    assert parsed[2] == (62.3, "Line 3")


def test_parse_lrc_unsorted_and_empty():
    sample_lrc = """
[01:00.00]Second line
[00:30.00]First line
[invalid]Not a line
[00:00.00]
"""
    parsed = parse_lrc(sample_lrc)
    assert len(parsed) == 2
    assert parsed[0] == (30.0, "First line")
    assert parsed[1] == (60.0, "Second line")


def test_lrc_offset_and_slower_recording_timestamps(qapp, monkeypatch):
    import io
    import json
    from urllib.parse import parse_qs, urlsplit

    original = {
        "trackName": "Example",
        "artistName": "Artist",
        "duration": 100,
        "syncedLyrics": "[offset:+1000]\n[00:11.00]<00:11.00>深<00:11.40>夜\n[00:21.00]Chorus",
    }
    manager = LyricsManager()

    def fetch(request, timeout):
        query = parse_qs(urlsplit(request.full_url).query)
        records = [original] if query.get("track_name") == ["Example"] else []
        return io.BytesIO(json.dumps(records).encode())

    monkeypatch.setattr(manager, "_urlopen", fetch)
    try:
        assert parse_lrc(original["syncedLyrics"]) == [(10, "深夜"), (20, "Chorus")]
        assert manager._best_match([original], "Example - Slowed", "Artist", duration=100) is None
        result = manager._query_lrclib("Example - Slowed", "Artist", "", duration=125)
        assert parse_lrc(result["syncedLyrics"], word_timing=True) == [
            (12.5, "深夜", ((12.5, "深"), (13.0, "夜"))),
            (25, "Chorus"),
        ]
    finally:
        manager.close()


def test_synced_lyrics_keyboard_seek_and_tab_exit(qapp):
    from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget

    window = QWidget()
    layout = QVBoxLayout(window)
    lyrics = SpotifyLyricsWidget()
    layout.addWidget(lyrics)
    after = QPushButton("After lyrics")
    layout.addWidget(after)
    lyrics.set_synced_lyrics([(i * 5.0, f"Line {i}") for i in range(30)])
    seeks = []
    lyrics.seek_requested.connect(seeks.append)
    window.resize(420, 280)
    window.show()
    window.activateWindow()
    qapp.processEvents()
    first, second = lyrics._line_buttons[:2]
    first.setFocus(Qt.FocusReason.TabFocusReason)
    assert first.hasFocus()
    QTest.keyClick(first, Qt.Key.Key_Down)
    assert second.hasFocus()
    lyrics.update_playback_time(60)
    assert second.hasFocus()
    QTest.keyClick(second, Qt.Key.Key_Return)
    assert seeks == [5.0]
    QTest.keyClick(second, Qt.Key.Key_Tab)
    assert after.hasFocus()


@pytest.mark.live_service
def test_lyrics_query_lrclib_mind_over_matter():
    mgr = LyricsManager()
    data = mgr._query_lrclib("Mind Over Matter (Reprise)", "Young the Giant", "Mirrorball / Mind Over Matter (Reprise)")
    assert data is not None
    assert bool(data.get("syncedLyrics")) is True
    synced = parse_lrc(data.get("syncedLyrics"))
    assert len(synced) > 10
    assert any("matter" in text.lower() for _, text in synced)



def test_music_tab_format_time(qapp):
    tab = MusicTabView()
    assert tab._format_time(0.0) == "00:00"
    assert tab._format_time(65.0) == "01:05"
    assert tab._format_time(3600.0) == "60:00"


def test_spotify_lyrics_widget_sync_and_progress(qapp):
    widget = SpotifyLyricsWidget()
    widget.show()
    synced = [
        (5.0, "Intro"),
        (10.0, "Verse 1"),
        (20.0, "Chorus")
    ]
    widget.set_synced_lyrics(synced)
    assert len(widget._line_buttons) == 3
    assert widget.content_stack.currentIndex() == 0

    # Time before any lyrics
    widget.update_playback_time(2.0)
    assert widget._current_line_idx == -1

    # Time at Intro
    widget.update_playback_time(5.5)
    assert widget._current_line_idx == 0
    assert widget._line_buttons[0]._is_active
    assert not widget._line_buttons[1]._is_active

    # Time at Chorus
    widget.update_playback_time(22.0)
    assert widget._current_line_idx == 2
    assert widget._line_buttons[2]._is_active
    assert not widget._line_buttons[0]._is_active


def test_new_lyrics_center_the_current_line_after_layout(qapp):
    from PySide6.QtTest import QTest
    widget = SpotifyLyricsWidget()
    widget.resize(400, 300)
    widget.show()
    widget.set_synced_lyrics([(i * 5, f"Lyric line {i}") for i in range(80)])
    widget.update_playback_time(200)
    QTest.qWait(30)
    widget._scroll_anim.setCurrentTime(widget._scroll_anim.duration())
    line = widget._line_buttons[40]
    bar = widget.scroll_area.verticalScrollBar()
    assert bar.value() > 0
    assert 0 <= line.y() - bar.value()
    assert line.y() - bar.value() + line.height() <= widget.scroll_area.viewport().height()


def test_lyrics_start_at_top_then_hold_active_line_at_center(qapp):
    widget = SpotifyLyricsWidget()
    widget.resize(460, 320)
    widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    widget.show()
    widget.setFocus()
    widget.set_synced_lyrics([(5.0 + i * 4, f"Lyric line {i}") for i in range(9)])
    bar = widget.scroll_area.verticalScrollBar()

    def seek(position):
        widget.update_playback_time(position)
        qapp.processEvents()
        widget._scroll_anim.setCurrentTime(widget._scroll_anim.duration())

    seek(0)
    assert bar.value() == 0
    assert widget._line_buttons[0].y() <= 8
    seek(9)
    assert bar.value() == 0
    for index in (4, 8):
        seek(5 + index * 4)
        midpoint = widget.scroll_area.viewport().height() // 2
        assert abs(widget._line_buttons[index].geometry().center().y() - bar.value() - midpoint) <= 1
    seek(0)
    assert bar.value() == 0


def test_word_by_word_lyrics_highlight_and_timeline_jitter_guard(qapp):
    from poppy.ui.views import MusicTabView

    enhanced = "[00:10.00]<00:10.00>Hello <00:10.50>dark <00:12.50>world"
    assert parse_lrc(enhanced) == [(10.0, "Hello dark world")]

    widget = SpotifyLyricsWidget()
    widget.set_synced_lyrics([
        *parse_lrc(enhanced, word_timing=True),
        (13.0, "Next line here"),
    ])
    widget.update_playback_time(9.99)
    assert widget._current_line_idx == -1
    widget.update_playback_time(10.0)
    row0 = widget._line_buttons[0]
    assert row0._is_active is True
    assert row0._lbl.textFormat() == Qt.TextFormat.RichText
    start_html = row0._lbl.text()
    assert row0._last_timed_state == (True, False, False)

    widget.update_playback_time(10.5)
    end_html = row0._lbl.text()
    assert end_html != start_html
    assert row0._last_timed_state == (True, True, False)
    widget.update_playback_time(12.49)
    assert row0._lbl.text() == end_html
    widget.update_playback_time(12.5)
    assert row0._last_timed_state == (True, True, True)
    widget.update_playback_time(10.0)
    assert row0._lbl.text() == start_html

    widget.update_playback_time(13.0)
    assert row0._is_active is False
    assert row0._lbl.textFormat() == Qt.TextFormat.PlainText
    assert row0._lbl.text() == "Hello dark world"
    row1 = widget._line_buttons[1]
    assert row1._is_active
    assert row1._lbl.textFormat() == Qt.TextFormat.RichText
    assert row1._last_timed_state == (True, False, False)
    widget.update_playback_time(14.5)
    assert row1._last_timed_state == (True, True, True)

    tab = MusicTabView()
    tab.update_timeline(20.0, 120.0, True)
    tab._pos_sec = 20.5
    tab.update_timeline(20.1, 120.0, True)
    assert tab._pos_sec == 20.5
    tab.update_timeline(21.0, 120.0, True)
    assert tab._pos_sec == 21.0


def test_estimated_words_finish_before_next_line_or_instrumental_break(qapp):
    widget = SpotifyLyricsWidget()
    widget.set_synced_lyrics([(5.0, "One two three"), (5.6, "Short line"), (30.0, "Last line")])
    widget.update_playback_time(5.4)
    assert widget._line_buttons[0]._last_timed_state == (True, True, True)
    widget.update_playback_time(6.3)
    assert widget._line_buttons[1]._last_timed_state == (True, True)
    widget.set_plain_lyrics("A line without timing")
    widget.update_playback_time(30.0)
    assert widget._line_buttons == []


def test_media_position_includes_time_since_windows_sample(monkeypatch):
    from poppy.core.media_manager import MediaManager, SessionData

    monkeypatch.setattr("poppy.core.media_manager.time.monotonic", lambda: 105)
    manager = MediaManager()
    manager.sessions = [SessionData(0, None, "player", "Track", "Artist", "", True,
                                    position_sec=20, duration_sec=120, sampled_at=104.5)]
    assert manager.get_timeline() == (20.5, 120, True)


def test_clickable_slider_jump(qapp):
    slider = ClickableSlider(Qt.Orientation.Horizontal)
    slider.setRange(0, 100)
    slider.setValue(10)
    assert slider.value() == 10


def test_audio_peak_meter_telemetry():
    from poppy.core.system_controls import AudioPeakMeter
    meter = AudioPeakMeter.get_instance()
    peaks = meter.get_peaks()
    assert isinstance(peaks, tuple)
    assert len(peaks) == 3
    master, left, right = peaks
    assert 0.0 <= master <= 1.0
    assert 0.0 <= left <= 1.0
    assert 0.0 <= right <= 1.0


def test_audio_visualizer_bars_fluid_physics(qapp):
    from poppy.ui.components import AudioVisualizerBars
    viz = AudioVisualizerBars()
    viz.show()
    assert len(viz._heights) == 4
    for h in viz._heights:
        assert h == 2.5

    class Meter:
        peaks = (0.0, 0.0, 0.0)

        def get_peaks(self):
            return self.peaks

    viz._meter = Meter()

    # Start playing
    viz.set_playing(True)
    assert viz._is_playing is True
    assert viz._timer.isActive()

    # Step simulation
    viz._animate_bars()
    assert viz._heights == [2.5] * 4
    viz._meter.peaks = (0.6, 0.4, 0.2)
    viz._animate_bars()
    assert all(h > 2.5 for h in viz._heights)
    viz.set_muted(True)
    for _ in range(30):
        viz._animate_bars()
    assert all(h < 2.51 for h in viz._heights)
    viz.set_muted(False)
    viz._animate_bars()
    assert all(h > 2.51 for h in viz._heights)
    for h in viz._heights:
        assert 2.5 <= h <= 14.0

    # Stop playing -> should trigger decay
    viz.set_playing(False)
    assert viz._is_playing is False
    # Simulate a decay tick
    viz._animate_bars()
    for h in viz._heights:
        assert 2.5 <= h <= 14.0


@pytest.mark.live_service
def test_netease_romanized_synced_lyrics():
    mgr = LyricsManager()
    data = mgr._query_netease("Dilliwaali Girlfriend", "Pritam")
    assert data is not None
    assert bool(data.get("syncedLyrics")) is True
    synced = parse_lrc(data.get("syncedLyrics"))
    assert len(synced) > 10
    # Must have Romanized lyrics matching Spotify, NOT Gurmukhi script
    assert any("girlfriend" in text.lower() or "dilliwali" in text.lower() for _, text in synced)


