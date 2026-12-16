"""Exercise the reported bugs with isolated profiles and Windows service doubles."""

import asyncio
import ctypes
import json
import sys
from datetime import date
from threading import Event, get_ident
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QBuffer, QIODevice, QMimeData, QPoint, QRect, Qt, QUrl
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QPushButton

from poppy import main
from poppy.core import brightness_flyout, screenshot_watcher, screentime_manager, system_controls, window
from poppy.core.discord_rpc import DiscordRPCManager
from poppy.core.media_manager import MediaManager
from poppy.core.storage import data_path
from poppy.core.system_features import ClipboardHistoryManager
from poppy.core.updates import UpdateChecker
from poppy.core.weather_manager import WeatherManager
from poppy.ui.extended_views import CalendarTabView, DocsTabView
from poppy.ui.views import HomeTabView


def test_startup_recovers_invalid_settings_section_without_erasing_profile():
    profile = data_path("config.json")
    profile.parent.mkdir(parents=True, exist_ok=True)
    saved = {"appearance": None, "notifications": {"sound": False}, "custom": ["keep"]}
    profile.write_text(json.dumps(saved), encoding="utf-8")
    config = main.load_config()
    assert config["appearance"]["layout"] == "Classic"
    assert config["notifications"] == {"sound": False}
    assert config["custom"] == ["keep"]
    assert json.loads(profile.read_text(encoding="utf-8")) == saved


def test_alert_has_a_visible_fallback_with_the_tray_hidden(monkeypatch):
    alerts, tray_alerts = [], []
    monkeypatch.setattr(main.QToolTip, "showText", lambda *args, **kwargs: alerts.append(args))
    tray = SimpleNamespace(isVisible=lambda: False, supportsMessages=lambda: True,
                           showMessage=lambda *args: tray_alerts.append(args))
    notch = SimpleNamespace(_displayed_geometry=lambda: QRect(20, 0, 240, 30))
    main.show_notification(notch, tray, "Download ready", "notes & music.zip")
    assert alerts[0][:2] == (QPoint(28, 35), "<b>Download ready</b><br>notes &amp; music.zip")
    assert not tray_alerts
    tray.isVisible = lambda: True
    main.show_notification(notch, tray, "Download ready", "notes & music.zip")
    assert tray_alerts == [("Download ready", "notes & music.zip")]
    assert len(alerts) == 1


def test_media_keeps_selected_browser_session_across_polls():
    class Session:
        source_app_user_model_id = "chrome.exe"

        def __init__(self, title):
            self.title = title

        def get_playback_info(self):
            return None

        async def try_get_media_properties_async(self):
            return SimpleNamespace(title=self.title, artist="", album_title="", thumbnail=None)

        def get_timeline_properties(self):
            return None

    manager = MediaManager()
    titles = ["First", "Second"]
    manager._session_manager = SimpleNamespace(get_sessions=lambda: [Session(title) for title in titles])

    async def refresh():
        await manager._refresh_all_sessions()
        return manager.sessions[manager.get_active_index()].title

    assert asyncio.run(refresh()) == "First"
    manager.select_session(1)
    assert asyncio.run(refresh()) == "Second"
    titles.reverse()
    assert asyncio.run(refresh()) == "Second"
    titles[0] = "Second tab's next track"
    assert asyncio.run(refresh()) == "Second tab's next track"


def test_discord_enable_disable_and_client_change_keep_one_rpc_worker(monkeypatch):
    activity = []
    sent = Event()
    disconnected = Event()

    class Presence:
        def __init__(self, client_id):
            self.client_id = client_id
            self.owner = get_ident()

        def connect(self):
            assert get_ident() == self.owner

        def update(self, **payload):
            assert get_ident() == self.owner
            activity.append((self.client_id, payload["details"], self.owner))
            sent.set()

        def close(self):
            assert get_ident() == self.owner
            disconnected.set()

    monkeypatch.setitem(sys.modules, "pypresence", SimpleNamespace(Presence=Presence))
    rpc = DiscordRPCManager({"enabled": False})
    try:
        for client in ("first", "second"):
            sent.clear()
            rpc.update_config({"enabled": True, "mode": "custom", "client_id": client,
                               "custom_presence": {"details": client}})
            assert sent.wait(2)
        disconnected.clear()
        rpc.update_config({"enabled": False})
        assert disconnected.wait(2) and not rpc._connected
        sent.clear()
        rpc.update_config({"enabled": True, "mode": "custom", "client_id": "third",
                           "custom_presence": {"details": "third"}})
        assert sent.wait(2)
        assert [(client, details) for client, details, _ in activity] == [
            ("first", "first"), ("second", "second"), ("third", "third")]
        assert {owner for _, _, owner in activity} == {rpc._worker_thread.ident}
    finally:
        rpc.close()
        rpc._worker_thread.join(2)
    assert not rpc._worker_thread.is_alive()


def test_display_primary_ignores_window_position_and_display_numbers_are_exact(monkeypatch):
    screens = [SimpleNamespace(geometry=lambda i=i: QRect(i * 1000, 0, 1000, 800),
                               name=lambda i=i: str(i)) for i in range(10)]
    monkeypatch.setattr(window.QGuiApplication, "screens", lambda: screens)
    monkeypatch.setattr(window.QGuiApplication, "primaryScreen", lambda: screens[0])
    monkeypatch.setattr(window.QGuiApplication, "screenAt", lambda _: screens[1])
    notch = SimpleNamespace(_display="Primary", geometry=screens[1].geometry)
    assert window.DynamicNotchWindow._get_current_screen_geometry(notch) == screens[0].geometry()
    notch._display = "Display 10 (1000x800)"
    assert window.DynamicNotchWindow._get_current_screen_geometry(notch) == screens[9].geometry()


@pytest.mark.parametrize("channels", [1, 2, 6])
def test_audio_meter_reads_the_actual_channel_count(channels):
    from ctypes import POINTER, c_float, c_void_p, wintypes

    @ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, POINTER(c_float))
    def master(_, result):
        result[0] = 0.75
        return 0

    @ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, POINTER(wintypes.UINT))
    def count(_, result):
        result[0] = channels
        return 0

    @ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, wintypes.UINT, POINTER(c_float))
    def peaks(_, requested, result):
        if requested != channels:
            return -2147024809
        for index in range(channels):
            result[index] = 0.25 if index == 0 else 0.5
        return 0

    table = (c_void_p * 6)()
    for index, callback in enumerate((master, count, peaks), 3):
        table[index] = ctypes.cast(callback, c_void_p).value
    instance = ctypes.pointer(ctypes.cast(table, POINTER(c_void_p)))
    meter = system_controls.AudioPeakMeter.__new__(system_controls.AudioPeakMeter)
    meter._pMeter = ctypes.cast(instance, c_void_p)
    meter._release = lambda _: None
    assert meter.get_peaks() == (0.75, 0.25, 0.25 if channels == 1 else 0.5)


@pytest.mark.parametrize("key, level", [(0xAE, 0), (0xAF, 100)])
def test_volume_limit_feedback_requires_matching_passthrough_key(monkeypatch, key, level):
    displayed, passed = [], []
    current = (level, False)
    flyout = brightness_flyout.BrightnessFlyout(
        lambda: True, lambda *_: None, read_volume=lambda: current,
        show_volume=lambda *args: displayed.append(args),
    )
    monkeypatch.setattr(brightness_flyout, "monotonic", lambda: 10.0)
    flyout._user32 = SimpleNamespace(CallNextHookEx=lambda *args: passed.append(args) or 7)
    flyout._volume = current
    flyout._volume_window = (42, 10.0)
    flyout._clipped = (42, None)
    flyout._poll_volume()
    assert not displayed
    value = ctypes.c_uint32(key)
    assert flyout._keyboard_event(0, 0x100, ctypes.addressof(value)) == 7
    flyout._poll_volume()
    flyout._poll_volume()
    assert len(passed) == 1 and displayed == [(current, current)]


def test_capture_shield_retains_state_when_windows_rejects_toggle(monkeypatch):
    notices = []
    notch = SimpleNamespace(_is_screen_shielded=True, winId=lambda: 1, btn_hdr_shield=QPushButton(),
                            message_requested=SimpleNamespace(emit=lambda *args: notices.append(args)))
    notch.btn_hdr_shield.setToolTip("Active")
    monkeypatch.setattr(window.ScreenCaptureShield, "set_shield", lambda *args: False)
    window.DynamicNotchWindow._toggle_screen_shield(notch)
    assert notch._is_screen_shielded and notch.btn_hdr_shield.toolTip() == "Active"
    assert notices[0][0] == "Screen Capture Shield"


def test_calendar_navigation_schedules_in_the_visible_month():
    calendar = CalendarTabView()
    calendar.current_year, calendar.current_month = 2026, 1
    calendar.selected_date = date(2026, 1, 31)
    calendar._next_month()
    calendar.input_event.setText("February event")
    calendar.input_event.returnPressed.emit()
    assert calendar.selected_date == date(2026, 2, 28)
    assert calendar.events["2026-02-28"][0]["title"] == "February event"
    assert calendar._day_buttons[calendar.selected_date].isChecked()


def test_clipboard_recopy_retries_unsaved_history(monkeypatch):
    history = ClipboardHistoryManager()
    with monkeypatch.context() as scoped:
        def fail(*args):
            raise OSError("transient write failure")

        scoped.setattr("poppy.core.system_features.write_json", fail)
        assert history.add_clip("Saved once")
    original = history.history[0]
    assert history.last_save_error
    assert history.add_clip("Saved once")
    assert not history.last_save_error
    assert json.loads(history.store_file.read_text(encoding="utf-8")) == [original]


def test_weather_ignores_old_requests_and_displays_the_configured_unit(monkeypatch):
    weather = WeatherManager({"weather": {"city": "London", "unit": "celsius"}})
    messages = []
    weather.weather_updated.connect(messages.append)
    london = weather._preferences()
    weather._publish(0, london, {"temp": 18, "city": "London", "unit": "°C"})
    weather.update_config({"weather": {"city": "Mumbai", "unit": "fahrenheit"}})
    weather._publish(0, london, {"temp": 19, "city": "London", "unit": "°C"})
    weather._publish(weather._request, weather._preferences(), {})
    assert messages[-1] == {"display_text": "Weather unavailable"}
    home = HomeTabView()
    home.update_weather({"temp": 77, "unit": "°F", "city": "Mumbai", "high": 81, "low": 69})
    assert all(value in home.lbl_weather_text.toolTip() for value in ("77°F", "81°F", "69°F"))


def test_docs_open_reports_a_missing_recent_pdf(monkeypatch, tmp_path):
    view = DocsTabView()
    view._add_recent(str(tmp_path / "removed.pdf"))
    def missing(_):
        raise FileNotFoundError

    monkeypatch.setattr("poppy.ui.extended_views.os.startfile", missing)
    next(button for button in view.findChildren(QPushButton) if button.text() == "Open").click()
    assert view.doc_status.text() == "This PDF was moved or deleted."


def test_screentime_clears_the_active_label_for_excluded_apps(monkeypatch):
    manager = screentime_manager.ScreenTimeManager({"screentime": {"excluded_apps": ["Private"]}})
    active = iter(("Editor", "Private"))
    monkeypatch.setattr(screentime_manager, "_get_idle_seconds", lambda: 0)
    monkeypatch.setattr(screentime_manager, "_get_active_app_info", lambda: (next(active), ""))
    manager._on_tick()
    assert manager._current_app == "Editor"
    manager._on_tick()
    assert not manager._current_app and manager.get_top_apps() == [("Editor", 1, "0m")]
    manager.close()


def test_only_local_urls_open_shelf_during_drag():
    transitions = []
    notch = SimpleNamespace(state=window.NotchState.COLLAPSED,
                            _transition_to=lambda *args, **kwargs: transitions.append((args, kwargs)))
    mime = QMimeData()
    accepted = []
    event = SimpleNamespace(mimeData=lambda: mime, ignore=lambda: accepted.append(False),
                            acceptProposedAction=lambda: accepted.append(True))
    mime.setUrls([QUrl("https://example.invalid/file")])
    window.DynamicNotchWindow.dragEnterEvent(notch, event)
    assert accepted == [False] and not transitions
    mime.setUrls([QUrl.fromLocalFile("C:/download.zip")])
    window.DynamicNotchWindow.dragEnterEvent(notch, event)
    assert accepted[-1] and transitions == [((window.NotchState.EXPANDED,), {"target_tab": "Shelf"})]


def test_turning_off_automatic_updates_cancels_only_automatic_reply():
    class Reply:
        def __init__(self, checker):
            self.checker = checker
            self.aborted = self.deleted = False

        def abort(self):
            self.aborted = True
            self.checker._finish(self)

        def deleteLater(self):
            self.deleted = True

    checker = UpdateChecker()
    results = []
    checker.checked.connect(lambda *args: results.append(args))
    automatic = checker._reply = Reply(checker)
    checker.configure(False)
    assert automatic.aborted and automatic.deleted and not results
    manual = checker._reply = Reply(checker)
    checker.check(manual=True)
    checker.configure(False)
    assert checker._reply is manual and not manual.aborted


def test_screenshot_staging_retries_busy_clipboard_and_accepts_windows_png(monkeypatch, audit_app):
    watcher = screenshot_watcher.ScreenshotWatcher()
    watcher.enabled = True
    image = QImage(32, 32, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.red)
    png = QBuffer()
    png.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(png, "PNG")
    mime = QMimeData()
    mime.setData('application/x-qt-windows-mime;value="PNG"', png.data())
    assert not mime.hasImage()
    permission = iter((None, False, True))
    clipboard = SimpleNamespace(mimeData=lambda: mime)
    monkeypatch.setattr(screenshot_watcher, "clipboard_history_permission", lambda: next(permission))
    monkeypatch.setattr(screenshot_watcher, "GetClipboardSequenceNumber", lambda: 1)
    monkeypatch.setattr(screenshot_watcher.QApplication, "clipboard", lambda: clipboard)
    captured = []
    watcher.screenshot_captured.connect(lambda path, image: captured.append((path, image)))
    watcher._on_clipboard_data_changed()
    watcher._debounce_timer.stop()
    watcher._process_clipboard()
    assert watcher._debounce_timer.isActive() and not captured
    watcher._debounce_timer.stop()
    watcher._process_clipboard()
    assert not watcher._debounce_timer.isActive() and not captured
    watcher._process_clipboard()
    from PySide6.QtTest import QTest
    for _ in range(100):
        if captured:
            break
        QTest.qWait(10)
    watcher.stop()
    assert len(captured) == 1
    path, staged_image = captured[0]
    assert QImage(path).pixelColor(0, 0) == staged_image.pixelColor(0, 0) == image.pixelColor(0, 0)


def test_capsule_slider_and_sticky_image_wa_delete_on_close(audit_app):
    from PySide6.QtGui import QPixmap
    from poppy.ui.components import CapsuleSlider
    from poppy.ui.sticky_note import FloatingStickyImage

    slider = CapsuleSlider()
    slider.resize(120, 30)
    slider._update_val_from_x(60.0)
    pixmap = QPixmap(120, 30)
    slider.render(pixmap)
    assert not pixmap.isNull()
    slider.close()

    img = FloatingStickyImage("")
    assert img.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    img.close()


def test_dictation_strips_crlf_vocabulary_and_netease_omits_cookie(monkeypatch):
    from poppy.core.dictation_api import _request_for
    from poppy.core.lyrics_manager import LyricsManager

    _, _, body = _request_for(
        "groq", "whisper-large-v3", "audio", b"RIFF", "", ["Alice\r\nContent-Disposition: evil"], "",
    )
    assert b"\r\nContent-Disposition: evil" not in body

    seen_headers = []

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return b'{"result":{"songs":[]}}'

    mgr = LyricsManager()
    monkeypatch.setattr(mgr, "_urlopen", lambda req, timeout=4: seen_headers.append(dict(req.header_items())) or FakeResp())
    mgr._query_netease("Song", "Artist")
    assert seen_headers and not any(k.casefold() == "cookie" for hdrs in seen_headers for k in hdrs)


def test_spotify_volume_coalesces_in_flight_drags_and_screenshot_defers_ignore_reset(audit_app, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    from poppy.core.spotify_playback import SpotifyPlayback, SCOPES
    from poppy.tests.test_spotify_playback import authorized, network_for, playback_state

    manager = SpotifyPlayback()
    authorized(manager)
    requests = network_for(manager, monkeypatch)
    manager._received_playback(200, playback_state())
    assert manager.set_volume("desktop", 25)
    assert manager.set_volume("desktop", 80)
    assert len(requests) == 1
    requests[0].complete(204)
    assert len(requests) == 2 and "volume_percent=80" in requests[1].request.url().toString()
    requests[1].complete(204)
    manager.close()

    img = QImage(16, 16, QImage.Format.Format_RGB32)
    img.fill(Qt.GlobalColor.blue)
    png_path = tmp_path / "shot.png"
    assert img.save(str(png_path), "PNG")
    watcher = screenshot_watcher.ScreenshotWatcher(shelf_dir=str(tmp_path))
    monkeypatch.setattr(screenshot_watcher.QApplication, "clipboard",
                        lambda: SimpleNamespace(setMimeData=lambda _mime: None))
    assert watcher.copy_image_for_chat(str(png_path))
    assert watcher._ignore_clipboard is True
    QTest.qWait(300)
    assert watcher._ignore_clipboard is False
    watcher.stop()


def test_media_fingerprint_compact_and_spotify_lyrics_token_cached(monkeypatch):
    from poppy.core.lyrics_manager import LyricsManager
    from poppy.core.media_manager import SessionData

    mgr = MediaManager()
    raw = b"\x01\x02" * 50000
    session = SessionData(
        index=0, session_obj=None, app_id="spotify.exe", title="Song", artist="Artist",
        album="Album", is_playing=True, thumbnail_bytes=raw, position_sec=0.0, duration_sec=100.0,
    )
    mgr.sessions = [session]
    fp = mgr._fingerprint(session)
    assert fp[6] == (len(raw), hash(raw))
    mgr.stop()

    token_calls = []

    class FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return json.dumps(self._payload).encode()

    def fake_urlopen(req, timeout=4):
        url = req.full_url
        if "get_access_token" in url:
            token_calls.append(url)
            return FakeResp({"accessToken": "tok-123", "accessTokenExpirationTimestampMs": 9999999999000})
        return FakeResp({"tracks": {"items": []}})

    lyrics = LyricsManager()
    monkeypatch.setattr(lyrics, "_urlopen", fake_urlopen)
    lyrics._query_spotify("Song One", "Artist", "spdc-abc")
    lyrics._query_spotify("Song Two", "Artist", "spdc-abc")
    assert len(token_calls) == 1


def test_storage_dpapi_roundtrip_and_settings_refresh_displays(audit_app, monkeypatch):
    from poppy.core import storage
    from poppy.ui.settings_window import SettingsWindow

    sealed_cookie = storage.protect_spotify_cookie("cookie-val")
    assert sealed_cookie and storage.spotify_cookie({"spotify_sp_dc_protected": sealed_cookie}) == "cookie-val"
    sealed_key = storage.protect_tavily_key("tvly-123")
    assert sealed_key and storage.tavily_key({"tavily_key_protected": sealed_key}) == "tvly-123"

    settings = SettingsWindow()
    fake_screens = [
        SimpleNamespace(geometry=lambda: QRect(0, 0, 1920, 1080)),
        SimpleNamespace(geometry=lambda: QRect(1920, 0, 2560, 1440)),
    ]
    monkeypatch.setattr("poppy.ui.settings_window.QGuiApplication.screens", lambda: fake_screens)
    settings._refresh_displays()
    items = [settings.combo_display.itemText(i) for i in range(settings.combo_display.count())]
    assert items == ["Primary", "Display 1 (1920x1080)", "Display 2 (2560x1440)"]
    settings.close()


def test_notch_stays_topmost_instead_of_hiding_in_fullscreen(monkeypatch):
    calls = []

    def fake_set_window_pos(hwnd, insert_after, x, y, cx, cy, flags):
        calls.append((hwnd.value, insert_after.value, x, y, cx, cy, flags))
        return 1

    popup_holder = {"popup": None}
    monkeypatch.setattr(window.QApplication, "platformName", staticmethod(lambda: "windows"))
    monkeypatch.setattr(window.QApplication, "activePopupWidget", staticmethod(lambda: popup_holder["popup"]))
    monkeypatch.setattr(window.ctypes.windll.user32, "SetWindowPos", fake_set_window_pos)

    dummy = SimpleNamespace(
        isVisible=lambda: True,
        _shutting_down=False,
        winId=lambda: 12345,
    )
    window.DynamicNotchWindow._ensure_topmost(dummy)
    assert calls == [(12345, window.wintypes.HWND(-1).value, 0, 0, 0, 0, 0x0013)]

    calls.clear()
    dummy.isVisible = lambda: False
    window.DynamicNotchWindow._ensure_topmost(dummy)
    assert calls == []

    dummy.isVisible = lambda: True
    dummy._shutting_down = True
    window.DynamicNotchWindow._ensure_topmost(dummy)
    assert calls == []

    dummy._shutting_down = False
    dummy._hidden_for_game = True
    window.DynamicNotchWindow._ensure_topmost(dummy)
    assert calls == []

    dummy._hidden_for_game = False
    popup_holder["popup"] = object()
    window.DynamicNotchWindow._ensure_topmost(dummy)
    assert calls == []


def test_classify_fullscreen_game_distinguishes_apps_and_games():
    classify = window._classify_fullscreen_game
    # Regular fullscreen apps must never hide Poppy, even if QUNS_RUNNING_D3D_FULL_SCREEN (3) is reported.
    assert classify("Chrome_WidgetWin_1", r"C:\Program Files\Google\Chrome\Application\chrome.exe", 3) is False
    assert classify("Chrome_WidgetWin_1", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", 2) is False
    assert classify("Qt5QWindowIcon", r"C:\Program Files\VideoLAN\VLC\vlc.exe", 3) is False
    assert classify("Chrome_WidgetWin_1", r"C:\Users\u\AppData\Local\Programs\Microsoft VS Code\Code.exe", 2) is False

    # Borderless and exclusive fullscreen games must hide/disable Poppy.
    assert classify(
        "UnrealWindow",
        r"C:\Riot Games\VALORANT\live\ShooterGame\Binaries\Win64\VALORANT-Win64-Shipping.exe",
        2,
    ) is True
    assert classify("UnityWndClass", r"C:\Games\Indie\MyGame.exe", 2) is True
    assert classify("CustomEngineWnd", r"D:\SteamLibrary\steamapps\common\CS2\game\bin\win64\cs2.exe", 2) is True
    assert classify("CustomD3DWnd", r"C:\Custom\UnknownGame.exe", 3) is True
    assert classify("CustomAppWnd", r"C:\Program Files\SomeApp\app.exe", 2) is False


def test_sync_game_mode_hides_disables_and_restores_notch():
    events = []

    class FakeTimer:
        def __init__(self, name):
            self.name = name

        def stop(self):
            events.append(("stop", self.name))

    class FakePopup:
        def __init__(self, name, visible=True):
            self.name = name
            self._visible = visible

        def isVisible(self):
            return self._visible

        def hide(self):
            self._visible = False
            events.append(("hide_popup", self.name))

    visible = [True]
    game_active = [True]

    dummy = SimpleNamespace(
        _shutting_down=False,
        _hidden_for_game=False,
        state=window.NotchState.PEEK,
        config={"notifications": {"enabled": True}, "notch": {"pill_levels": True}},
        pomodoro=SimpleNamespace(is_running=False, state=SimpleNamespace(value="idle")),
        _hover_peek_timer=FakeTimer("hover"),
        _leave_timer=FakeTimer("leave"),
        _peek_presence_timer=FakeTimer("presence"),
        _island_timer=FakeTimer("island"),
        _pill_level_timer=FakeTimer("pill"),
        peek_volume_menu=FakePopup("vol_menu", True),
        _app_mixer=FakePopup("mixer", True),
        _is_fullscreen_game_active=lambda: game_active[0],
        isVisible=lambda: visible[0],
        show=lambda: (visible.__setitem__(0, True), events.append(("show",))),
        hide=lambda: (visible.__setitem__(0, False), events.append(("hide",))),
        _transition_to=lambda st, animate=True: (
            setattr(dummy, "state", st),
            events.append(("transition", st, animate)),
        ),
        _ensure_topmost=lambda: events.append(("topmost",)),
    )

    # Entering a fullscreen game collapses, stops timers, hides notch, blocks alerts/pill levels, and skips topmost.
    window.DynamicNotchWindow._sync_game_mode(dummy)
    assert dummy._hidden_for_game is True
    assert visible[0] is False
    assert dummy.state == window.NotchState.COLLAPSED
    assert ("hide",) in events
    assert ("topmost",) not in events
    assert window.DynamicNotchWindow._alerts_allowed(dummy) is False
    assert window.DynamicNotchWindow._can_show_pill_level(dummy) is False

    # Exiting the fullscreen game restores visibility and re-asserts topmost.
    events.clear()
    game_active[0] = False
    window.DynamicNotchWindow._sync_game_mode(dummy)
    assert dummy._hidden_for_game is False
    assert visible[0] is True
    assert ("show",) in events
    assert ("topmost",) in events
    assert window.DynamicNotchWindow._alerts_allowed(dummy) is True
    assert window.DynamicNotchWindow._can_show_pill_level(dummy) is True


def test_diagnostics_logs_poppy_hierarchy_and_redacts_tool_fields(monkeypatch):
    import logging
    import threading
    from logging.handlers import RotatingFileHandler
    from pathlib import Path
    from poppy.core import diagnostics
    from poppy.ui.live_assistant import _safe_log_fields

    poppy_logger = logging.getLogger("poppy")
    before_handlers = list(poppy_logger.handlers)
    prev_sys_hook, prev_thread_hook = sys.excepthook, threading.excepthook
    prev_crash = diagnostics._crash_file
    monkeypatch.setattr(diagnostics.faulthandler, "enable", lambda *_args: None)
    try:
        diagnostics.start_diagnostics("0.1.21")
        diagnostics.start_diagnostics("0.1.21")
        log_path = data_path("diagnostics.log").resolve()
        matching = [
            h for h in poppy_logger.handlers
            if isinstance(h, RotatingFileHandler) and Path(getattr(h, "baseFilename", "")).resolve() == log_path
        ]
        assert len(matching) == 1
        logging.getLogger("poppy.core.live_desktop").info("diag-hierarchy-check")
        matching[0].flush()
        assert "diag-hierarchy-check" in log_path.read_text(encoding="utf-8")
    finally:
        for h in list(poppy_logger.handlers):
            if h not in before_handlers:
                poppy_logger.removeHandler(h)
                h.close()
        if diagnostics._crash_file is not None and diagnostics._crash_file is not prev_crash:
            diagnostics._crash_file.close()
        diagnostics._crash_file = prev_crash
        sys.excepthook, threading.excepthook = prev_sys_hook, prev_thread_hook

    formatted = _safe_log_fields(
        {"operation": "pause", "source": "Spotify", "text": "secret-user-text", "query": "private"},
        {"error": "requested_media_source_not_selected", "returncode": 0, "message": "secret-reply"},
    )
    assert "operation=pause" in formatted and "source=Spotify" in formatted and "returncode=0" in formatted
    assert "error=requested_media_source_not_selected" in formatted
    assert "secret-user-text" not in formatted and "private" not in formatted and "secret-reply" not in formatted


def test_media_control_playback_matches_any_active_session_by_source():
    import threading
    from poppy.core.media_manager import SessionData

    class FakeSession:
        def __init__(self):
            self.paused = False

        async def try_pause_async(self):
            self.paused = True
            return True

        def get_playback_info(self):
            return SimpleNamespace(playback_status=SimpleNamespace(name="PAUSED" if self.paused else "PLAYING"))

    loop = asyncio.new_event_loop()
    ready = Event()

    def run_loop():
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run_loop, daemon=True)
    thread.start()
    ready.wait(2)
    try:
        mgr = MediaManager()
        mgr._loop = loop
        mgr._running = True
        chrome_obj, spotify_obj = FakeSession(), FakeSession()
        chrome = SessionData(0, chrome_obj, "chrome.exe", "Video", "Channel", "", True)
        spotify = SessionData(1, spotify_obj, "Spotify.exe", "Song", "Artist", "", True)
        mgr.sessions = [chrome]
        mgr._selected_index = 0
        assert mgr.control_playback("pause", "Spotify", Event()) == {"error": "requested_media_source_not_selected"}

        mgr.sessions = [chrome, spotify]
        mgr._selected_index = 0
        res = mgr.control_playback("pause", "Spotify", Event())
        assert res == {"verified": True, "playing": False}
        assert spotify_obj.paused and not chrome_obj.paused
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2)
        loop.close()


def test_windows_com_interface_handles_rpc_e_changed_mode(monkeypatch):
    from ctypes import wintypes
    from poppy.core import system_features

    uninit_calls = []
    released = []
    ReleaseFn = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
    release_cb = ReleaseFn(lambda _this: released.append(True) or 0)
    vtable = (ctypes.c_void_p * 3)(0, 0, ctypes.cast(release_cb, ctypes.c_void_p))
    lpvtbl = ctypes.c_void_p(ctypes.addressof(vtable))

    class FakeFn:
        def __init__(self, impl):
            self._impl = impl
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            return self._impl(*args)

    co_init = FakeFn(lambda *_args: -2147417850)

    def co_create_impl(_clsid, _outer, _ctx, _iid, out_ptr):
        out_ptr._obj.value = ctypes.addressof(lpvtbl)
        return 0

    co_create = FakeFn(co_create_impl)
    fake_ole32 = SimpleNamespace(
        CoInitializeEx=co_init,
        CoCreateInstance=co_create,
        CoUninitialize=lambda: uninit_calls.append(True),
    )
    monkeypatch.setattr(system_features.ctypes, "WinDLL", lambda name: fake_ole32 if name == "ole32" else None)

    with system_features._windows_com_interface("e22ad333-b25f-460c-83d0-0581107395c9",
                                                "34723aff-0c9d-49d0-9896-7ab52df8cd8a") as (ptr, table):
        assert ptr.value == ctypes.addressof(lpvtbl)
        assert table[2] == vtable[2]

    assert co_init.restype is ctypes.c_long
    assert co_create.restype is ctypes.c_long
    assert released == [True]
    assert not uninit_calls


def test_finish_plan_rolls_back_once_on_transient_plan_review_error():
    from collections import deque
    from poppy.ui.live_assistant import LiveAssistant, SpokenPlan

    sent = []
    dummy = SimpleNamespace(
        _plan=None,
        _plan_review=SimpleNamespace(cancel=lambda: None),
        _plan_rounds=1,
        _plan_review_retries=0,
        _turn_steps=2,
        _last_verified_steps=[],
        _result=lambda call, payload: sent.append((call, payload)),
    )
    steps = [{"tool": "open_app", "args": {"app": "Spotify"}}, {"tool": "read_window", "args": {"detail": "controls"}}]
    dummy._plan = SpokenPlan(SimpleNamespace(cancelled=Event()), "open spotify", deque(steps))

    LiveAssistant._finish_plan(dummy, "plan_review_unavailable")
    assert dummy._plan_rounds == 0
    assert dummy._turn_steps == 0
    assert dummy._plan_review_retries == 1
    assert sent[-1][1]["error"] == "plan_review_unavailable"

    dummy._plan_rounds = 1
    dummy._turn_steps = 2
    dummy._plan = SpokenPlan(SimpleNamespace(cancelled=Event()), "open spotify", deque(steps))
    LiveAssistant._finish_plan(dummy, "plan_review_unavailable")
    assert dummy._plan_rounds == 1
    assert dummy._turn_steps == 2
    assert dummy._plan_review_retries == 1


def test_click_visual_accepts_numeric_coordinates_and_rejects_booleans():
    from poppy.core.live_tools import arguments

    assert arguments("click_visual", {"x": 500, "y": 300.4, "description": "Play button"}, tavily=False) == {
        "x": "500", "y": "300", "description": "Play button",
    }
    assert arguments("click_visual", {"x": True, "y": 100, "description": "Play button"}, tavily=False) is None
    assert arguments("click_visual", {"x": float("nan"), "y": 100, "description": "Play button"}, tavily=False) is None


def test_repeated_live_errors_present_bubble_feedback():
    from poppy.ui.live_assistant import LiveAssistant, _TOOL_FEEDBACK

    for key in ("invalid_or_excess_tool_call", "continuation_scope_changed", "one_plan_per_request"):
        assert _TOOL_FEEDBACK.get(key)

    presented = []
    shown = []
    timer_starts = []
    sent = []
    bubble = SimpleNamespace(
        isVisible=lambda: False,
        present=lambda: presented.append(True),
        show_status=lambda msg: shown.append(msg),
    )
    dummy = SimpleNamespace(
        _active=True,
        _plan=None,
        _turn_errors=0,
        _jobs={},
        _display_status="Working",
        _feedback="",
        _feedback_timer=SimpleNamespace(start=lambda *args: timer_starts.append(args)),
        _bubble=bubble,
        _status=lambda _text: None,
        send_response=SimpleNamespace(emit=lambda payload: sent.append(payload)),
    )

    for idx in range(3):
        call = SimpleNamespace(id=f"c{idx}", name="plan_actions")
        LiveAssistant._result(dummy, call, {"error": "invalid_or_excess_tool_call"})

    assert len(presented) == 1
    assert shown[-1] == "That kept failing — try rephrasing or saying it again"
    assert timer_starts[-1] == (5500,)
    assert len(sent) == 3


def test_detect_agent_cli_finds_agy_fallback_and_runs_hydrogen_low(monkeypatch, tmp_path):
    from poppy.core import live_desktop

    fake_home = tmp_path / "home"
    agy_bin = fake_home / ".gemini" / "bin"
    agy_bin.mkdir(parents=True)
    fake_agy = agy_bin / "agy.exe"
    fake_agy.write_text("", encoding="utf-8")

    monkeypatch.setattr(live_desktop.shutil, "which", lambda _name: None)
    monkeypatch.setattr(live_desktop.Path, "home", staticmethod(lambda: fake_home))
    assert live_desktop.detect_agent_cli("agy") == ("Antigravity CLI", str(fake_agy))

    captured = {}

    class FakeProc:
        returncode = 0

        def __init__(self, cmd, **_kwargs):
            captured["cmd"] = cmd

        def poll(self):
            return 0

        def communicate(self, timeout=2):
            return "ok", ""

    monkeypatch.setattr(live_desktop.subprocess, "Popen", FakeProc)
    res = live_desktop.run_agent_task(
        "check files", Event(), backend="agy", model="gemini-4-hydrogen-low", effort="low",
    )
    assert captured["cmd"] == [
        str(fake_agy), "-p", "check files", "--model", "gemini-4-hydrogen-low", "--effort", "low",
        "--dangerously-skip-permissions", "--disable-slash-commands",
    ]
    assert res == {
        "verified": True, "cli": "Antigravity CLI",
        "model": "gemini-4-hydrogen-low", "effort": "low", "output": "ok",
    }


def test_switch_agent_model_validation_and_oral_dispatch(audit_app):
    from poppy.core.live_tools import arguments, local_permission
    from poppy.ui.live_assistant import Call, LiveAssistant, _normalize_agent_model

    assert arguments("switch_agent_model", {}, tavily=False) is None
    assert arguments("switch_agent_model", {"backend": "agy", "model": "hydrogen low", "effort": "low"}, tavily=False) == {
        "backend": "agy", "model": "hydrogen low", "effort": "low",
    }
    assert local_permission("switch_agent_model", {"model": "hydrogen low"}, "switch to hydrogen low",
                            prior_urls={}, prior_file=None) is True
    assert _normalize_agent_model("hydrogen low") == "gemini-4-hydrogen-low"

    results = []
    notch = SimpleNamespace(config={})
    dummy = SimpleNamespace(
        _active=True,
        _notch=notch,
        _agent_backend="agy",
        _agent_model="gemini-4-hydrogen-low",
        _agent_effort="low",
        _agent_primary=False,
        _app_control=True,
        _bubble=None,
        _result=lambda call, payload: results.append(payload),
    )
    call = Call("c1", "switch_agent_model", {"backend": "agy", "model": "hydrogen low", "effort": "medium"}, Event(), 0.0)
    LiveAssistant._dispatch(dummy, call)
    assert notch.config["agent"] == {
        "backend": "agy", "model": "gemini-4-hydrogen-low", "effort": "medium", "primary": True,
    }
    assert results[-1] == {
        "verified": True, "backend": "agy", "model": "gemini-4-hydrogen-low", "effort": "medium", "primary": True,
    }


def test_settings_window_first_run_wizard_and_agent_config(audit_app):
    from poppy.ui.settings_window import SettingsWindow

    win = SettingsWindow(
        config={"setup_completed": False, "agent": {"backend": "agy", "model": "gemini-4-hydrogen-low", "effort": "low"}},
        first_run=True,
    )
    win.show()
    try:
        assert win.setup_banner.isVisible()
        assert win.btn_setup_back.isVisible()
        assert win.btn_setup_next.isVisible()
        assert win.btn_done.text() == "Finish Setup"
        assert win.nav_list.currentItem().text() == "Voice typing"
        assert win.lbl_setup_step.text() == "Step 1 of 12 · Voice typing"

        win.btn_setup_next.click()
        assert win.lbl_setup_step.text() == "Step 2 of 12 · Appearance"
        win.btn_setup_back.click()
        assert win.lbl_setup_step.text() == "Step 1 of 12 · Voice typing"

        win.combo_agent_model.setCurrentText("gemini-4-hydrogen-medium")
        win.combo_agent_effort.setCurrentText("medium")
        assert win._save_settings() is True
        assert win.config["setup_completed"] is True
        assert win.config["agent"] == {
            "backend": "agy", "model": "gemini-4-hydrogen-medium", "effort": "medium",
            "primary": True, "wake_word": True,
        }
        win.chk_agent_primary.setChecked(False, animate=False)
        assert win._save_settings() is True
        assert win.config["agent"]["primary"] is False
    finally:
        win.close()

    normal = SettingsWindow(config=win.config, first_run=False)
    normal.show()
    try:
        assert not normal.setup_banner.isVisible()
        assert not normal.btn_setup_next.isVisible()
        assert normal.btn_done.text() == "Done"
    finally:
        normal.close()


def test_switch_window_matches_process_name_when_title_is_song(monkeypatch):
    from poppy.core import live_desktop

    monkeypatch.setattr(
        live_desktop, "current_desktop_windows",
        lambda: [(101, "Blinding Lights - The Weeknd"), (102, "Inbox - Gmail")],
    )
    monkeypatch.setattr(
        live_desktop.win32process, "GetWindowThreadProcessId",
        lambda hwnd: (1, 9001 if hwnd == 101 else 9002),
    )
    monkeypatch.setattr(
        live_desktop.psutil, "Process",
        lambda pid: SimpleNamespace(name=lambda: "Spotify.exe" if pid == 9001 else "chrome.exe"),
    )
    activated = []
    monkeypatch.setattr(live_desktop, "_activate", lambda win: activated.append(win) or True)

    res, win = live_desktop.switch_window("Spotify", Event())
    assert res == {"verified": True, "title": "Blinding Lights - The Weeknd"}
    assert win == (101, 9001)
    assert activated == [(101, 9001)]


def test_finish_plan_allows_one_recovery_on_window_not_found():
    from collections import deque
    from poppy.ui.live_assistant import LiveAssistant, SpokenPlan

    sent = []
    dummy = SimpleNamespace(
        _plan=None,
        _plan_review=SimpleNamespace(cancel=lambda: None),
        _plan_rounds=1,
        _plan_review_retries=0,
        _plan_recovery_used=0,
        _turn_steps=1,
        _last_verified_steps=[],
        _result=lambda call, payload: sent.append((call, payload)),
    )
    plan = SpokenPlan(SimpleNamespace(cancelled=Event()), "switch to spotify", deque())
    plan.receipts.append({"tool": "switch_window", "error": "window_not_found"})
    dummy._plan = plan

    LiveAssistant._finish_plan(dummy, "window_not_found")
    assert dummy._plan_rounds == 0
    assert dummy._plan_recovery_used == 1
    assert sent[-1][1]["error"] == "window_not_found"

    dummy._plan_rounds = 1
    plan2 = SpokenPlan(SimpleNamespace(cancelled=Event()), "switch to spotify", deque())
    plan2.receipts.append({"tool": "switch_window", "error": "window_not_found"})
    dummy._plan = plan2
    LiveAssistant._finish_plan(dummy, "window_not_found")
    assert dummy._plan_rounds == 1
    assert dummy._plan_recovery_used == 1


def test_agent_bridge_cli_tools_list_windows_and_media(monkeypatch, capsys):
    from poppy.core import agent_bridge, system_features

    monkeypatch.setattr(system_features, "current_desktop_windows", lambda: [(123, "Spotify")])
    assert agent_bridge.run_cli_tool(["list-windows"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"windows": [{"hwnd": 123, "title": "Spotify"}]}

    sent_vks = []
    monkeypatch.setattr(agent_bridge, "_send_vk", lambda vk: sent_vks.append(vk) or True)
    assert agent_bridge.run_cli_tool(["media", "play"]) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2 == {"verified": True, "operation": "play"}
    assert sent_vks == [0xB3]


def test_action_controller_routes_to_agent_primary_and_switches_orally(audit_app, monkeypatch):
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QWidget
    from poppy.ui import actions as actions_mod

    parent = QWidget()
    parent.config = {
        "agent": {"backend": "agy", "model": "gemini-4-hydrogen-low", "effort": "low", "primary": True},
    }
    parent._active_tab_names = ["Home", "Music"]
    controller = actions_mod.ActionController(parent, lambda _: None)
    monkeypatch.setattr(actions_mod, "detect_agent_cli", lambda _pref="auto": ("Antigravity CLI", "C:/bin/agy.exe"))
    controller.configure({"protected_keys": "", "live_assistant": True})
    controller._keys = {"gemini": ["fake-gemini-key"]}
    assert controller._agent_primary_available() is True
    assert controller._live_available() is True

    seen = []
    monkeypatch.setattr(
        actions_mod, "run_agent_task",
        lambda prompt, cancel, **kwargs: seen.append((prompt, kwargs)) or {
            "verified": True, "cli": "Antigravity CLI", "output": "Playing Bluebird in Spotify.",
        },
    )
    monkeypatch.setattr(actions_mod, "active_window_title", lambda _w: "")

    controller.submit("Open Spotify and play Bluebird", spoken=False)
    loop = QEventLoop()
    QTimer.singleShot(80, loop, loop.quit)
    loop.exec()
    assert len(seen) == 1
    assert "Open Spotify and play Bluebird" in seen[0][0]
    assert seen[0][1]["desktop_prompt"] is True
    assert seen[0][1]["model"] == "gemini-4-hydrogen-low"
    assert controller._panel.status.text() == "Playing Bluebird in Spotify."

    controller.submit("switch to hydrogen medium", spoken=False)
    assert parent.config["agent"]["model"] == "gemini-4-hydrogen-medium"
    assert parent.config["agent"]["effort"] == "medium"

    controller.submit("switch to live mode", spoken=False)
    assert parent.config["agent"]["primary"] is False
    assert controller._agent_primary_available() is False

    controller.close()
    parent.close()


def test_hands_free_run_desktop_task_delegates_to_agy(audit_app, monkeypatch):
    from poppy.core import live_desktop
    from poppy.core.live_conversation import setup_message
    from poppy.core.live_tools import arguments, declarations, local_permission
    from poppy.ui.live_assistant import Call, LiveAssistant

    decls = declarations(False, app_control=True, planned_only=True, agent_primary=True)
    names = {item["name"] for item in decls}
    assert "run_desktop_task" in names
    assert "switch_agent_model" in names
    assert {"open_app", "media_playback"} <= names

    msg = setup_message(decls, agent_primary=True)
    instr = msg["setup"]["systemInstruction"]["parts"][0]["text"]
    assert "AUTONOMOUS AGENT MODE" in instr and "run_desktop_task" in instr and "open_app" in instr

    args = arguments("run_desktop_task", {"task": "Open Spotify and play Bluebird"}, tavily=False)
    assert args == {"task": "Open Spotify and play Bluebird"}
    assert local_permission("run_desktop_task", args, "Open Spotify and play Bluebird",
                            prior_urls={}, prior_file=None) is True

    calls = []
    monkeypatch.setattr(
        live_desktop, "run_agent_task",
        lambda task, cancel, **kwargs: calls.append((task, kwargs)) or {
            "verified": True, "cli": "Antigravity CLI", "output": "Playing Bluebird.",
        },
    )
    dummy = SimpleNamespace(
        _agent_backend="agy",
        _agent_model="gemini-4-hydrogen-low",
        _agent_effort="low",
        _agent_has_turn=False,
    )
    call = Call("d1", "run_desktop_task", args, Event(), 0.0)
    res, local = LiveAssistant._run_tool(dummy, call, None, None, None, None, None, None, (), None)
    assert local is None and res["verified"] is True
    assert dummy._agent_has_turn is True
    assert calls == [(
        "Open Spotify and play Bluebird",
        {
            "backend": "agy", "model": "gemini-4-hydrogen-low", "effort": "low",
            "desktop_prompt": True, "continue_session": False,
        },
    )]

    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QWidget

    notch = QWidget()
    notch.config = {"agent": {"backend": "agy", "model": "gemini-4-hydrogen-low", "effort": "low", "primary": True}}
    assistant = LiveAssistant(notch, lambda _tab: None)
    assistant._active = True
    assistant._foreground = assistant._focus = assistant._window = assistant._edit = assistant._file = assistant._research = None
    assistant._pending_urls = {}
    assistant._app_control = True
    worked_results = []
    assistant.worked.connect(lambda c, r, _loc: worked_results.append((c.id, r)))
    call2 = Call("d2", "run_desktop_task", args, Event(), 0.0)
    assistant._dispatch(call2)
    loop = QEventLoop()
    QTimer.singleShot(150, loop, loop.quit)
    loop.exec()
    assert len(worked_results) == 1 and worked_results[0] == (
        "d2", {"verified": True, "cli": "Antigravity CLI", "output": "Playing Bluebird."},
    )

    active_agent_call = Call("d3", "run_desktop_task", args, Event(), 0.0)
    assistant._jobs["d3"] = active_agent_call
    assistant._cancel_all(reply=False, keep_agent=True)
    assert not active_agent_call.cancelled.is_set()
    assistant._cancel_all(reply=True)
    assert active_agent_call.cancelled.is_set()
    notch.close()


def test_wake_word_matching_and_controller_dispatch(audit_app):
    from pathlib import Path
    from PySide6.QtWidgets import QWidget
    from poppy.core.wake_word import matches_wake_phrase
    from poppy.ui.actions import ActionController
    from poppy.ui.settings_window import SettingsWindow

    assert matches_wake_phrase("Hey Poppy") is True
    assert matches_wake_phrase("okay poppy!") is True
    assert matches_wake_phrase("open spotify") is False

    notch = QWidget()
    notch.config = {"agent": {"backend": "agy", "model": "gemini-4-hydrogen-low", "effort": "low", "primary": True, "wake_word": True}}
    notch.dictation = SimpleNamespace(recording=False)
    ctrl = ActionController(notch, lambda _tab: None)
    ctrl._config = {"live_assistant": True}
    ctrl._keys = {"gemini": ["test-key"]}

    toggled = []
    paused_calls = []
    ctrl._toggle_conversation = lambda: toggled.append(True)
    ctrl._wake.set_paused = lambda p: paused_calls.append(p)

    ctrl._on_wake_word("Hey Poppy")
    assert toggled == [True]
    assert paused_calls == [True]

    ctrl._conversation._active = True
    ctrl._on_wake_word("Hey Poppy")
    assert toggled == [True]
    notch.close()

    parent = QWidget()
    win = SettingsWindow(config={
        "appearance": {"layout": "Classic"},
        "dictation": {},
        "agent": {"wake_word": False},
    }, parent=parent)
    assert win.chk_wake_word.isChecked() is False
    win.chk_wake_word.setChecked(True, animate=False)
    saved = []
    win.settings_saved.connect(saved.append)
    win._save_settings()
    assert saved[-1]["agent"]["wake_word"] is True
    win.close()
    parent.close()

    iss = (Path(__file__).resolve().parents[1] / "packaging" / "poppy.iss").read_text(encoding="utf-8")
    assert r'Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"' in iss
    assert 'ValueName: "Poppy"' in iss


def test_agent_bridge_server_and_wake_com_mta(tmp_path, monkeypatch, audit_app):
    import pythoncom
    from poppy.core import agent_bridge, storage, wake_word

    monkeypatch.setattr(storage, "data_path", lambda name: tmp_path / name)
    monkeypatch.setattr(agent_bridge, "_dispatch_cli_tool", lambda argv: {"verified": True, "echo": argv})
    monkeypatch.delenv("POPPY_AGENT_BRIDGE_PORT", raising=False)
    monkeypatch.delenv("POPPY_AGENT_BRIDGE_TOKEN", raising=False)

    with agent_bridge.AgentBridgeServer() as env:
        port = env["POPPY_AGENT_BRIDGE_PORT"]
        token = env["POPPY_AGENT_BRIDGE_TOKEN"]
        assert (tmp_path / "agent-bridge.json").is_file()
        assert agent_bridge._forward_to_bridge(["open-app", "Spotify"], port=port, token=token) == {
            "verified": True, "echo": ["open-app", "Spotify"],
        }
        # Fallback via agent-bridge.json when env vars are unset
        assert agent_bridge._forward_to_bridge(["list-windows"]) == {
            "verified": True, "echo": ["list-windows"],
        }
        assert agent_bridge._forward_to_bridge(["list-windows"], port=port, token="bad-token") == {
            "error": "unauthorized",
        }
    assert not (tmp_path / "agent-bridge.json").exists()

    calls = []
    monkeypatch.setattr(pythoncom, "CoInitializeEx", lambda mode: calls.append(("init", mode)))
    monkeypatch.setattr(pythoncom, "CoUninitialize", lambda: calls.append(("uninit", None)))

    async def noop_listen():
        return None

    listener = wake_word.WakeWordListener()
    listener._listen_loop = noop_listen
    listener._run()
    assert calls == [("init", pythoncom.COINIT_MULTITHREADED), ("uninit", None)]


def test_computer_use_visual_loop_executes_and_verifies(audit_app, monkeypatch):
    from threading import Event
    from poppy.core import computer_use, live_desktop
    from poppy.core.live_tools import declarations
    from poppy.ui.live_assistant import Call, LiveAssistant

    decls = declarations(False, app_control=True, planned_only=True, agent_primary=True)
    names = {item["name"] for item in decls}
    assert "run_desktop_task" in names and "play_spotify" not in names

    clicks = []
    typed = []
    shortcuts = []
    fg = (123, 456)
    monkeypatch.setattr(computer_use, "focused_target", lambda: ((123, 123, ()), (0, 0)))
    monkeypatch.setattr(computer_use.access, "read_window", lambda *_: {"controls": []})
    monkeypatch.setattr(computer_use, "pointer_window", lambda *_: (123, 1, 456))
    monkeypatch.setattr(computer_use.Frame, "patch", lambda *_: b"same")
    monkeypatch.setattr(live_desktop, "open_registered_app", lambda app, _c: ({"verified": True, "app": app}, fg))
    monkeypatch.setattr(computer_use, "foreground_window", lambda: fg)
    monkeypatch.setattr(live_desktop, "window_context", lambda _w: {"app": "Spotify", "title": "Spotify"})
    monkeypatch.setattr(live_desktop, "list_windows", lambda _c: {"windows": [{"title": "Spotify"}]})
    monkeypatch.setattr(
        computer_use, "send_pointer_action",
        lambda kind, px, py, **_kw: clicks.append((kind, px, py)) or True,
    )
    monkeypatch.setattr(live_desktop, "_type_unicode_text", lambda _w, text: typed.append(text) or True)
    monkeypatch.setattr(
        live_desktop, "send_safe_shortcut",
        lambda _w, keys, _c: shortcuts.append(keys) or {"requested": True, "shortcut": keys},
    )

    decisions = iter([
        {"thought": "open app", "action": "open_app", "app": "Spotify"},
        {"thought": "click search", "action": "click", "x": 500, "y": 500, "button": "left"},
        {"thought": "type query", "action": "type_text", "text": "Bluebird", "clear": True, "enter": False},
        {"thought": "play top track", "action": "shortcut", "keys": "shift+enter"},
        {"thought": "now playing updated", "action": "done", "summary": "Playing Bluebird in Spotify."},
        {"action": "confirmed", "evidence": "Observed the expected final state"},
    ])
    cancel = Event()
    monkeypatch.setattr(cancel, "wait", lambda _s: False)

    res = computer_use.run_computer_task(
        "Open Spotify and play Bluebird", "api-key", cancel,
        capture_fn=lambda: (b"fakejpeg", (0, 0, 1920, 1080)),
        model_fn=lambda _k, _s, _j: next(decisions),
    )
    assert res == {"verified": True, "steps": 5, "output": "Playing Bluebird in Spotify."}
    assert clicks == [("click", 960, 540)]
    assert typed == ["Bluebird"]
    assert shortcuts == ["ctrl+a", "shift+enter"]

    cancelled = Event()
    cancelled.set()
    assert computer_use.run_computer_task(
        "anything", "api-key", cancelled, capture_fn=lambda: (b"fakejpeg", (0, 0, 1920, 1080)),
    ) == {"error": "cancelled"}

    dummy = SimpleNamespace(
        _api_key="live-key",
        _capture_screen_blocking=lambda _c: (b"fakejpeg", (0, 0, 1920, 1080)),
        _agent_backend="agy",
        _agent_model="gemini-4-hydrogen-low",
        _agent_effort="low",
        _agent_has_turn=False,
    )
    seen = []
    monkeypatch.setattr(
        computer_use, "run_computer_task",
        lambda task, api_key, _c, **kw: seen.append((task, api_key)) or {"verified": True, "output": "OK"},
    )
    call = Call("cu1", "run_desktop_task", {"task": "Do visual step"}, Event(), 0.0)
    out, local = LiveAssistant._run_tool(dummy, call, None, None, None, None, None, None, (), None)
    assert local is None and out == {"verified": True, "output": "OK"}
    assert seen == [("Do visual step", "live-key")]


def test_computer_use_media_close_and_repeat_warning(audit_app, monkeypatch):
    from threading import Event
    from poppy.core import computer_use, live_desktop

    fg = (123, 456)
    monkeypatch.setattr(computer_use, "focused_target", lambda: ((123, 123, ()), (0, 0)))
    monkeypatch.setattr(computer_use.access, "read_window", lambda *_: {"controls": []})
    monkeypatch.setattr(computer_use, "pointer_window", lambda *_: (123, 1, 456))
    monkeypatch.setattr(computer_use.Frame, "patch", lambda *_: b"same")
    monkeypatch.setattr(computer_use, "foreground_window", lambda: fg)
    monkeypatch.setattr(live_desktop, "window_context", lambda _w: {"app": "Spotify", "title": "Spotify"})
    monkeypatch.setattr(live_desktop, "list_windows", lambda _c: {"windows": [{"title": "Spotify"}]})

    closed = []
    monkeypatch.setattr(
        live_desktop, "close_window",
        lambda name, _c, foreground=None: closed.append((name, foreground)) or {"verified": True},
    )
    monkeypatch.setattr(
        computer_use, "send_pointer_action",
        lambda *_a, **_kw: True,
    )

    media_calls = []

    class FakeMedia:
        def current_track(self):
            return {"title": "Bluebird", "status": "Playing", "source": "Spotify"}

        def control_playback(self, op, source, _c):
            media_calls.append((op, source))
            return {"verified": True, "operation": op}

    states = []
    decisions = iter([
        {"thought": "click1", "action": "click", "x": 100, "y": 100},
        {"thought": "click2", "action": "click", "x": 100, "y": 100},
        {"thought": "pause", "action": "media", "operation": "pause", "source": "Spotify"},
        {"thought": "close", "action": "close_window", "name": "Spotify"},
        {"thought": "done", "action": "done", "summary": "Paused and closed Spotify."},
        {"action": "confirmed", "evidence": "Observed the expected final state"},
    ])
    cancel = Event()
    monkeypatch.setattr(cancel, "wait", lambda _s: False)

    def fake_model(_k, state, _j):
        states.append(state)
        return next(decisions)

    res = computer_use.run_computer_task(
        "Pause and close Spotify", "api-key", cancel,
        capture_fn=lambda: (b"fakejpeg", (0, 0, 1920, 1080)),
        media_manager=FakeMedia(),
        model_fn=fake_model,
    )
    assert res == {"verified": True, "steps": 5, "output": "Paused and closed Spotify."}
    assert states[0]["now_playing"] == {"title": "Bluebird", "status": "Playing", "source": "Spotify"}
    assert "warning" not in states[1]
    assert "warning" in states[2]
    assert media_calls == [("pause", "Spotify")]
    assert closed == [("Spotify", fg)]


def test_pomodoro_persists_sessions_totals_and_active_timer():
    import datetime
    from poppy.core.pomodoro import PomodoroManager, PomoState

    now = [100.0]
    today = [datetime.date(2026, 12, 11)]
    pomo = PomodoroManager(work_duration=25, break_duration=5, clock=lambda: now[0], today_fn=lambda: today[0])
    pomo.sound_enabled = False
    pomo.start()
    now[0] = 125.0
    pomo._tick()  # completes focus sprint #1 -> short_break (5s)

    assert pomo.completed_cycles == 1
    assert pomo.completed_focus_seconds == 25
    assert pomo.state == PomoState.SHORT_BREAK

    now[0] = 127.0  # 3s remaining in break while still running
    pomo.close()

    # Re-instantiate with the same POPPY_DATA_DIR to simulate app restart
    restored = PomodoroManager(work_duration=25, break_duration=5, clock=lambda: now[0], today_fn=lambda: today[0])
    assert restored.completed_cycles == 1
    assert restored.completed_focus_seconds == 25
    assert restored.state == PomoState.SHORT_BREAK
    assert restored.remaining_seconds == 3
    assert restored.is_running is False

    stats = restored.get_stats()
    assert stats["today"]["completed_cycles"] == 1
    assert stats["today"]["focus_seconds"] == 25
    assert stats["totals"]["completed_cycles"] == 1
    assert stats["totals"]["focus_seconds"] == 25
    assert len(stats["sessions"]) == 1
    assert stats["sessions"][0]["phase"] == "focus"
    assert stats["sessions"][0]["completed"] is True

    # Resuming continues from the restored remaining seconds
    restored.resume()
    assert restored.is_running is True
    now[0] = 130.0
    restored._tick()
    assert restored.state == PomoState.WORKING
    assert restored.get_stats()["totals"]["break_seconds"] == 5


def test_pomodoro_rolls_over_today_while_keeping_history():
    import datetime
    from poppy.core.pomodoro import PomodoroManager

    now = [0.0]
    today = [datetime.date(2026, 12, 11)]
    pomo = PomodoroManager(work_duration=10, break_duration=5, clock=lambda: now[0], today_fn=lambda: today[0])
    pomo.sound_enabled = False
    pomo.start()
    now[0] = 10.0
    pomo._tick()
    pomo.close()

    # Next day startup resets daily counters while preserving days + lifetime totals
    today[0] = datetime.date(2026, 12, 12)
    next_day = PomodoroManager(work_duration=10, break_duration=5, clock=lambda: now[0], today_fn=lambda: today[0])
    assert next_day.completed_cycles == 0
    assert next_day.completed_focus_seconds == 0
    stats = next_day.get_stats()
    assert stats["days"]["2026-12-11"]["completed_cycles"] == 1
    assert stats["totals"]["completed_cycles"] == 1
    assert stats["totals"]["focus_seconds"] == 10


def test_timer_tab_persists_mode_countdown_and_stopwatch():
    from poppy.ui.views import TimerTabView

    now = [50.0]
    tab = TimerTabView()
    tab.countdown._clock = lambda: now[0]
    tab.stopwatch._clock = lambda: now[0]

    tab.mode.setCurrentIndex(1)
    tab.countdown.duration.setValue(12)
    tab.countdown.toggle.click()
    now[0] = 55.0
    tab.countdown.toggle.click()  # pause after 5s -> 11:55 remaining

    tab.stopwatch.toggle.click()
    now[0] = 65.0
    tab.stopwatch.toggle.click()  # pause at 00:10
    tab.save_state()
    tab.close()

    reloaded = TimerTabView()
    assert reloaded.mode.currentIndex() == 1
    assert reloaded.countdown.duration.value() == 12
    assert reloaded.countdown.readout.text() == "11:55"
    assert reloaded.countdown.toggle.text() == "Resume"
    assert reloaded.stopwatch.readout.text() == "00:10"
    assert reloaded.stopwatch.toggle.text() == "Resume"
    reloaded.close()
