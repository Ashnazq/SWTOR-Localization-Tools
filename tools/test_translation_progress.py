import json
import tempfile
from pathlib import Path
import unittest

import translation_progress
from translation_progress import render, windowed_rate


class WindowTests(unittest.TestCase):
    """The rate must not be guessed from a few seconds of history."""

    def test_one_reading_gives_no_rate(self):
        self.assertEqual(windowed_rate([(0.0, 10)])[0], None)

    def test_a_span_under_a_minute_gives_no_rate(self):
        rate, _ = windowed_rate([(0.0, 10), (30.0, 100)])
        self.assertIsNone(rate, 'half a minute is noise, not a rate')

    def test_a_full_minute_gives_lines_per_minute(self):
        rate, _ = windowed_rate([(0.0, 100), (60.0, 400)])
        self.assertAlmostEqual(rate, 300.0)

    def test_readings_older_than_the_window_are_left_out(self):
        history = [(0.0, 0), (1000.0, 5000), (1060.0, 5100)]
        rate, _ = windowed_rate(history, window=600)
        self.assertAlmostEqual(rate, 100.0, msg='the first reading is 17 minutes old')

    def test_a_still_counter_reads_zero_not_nothing(self):
        rate, _ = windowed_rate([(0.0, 500), (600.0, 500)])
        self.assertEqual(rate, 0.0)

    def test_a_burst_between_two_passes_no_longer_reads_zero(self):
        """The bug this replaced: 100 lines land every ~25s, so pass-to-pass
        readings alternate between 0 and 400 and the page looks stalled."""
        history = [(t * 15.0, 100 * (int(t * 15.0) // 25)) for t in range(41)]
        rate, _ = windowed_rate(history)
        self.assertGreater(rate, 100)


class PageTests(unittest.TestCase):
    def snapshot(self, done=1000):
        return dict(done=done, total=10000, by_status={'draft_language_review': done},
                    recent=[('Hello there', 'Merhaba')])

    def test_a_page_with_no_rate_yet_says_it_is_measuring(self):
        page = render(self.snapshot(), None, None)
        self.assertIn('Hız ölçülüyor', page)

    def test_a_long_standstill_is_called_out(self):
        page = render(self.snapshot(), 0.0, None, idle_seconds=900)
        self.assertIn('durmuş olabilir', page)

    def test_a_still_counter_with_recent_writes_is_not_called_stopped(self):
        """100-line bursts mean a healthy run can show no change for a while."""
        page = render(self.snapshot(), 240.0, None, idle_seconds=20)
        self.assertNotIn('durmuş olabilir', page)
        self.assertIn('Hız iyi', page)

    def test_the_readings_table_shows_the_gain_between_passes(self):
        history = [(0.0, 900), (15.0, 900), (30.0, 1000)]
        page = render(self.snapshot(), 200.0, None, history=history, idle_seconds=5)
        self.assertIn('+100', page)
        self.assertIn('—', page, 'a pass with no gain is shown, not hidden')

    def test_the_page_escapes_the_text_it_shows(self):
        now = self.snapshot()
        now['recent'] = [('<b>x</b>', '<i>y</i>')]
        self.assertNotIn('<b>x</b>', render(now, 100.0, None, idle_seconds=1))


class WindowReadingsTests(unittest.TestCase):
    """The readings a rate was taken from must be the ones inside the window.

    The caller builds "lines in the last ten minutes" from readings[0], so
    handing it the whole hour of history put an hour's growth under a
    ten-minute label. Measured on the live page: +15.094 shown where the
    honest answer was about 1.800, which read as a speed-up that had not
    happened.
    """

    def history(self, minutes, per_minute=100):
        return [(1000.0 + 60 * i, 1000 + per_minute * i)
                for i in range(minutes + 1)]

    def test_readings_stop_at_the_window_edge(self):
        rate, readings = windowed_rate(self.history(60), window=600.0)
        self.assertEqual(rate, 100.0)
        self.assertEqual(len(readings), 11)          # ten minutes of minutes

    def test_the_gain_the_caller_computes_is_the_window_gain(self):
        history = self.history(60)
        _, readings = windowed_rate(history, window=600.0)
        self.assertEqual(history[-1][1] - readings[0][1], 1000)

    def test_a_short_history_is_returned_whole(self):
        rate, readings = windowed_rate(self.history(3), window=600.0)
        self.assertEqual(len(readings), 4)
        self.assertEqual(rate, 100.0)


if __name__ == '__main__':
    unittest.main()


class PhaseTests(unittest.TestCase):
    """A standstill while packets load is normal and must be said so."""

    def snapshot(self):
        return dict(done=1000, total=10000, by_status={}, recent=[])

    def test_loading_explains_the_standstill(self):
        page = render(self.snapshot(), 0.0, None, idle_seconds=400,
                      status=dict(phase='paketler_yukleniyor', age_seconds=2, stale=False,
                                  chunk=3, chunks=62))
        self.assertIn('yükleniyor', page)
        self.assertNotIn('durmuş olabilir', page)
        self.assertIn('3 / 62', page)

    def test_a_silent_run_is_reported_as_silent(self):
        page = render(self.snapshot(), 100.0, None, idle_seconds=10,
                      status=dict(phase='ceviri_gonderiliyor', age_seconds=900, stale=True))
        self.assertIn('haber yok', page)

    def test_server_busy_is_shown_apart_from_quota(self):
        page = render(self.snapshot(), 100.0, None, idle_seconds=5,
                      status=dict(phase='ceviri_gonderiliyor', age_seconds=1, stale=False,
                                  overloaded=12, throttled=0, requests=50, accepted=4000))
        self.assertIn('sunucu meşgul', page)
        self.assertIn('kota uyarısı', page)

    def test_no_heartbeat_file_still_renders(self):
        self.assertIn('Çeviri Durumu', render(self.snapshot(), 100.0, None, idle_seconds=5))


class ApiEventTests(unittest.TestCase):
    """Reading the run's record of its own requests."""

    def write(self, payload):
        path = Path(tempfile.mkdtemp()) / 'api.json'
        path.write_text(json.dumps(payload), encoding='utf-8')
        return path

    def test_a_missing_file_is_not_an_error(self):
        """The monitor must survive being started before the run."""
        self.assertEqual(translation_progress.api_events('nowhere/at/all.json'), [])

    def test_a_broken_file_is_not_an_error(self):
        path = Path(tempfile.mkdtemp()) / 'api.json'
        path.write_text('{half written', encoding='utf-8')
        self.assertEqual(translation_progress.api_events(path), [])

    def test_the_rows_come_back_in_order(self):
        path = self.write([dict(at=1, result='tamam'), dict(at=2, result='hata')])
        self.assertEqual([row['at'] for row in translation_progress.api_events(path)], [1, 2])

    def test_anything_that_is_not_a_row_is_dropped(self):
        path = self.write([dict(at=1), 'yok', None, 7])
        self.assertEqual(len(translation_progress.api_events(path)), 1)


class ApiBusyTests(unittest.TestCase):
    """How much of the window had a request in the air.

    This is the number that answers "is the API working or is nothing
    happening" -- the question a counter that jumps every few minutes cannot
    answer.
    """

    def share(self, rows, now=1000.0, window=100.0):
        return translation_progress.api_busy_share(rows, now=now, window=window)

    def test_nothing_recorded_is_nothing_busy(self):
        self.assertEqual(self.share([]), 0.0)

    def test_one_request_fills_its_own_time(self):
        self.assertAlmostEqual(self.share([dict(at=950.0, took=10.0)]), 0.1)

    def test_requests_in_flight_together_count_once(self):
        """Four at a time for ten seconds is ten seconds of work, not forty."""
        rows = [dict(at=950.0, took=10.0) for _ in range(4)]
        self.assertAlmostEqual(self.share(rows), 0.1)

    def test_a_partial_overlap_counts_the_union(self):
        rows = [dict(at=950.0, took=10.0), dict(at=955.0, took=10.0)]
        self.assertAlmostEqual(self.share(rows), 0.15)

    def test_separate_requests_add_up(self):
        rows = [dict(at=910.0, took=10.0), dict(at=950.0, took=10.0)]
        self.assertAlmostEqual(self.share(rows), 0.2)

    def test_a_request_older_than_the_window_is_ignored(self):
        self.assertEqual(self.share([dict(at=100.0, took=10.0)]), 0.0)

    def test_a_request_straddling_the_edge_counts_only_its_tail(self):
        self.assertAlmostEqual(self.share([dict(at=890.0, took=20.0)]), 0.1)

    def test_a_row_without_a_time_is_skipped(self):
        self.assertEqual(self.share([dict(took=10.0)]), 0.0)

    def test_a_row_without_a_duration_adds_nothing(self):
        self.assertEqual(self.share([dict(at=950.0)]), 0.0)

    def test_the_share_never_passes_one(self):
        rows = [dict(at=900.0 + i, took=100.0) for i in range(50)]
        self.assertLessEqual(self.share(rows), 1.0)
