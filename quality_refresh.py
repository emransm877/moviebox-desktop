"""Optional menu-only discovery for a low-resolution native playback result."""
import socket
import time
from urllib.error import HTTPError, URLError

from audio_options import matching_runtime

RECHECK_MS = (46_000, 92_000)


class NativeHTTPFailure(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(f'Native API HTTP {code}: {message}')


def temporary_failure(error):
    # The service wraps native errors in ServiceError without exposing details.
    if isinstance(error, RuntimeError) and isinstance(error.__context__, NativeHTTPFailure):
        error = error.__context__
    if isinstance(error, (NativeHTTPFailure, HTTPError)):
        return error.code in (408, 500, 502, 503, 504)
    if isinstance(error, URLError):
        error = error.reason
    return isinstance(error, (TimeoutError, ConnectionError, socket.gaierror))


def cancel_refresh(window):
    timer = getattr(window, '_quality_timer', None)
    if timer is not None:
        window._quality_timer = None
        timer.stop()
        timer.deleteLater()


def schedule_refresh(window):
    from PySide6.QtCore import QTimer

    cancel_refresh(window)
    active = window.current_stream
    if (not active or not active.get('_refresh_quality') or window.preview_limit
            or not window.playing_subject or not window.api.native):
        return
    service = window.api
    subject = window.playing_subject.copy()
    key = window.playing_key
    _, season, episode = key.rsplit(':', 2)
    intent = window.play_intent, window.audio_switch_intent
    timer = window._quality_timer = QTimer(window)
    timer.setSingleShot(True)
    attempt = 0

    def current():
        return (window._quality_timer is timer and not getattr(window, 'closing', False)
                and window.stack.currentIndex() == 2 and window.playing_key == key
                and window.api is service and window.current_stream is active
                and intent == (window.play_intent, window.audio_switch_intent)
                and not window.audio_switching and not getattr(window, '_recovery_pending', None))

    def request():
        try:
            return service.playback(subject, int(season), int(episode))
        except Exception as error:
            if temporary_failure(error):
                return None
            raise

    def stop(*_):
        if window._quality_timer is timer:
            cancel_refresh(window)

    def ready(rows):
        nonlocal attempt
        if not current():
            stop()
            return
        if rows:
            duration = float(active.get('duration') or window.player.duration() / 1000)
            try:
                matches = matching_runtime(rows, duration)
            except ValueError:
                stop()
                return
            # Keep the active URL, selection and adaptive pool exactly as-is.
            # The normal adaptive timer must not restart a film on discovery.
            higher = [s for s in matches if s['resolutions'] > 480]
            if higher:
                picker = window.quality
                blocked = picker.blockSignals(True)
                try:
                    for index, row in enumerate(higher, 1):
                        picker.insertItem(index, f"{row['resolutions']}p", row)
                finally:
                    picker.blockSignals(blocked)
                window.stream_cache[key] = (time.monotonic(), matches)
                stop()
                return
        attempt += 1
        if attempt < len(RECHECK_MS) and (rows is None or (rows and rows[0].get('_refresh_quality'))):
            timer.start(RECHECK_MS[attempt])
        else:
            stop()

    def fire():
        if current():
            window.submit(request, ready, message='', failure=stop)
        else:
            stop()

    timer.timeout.connect(fire)
    timer.start(RECHECK_MS[0])
