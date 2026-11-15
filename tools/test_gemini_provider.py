import json
import tempfile
import unittest

import gemini_provider
from pathlib import Path

from gemini_provider import (KeyPool, fingerprint, load_keys, quota_detail,
                             read_detail)

KEYS = ['AIza' + 'a' * 35, 'AIza' + 'b' * 35, 'AIza' + 'c' * 35]


class Clock:
    def __init__(self, start=1000.0):
        self.value = start

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


def pool(keys=None, limits=None, clock=None, state=None, today='2026-11-05'):
    return KeyPool(keys or KEYS, limits=limits or dict(rpm=2, tpm=1000, rpd=4),
                   now=clock or Clock(), state_path=state, today=today)


class FingerprintTests(unittest.TestCase):
    def test_a_fingerprint_does_not_contain_the_key(self):
        key = KEYS[0]
        mark = fingerprint(key)
        self.assertNotIn(mark, key)
        self.assertNotIn(key[:8], mark)
        self.assertEqual(len(mark), 12)

    def test_different_keys_get_different_fingerprints(self):
        self.assertEqual(len({fingerprint(k) for k in KEYS}), 3)


class LoadTests(unittest.TestCase):
    def write(self, text):
        handle = tempfile.NamedTemporaryFile('w', suffix='.env', delete=False, encoding='utf-8')
        handle.write(text)
        handle.close()
        return handle.name

    def test_keys_and_model_are_read(self):
        keys, model = load_keys(self.write(
            'GEMINI_API_KEYS=%s,%s\nGEMINI_MODEL=gemini-3.1-flash-lite\n' % (KEYS[0], KEYS[1])))
        self.assertEqual(keys, [KEYS[0], KEYS[1]])
        self.assertEqual(model, 'gemini-3.1-flash-lite')

    def test_whitespace_and_quotes_are_tolerated(self):
        keys, _ = load_keys(self.write('GEMINI_API_KEYS="%s , %s"\n' % (KEYS[0], KEYS[1])))
        self.assertEqual(keys, [KEYS[0], KEYS[1]])

    def test_a_repeated_key_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'repeats'):
            load_keys(self.write('GEMINI_API_KEYS=%s,%s' % (KEYS[0], KEYS[0])))

    def test_an_absent_variable_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'no keys'):
            load_keys(self.write('OTHER=1\n'))

    def test_comments_are_ignored(self):
        keys, _ = load_keys(self.write('# GEMINI_API_KEYS=nope\nGEMINI_API_KEYS=%s\n' % KEYS[0]))
        self.assertEqual(keys, [KEYS[0]])


class RotationTests(unittest.TestCase):
    def test_work_spreads_over_the_keys_instead_of_draining_one(self):
        # the real sequence is acquire -> send -> record, so recording happens
        # before the next key is asked for
        p = pool()
        used = []
        for _ in range(3):
            index = p.acquire()
            p.record(index)
            used.append(index)
        self.assertEqual(sorted(used), [0, 1, 2])

    def test_the_least_spent_key_is_offered_first(self):
        p = pool()
        p.record(0)
        p.record(0)
        p.record(1)
        self.assertEqual(p.acquire(), 2)

    def test_a_key_at_its_minute_limit_is_stepped_over(self):
        p = pool(keys=KEYS[:1], limits=dict(rpm=2, tpm=1000, rpd=10))
        p.record(0)
        p.record(0)
        self.assertIsNone(p.acquire())

    def test_the_minute_window_reopens(self):
        clock = Clock()
        p = pool(keys=KEYS[:1], limits=dict(rpm=2, tpm=1000, rpd=10), clock=clock)
        p.record(0)
        p.record(0)
        self.assertIsNone(p.acquire())
        clock.advance(61)
        self.assertEqual(p.acquire(), 0)

    def test_a_key_that_would_exceed_the_token_minute_is_not_offered(self):
        p = pool(keys=KEYS[:1], limits=dict(rpm=10, tpm=1000, rpd=10))
        p.record(0, tokens=900)
        self.assertIsNone(p.acquire(estimated_tokens=200))
        self.assertEqual(p.acquire(estimated_tokens=50), 0)

    def test_a_rate_limited_key_is_skipped_not_waited_on(self):
        p = pool()
        p.penalise(0, seconds=30)
        self.assertNotEqual(p.acquire(), 0)

    def test_a_penalty_expires(self):
        clock = Clock()
        p = pool(keys=KEYS[:1], clock=clock)
        p.penalise(0, seconds=30)
        self.assertIsNone(p.acquire())
        clock.advance(31)
        self.assertEqual(p.acquire(), 0)

    def test_the_day_limit_is_final_for_that_key(self):
        clock = Clock()
        p = pool(keys=KEYS[:1], limits=dict(rpm=100, tpm=100000, rpd=2), clock=clock)
        p.record(0)
        p.record(0)
        clock.advance(3600)
        self.assertIsNone(p.acquire())
        self.assertTrue(p.exhausted())

    def test_exhausted_is_false_while_any_key_has_room(self):
        p = pool(limits=dict(rpm=100, tpm=100000, rpd=1))
        p.record(0)
        self.assertFalse(p.exhausted())

    def test_wait_time_is_none_only_when_the_day_is_spent(self):
        p = pool(keys=KEYS[:1], limits=dict(rpm=1, tpm=1000, rpd=2))
        p.record(0)
        self.assertIsNotNone(p.wait_time())
        p.record(0)
        self.assertIsNone(p.wait_time())

    def test_capacity_matches_the_real_fleet(self):
        # 21 keys at 500 requests a day is what makes the whole game viable
        p = KeyPool(['AIza%035d' % i for i in range(21)], today='2026-11-05', state_path=None)
        self.assertEqual(p.report()['daily_capacity'], 10500)


class StateTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / 'state.json'

    def test_todays_spending_survives_a_restart(self):
        first = pool(state=self.path)
        first.record(0)
        first.record(0)
        first.save()
        second = pool(state=self.path)
        self.assertEqual(second.used_today[0], 2)

    def test_a_new_day_starts_fresh(self):
        first = pool(state=self.path, today='2026-11-05')
        first.record(0)
        first.save()
        second = pool(state=self.path, today='2026-11-06')
        self.assertEqual(second.used_today[0], 0)

    def test_the_state_file_never_holds_a_key(self):
        p = pool(state=self.path)
        p.record(0)
        p.save()
        text = self.path.read_text(encoding='utf-8')
        for key in KEYS:
            self.assertNotIn(key, text)
            self.assertNotIn(key[4:20], text)

    def test_a_corrupt_state_file_does_not_stop_a_run(self):
        self.path.write_text('{not json', encoding='utf-8')
        p = pool(state=self.path)
        self.assertEqual(p.used_today, [0, 0, 0])

    def test_a_report_names_keys_only_by_fingerprint(self):
        p = pool(state=self.path)
        text = json.dumps(p.report())
        for key in KEYS:
            self.assertNotIn(key, text)


class NamedQuotaTests(unittest.TestCase):
    """Telling our limit from their capacity."""

    def error(self, detail):
        import urllib.error
        err = urllib.error.HTTPError('u', 429, 'no', None, None)
        err.quota_detail = detail
        return err

    def test_the_free_tier_sentence_names_nothing(self):
        self.assertFalse(gemini_provider.names_a_quota(
            self.error('Resource has been exhausted (e.g. check quota).')))

    def test_a_violation_is_a_named_quota(self):
        self.assertTrue(gemini_provider.names_a_quota(
            self.error('Quota exceeded | kota=GenerateRequestsPerDay deger=500')))

    def test_an_error_carrying_no_detail_names_nothing(self):
        import urllib.error
        self.assertFalse(gemini_provider.names_a_quota(
            urllib.error.HTTPError('u', 429, 'no', None, None)))


class DayRollTests(unittest.TestCase):
    """A run that lasts through the night must notice the night.

    The overnight run of 2026-11-07 started at 20:23 and at 09:16 the next
    morning was still charging 7,120 attempts to the 7th, because the day was
    worked out once, when the pool was built.
    """

    def pool_at(self, moment):
        clock = [moment]
        p = KeyPool(KEYS, limits=dict(rpm=100, tpm=100000, rpd=4),
                    now=lambda: clock[0], state_path=None)
        return p, clock

    def test_the_allowance_is_fresh_after_midnight(self):
        p, clock = self.pool_at(1000000.0)
        for index in range(len(KEYS)):
            p.used_today[index] = 4
        self.assertIsNone(p.acquire())
        clock[0] += 86400
        self.assertIsNotNone(p.acquire())

    def test_the_same_day_is_not_rolled(self):
        p, clock = self.pool_at(1000000.0)
        p.used_today[0] = 3
        clock[0] += 600
        p.acquire()
        self.assertEqual(p.used_today[0], 3)

    def test_a_refused_key_does_not_come_back_with_the_new_day(self):
        """Retirement is not a spent allowance."""
        p, clock = self.pool_at(1000000.0)
        p.retire(0)
        clock[0] += 86400
        self.assertNotEqual(p.acquire(), 0)
        self.assertFalse(p.available(0))

    def test_every_key_retired_counts_as_exhausted(self):
        p, _ = self.pool_at(1000000.0)
        for index in range(len(KEYS)):
            p.retire(index)
        self.assertTrue(p.exhausted())
        self.assertIsNone(p.wait_time())

    def test_a_day_the_caller_pinned_is_left_alone(self):
        clock = [1000000.0]
        p = KeyPool(KEYS, limits=dict(rpm=100, tpm=100000, rpd=4),
                    now=lambda: clock[0], state_path=None, today='2026-11-05')
        p.used_today[0] = 3
        clock[0] += 86400
        p.acquire()
        self.assertEqual(p.day, '2026-11-05')
        self.assertEqual(p.used_today[0], 3)


if __name__ == '__main__':
    unittest.main()


class TruncatedReplyTests(unittest.TestCase):
    """A reply that ran out of budget must say so, not hand back half a JSON.

    Measured 9 November: 107 of 972 replies came back with
    ``finishReason: MAX_TOKENS``, were treated as ordinary answers, and failed
    in the JSON parser at character 26,000-29,000 -- the old 8,192-token
    ceiling, in Turkish. About 11,400 lines were lost that way, and the run
    reported them as unreadable replies rather than as requests too large.
    """

    def respond(self, body):
        """gemini_provider.call against a fake endpoint returning ``body``."""
        import contextlib
        import io
        import urllib.request

        payload = json.dumps(body).encode('utf-8')

        @contextlib.contextmanager
        def fake_urlopen(request, timeout=None):
            yield io.BytesIO(payload)

        previous = urllib.request.urlopen
        urllib.request.urlopen = fake_urlopen
        self.addCleanup(setattr, urllib.request, 'urlopen', previous)
        return gemini_provider.call(KEYS[0], 'm', 'system', 'user')

    def answer(self, finish_reason, text='{"lines": []}'):
        return {'candidates': [{'finishReason': finish_reason,
                                'content': {'parts': [{'text': text}]}}],
                'usageMetadata': {'promptTokenCount': 100,
                                  'candidatesTokenCount': 8192}}

    def test_a_finished_reply_comes_back(self):
        text, used_in, used_out = self.respond(self.answer('STOP'))
        self.assertEqual(text, '{"lines": []}')
        self.assertEqual((used_in, used_out), (100, 8192))

    def test_a_cut_off_reply_raises(self):
        with self.assertRaises(gemini_provider.ReplyTruncated):
            self.respond(self.answer('MAX_TOKENS'))

    def test_the_error_names_the_budget_it_ran_out_of(self):
        with self.assertRaises(gemini_provider.ReplyTruncated) as caught:
            self.respond(self.answer('MAX_TOKENS'))
        self.assertIn('8192', str(caught.exception))

    def test_a_missing_finish_reason_is_not_treated_as_truncation(self):
        """Absence of the field is not evidence of anything."""
        body = {'candidates': [{'content': {'parts': [{'text': 'ok'}]}}],
                'usageMetadata': {}}
        self.assertEqual(self.respond(body)[0], 'ok')

    def test_the_default_budget_is_no_longer_the_one_that_cut_replies(self):
        self.assertGreater(gemini_provider.MAX_OUTPUT, 8192)


class RefusalDetailTests(unittest.TestCase):
    """A 429 is only useful if it says which quota it violated."""

    def refusal(self, body):
        class Refusal(Exception):
            code = 429

            def read(inner):
                return body.encode('utf-8')
        return Refusal()

    def test_the_violated_quota_is_pulled_out(self):
        body = json.dumps({'error': {
            'message': 'Quota exceeded for quota metric ...',
            'details': [{'violations': [
                {'quotaMetric': 'generate_requests_per_model_per_day',
                 'quotaValue': '500'}]}]}})
        detail = read_detail(self.refusal(body))
        self.assertIn('generate_requests_per_model_per_day', detail)
        self.assertIn('500', detail)

    def test_a_message_without_violations_still_comes_through(self):
        body = json.dumps({'error': {'message': 'Too many requests'}})
        self.assertEqual(read_detail(self.refusal(body)), 'Too many requests')

    def test_a_body_that_is_not_json_is_returned_as_text(self):
        self.assertEqual(read_detail(self.refusal('<html>no</html>')), '<html>no</html>')

    def test_an_unreadable_body_is_not_an_error(self):
        class Silent(Exception):
            code = 429

            def read(inner):
                raise OSError('socket closed')
        self.assertEqual(read_detail(Silent()), '')

    def test_the_detail_is_capped(self):
        body = json.dumps({'error': {'message': 'x' * 900}})
        self.assertLessEqual(len(read_detail(self.refusal(body))), 400)

    def test_an_error_carrying_no_detail_reads_as_empty(self):
        self.assertEqual(quota_detail(ValueError('boom')), '')

    def test_a_recorded_detail_is_given_back(self):
        error = ValueError('boom')
        error.quota_detail = 'kota=requests_per_day deger=500'
        self.assertEqual(quota_detail(error), 'kota=requests_per_day deger=500')
