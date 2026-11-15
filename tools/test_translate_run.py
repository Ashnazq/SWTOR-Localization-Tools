import json
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import translate_run
import gemini_provider

gemini_provider_call = gemini_provider.call
from translate_run import already_translated, load_packets, read_key, run


class KeyTests(unittest.TestCase):
    def write(self, text):
        handle = tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False, encoding='utf-8')
        handle.write(text)
        handle.close()
        return handle.name

    def test_an_anthropic_key_is_recognised(self):
        key, provider = read_key(self.write('sk-ant-abc123\n'))
        self.assertEqual(provider, 'anthropic')
        self.assertEqual(key, 'sk-ant-abc123')

    def test_anything_else_is_treated_as_openai(self):
        self.assertEqual(read_key(self.write('sk-proj-abc'))[1], 'openai')

    def test_an_empty_key_file_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'empty'):
            read_key(self.write('   \n'))

    def test_a_file_with_more_than_the_key_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'only the key'):
            read_key(self.write('sk-ant-abc\nexport FOO=1\n'))


class SpendingGuardTests(unittest.TestCase):
    def test_sending_without_a_key_file_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'key-file'):
            run(send=True)

    def test_sending_without_a_budget_is_refused(self):
        handle = tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False, encoding='utf-8')
        handle.write('sk-ant-abc')
        handle.close()
        with self.assertRaisesRegex(ValueError, 'budget'):
            run(send=True, key_file=handle.name)


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.execute('CREATE TABLE occurrences(id INTEGER PRIMARY KEY, uid TEXT)')
        self.db.execute('CREATE TABLE translations(occurrence_id INTEGER, origin TEXT)')
        for index, uid in enumerate(('a', 'b', 'c'), start=1):
            self.db.execute('INSERT INTO occurrences VALUES(?,?)', (index, uid))
        self.db.execute("INSERT INTO translations VALUES(1,'packet:deadbeef')")
        self.db.execute("INSERT INTO translations VALUES(2,'pilot_tr.json')")

    def tearDown(self):
        self.db.close()

    def test_only_packet_pipeline_translations_count_as_done(self):
        done = already_translated(self.db, ['a', 'b', 'c'])
        self.assertEqual(done, {'a'})

    def test_an_empty_request_list_is_handled(self):
        self.assertEqual(already_translated(self.db, []), set())

    def test_more_uids_than_one_query_can_hold_are_all_checked(self):
        many = ['a'] + ['x%d' % i for i in range(900)]
        self.assertEqual(already_translated(self.db, many), {'a'})


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.previous = translate_run.BATCHES
        translate_run.BATCHES = self.root

    def tearDown(self):
        translate_run.BATCHES = self.previous

    def batch(self, name, packets):
        directory = self.root / name
        directory.mkdir()
        entries = []
        for index, packet in enumerate(packets, start=1):
            filename = '%04d.json' % index
            (directory / filename).write_text(json.dumps(packet), encoding='utf-8')
            entries.append(dict(file=filename, uid=packet['target']['uid']))
        (directory / 'manifest.json').write_text(
            json.dumps(dict(namespace='cnv', packets=entries)), encoding='utf-8')
        return directory

    def packet(self, uid, conversation):
        return {'target': {'uid': uid, 'source_text': 'x'},
                'verified': {'conversation_graph': [{'fqn': conversation}]},
                'source': {'internal_path': '/x.stb'}}

    def test_packets_of_one_conversation_arrive_in_one_group(self):
        self.batch('batch_cnv_01', [self.packet('u1', 'cnv.a'), self.packet('u2', 'cnv.a'),
                                    self.packet('u3', 'cnv.b')])
        groups = load_packets('cnv')
        self.assertEqual(sorted(groups), ['cnv:cnv.a', 'cnv:cnv.b'])
        self.assertEqual(len(groups['cnv:cnv.a']), 2)

    def test_a_conversation_split_over_two_batches_is_rejoined(self):
        self.batch('batch_cnv_01', [self.packet('u1', 'cnv.a')])
        self.batch('batch_cnv_02', [self.packet('u2', 'cnv.a')])
        groups = load_packets('cnv')
        self.assertEqual(len(groups['cnv:cnv.a']), 2)

    def test_a_directory_without_a_manifest_is_skipped(self):
        (self.root / 'batch_cnv_03').mkdir()
        self.assertEqual(load_packets('cnv'), {})

    def test_a_manifest_naming_a_missing_file_does_not_break_the_load(self):
        directory = self.batch('batch_cnv_01', [self.packet('u1', 'cnv.a')])
        os.remove(directory / '0001.json')
        self.assertEqual(load_packets('cnv'), {})


class DryRunTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.previous = translate_run.BATCHES
        translate_run.BATCHES = self.root
        # run() publishes, and the module's STATUS and EVENTS are the live
        # run's own files. Twice now the suite overwrote them mid-run and the
        # monitor read 'bitti, 1 paket' off a translation that was three
        # hours in. The suite writes to its own copies.
        self.previous_status = translate_run.STATUS
        self.previous_events = translate_run.EVENTS
        translate_run.STATUS = self.root / 'status.json'
        translate_run.EVENTS = self.root / 'events.json'
        self.db_path = str(self.root / 'x.sqlite')
        db = sqlite3.connect(self.db_path)
        db.execute('CREATE TABLE occurrences(id INTEGER PRIMARY KEY, uid TEXT)')
        db.execute('CREATE TABLE translations(occurrence_id INTEGER, origin TEXT)')
        # connect() checks the index version, so the fixture needs it too
        db.execute('CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)')
        db.execute("INSERT INTO meta VALUES('schema_version','1')")
        db.commit()
        db.close()

    def tearDown(self):
        translate_run.BATCHES = self.previous
        translate_run.STATUS = self.previous_status
        translate_run.EVENTS = self.previous_events

    def test_a_dry_run_reports_an_estimate_and_sends_nothing(self):
        directory = self.root / 'batch_cnv_01'
        directory.mkdir()
        packet = {'policy': {'rules': ['r'], 'target_language': 'tr-TR'},
                  'target': {'uid': 'u1', 'source_text': 'hello', 'source_text_sha256': 'a' * 64},
                  'verified': {'conversation_graph': [{'fqn': 'cnv.a'}]},
                  'source': {'internal_path': '/x.stb'}, 'context_sha256': 'c' * 64}
        (directory / '0001.json').write_text(json.dumps(packet), encoding='utf-8')
        (directory / 'manifest.json').write_text(
            json.dumps(dict(namespace='cnv', packets=[dict(file='0001.json', uid='u1')])),
            encoding='utf-8')
        report = str(self.root / 'report.json')
        result = run(db_path=self.db_path, namespace='cnv', report=report)
        self.assertEqual(result['mode'], 'dry_run')
        self.assertEqual(result['counts']['requests'], 1)
        self.assertEqual(result['counts']['records_in_requests'], 1)
        self.assertGreater(result['estimated_input_tokens_at_4_chars'], 0)
        self.assertIsNone(result['model'])
        self.assertTrue(os.path.exists(report))


class GeminiSenderTests(unittest.TestCase):
    """The sender must spread work over the keys and never overrun a day."""

    def setUp(self):
        self.keys = ['AIza%035d' % i for i in range(3)]
        self.calls = []
        self.clock = [1000.0]

    def sender(self, replies, limits=None):
        from translate_run import GeminiSender
        import gemini_provider

        def fake_call(key, model, system, user, **kwargs):
            self.calls.append(key)
            outcome = replies.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome, 10, 5

        def sleeper(seconds):
            # A sleep that leaves the clock where it was is not a sleep: the
            # queue it was waiting for never arrives, and with the slot
            # horizon in place the worker would park against a backlog that
            # can never drain. Time passing is the thing being modelled.
            self.clock[0] += seconds

        self.previous = gemini_provider.call
        gemini_provider.call = fake_call
        self.addCleanup(setattr, gemini_provider, 'call', self.previous)
        return GeminiSender(self.keys, 'gemini-3.1-flash-lite',
                            limits=limits or dict(rpm=1, tpm=10000, rpd=2),
                            state_path=None, sleeper=sleeper,
                            now=lambda: self.clock[0])

    def test_consecutive_requests_use_different_keys(self):
        s = self.sender(['a', 'b', 'c'])
        for _ in range(3):
            s.send('sys', 'user')
        self.assertEqual(len(set(self.calls)), 3)

    def test_a_rate_limited_key_is_abandoned_for_the_next_one(self):
        import urllib.error
        limited = urllib.error.HTTPError('u', 429, 'slow down', None, None)
        s = self.sender([limited, 'ok'])
        text, _, _ = s.send('sys', 'user')
        self.assertEqual(text, 'ok')
        self.assertEqual(len(set(self.calls)), 2)

    def test_a_real_error_is_raised_not_rotated_away(self):
        import urllib.error
        broken = urllib.error.HTTPError('u', 400, 'bad request', None, None)
        s = self.sender([broken])
        with self.assertRaises(urllib.error.HTTPError):
            s.send('sys', 'user')
        self.assertEqual(len(self.calls), 1)

    def test_the_run_stops_with_a_clear_message_when_the_day_is_spent(self):
        s = self.sender(['a'] * 10, limits=dict(rpm=100, tpm=100000, rpd=1))
        for _ in range(3):
            s.send('sys', 'user')
        with self.assertRaisesRegex(RuntimeError, 'tomorrow'):
            s.send('sys', 'user')

    def test_an_attempt_counts_against_the_key_even_when_it_fails(self):
        import urllib.error
        limited = urllib.error.HTTPError('u', 429, 'slow down', None, None)
        s = self.sender([limited, 'ok'], limits=dict(rpm=100, tpm=100000, rpd=10))
        s.send('sys', 'user')
        self.assertEqual(sum(s.pool.used_today), 2)

    def test_a_named_quota_refusal_slows_the_whole_run_not_just_the_key(self):
        """A quota we really broke means the pace is wrong for every worker."""
        s = self.sender([named_quota_refusal(), 'ok'],
                        limits=dict(rpm=100, tpm=100000, rpd=10))
        before = s.pace
        s.send('sys', 'user')
        self.assertGreater(s.pace, before)
        self.assertEqual(s.throttled, 1)

    def test_an_unnamed_refusal_does_not_slow_the_whole_run(self):
        """The free tier's 429 names nothing, so it proves nothing about us.

        Measured against Google's dashboard while 486 of these were arriving:
        1 of 15 requests per minute, 98 of 500 per day. Widening the pace for
        them cost a 13.9-second gap against a 5-second floor.
        """
        s = self.sender([unnamed_refusal(), 'ok'],
                        limits=dict(rpm=100, tpm=100000, rpd=10))
        before = s.pace
        s.send('sys', 'user')
        self.assertEqual(s.pace, before)
        self.assertEqual(s.throttled, 0)
        self.assertEqual(s.shed, 1)

    def test_the_shed_key_is_benched_only_briefly(self):
        s = self.sender([unnamed_refusal(), 'ok'],
                        limits=dict(rpm=100, tpm=100000, rpd=10))
        benched = []
        s.pool.penalise = lambda index, seconds=60: benched.append(seconds)
        s.send('sys', 'user')
        self.assertEqual(benched, [5])

    def test_the_refusal_is_still_recorded_even_when_it_names_nothing(self):
        s = self.sender([unnamed_refusal(), 'ok'],
                        limits=dict(rpm=100, tpm=100000, rpd=10))
        s.send('sys', 'user')
        self.assertEqual(sum(s.quota_notes.values()), 1)

    def test_one_shed_attempt_does_not_trip_the_brake(self):
        """Another key fixes a busy moment, so a busy moment is not a storm."""
        s = self.sender(['ok'], limits=dict(rpm=100, tpm=100000, rpd=10))
        s.attempted_at.extend([s.now()] * 10)
        self.assertFalse(s._shedding_hard())

    def test_the_brake_does_not_charge_twice_for_one_minute(self):
        """What drove the pace to its ceiling in seventeen seconds.

        The brake tripped, widened, and then tripped again on the very same
        sixty seconds of refusals -- three doublings off one piece of
        evidence. Acting on it spends it.
        """
        s = self.sender(['ok'], limits=dict(rpm=100, tpm=100000, rpd=10))
        s.attempted_at.extend([s.now()] * 10)
        for _ in range(6):
            s._shedding_hard()
        self.assertFalse(s._shedding_hard())

    def test_mostly_shed_attempts_trip_the_brake(self):
        """Another key does not fix a service that is refusing everything.

        One shed request is a busy moment. Most of them being shed spends the
        day's allowance on nothing, so the brake goes on.
        """
        s = self.sender(['ok'], limits=dict(rpm=100, tpm=100000, rpd=10))
        s.attempted_at.extend([s.now()] * 10)
        tripped = [s._shedding_hard() for _ in range(6)]
        self.assertFalse(tripped[0])
        # once, on the fifth of ten attempts being shed, and not again until
        # a fresh minute of refusals says so
        self.assertEqual(tripped.count(True), 1)

    def test_old_attempts_fall_out_of_the_window(self):
        """A storm an hour ago is not a storm now."""
        clock = [1000.0]
        s = self.sender(['ok'], limits=dict(rpm=100, tpm=100000, rpd=10))
        s.now = lambda: clock[0]
        s.attempted_at.extend([clock[0]] * 10)
        for _ in range(8):
            s._shedding_hard()
        clock[0] += 3600
        s.attempted_at.extend([clock[0]] * 10)
        self.assertFalse(s._shedding_hard())

    def test_a_run_of_successes_lets_the_pace_recover(self):
        s = self.sender(['ok'] * 6, limits=dict(rpm=100, tpm=100000, rpd=10))
        s.pace = 8.0
        for _ in range(6):
            s.send('sys', 'user')
        self.assertLess(s.pace, 8.0)

    def test_the_pace_never_drops_below_the_floor(self):
        s = self.sender(['ok'] * 30, limits=dict(rpm=1000, tpm=1000000, rpd=100))
        for _ in range(30):
            s.send('sys', 'user')
        self.assertGreaterEqual(s.pace, s.PACE_FLOOR)

    def test_a_busy_server_does_not_slow_the_whole_run(self):
        """503 is their capacity, not our rate: the pace must not move."""
        import urllib.error
        busy = urllib.error.HTTPError('u', 503, 'high demand', None, None)
        s = self.sender([busy, 'ok'], limits=dict(rpm=100, tpm=100000, rpd=10))
        before = s.pace
        text, _, _ = s.send('sys', 'user')
        self.assertEqual(text, 'ok')
        self.assertEqual(s.pace, before)
        self.assertEqual(s.throttled, 0)
        self.assertEqual(s.overloaded, 1)

    def test_a_busy_server_is_answered_by_another_key(self):
        import urllib.error
        busy = urllib.error.HTTPError('u', 503, 'high demand', None, None)
        s = self.sender([busy, 'ok'], limits=dict(rpm=100, tpm=100000, rpd=10))
        s.send('sys', 'user')
        self.assertEqual(len(set(self.calls)), 2)

    def test_other_transient_server_faults_are_treated_the_same(self):
        import urllib.error
        for code in (500, 502, 504):
            with self.subTest(code=code):
                broken = urllib.error.HTTPError('u', code, 'oops', None, None)
                s = self.sender([broken, 'ok'], limits=dict(rpm=100, tpm=100000, rpd=10))
                before = s.pace
                self.assertEqual(s.send('sys', 'user')[0], 'ok')
                self.assertEqual(s.pace, before)

    def test_a_named_quota_refusal_still_widens_the_pace(self):
        """A named 429 is ours to fix; it must stay distinct from 503."""
        s = self.sender([named_quota_refusal(), 'ok'],
                        limits=dict(rpm=100, tpm=100000, rpd=10))
        before = s.pace
        s.send('sys', 'user')
        self.assertGreater(s.pace, before)
        self.assertEqual(s.overloaded, 0)

    def test_requests_are_spaced_by_the_pace(self):
        waits = []
        s = self.sender(['ok', 'ok'], limits=dict(rpm=100, tpm=100000, rpd=10))
        s.sleeper = waits.append
        s.now = lambda: 0.0          # time never advances, so the gap is the full pace
        s.send('sys', 'user')
        s.send('sys', 'user')
        self.assertTrue(any(w > 0 for w in waits))



def unnamed_refusal():
    """The free tier's 429: a sentence, and no violated quota named."""
    import urllib.error
    error = urllib.error.HTTPError('u', 429, 'slow down', None, None)
    error.quota_detail = 'Resource has been exhausted (e.g. check quota).'
    return error


def named_quota_refusal():
    """A 429 that says which limit we broke."""
    import urllib.error
    error = urllib.error.HTTPError('u', 429, 'slow down', None, None)
    error.quota_detail = ('Quota exceeded | kota=GenerateRequestsPerMinute '
                          'deger=15')
    return error


if __name__ == '__main__':
    unittest.main()


class PaceFloorTests(unittest.TestCase):
    """The floor is a setting because it was calibrated against a bug.

    While 503 counted as a rate limit the run widened its own spacing on every
    busy server, so every "faster made it refuse" reading from that period is
    suspect. A number that has to be re-measured must not be welded shut.
    """

    def sender(self, **extra):
        return translate_run.GeminiSender(
            ['AIza' + 'a' * 35], 'm', sleeper=lambda s: None, **extra)

    def test_the_default_is_the_class_floor(self):
        self.assertEqual(self.sender().pace, translate_run.GeminiSender.PACE_FLOOR)

    def test_a_given_floor_is_the_starting_pace(self):
        self.assertEqual(self.sender(pace_floor=1.5).pace, 1.5)

    def test_recovery_returns_to_the_given_floor_not_the_class_one(self):
        sender = self.sender(pace_floor=1.0)
        sender.pace = 20.0
        clock = [sender.now()]
        sender.now = lambda: clock[0]
        for _ in range(30):
            clock[0] += sender.WIDEN_COOLDOWN + 1
            sender._narrow()
        self.assertEqual(sender.pace, 1.0)

    def test_zero_falls_back_to_the_class_floor(self):
        """An empty setting means 'unset', not 'no spacing at all'."""
        self.assertEqual(self.sender(pace_floor=0).pace,
                         translate_run.GeminiSender.PACE_FLOOR)


class WaveTests(unittest.TestCase):
    """Sending side by side must not reorder, lose or double anything."""

    def outcomes(self, jobs, parallel, deliver=None):
        deliver = deliver or (lambda job: dict(job, answer=job['n'] * 2))
        return list(translate_run.send_in_waves(jobs, deliver, parallel))

    def jobs(self, count):
        return [dict(n=i) for i in range(count)]

    def test_the_order_of_the_jobs_is_the_order_of_the_answers(self):
        """Translations are written in this order; shuffling them would make
        the review queue and the log impossible to follow."""
        for parallel in (1, 2, 4, 7):
            with self.subTest(parallel=parallel):
                got = [row['answer'] for row in self.outcomes(self.jobs(20), parallel)]
                self.assertEqual(got, [i * 2 for i in range(20)])

    def test_every_job_is_delivered_exactly_once(self):
        seen = []
        lock = threading.Lock()

        def deliver(job):
            with lock:
                seen.append(job['n'])
            return job
        self.outcomes(self.jobs(30), 5, deliver)
        self.assertEqual(sorted(seen), list(range(30)))

    def test_one_worker_is_plain_serial(self):
        order = []
        self.outcomes(self.jobs(5), 1, lambda job: order.append(job['n']) or job)
        self.assertEqual(order, [0, 1, 2, 3, 4])

    def test_a_job_that_raises_is_not_swallowed(self):
        """deliver is expected to hand errors back; if it raises, the run must
        hear about it rather than quietly skip a conversation."""
        def explode(job):
            raise ValueError('boom')
        with self.assertRaises(ValueError):
            self.outcomes(self.jobs(3), 2, explode)

    def test_breaking_out_stops_the_next_wave(self):
        """The wave is the unit a run can stop at, and it is wider than the
        worker count so the workers are not left idling at every boundary.
        Breaking must not start another one: that would spend quota on work
        the caller has already decided against."""
        started, lock = [], threading.Lock()

        def deliver(job):
            with lock:
                started.append(job['n'])
            return job
        for outcome in translate_run.send_in_waves(self.jobs(500), deliver, 4):
            if outcome['n'] == 0:
                break
        self.assertLessEqual(len(started), 4 * 4,
                             'a wave after the break would spend quota nobody asked for')

    def test_no_jobs_is_not_an_error(self):
        self.assertEqual(self.outcomes([], 4), [])


class ConcurrentSenderTests(unittest.TestCase):
    """The pool is shared state; two workers must not spend one allowance."""

    #: Not 0.0: ``pace_floor`` is read as ``if pace_floor``, so a zero falls
    #: back to the 6-second floor, and these tests would then queue 150
    #: seconds of slots against a clock that does not move. A millisecond is
    #: the "no pacing" this test always meant.
    def sender(self, keys=6, pace=0.001):
        state = Path(tempfile.mkdtemp()) / 'state.json'
        keys = ['AIza' + chr(ord('a') + i) * 35 for i in range(keys)]
        return translate_run.GeminiSender(
            keys, 'm', state_path=state, sleeper=lambda s: None, pace_floor=pace)

    def test_no_key_is_handed_to_two_workers_at_once(self):
        sender = self.sender(keys=8)
        handed, lock = [], threading.Lock()

        # **kwargs: send() also passes the temperature, and a stub that
        # refuses it fails the test for a reason the test is not about
        def call(key, model, system, user, **kwargs):
            with lock:
                handed.append(key)
            return '[]', 1, 1
        translate_run.gemini_provider.call = call
        self.addCleanup(setattr, translate_run.gemini_provider, 'call',
                        gemini_provider_call)
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda i: sender.send('s', 'u'), range(8)))
        self.assertEqual(len(handed), 8)
        self.assertEqual(len(set(handed)), 8, 'a key was spent twice in one round')

    def test_the_day_counter_matches_the_requests_made(self):
        sender = self.sender(keys=5)
        translate_run.gemini_provider.call = lambda *a, **k: ('[]', 1, 1)
        self.addCleanup(setattr, translate_run.gemini_provider, 'call',
                        gemini_provider_call)
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda i: sender.send('s', 'u'), range(25)))
        self.assertEqual(sum(sender.pool.used_today), 25,
                         'the pool must count every request exactly once')


class SlotTests(unittest.TestCase):
    """Claiming a slot must not sleep, and slots must be a pace apart.

    The first parallel run stalled for 295 seconds because the pacing sleep
    happened while the lock was held: at a pace of 27 seconds six workers
    waited 162 seconds a round for each other, and the pace narrows only on a
    success none of them could reach. Claiming is now bookkeeping, and the
    waiting happens outside the lock.
    """

    def sender(self, pace=5.0):
        self.now = [1000.0]
        self.slept = []
        return translate_run.GeminiSender(
            ['AIza' + 'a' * 35], 'm', sleeper=self.slept.append,
            now=lambda: self.now[0], pace_floor=pace)

    def test_claiming_a_slot_never_sleeps(self):
        sender = self.sender()
        for _ in range(5):
            sender._claim_slot()
        self.assertEqual(self.slept, [], 'the lock is held here; sleeping blocks everyone')

    def test_slots_are_one_pace_apart(self):
        sender = self.sender(pace=5.0)
        self.assertEqual([sender._claim_slot() for _ in range(4)], [0.0, 5.0, 10.0, 15.0])

    def test_a_slot_in_the_past_is_not_waited_for(self):
        """Time already spent elsewhere counts towards the gap."""
        sender = self.sender(pace=5.0)
        sender._claim_slot()
        self.now[0] += 100.0
        self.assertEqual(sender._claim_slot(), 0.0)


class SlotHorizonTests(unittest.TestCase):
    """A refused attempt must not push the queue further into the future.

    Measured on 8 November: the service shed load for about five minutes, and
    because every attempt booked the next slot whether or not it was answered,
    waits climbed 74 -> 121 -> 158 -> 197 seconds and the run wrote nothing
    for thirteen. A probe during the stall got 200 in 0.7 seconds, so the
    service had already recovered while the run queued behind its own
    refusals.
    """

    def sender(self, pace=5.0, replies=None, keys=1, workers=1):
        import gemini_provider
        self.now = [1000.0]
        self.slept = []
        replies = list(replies or ['ok'])

        def clock():
            return self.now[0]

        def sleeper(seconds):
            # a sleep that does not move the clock cannot drain a backlog,
            # and the whole point here is whether the backlog drains
            self.slept.append(seconds)
            self.now[0] += seconds

        def fake_call(key, model, system, user, **kwargs):
            outcome = replies.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome, 10, 5

        previous = gemini_provider.call
        gemini_provider.call = fake_call
        self.addCleanup(setattr, gemini_provider, 'call', previous)
        return translate_run.GeminiSender(
            ['AIza' + chr(ord('a') + i) * 35 for i in range(keys)], 'm',
            limits=dict(rpm=1000, tpm=10 ** 7, rpd=1000),
            state_path=None, sleeper=sleeper, now=clock, pace_floor=pace,
            workers=workers)

    def test_a_slot_past_the_horizon_is_refused(self):
        sender = self.sender()
        sender.last_sent = self.now[0] + sender.horizon + 10
        self.assertIsNone(sender._claim_slot())

    def test_a_refused_slot_does_not_book_the_queue(self):
        """The queue may only be drained by time, never grown by a refusal."""
        sender = self.sender()
        booked = self.now[0] + sender.horizon + 10
        sender.last_sent = booked
        for _ in range(5):
            sender._claim_slot()
        self.assertEqual(sender.last_sent, booked)

    def test_a_slot_inside_the_horizon_is_still_booked(self):
        sender = self.sender(pace=5.0)
        self.assertEqual([sender._claim_slot() for _ in range(4)],
                         [0.0, 5.0, 10.0, 15.0])

    def test_a_worker_parks_until_the_queue_comes_within_reach(self):
        sender = self.sender()
        sender.last_sent = self.now[0] + 300
        report = {}
        text, _, _ = sender.send('sys', 'user', report=report)
        self.assertEqual(text, 'ok')
        self.assertGreater(sender.parked, 0)
        self.assertEqual(report['tries'], 1, 'parking is not an attempt')

    def test_parking_does_not_spend_the_requests_attempts(self):
        """Nothing was sent, so nothing was tried.

        Two keys, because a refusal benches the key it came from: with one
        key the attempts would be spent waiting out that bench, which is a
        different thing from what this test is about.
        """
        sender = self.sender(keys=2, replies=[unnamed_refusal(), 'ok'])
        sender.last_sent = self.now[0] + 200
        report = {}
        text, _, _ = sender.send('sys', 'user', report=report)
        self.assertEqual(text, 'ok')
        self.assertGreater(sender.parked, 0, 'the queue was booked; it had to park')
        self.assertEqual(report['tries'], 2, 'one refusal, not one refusal plus parks')

    def test_a_queue_that_never_frees_raises_instead_of_hanging(self):
        sender = self.sender()
        sender.last_sent = self.now[0] + sender.PARK_LIMIT * sender.SLOT_PARK + 10000
        with self.assertRaises(RuntimeError) as caught:
            sender.send('sys', 'user')
        self.assertIn('queue', str(caught.exception))

    def test_the_park_budget_is_bounded(self):
        sender = self.sender()
        sender.last_sent = self.now[0] + 10 ** 6
        with self.assertRaises(RuntimeError):
            sender.send('sys', 'user')
        self.assertLessEqual(sender.parked, sender.PARK_LIMIT)

    def test_the_horizon_grows_with_the_workers(self):
        """Ten workers taking their turn are not a runaway.

        With the horizon fixed at a minute, ten workers spaced at the
        15-second ceiling book 150 seconds between them, so six of them are
        refused every round and do nothing but park. The 9 November run died
        of exactly this, five minutes after it started sending.
        """
        sender = self.sender(workers=10)
        self.assertEqual(sender.horizon, 10 * sender.PACE_CEILING)

    def test_a_lone_worker_keeps_the_default_horizon(self):
        """Scaling may raise the horizon, never lower it below the measured
        minute: one worker at the ceiling would otherwise get 15 seconds."""
        self.assertEqual(self.sender(workers=1).horizon,
                         translate_run.GeminiSender.SLOT_HORIZON)

    def test_a_full_round_of_workers_is_not_refused(self):
        """The last worker of a full round still gets its slot."""
        sender = self.sender(pace=translate_run.GeminiSender.PACE_CEILING,
                             workers=10)
        waits = [sender._claim_slot() for _ in range(10)]
        self.assertNotIn(None, waits, 'a worker was refused its own turn')

    def test_a_queue_past_the_scaled_horizon_is_still_refused(self):
        """Scaling widens the brake; it does not remove it."""
        sender = self.sender(workers=10)
        sender.last_sent = self.now[0] + sender.horizon + 10
        self.assertIsNone(sender._claim_slot())


class ResampleTests(unittest.TestCase):
    """An unreadable reply is asked again at a temperature that can differ.

    Measured 9 November on ``gui/emotes.stb``: the model dropped the opening
    quote of one entry and 36 of 52 requests were thrown away for it. The
    source was ordinary ("You let everyone know you'll be right back.") and
    halving the request to 25 lines changed nothing, because at temperature 0
    the same request returns the same broken reply character for character.
    """

    def uids(self, count=2):
        return ['uid-%d' % i for i in range(1, count + 1)]

    def reply(self, count=2):
        return json.dumps([{'n': i, 'translation': 't%d' % i, 'uncertainties': []}
                           for i in range(1, count + 1)])

    def test_a_readable_reply_is_readable(self):
        self.assertTrue(translate_run.readable(self.reply(), self.uids()))

    def test_a_broken_reply_is_not(self):
        broken = '[{"n": 1, "translation": t1", "uncertainties": []}]'
        self.assertFalse(translate_run.readable(broken, self.uids(1)))

    def test_a_reply_missing_a_line_is_not_readable(self):
        """Short of the group is as unusable as broken JSON: a line would be
        left without a translation and nothing would say so."""
        self.assertFalse(translate_run.readable(self.reply(1), self.uids(2)))

    def test_the_resample_temperature_is_not_zero(self):
        """Zero is what produced the same broken reply every time."""
        self.assertGreater(translate_run.RESAMPLE_TEMPERATURE, 0)

    def test_the_work_itself_is_still_asked_at_zero(self):
        """Only the second ask moves; the first must stay reproducible."""
        import inspect
        signature = inspect.signature(translate_run.GeminiSender.send)
        self.assertEqual(signature.parameters['temperature'].default, 0.0)
        signature = inspect.signature(gemini_provider.call)
        self.assertEqual(signature.parameters['temperature'].default, 0.0)

    def test_resampling_is_off_unless_asked(self):
        """Measured 9 November: 35 resamples rescued 2 requests and spent a
        second ask on every failure. The machinery stays, the default does
        not."""
        import inspect
        self.assertIs(
            inspect.signature(translate_run.run).parameters['resample'].default,
            False)

    def test_the_switch_exists_on_the_command_line(self):
        """Off by default is a decision about this measurement, not about the
        idea; turning it back on must not need a code change."""
        import argparse
        import contextlib
        import io
        help_text = io.StringIO()
        with contextlib.redirect_stdout(help_text):
            with self.assertRaises(SystemExit):
                previous = __import__('sys').argv
                __import__('sys').argv = ['translate_run.py', '--help']
                try:
                    translate_run.main()
                finally:
                    __import__('sys').argv = previous
        self.assertIn('--resample', help_text.getvalue())

    def test_the_temperature_reaches_the_request(self):
        sent = {}

        def fake_call(key, model, system, user, **kwargs):
            sent.update(kwargs)
            return self.reply(), 10, 5

        previous = gemini_provider.call
        gemini_provider.call = fake_call
        self.addCleanup(setattr, gemini_provider, 'call', previous)
        sender = translate_run.GeminiSender(
            ['AIza' + 'a' * 35], 'm', limits=dict(rpm=99, tpm=10 ** 7, rpd=99),
            state_path=None, sleeper=lambda s: None, now=lambda: 1000.0,
            pace_floor=0.001)
        sender.send('sys', 'user', temperature=0.4)
        self.assertEqual(sent.get('temperature'), 0.4)


class StoppingErrorTests(unittest.TestCase):
    """Only a spent day stops the run; a full queue is one request's problem.

    Measured 9 November: the run was raised to ten workers, the horizon was
    still the one measured for four, a worker parked out its five minutes and
    raised a RuntimeError -- and the caller, which stopped on any RuntimeError,
    reported that every key had spent its daily allowance. The keys were at
    146 of 500, and the run sat dead for half an hour.
    """

    def test_a_spent_day_stops_the_run(self):
        self.assertTrue(issubclass(translate_run.DailyQuotaExhausted, RuntimeError))

    def test_a_full_queue_is_not_a_spent_day(self):
        self.assertFalse(issubclass(translate_run.RequestQueueFull,
                                    translate_run.DailyQuotaExhausted))

    def test_the_queue_raises_its_own_error(self):
        sender = translate_run.GeminiSender(
            ['AIza' + 'a' * 35], 'm', limits=dict(rpm=1000, tpm=10 ** 7, rpd=1000),
            state_path=None, sleeper=lambda s: None, now=lambda: 1000.0,
            pace_floor=5.0)
        sender.last_sent = 10 ** 9
        with self.assertRaises(translate_run.RequestQueueFull):
            sender.send('sys', 'user')

    def test_a_spent_day_raises_its_own_error(self):
        sender = translate_run.GeminiSender(
            ['AIza' + 'a' * 35], 'm', limits=dict(rpm=1000, tpm=10 ** 7, rpd=1),
            state_path=None, sleeper=lambda s: None, now=lambda: 1000.0,
            pace_floor=5.0)
        sender.pool.used_today[0] = 1
        with self.assertRaises(translate_run.DailyQuotaExhausted):
            sender.send('sys', 'user')


class WideningTests(unittest.TestCase):
    """A burst of refusals is one piece of news about our rate, not six."""

    def sender(self, pace=2.0):
        self.now = [1000.0]
        return translate_run.GeminiSender(
            ['AIza' + 'a' * 35], 'm', sleeper=lambda s: None,
            now=lambda: self.now[0], pace_floor=pace)

    def test_the_first_refusal_widens_the_pace(self):
        sender = self.sender(pace=2.0)
        sender._widen()
        self.assertEqual(sender.pace, 4.0)

    def test_a_burst_widens_it_only_once(self):
        """Six workers meeting the same bad moment took the pace from 2
        seconds to the ceiling in one go, and it never came back."""
        sender = self.sender(pace=2.0)
        for _ in range(6):
            sender._widen()
        self.assertEqual(sender.pace, 4.0)

    def test_a_refusal_after_a_long_wait_still_does_not_widen_again(self):
        """A refused request waits out a 60-second key penalty, which is
        longer than any young pace. Keying the cooldown to the pace let every
        refusal in one burst widen again: 2 -> 4 -> 8 -> 16 -> 32 was measured
        in the live run."""
        sender = self.sender(pace=2.0)
        sender._widen()
        self.now[0] += 10.0
        sender._widen()
        self.assertEqual(sender.pace, 4.0)

    def test_a_later_refusal_widens_it_again(self):
        sender = self.sender(pace=2.0)
        sender._widen()
        self.now[0] += translate_run.GeminiSender.WIDEN_COOLDOWN + 1
        sender._widen()
        self.assertEqual(sender.pace, 8.0)

    def test_the_ceiling_still_holds(self):
        sender = self.sender(pace=2.0)
        for _ in range(20):
            sender._widen()
            self.now[0] += translate_run.GeminiSender.WIDEN_COOLDOWN + 1
        self.assertEqual(sender.pace, translate_run.GeminiSender.PACE_CEILING)


class SkipFinishedTests(unittest.TestCase):
    """A finished directory costs thousands of file reads to learn nothing.

    The manifest lists its records' uids, so the question can be answered from
    370 small files instead of 740,000 packets. Getting this wrong in the
    other direction would silently abandon untranslated work, so anything
    unreadable is kept.
    """

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def batch(self, name, uids, manifest=True):
        directory = self.root / name
        directory.mkdir()
        if manifest:
            (directory / 'manifest.json').write_text(
                json.dumps(dict(packets=[dict(file='%s.json' % u, uid=u) for u in uids])),
                encoding='utf-8')
        return directory

    def test_a_finished_directory_is_dropped(self):
        done = self.batch('batch_a', ['u1', 'u2'])
        self.assertEqual(
            translate_run.directories_with_work([done], {'u1', 'u2'}), [])

    def test_a_directory_with_one_record_left_is_kept(self):
        half = self.batch('batch_b', ['u1', 'u2'])
        self.assertEqual(
            translate_run.directories_with_work([half], {'u1'}), [half])

    def test_an_untouched_directory_is_kept(self):
        fresh = self.batch('batch_c', ['u1'])
        self.assertEqual(translate_run.directories_with_work([fresh], set()), [fresh])

    def test_a_directory_without_a_manifest_is_kept(self):
        """Not being able to tell must not be read as nothing to do."""
        blind = self.batch('batch_d', [], manifest=False)
        self.assertEqual(translate_run.directories_with_work([blind], {'u1'}), [blind])

    def test_a_broken_manifest_is_kept(self):
        broken = self.batch('batch_e', ['u1'])
        (broken / 'manifest.json').write_text('{not json', encoding='utf-8')
        self.assertEqual(translate_run.directories_with_work([broken], {'u1'}), [broken])

    def test_an_entry_without_a_uid_counts_as_work(self):
        odd = self.root / 'batch_f'
        odd.mkdir()
        (odd / 'manifest.json').write_text(json.dumps(dict(packets=[dict(file='x.json')])),
                                           encoding='utf-8')
        self.assertEqual(translate_run.directories_with_work([odd], {'u1'}), [odd])

    def test_the_order_of_the_directories_is_kept(self):
        first = self.batch('batch_g', ['a'])
        done = self.batch('batch_h', ['b'])
        last = self.batch('batch_i', ['c'])
        self.assertEqual(
            translate_run.directories_with_work([first, done, last], {'b'}), [first, last])

    def test_an_empty_manifest_is_dropped(self):
        empty = self.batch('batch_j', [])
        self.assertEqual(translate_run.directories_with_work([empty], set()), [])


class DensestFirstTests(SkipFinishedTests):
    """Loading a directory costs the same whatever is left in it.

    The restarted run opened by reading 11,718 packet files to find 301
    records, because the nearly-finished directories sorted to the front.
    Order changes nothing about what is translated, only how long the run
    waits between translations.
    """

    def test_the_fullest_directory_comes_first(self):
        thin = self.batch('batch_thin', ['a', 'b', 'c'])
        fat = self.batch('batch_fat', ['d', 'e', 'f', 'g'])
        self.assertEqual(translate_run.densest_first([thin, fat], {'a', 'b'}), [fat, thin])

    def test_finished_directories_are_still_dropped(self):
        done = self.batch('batch_done', ['a'])
        left = self.batch('batch_left', ['b'])
        self.assertEqual(translate_run.densest_first([done, left], {'a'}), [left])

    def test_an_unreadable_directory_goes_first(self):
        """It may hold anything; finding out early beats finding out last."""
        fat = self.batch('batch_fat2', ['a', 'b', 'c'])
        blind = self.batch('batch_blind', [], manifest=False)
        self.assertEqual(translate_run.densest_first([fat, blind], set()), [blind, fat])

    def test_nothing_left_anywhere_gives_nothing(self):
        one = self.batch('batch_one', ['a'])
        two = self.batch('batch_two', ['b'])
        self.assertEqual(translate_run.densest_first([one, two], {'a', 'b'}), [])

    def test_the_count_is_records_left_not_records_held(self):
        """A big directory nearly finished must not outrank a small fresh one."""
        big = self.batch('batch_big', [str(i) for i in range(100)])
        small = self.batch('batch_small', ['x', 'y', 'z'])
        done = {str(i) for i in range(98)}
        self.assertEqual(translate_run.densest_first([big, small], done), [small, big])


class NarrowingTests(unittest.TestCase):
    """Coming back down after a burst, and not before the burst means anything.

    Measured in the live run: one refusal burst put the pace at the 45-second
    ceiling, and four minutes later it was still at 32 seconds while every
    request was passing on its first attempt. The widening had outlived the
    problem it was for, because narrowing was per success -- and successes
    are rare by construction when the pace is wide.
    """

    def sender(self, pace=5.0):
        self.now = [1000.0]
        return translate_run.GeminiSender(
            ['AIza' + 'a' * 35], 'm', sleeper=lambda s: None,
            now=lambda: self.now[0], pace_floor=pace)

    def tick(self, sender, seconds=None):
        self.now[0] += sender.WIDEN_COOLDOWN + 1 if seconds is None else seconds

    def test_a_fresh_widening_is_not_undone_by_the_next_success(self):
        """A refusal has to be allowed to mean something."""
        sender = self.sender()
        sender._widen()
        sender._narrow()
        self.assertEqual(sender.pace, 10.0)

    def test_each_cooldown_halves_the_excess(self):
        sender = self.sender(pace=5.0)
        sender.pace = 45.0
        self.tick(sender)
        sender._narrow()
        self.assertEqual(sender.pace, 25.0)
        self.tick(sender)
        sender._narrow()
        self.assertEqual(sender.pace, 15.0)

    def test_several_successes_in_one_cooldown_narrow_once(self):
        sender = self.sender(pace=5.0)
        sender.pace = 45.0
        self.tick(sender)
        for _ in range(8):
            sender._narrow()
        self.assertEqual(sender.pace, 25.0)

    def test_it_comes_back_from_the_ceiling_within_two_minutes(self):
        """The whole point: the old rule needed fourteen successes."""
        sender = self.sender(pace=5.0)
        sender.pace = translate_run.GeminiSender.PACE_CEILING
        spent = 0.0
        while sender.pace > 6.0 and spent < 600:
            self.tick(sender)
            spent += sender.WIDEN_COOLDOWN + 1
            sender._narrow()
        self.assertLessEqual(sender.pace, 6.0)
        self.assertLessEqual(spent, 130.0)

    def test_it_never_goes_under_the_floor(self):
        sender = self.sender(pace=5.0)
        for _ in range(40):
            self.tick(sender)
            sender._narrow()
        self.assertEqual(sender.pace, 5.0)

    def test_a_refusal_during_the_climb_down_widens_again(self):
        sender = self.sender(pace=5.0)
        sender.pace = 8.0
        self.tick(sender)
        sender._narrow()
        self.assertEqual(sender.pace, 6.5)
        self.tick(sender)
        sender._widen()
        self.assertEqual(sender.pace, 13.0)

    def test_widening_never_passes_the_ceiling(self):
        sender = self.sender(pace=5.0)
        for _ in range(10):
            self.tick(sender)
            sender._widen()
        self.assertEqual(sender.pace, sender.PACE_CEILING)
