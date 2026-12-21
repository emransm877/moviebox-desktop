"""No network, no playback commands. Exercise real Qt timers and quality models."""
import os
import unittest
from unittest.mock import Mock
from pathlib import Path

from PySide6.QtWidgets import QApplication, QComboBox, QWidget

from quality_refresh import (RECHECK_MS, NativeHTTPFailure, cancel_refresh,
                             schedule_refresh, temporary_failure)
from service import MovieBoxService
from test_native_regressions import ready_native, source


class QualityRefreshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        w = self.window = QWidget()
        self.addCleanup(cancel_refresh, w)
        w.api = MovieBoxService(use_native=False)
        w.api.native = ready_native()
        w.playing_subject = {'subjectType': 2, 'subjectId': 'show'}
        w.playing_key = 'show:1:7'
        w.preview_limit = w.play_intent = w.audio_switch_intent = 0
        w.audio_switching = False
        w.stream_cache = {}
        w.stack = Mock()
        w.stack.currentIndex.return_value = 2
        w.player = Mock()
        w.submit = Mock()
        w.quality = QComboBox(w)
        w.quality.addItem('Auto')
        self.feed = w.api.native.resources = Mock(return_value=self.batch(480))
        w.streams = w.api.playback(w.playing_subject, 1, 7)
        w.current_stream = w.streams[0]
        w.quality.addItem('480p', w.current_stream)
        self.feed.reset_mock()

    @staticmethod
    def batch(*qualities):
        return {'list': [source(q, season=1, episode=7) for q in qualities]}

    def fire(self):
        w = self.window
        w._quality_timer.stop()
        w._quality_timer.timeout.emit()
        job, done = w.submit.call_args.args
        try:
            rows = job()
        except Exception as error:
            w.submit.call_args.kwargs['failure'](str(error))
            return
        done(rows)

    def test_adds_advertised_4k_and_hd_without_switching_or_seeking(self):
        w = self.window
        w.quality.setCurrentIndex(1)
        changed = Mock()
        w.quality.currentIndexChanged.connect(changed)
        self.feed.side_effect = [
            dict(self.batch(1080, 720, 480), collectionResolutions=[{'resolution': 2160}]),
            self.batch(2160)]
        schedule_refresh(w)
        self.fire()
        self.assertEqual([w.quality.itemText(i) for i in range(w.quality.count())],
                         ['Auto', '2160p', '1080p', '720p', '480p'])
        self.assertEqual(w.quality.currentText(), '480p')
        self.assertEqual(self.feed.call_args.args, ('show', 1, 7, 2160))
        changed.assert_not_called()
        self.assertFalse(w.player.mock_calls)
        self.assertEqual(w.streams, [w.current_stream])
        self.assertIsNone(w._quality_timer)

    def test_temporary_failure_is_bounded(self):
        self.feed.side_effect = NativeHTTPFailure(503, 'fixture')
        schedule_refresh(self.window)
        for delay in RECHECK_MS:
            self.assertEqual(self.window._quality_timer.interval(), delay)
            self.fire()
        self.assertIsNone(self.window._quality_timer)
        self.assertEqual(self.feed.call_count, 2)
        self.assertEqual(self.window.quality.count(), 2)

    def test_no_probes_or_retries_for_restricted_qualities(self):
        self.feed.return_value = dict(self.batch(480, 2160), collectionResolutions=[
            {'resolution': 2160}, {'resolution': 2160, 'vipLocked': True},
            {'resolution': 1080, 'requireMemberType': 1}])
        rows = self.window.api.playback(self.window.playing_subject, 1, 7)
        self.assertEqual([s['resolutions'] for s in rows], [480])
        self.assertFalse(rows[0].get('_refresh_quality'))
        self.assertEqual(self.feed.call_count, 1)
        for code in (401, 403, 429, 441):
            self.assertFalse(temporary_failure(NativeHTTPFailure(code, 'fixture')))

    def test_no_recovery_after_access_failure_or_preview(self):
        w = self.window
        w.preview_limit = 30000
        schedule_refresh(w)
        self.assertIsNone(getattr(w, '_quality_timer', None))
        w.preview_limit = 0
        self.feed.side_effect = NativeHTTPFailure(403, 'fixture')
        schedule_refresh(w)
        self.fire()
        self.assertIsNone(w._quality_timer)

    def test_stale_inflight_result_ignored(self):
        w = self.window
        self.feed.return_value = self.batch(1080)
        schedule_refresh(w)
        w._quality_timer.timeout.emit()
        request, done = w.submit.call_args.args
        rows = request()
        w.play_intent += 1
        done(rows)
        self.assertEqual(w.quality.count(), 2)
        self.assertIsNone(w._quality_timer)

    def test_wrong_episode_and_cut_excluded(self):
        self.feed.return_value = {'list': [source(2160, season=1, episode=8),
                                           dict(source(720, season=1, episode=7), duration=600)]}
        schedule_refresh(self.window)
        self.fire()
        self.assertEqual(self.window.quality.count(), 2)

    def test_caption_defaults_and_saved_size(self):
        root = Path(__file__).parent
        main = (root / 'main.py').read_text(encoding='utf-8')
        self.assertIn('self.caption.setTextFormat(Qt.PlainText)', main)
        self.assertIn('background:transparent;color:white;font-size:14px', main)
        ui = (root / 'fluent_ui.py').read_text(encoding='utf-8')
        self.assertIn("max(14, min(44, int(w.state.get('subtitle_size', 14))))", ui)
        self.assertIn('background:transparent;color:white;font-size:{subtitle_size}px', ui)
