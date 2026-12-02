import hashlib
import base64
import json
import socket
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from PySide6.QtCore import QObject, QEventLoop, QPoint, Qt, QTimer, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from poppy.core.app_mixer import AppVolume
from poppy.core.spotify_playback import REDIRECT_URI, SCOPES, SpotifyPlayback
from poppy.ui.settings_window import SettingsWindow
from poppy.ui.app_mixer import AppMixerMenu


class Reply(QObject):
    readyRead = Signal()
    finished = Signal()

    def __init__(self, request, method, body):
        super().__init__()
        self.request, self.method, self.body = request, bytes(method), bytes(body)
        self.status, self.data, self.retry_after = 200, b"", b"1"
        self.aborted = False

    def setReadBufferSize(self, size):
        pass

    def attribute(self, attribute):
        return self.status

    def bytesAvailable(self):
        return len(self.data)

    def rawHeader(self, name):
        return self.retry_after

    def read(self, limit):
        return self.data[:limit]

    def abort(self):
        self.aborted = True

    def complete(self, status, data=None):
        self.status = status
        self.data = json.dumps(data).encode() if data is not None else b""
        self.finished.emit()


def network_for(manager, monkeypatch):
    requests = []

    def send(request, method, body):
        reply = Reply(request, method, body)
        requests.append(reply)
        return reply

    monkeypatch.setattr(manager._network, "sendCustomRequest", send)
    return requests


def wait_until(predicate):
    if predicate():
        return
    loop = QEventLoop()
    timer = QTimer(interval=10)
    timer.timeout.connect(lambda: loop.quit() if predicate() else None)
    timer.start()
    QTimer.singleShot(1500, loop, loop.quit)
    loop.exec()
    assert predicate()


def playback_state(device_id="desktop", level=35):
    return {"device": {"id": device_id, "name": "Spotify desktop", "volume_percent": level,
                       "supports_volume": True, "is_restricted": False}}


def authorized(manager):
    manager.client_id = "a" * 32
    manager._tokens = {"access_token": "test-access", "refresh_token": "test-refresh",
                       "expires_at": time.time() + 300}
    manager.device = playback_state()["device"]


@pytest.fixture
def connected_mixer(audit_app, monkeypatch):
    manager = SpotifyPlayback()
    authorized(manager)
    requests = network_for(manager, monkeypatch)
    snapshot = [None, [AppVolume("Spotify", "", ("local-spotify",), 100, False, False)]]
    windows_writes = []
    monkeypatch.setattr("poppy.ui.app_mixer.read_app_volumes", lambda: tuple(snapshot))
    monkeypatch.setattr("poppy.ui.app_mixer.set_app_volume", lambda *args, **kwargs: windows_writes.append(kwargs))
    monkeypatch.setattr("poppy.ui.app_mixer.AudioEndpointManager.get_output_endpoints", lambda: [])
    monkeypatch.setattr("poppy.ui.spotify_controls.system_animations_enabled", lambda: True)
    parent = QWidget()
    parent.spotify_playback = manager
    menu = AppMixerMenu(parent)
    menu.prepare()
    menu.popup(QPoint(0, 0))
    audit_app.processEvents()
    requests[-1].complete(200, playback_state())
    yield manager, requests, menu, snapshot, windows_writes
    menu.hide()
    manager.close()


def test_delayed_volume_replies_never_rollback_the_latest_gesture(connected_mixer):
    manager, requests, menu, _, windows_writes = connected_mixer
    control = next(iter(menu._spotify_rows.values()))
    slider = control.slider
    QTest.keyClick(slider, Qt.Key.Key_Right)
    control._write_volume()
    first_write = requests[-1]
    assert first_write.method == b"PUT"
    menu.refresh()  # Windows refresh arrives before Spotify acknowledges the write.
    assert slider.value() == 36 and control.readout.text() == "36%"
    QTest.keyClick(slider, Qt.Key.Key_Right)
    QTest.keyClick(slider, Qt.Key.Key_Right)
    first_write.complete(204)
    menu.refresh()
    assert slider.value() == 38 and control.readout.text() == "38%"
    control._write_volume()
    assert "volume_percent=38" in requests[-1].request.url().toString()
    requests[-1].complete(204)
    assert manager.device["volume_percent"] == 38 and not windows_writes


def test_spotify_row_survives_windows_session_churn_and_read_errors(connected_mixer, monkeypatch):
    _, _, menu, snapshot, _ = connected_mixer
    control = next(iter(menu._spotify_rows.values()))
    spotify = snapshot[1][0]
    others = [AppVolume("Browser", "", ("browser",), 50, False, False),
              AppVolume("System sounds", "", ("system",), 100, False, False)]
    snapshot[1] = [spotify, *others]
    menu.refresh()
    row_index = menu.rows.indexOf(control.parent())
    snapshot[1] = others
    menu.refresh()
    assert next(iter(menu._spotify_rows.values())) is control
    assert menu.rows.indexOf(control.parent()) == row_index
    snapshot[:] = ["headphones", [AppVolume("Spotify", "", ("replacement-session",), 100, False, False), *others]]
    menu.refresh()
    assert next(iter(menu._spotify_rows.values())) is control
    assert menu.rows.indexOf(control.parent()) == row_index
    def failed_read():
        raise OSError("temporary output enumeration failure")
    monkeypatch.setattr("poppy.ui.app_mixer.read_app_volumes", failed_read)
    menu.refresh()
    assert next(iter(menu._spotify_rows.values())) is control and control.slider.value() == 35


def test_continuous_drag_updates_spotify_before_mouse_release(connected_mixer):
    manager, requests, menu, _, windows_writes = connected_mixer
    control = next(iter(menu._spotify_rows.values()))
    slider = control.slider
    y = slider.height() // 2
    QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=QPoint(2, y))
    for step in range(1, 13):
        QTest.mouseMove(slider, QPoint(2 + (slider.width() - 5) * step // 12, y))
        QTest.qWait(35)
        if requests[-1].method == b"PUT" and manager.busy:
            requests[-1].complete(204)
    assert slider.isSliderDown()
    assert sum(reply.method == b"PUT" for reply in requests) >= 2
    final_level = slider.value()
    QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=QPoint(slider.width() - 3, y))
    if manager.busy:
        requests[-1].complete(204)
    control._write_volume()
    if manager.busy:
        requests[-1].complete(204)
    assert manager.device["volume_percent"] == final_level
    assert not windows_writes


def test_live_poll_animates_external_changes_without_audio_writes(connected_mixer):
    _, requests, menu, _, windows_writes = connected_mixer
    control = next(iter(menu._spotify_rows.values()))
    menu._spotify_timer.timeout.emit()
    assert requests[-1].method == b"GET"
    requests[-1].complete(200, playback_state(level=65))
    assert control.slider.value() == 35  # External changes ease into place instead of snapping.
    QTest.qWait(65)
    assert 35 < control.slider.value() < 65
    QTest.qWait(100)
    assert control.slider.value() == 65 and control.readout.text() == "65%"
    assert all(reply.method == b"GET" for reply in requests) and not windows_writes


def test_external_volume_respects_reduced_motion(connected_mixer, monkeypatch):
    manager, requests, menu, _, _ = connected_mixer
    monkeypatch.setattr("poppy.ui.spotify_controls.system_animations_enabled", lambda: False)
    control = next(iter(menu._spotify_rows.values()))
    manager._received_playback(200, playback_state(level=62))
    assert control.slider.value() == 62 and control.readout.text() == "62%"
    assert all(reply.method == b"GET" for reply in requests)


def test_inflight_poll_and_stale_readback_do_not_override_local_changes(connected_mixer, monkeypatch):
    manager, requests, menu, _, _ = connected_mixer
    control = next(iter(menu._spotify_rows.values()))
    manager.refresh()
    QTest.keyClick(control.slider, Qt.Key.Key_Right)
    control._write_volume()
    assert requests[-1].method == b"GET"
    requests[-1].complete(200, playback_state(level=5))
    menu.refresh()
    assert control.slider.value() == 36 and control.readout.text() == "36%"
    control._write_volume()
    assert "volume_percent=36" in requests[-1].request.url().toString()
    requests[-1].complete(204)
    manager.refresh()
    requests[-1].complete(200, playback_state(level=5))
    assert control.slider.value() == 36
    later = time.monotonic() + 2
    monkeypatch.setattr("poppy.core.spotify_playback.time.monotonic", lambda: later)
    manager.refresh()
    requests[-1].complete(200, playback_state(level=18))
    QTest.qWait(170)
    assert control.slider.value() == 18 and control.readout.text() == "18%"


def test_transient_api_failure_preserves_last_volume_and_device_switch_cancels_write(connected_mixer):
    manager, requests, menu, _, windows_writes = connected_mixer
    control = next(iter(menu._spotify_rows.values()))
    manager.refresh()
    requests[-1].complete(503)
    assert manager.device["volume_percent"] == 35
    assert not control.slider.isEnabled() and control.readout.text() == "35%"
    manager.refresh()
    requests[-1].complete(200, playback_state())
    assert control.slider.isEnabled()
    QTest.keyClick(control.slider, Qt.Key.Key_Right)
    control._write_volume()
    old_device_write = requests[-1]
    manager._received_playback(200, playback_state("phone", 20))
    old_device_write.complete(204)
    assert manager.device["id"] == "phone" and manager.device["volume_percent"] == 20
    assert control.slider.value() == 20 and not windows_writes
    QTest.keyClick(control.slider, Qt.Key.Key_Right)
    count = len(requests)
    menu.hide()
    QTest.qWait(200)
    assert len(requests) == count  # Closing the menu cancels its queued gestures and reads.


def test_oauth_state_pkce_and_encrypted_persistence(audit_app, monkeypatch):
    manager = SpotifyPlayback()
    urls = []
    requests = network_for(manager, monkeypatch)
    monkeypatch.setattr("poppy.core.spotify_playback.QDesktopServices.openUrl", lambda url: urls.append(url) or True)
    try:
        manager.connect_account("a" * 32)
        assert manager._server.serverAddress().toString() == "127.0.0.1"
        query = parse_qs(urlsplit(urls[0].toString()).query)
        assert query["redirect_uri"] == [REDIRECT_URI]
        assert set(query["scope"][0].split()) == SCOPES
        challenge = base64.urlsafe_b64encode(hashlib.sha256(manager._verifier.encode()).digest()).rstrip(b"=").decode()
        assert query["code_challenge"] == [challenge] and query["code_challenge_method"] == ["S256"]

        with socket.create_connection(("127.0.0.1", 43821), timeout=1) as client:
            client.sendall(b"GET /callback?state=wrong&code=bad HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            audit_app.processEvents()
            audit_app.processEvents()
            assert manager.connecting and not requests

        state = query["state"][0]
        client = socket.create_connection(("127.0.0.1", 43821), timeout=1)
        client.sendall(f"GET /callback?state={state}&code=sample-code HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
        wait_until(lambda: bool(requests))
        client.close()
        reply = requests[-1]
        form = parse_qs(reply.body.decode())
        assert form["code"] == ["sample-code"]
        assert form["code_verifier"][0] and "client_secret" not in form
        assert not reply.request.rawHeader("Authorization")
        reply.complete(200, {"access_token": "test-access", "refresh_token": "test-refresh", "expires_in": 3600,
                             "scope": " ".join(SCOPES)})
        assert manager.connected
        stored = manager._credentials.read_text()
        assert "test-access" not in stored and "test-refresh" not in stored
        reopened = SpotifyPlayback()
        assert reopened.connected and reopened.client_id == "a" * 32
        reopened.disconnect_account()
        assert not SpotifyPlayback().connected
    finally:
        manager.close()


def test_spotify_volume_is_ready_before_mixer_opens(audit_app, monkeypatch):
    manager = SpotifyPlayback()
    requests = network_for(manager, monkeypatch)
    manager.set_mixer_warming(True)
    assert not requests and not manager._mixer_warm_timer.isActive()
    authorized(manager)
    manager.device = {}
    manager.changed.emit()
    assert [request.method for request in requests] == [b"GET"]
    requests[-1].complete(200, playback_state(level=64))
    manager._poll_warm_mixer()
    assert len(requests) == 1  # No second poll for the same fresh result.

    monkeypatch.setattr("poppy.ui.app_mixer.read_app_volumes", lambda: (None, []))
    parent = QWidget()
    parent.spotify_playback = manager
    menu = AppMixerMenu(parent)
    menu.prepare()
    _, slider, readout, _ = menu._rows[("spotify-playback",)]
    assert slider.isEnabled() and slider.value() == 64 and readout.text() == "64%"
    assert all(request.method == b"GET" for request in requests)
    manager.set_mixer_warming(False)
    assert not manager._mixer_warm_timer.isActive()
    manager.close()


def test_mixer_reads_without_writes_and_gestures_target_device(audit_app, monkeypatch):
    manager = SpotifyPlayback()
    authorized(manager)
    requests = network_for(manager, monkeypatch)
    spotify = AppVolume("Spotify", "", ("spotify-session",), 100, False, False)
    browser = AppVolume("Browser", "", ("browser-session",), 30, False, False)
    windows_writes = []
    monkeypatch.setattr("poppy.ui.app_mixer.read_app_volumes", lambda: (None, [spotify, browser]))
    monkeypatch.setattr("poppy.ui.app_mixer.set_app_volume", lambda *args, **kwargs: windows_writes.append((args, kwargs)))
    parent = QWidget()
    parent.spotify_playback = manager
    menu = AppMixerMenu(parent)
    menu.prepare()
    menu.popup(QPoint(0, 0))
    audit_app.processEvents()
    assert [request.method for request in requests] == [b"GET"]
    requests[-1].complete(200, playback_state())
    _, slider, readout, mute = menu._rows[("spotify-playback",)]
    control = menu._spotify_rows[("spotify-playback",)]
    assert len(menu._rows) == 2 and not hasattr(menu, "spotify_volume")
    assert slider.value() == 35 and readout.text() == "35%"
    requests.clear()
    slider.setValue(70)
    assert not requests  # A polling or programmatic update must never become an audio write.

    slider.setValue(35)
    QTest.keyClick(slider, Qt.Key.Key_Right)
    control._write_volume()
    put, = requests
    assert put.method == b"PUT"
    assert parse_qs(urlsplit(put.request.url().toString()).query) == {"volume_percent": ["36"], "device_id": ["desktop"]}
    assert bytes(put.request.rawHeader("Authorization")) == b"Bearer test-access"
    put.complete(204)
    assert manager.device["volume_percent"] == 36 and readout.text() == "36%"
    mute.click()
    assert "volume_percent=0" in requests[-1].request.url().toString()
    requests[-1].complete(204)
    assert mute.text() == "Unmute"
    menu.hide()
    assert not menu._spotify_timer.isActive()
    menu.prepare()
    menu.popup(QPoint(0, 0))
    requests[-1].complete(200, playback_state(level=0))
    _, slider, readout, mute = menu._rows[("spotify-playback",)]
    control = menu._spotify_rows[("spotify-playback",)]
    mute.click()
    assert "volume_percent=36" in requests[-1].request.url().toString()
    requests[-1].complete(204)

    QTest.keyClick(slider, Qt.Key.Key_Right)
    manager._received_playback(200, playback_state("phone", 20))
    count = len(requests)
    control._write_volume()
    assert len(requests) == count and slider.value() == 20
    assert not windows_writes
    manager.disconnect_account()
    audit_app.processEvents()
    _, slider, readout, mute = menu._rows[spotify.sessions]
    assert slider.value() == 100
    QTest.keyClick(slider, Qt.Key.Key_Left)
    assert windows_writes[-1] == ((None, spotify.sessions), {"level": 99})
    menu.hide()
    assert not menu._spotify_timer.isActive() and control._pending is None
    manager.close()


def test_remote_spotify_uses_single_row_and_no_device_disables_it(audit_app, monkeypatch):
    manager = SpotifyPlayback()
    authorized(manager)
    requests = network_for(manager, monkeypatch)
    monkeypatch.setattr("poppy.ui.app_mixer.read_app_volumes", lambda: (None, []))
    parent = QWidget()
    parent.spotify_playback = manager
    menu = AppMixerMenu(parent)
    menu.prepare()
    menu.popup(QPoint(0, 0))
    audit_app.processEvents()
    requests[-1].complete(200, playback_state())
    assert len(menu._rows) == 1
    _, slider, readout, mute = next(iter(menu._rows.values()))
    assert slider.isEnabled() and slider.value() == 35
    QTest.keyClick(slider, Qt.Key.Key_Left)
    manager._received_playback(204, {})
    binding = next(iter(menu._spotify_rows.values()))
    binding._write_volume()
    assert len(requests) == 1
    assert not slider.isEnabled() and not mute.isEnabled() and readout.text() == "—"
    menu.hide()
    manager.close()


def test_refresh_rotation_401_once_and_rate_limit(audit_app, monkeypatch):
    manager = SpotifyPlayback()
    authorized(manager)
    requests = network_for(manager, monkeypatch)
    manager.refresh()
    requests[-1].complete(401)
    refresh = requests[-1]
    assert refresh.method == b"POST"
    assert parse_qs(refresh.body.decode())["grant_type"] == ["refresh_token"]
    refresh.complete(200, {"access_token": "new-access", "expires_in": 3600, "scope": " ".join(SCOPES)})
    assert manager._tokens["refresh_token"] == "test-refresh"
    requests[-1].complete(200, playback_state())
    assert manager.can_set_volume
    assert manager.set_volume("other-device", 100) is False
    assert manager.set_volume("desktop", 40)
    requests[-1].complete(429)
    assert not manager.can_set_volume
    count = len(requests)
    manager.refresh()
    manager.set_volume("desktop", 100)
    assert len(requests) == count
    manager.close()


def test_account_controls_use_shared_connection_and_reject_unsupported_device(audit_app, monkeypatch):
    manager = SpotifyPlayback()
    settings = SettingsWindow(spotify=manager)
    assert settings.spotify_account.playback is manager
    authorized(manager)
    requests = network_for(manager, monkeypatch)
    manager._received_playback(200, {"device": {**manager.device, "supports_volume": False}})
    assert manager.set_volume("desktop", 50) is False and not requests
    manager._received_playback(204, {})
    assert not manager.can_set_volume
    manager.close()
