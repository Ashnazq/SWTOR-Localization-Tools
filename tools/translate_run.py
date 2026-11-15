"""Run the translation: group packets, send one request per group, validate, accept.

Default behaviour is a dry run: the requests are built and measured and NOTHING
is sent. An API call happens only with ``--send``, and only after ``--key-file``
names a file holding the key. The key is read from that file, never printed and
never written to a report.

What the runner guarantees:

* **No silent spending.** ``--send`` without ``--budget-tokens`` is refused.
  The run stops the moment the measured input tokens would exceed the budget.
* **Nothing accepted unvalidated.** Every translation goes through
  ``validate_response``; a rejected one is retried once with the validator's
  complaint, and if it still fails it is written to the review queue and the
  record stays untranslated.
* **Resumable.** A record that already has a translation from the packet
  pipeline is skipped, so an interrupted run continues where it stopped.
* **Provenance.** ``accept_response`` archives the full packet before the
  translation is written, so every accepted line keeps the context it was made
  against.

The grouping is what makes this affordable; see translate_view for the
measurements behind it.
"""
import argparse
import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from pathlib import Path

from context_build import DEFAULT_DB, ROOT
from context_query import accept_response, connect, validate_response
import gemini_provider
from translate_view import build_request, group_key, parse_reply, response_for

REPORT = ROOT / 'out/translation_run.json'
QUEUE = ROOT / 'out/translation_review_queue.json'
#: A one-line heartbeat the live view reads. The run has two phases and only
#: one of them writes translations: loading a chunk of packet files off disk
#: takes minutes and produces nothing, so a counter standing still means
#: either "loading" or "sending" and the viewer cannot tell which. Writing the
#: phase down turns an alarming pause into an explained one.
STATUS = ROOT / 'out/translation_status.json'


def save_queue(queue, path=None):
    """Write the rejected-line list now rather than only when the run ends.

    The report and the queue used to be written after the loop, so stopping
    the run -- which the user does from the task list, and which does not let
    a finally block run -- threw away the record of what was refused and why.
    The translations themselves were never at risk: each one is committed as
    it is accepted. This is only about not losing the explanation.
    """
    try:
        target = Path(path or QUEUE)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(queue, ensure_ascii=False, indent=2) + chr(10),
                          encoding='utf-8')
    except OSError:
        pass


#: The last requests, newest last. Short on purpose: this is a window onto
#: what is happening now, not a log to keep.
EVENTS = ROOT / 'out/api_hareketi.json'
EVENT_HISTORY = 120


def note_event(events, outcome, result, accepted=None, pace=None):
    """Add one finished request to the window the monitor reads.

    Never lets reporting break a run: a request that was answered must not be
    lost because a file could not be written.
    """
    # the pace the request was sent at, where it was recorded; the sender's
    # current pace is only a fallback for an outcome that never reached one
    if outcome.get('sent_at_pace'):
        pace = round(outcome['sent_at_pace'], 1)
    events.append(dict(at=outcome.get('started'), took=round(outcome.get('took') or 0.0, 1),
                       lines=len(outcome.get('packets') or []), group=outcome.get('group'),
                       result=result, accepted=accepted, pace=pace,
                       tries=outcome.get('tries') or 1,
                       waited=round(outcome.get('waited') or 0.0, 1),
                       model=(None if outcome.get('model') is None
                              else round(outcome.get('model') or 0.0, 1))))
    del events[:-EVENT_HISTORY]
    try:
        EVENTS.parent.mkdir(parents=True, exist_ok=True)
        EVENTS.write_text(json.dumps(events, ensure_ascii=False), encoding='utf-8')
    except OSError:
        pass


def publish(phase, stats=None, sender=None, **extra):
    """Write the heartbeat. Never let reporting break the run."""
    try:
        payload = dict(at=time.time(), phase=phase)
        if stats is not None:
            payload.update(requests=stats.get('requests', 0),
                           sent=stats.get('sent', 0),
                           accepted=stats.get('accepted', 0),
                           invalid=stats.get('invalid_first_try', 0),
                           failed=stats.get('request_failed', 0),
                           resampled=stats.get('resampled', 0),
                           rescued=stats.get('resampled_rescued', 0),
                           chunk=stats.get('chunks', 0))
        if sender is not None:
            payload.update(throttled=sender.throttled, overloaded=sender.overloaded,
                           shed=getattr(sender, 'shed', 0),
                           parked=getattr(sender, 'parked', 0),
                           pace=round(sender.pace, 1))
            notes = getattr(sender, 'quota_notes', None)
            if notes:
                payload['quota_notes'] = sorted(
                    ({'note': note, 'times': count} for note, count in notes.items()),
                    key=lambda row: -row['times'])[:3]
        payload.update(extra)
        STATUS.parent.mkdir(parents=True, exist_ok=True)
        STATUS.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    except OSError:
        pass
BATCHES = ROOT / 'context'
ENDPOINTS = {
    'anthropic': 'https://api.anthropic.com/v1/messages',
    'openai': 'https://api.openai.com/v1/chat/completions',
}
DEFAULT_MODEL = {'anthropic': 'claude-opus-5', 'openai': 'gpt-4o',
                 'gemini': 'gemini-3.1-flash-lite'}


def read_key(path):
    """The key, from a file. Never returned to a report and never printed."""
    text = Path(path).read_text(encoding='utf-8-sig').strip()
    if not text:
        raise ValueError('key file is empty: ' + str(path))
    if '\n' in text:
        raise ValueError('key file should hold only the key, on one line')
    provider = 'anthropic' if text.startswith('sk-ant-') else 'openai'
    return text, provider


def translated_uids(db):
    """Every record the packet pipeline has already translated."""
    return set(uid for (uid,) in db.execute(
        'SELECT o.uid FROM translations t JOIN occurrences o ON o.id=t.occurrence_id '
        "WHERE t.origin LIKE 'packet:%'"))


def remaining_by_directory(dirs, done):
    """(directory, records left) for each, in the order given.

    Reads manifests, not packets: a manifest lists its records' uids, so this
    costs 370 small files instead of 740,000. A directory whose manifest
    cannot be read counts as None -- unknown, not empty.
    """
    counted = []
    for directory in dirs:
        manifest = Path(directory) / 'manifest.json'
        try:
            entries = json.loads(manifest.read_text(encoding='utf-8')).get('packets', [])
        except (OSError, ValueError):
            counted.append((directory, None))
            continue
        counted.append((directory, sum(1 for entry in entries if entry.get('uid') not in done)))
    return counted


def directories_with_work(dirs, done):
    """The given directories, minus the ones with nothing left to translate.

    A directory whose manifest cannot be read is kept, because "I could not
    tell" must not be rounded down to "nothing to do".
    """
    return [directory for directory, left in remaining_by_directory(dirs, done)
            if left is None or left > 0]


def densest_first(dirs, done):
    """The directories with work, the fullest ones first.

    Loading a directory costs the same whatever is left in it, so a chunk of
    nearly-finished directories pays full price for a handful of records. The
    ones we could not read go first: they may hold anything, and finding out
    early is better than finding out last.
    """
    counted = [row for row in remaining_by_directory(dirs, done)
               if row[1] is None or row[1] > 0]
    return [directory for directory, left in sorted(
        counted, key=lambda row: (0 if row[1] is None else 1, -(row[1] or 0)))]


def load_packets(namespace=None, directories=None):
    """Packets from the produced batches, grouped by what belongs in one request."""
    groups = defaultdict(list)
    dirs = [Path(d) for d in directories] if directories else sorted(
        p for p in BATCHES.glob('batch_%s_*' % (namespace or '*')) if p.is_dir())
    for directory in dirs:
        manifest = directory / 'manifest.json'
        if not manifest.exists():
            continue
        for entry in json.loads(manifest.read_text(encoding='utf-8')).get('packets', []):
            path = directory / entry['file']
            if path.exists():
                packet = json.loads(path.read_text(encoding='utf-8'))
                groups[group_key(packet)].append(packet)
    for key in groups:
        groups[key].sort(key=lambda p: p.get('target', {}).get('uid') or '')
    return groups


def already_translated(db, uids):
    """Which of these records the packet pipeline has already translated."""
    done = set()
    for start in range(0, len(uids), 400):
        chunk = uids[start:start + 400]
        marks = ','.join('?' * len(chunk))
        for (uid,) in db.execute(
                "SELECT o.uid FROM translations t JOIN occurrences o ON o.id=t.occurrence_id "
                "WHERE t.origin LIKE 'packet:%' AND o.uid IN (" + marks + ')', chunk):
            done.add(uid)
    return done


def call(provider, key, model, system, user, timeout=180, max_output=8000):
    """One API request. Returns (text, input_tokens, output_tokens)."""
    if provider == 'anthropic':
        headers = {'x-api-key': key, 'anthropic-version': '2023-06-01',
                   'content-type': 'application/json'}
        payload = {'model': model, 'max_tokens': max_output, 'temperature': 0,
                   'system': [{'type': 'text', 'text': system,
                               'cache_control': {'type': 'ephemeral'}}],
                   'messages': [{'role': 'user', 'content': user}]}
    else:
        headers = {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'}
        payload = {'model': model, 'temperature': 0, 'max_tokens': max_output,
                   'messages': [{'role': 'system', 'content': system},
                                {'role': 'user', 'content': user}]}
    request = urllib.request.Request(ENDPOINTS[provider], method='POST', headers=headers,
                                     data=json.dumps(payload).encode('utf-8'))
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        body = json.loads(reply.read().decode('utf-8', 'replace'))
    if provider == 'anthropic':
        text = ''.join(part.get('text', '') for part in body.get('content', []))
        usage = body.get('usage') or {}
        return text, usage.get('input_tokens', 0), usage.get('output_tokens', 0)
    text = body['choices'][0]['message']['content']
    usage = body.get('usage') or {}
    return text, usage.get('prompt_tokens', 0), usage.get('completion_tokens', 0)


def send_with_retry(provider, key, model, system, user, attempts=4):
    """Send, backing off on a rate limit or a server error."""
    delay = 5
    last = None
    for attempt in range(attempts):
        try:
            return call(provider, key, model, system, user)
        except urllib.error.HTTPError as error:
            last = error
            if error.code in (429, 500, 502, 503, 529) and attempt < attempts - 1:
                time.sleep(delay)
                delay *= 2
                continue
            raise
        except urllib.error.URLError as error:
            last = error
            if attempt < attempts - 1:
                time.sleep(delay)
                delay *= 2
                continue
            raise
    raise last


def send_in_waves(jobs, deliver, parallel):
    """Hand the jobs to ``deliver``, keeping ``parallel`` of them in the air.

    Yields an outcome per job, in the order the jobs were given, so the caller
    still writes translations in a predictable order and can stop by breaking
    out of the loop -- no further job is submitted once it does.

    A window of submitted jobs, rather than the single request, is the unit at
    which a run can stop. A serial run checks its token ceiling before every
    request; a parallel one cannot, because the requests are already in the
    air. So the ceiling can be overshot by at most one window, and that is the
    price of not waiting ten seconds doing nothing between every two requests.

    It slides, and that is the point. The first version handed the pool one
    fixed wave at a time, which is a barrier: the wave could not finish until
    its slowest request did. Measured over 34.5 minutes of the live run, 47%
    of the time had no request in the air -- gaps of 86, 156, 166, 251 and 324
    seconds, each one the other workers waiting on a single request that drew
    five refusals and sat out five sixty-second key penalties. Replacing a
    finished job immediately costs a slow request its own worker and nothing
    else.
    """
    if parallel <= 1:
        for job in jobs:
            yield deliver(job)
        return
    #: Wider than the worker count on purpose, so a worker always has the next
    #: job waiting and the caller's database write does not drain the pool.
    window = parallel * 4
    upcoming = iter(jobs)
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        in_flight = deque(pool.submit(deliver, job)
                          for job in islice(upcoming, window))
        while in_flight:
            # the head may be the slow one; the rest keep working meanwhile
            yield in_flight.popleft().result()
            # refilled after the yield, so breaking out submits nothing more
            for job in islice(upcoming, 1):
                in_flight.append(pool.submit(deliver, job))


#: The temperature a second ask uses when the first reply could not be read.
#: Not zero, because zero is deterministic and the whole point is to get a
#: different sample; not high either, because this is still the translation
#: being asked for and nothing about the wording should wander. 0.4 is the
#: smallest step that reliably changes the sampled path.
RESAMPLE_TEMPERATURE = 0.4


def readable(text, uids):
    """True when ``parse_reply`` can place this reply onto the group.

    Asked in the worker thread, so a reply that cannot be read is resampled
    there instead of being carried back and thrown away. Reading twice costs
    nothing next to the request that produced it.
    """
    try:
        parse_reply(text, uids)
    except ValueError:
        return False
    return True


class DailyQuotaExhausted(RuntimeError):
    """Every key has spent its daily allowance; tomorrow is the only cure.

    Its own type because the caller stops the whole run on it. It used to be
    a bare RuntimeError, and when the slot horizon started raising a second
    RuntimeError of its own the caller could not tell them apart: a run that
    was merely queueing reported a spent day and stopped with the keys at 146
    of 500. Measured 9 November, 00:11.
    """


class RequestQueueFull(RuntimeError):
    """This request waited out ``PARK_LIMIT`` and never got a slot.

    One request's problem, not the run's: it goes back on the queue like any
    other failure and a later pass picks it up.
    """


class GeminiSender:
    """Sends through whichever of the keys is inside its own quota right now.

    A request is recorded against a key when it is attempted, not when it
    succeeds: a refused request has already been counted by the provider, and
    pretending otherwise would overrun the day's allowance.
    """

    #: Pacing. Firing requests back to back makes the service refuse them in
    #: bursts -- a first run spent 554 requests this way and accepted nothing,
    #: because a refusal returns instantly and the next one follows at once.
    #: One request every FLOOR seconds is comfortable (measured: 12 keys, 12 of
    #: 12 accepted at one second apart); a refusal widens the gap and a run of
    #: successes narrows it again.
    #: The ceiling is deliberately low. A first attempt used 30 seconds and the
    #: run stuck there: widening doubles on one refusal but narrowing by a tenth
    #: per success needs ~35 successes to come back, and at 30 seconds each that
    #: is 17 minutes of crawling. A lower ceiling and a faster recovery keep a
    #: burst of refusals from becoming the steady state.
    #: Measured, not guessed. At 0.7 s the service refused in bursts and the run
    #: stalled twice. With 8 s between requests every size from 10 to 100 lines
    #: went through, so the sustainable gap is seconds, not fractions of one --
    #: the keys behave as if they share a burst allowance rather than each
    #: having its own. The floor is the rate; the ceiling only handles a bad
    #: patch.
    PACE_FLOOR = 6.0
    #: How long a widening stands before another one is allowed. A refused
    #: request waits out a 60-second key penalty, far longer than a young
    #: pace, so keying this to the pace let every refusal in one burst widen
    #: again. Twenty seconds covers a full round of requests in flight.
    WIDEN_COOLDOWN = 20.0
    #: The worst the pace may get. Lowered from 45 after two runs in one
    #: evening ratcheted up to it and stayed there: widening doubles, and
    #: under steady shedding the brake trips faster than the narrowing can
    #: undo it. A ceiling is the cheap, bounded answer to a rule that is not
    #: yet fully understood -- and it costs nothing in safety, because the
    #: ceiling is what caps the day's spending, not the brake. At 15 seconds
    #: an unattended run can make at most 5,760 attempts in a day, against an
    #: allowance of 10,500, so it cannot exhaust the keys however badly the
    #: service behaves.
    PACE_CEILING = 15.0
    #: The furthest ahead a request may book its place in the queue, when
    #: nothing better is known. Healthy waits in the measured run were 12 to
    #: 31 seconds, and four workers at the 15-second ceiling need 45, so a
    #: minute leaves normal running untouched and clips only the runaway
    #: described above this class. ``workers`` raises it: see ``horizon``.
    SLOT_HORIZON = 60.0
    #: How long a worker waits before asking for a slot again. Short, because
    #: the point is to be there when one frees up, not to form a second queue
    #: behind the first.
    SLOT_PARK = 2.0
    #: Parking does not spend one of the request's attempts -- nothing was
    #: sent -- so it needs a bound of its own, or a queue that never frees up
    #: would hold a worker for ever. Five minutes is far longer than any
    #: backlog measured, and reaching it means something worse than a busy
    #: service, which is worth an error rather than more waiting.
    PARK_LIMIT = 150

    def __init__(self, keys, model, limits=None, state_path=gemini_provider.STATE,
                 sleeper=time.sleep, now=time.time, pace_floor=None, workers=1):
        self.pool = gemini_provider.KeyPool(keys, limits=limits, state_path=state_path)
        self.model = model
        self.sleeper = sleeper
        self.now = now
        self.rotations = 0
        self.disabled = set()
        #: Everything that touches the pool or the spacing is taken under
        #: this; the model call is not, because that is the wait worth
        #: overlapping. Without it two workers can hand out the same key
        #: in the same instant and spend one allowance twice.
        self.lock = threading.Lock()
        self.floor = float(pace_floor) if pace_floor else self.PACE_FLOOR
        self.pace = self.floor
        self.widened_at = 0.0
        self.narrowed_at = 0.0
        self.last_sent = 0.0
        self.throttled = 0
        self.overloaded = 0
        #: what each distinct refusal said, and how often. A 429 that
        #: names its quota is something to act on; one that does not is
        #: only noise, and the difference has to be visible.
        self.quota_notes = {}
        #: Refusals that named no quota, and when they happened. Counted apart
        #: from ``throttled`` because they say nothing about our own rate.
        self.shed = 0
        # bounded: without a cap the attempt stamps would grow all day, and
        # only the last minute of them is ever read
        self.shed_at = deque(maxlen=2000)
        self.attempted_at = deque(maxlen=2000)
        #: Times a worker found the queue booked past the horizon and waited
        #: rather than adding to it. Not a failure and not an attempt: it is
        #: the backlog being drained instead of grown.
        self.parked = 0
        #: A queue as deep as the workers is not a runaway, it is the workers
        #: taking their turn: with ``workers`` of them spaced at most
        #: ``PACE_CEILING`` apart, the last one in a full round legitimately
        #: waits ``workers * PACE_CEILING`` seconds. A horizon below that
        #: refuses slots the run was always going to need, and every worker
        #: past the fourth does nothing but park -- which is what stopped the
        #: 9 November run five minutes in, with ten workers against a
        #: horizon measured for four.
        self.horizon = max(self.SLOT_HORIZON, workers * self.PACE_CEILING)

    def _claim_slot(self):
        """Book the next moment a request may start; return the wait for it.

        Called with the lock held, waited for without it. Sleeping under the
        lock was the first parallel run's stall: at a pace of 27 seconds six
        workers queued behind each other for 162 seconds a round, and the pace
        narrows only on a success, which none of them could reach.

        Returns None instead of booking when the queue already reaches past
        ``horizon``. The caller parks and asks again, so that a burst of
        refusals cannot push the queue further out with every retry.
        """
        now = self.now()
        start = max(now, self.last_sent + self.pace)
        if start - now > self.horizon:
            return None
        self.last_sent = start
        return start - now

    def _shedding_hard(self, window=60.0, share=0.5):
        """True when most recent attempts are being refused without a reason.

        One shed request means the service was busy for a moment. Most of them
        being shed means something is wrong that another key will not fix, and
        the pace widens after all -- the day's allowance is spent on attempts,
        refused ones included, and it should not be spent on nothing.
        """
        now = self.now()
        self.shed_at.append(now)
        for stamps in (self.shed_at, self.attempted_at):
            while stamps and now - stamps[0] > window:
                stamps.popleft()
        if (len(self.attempted_at) < 6
                or len(self.shed_at) < share * len(self.attempted_at)):
            return False
        # spent: the widening about to happen is what this minute of refusals
        # bought. Charging for it again at the next refusal is what drove the
        # pace to its ceiling in seventeen seconds.
        self.shed_at.clear()
        self.attempted_at.clear()
        return True

    def _widen(self):
        """Widen the spacing for a refusal, at most once per burst.

        One bad moment met by six workers is one piece of news about our rate,
        not six. Doubling per refusal took the pace from 2 seconds to the
        ceiling in a single burst.
        """
        now = self.now()
        if now - self.widened_at < self.WIDEN_COOLDOWN:
            return
        self.widened_at = now
        self.pace = min(self.PACE_CEILING, max(self.pace * 2, 1.0))

    def _narrow(self):
        """Bring the pace back down after a request got through.

        One halving of the excess over the floor per cooldown, and never
        while a widening is still fresh: a refusal has to be allowed to mean
        something before the next success undoes it.

        It is deliberately not per-success. The old rule multiplied by 0.85
        each time a request got through, which needs about fourteen of them
        to come down from the ceiling -- and when the pace is wide, successes
        are rare by construction, so the recovery crawled exactly when it was
        needed most. Measured: four minutes at a 32-second pace while every
        request was passing on its first attempt.
        """
        now = self.now()
        if now - self.widened_at < self.WIDEN_COOLDOWN:
            return
        if now - self.narrowed_at < self.WIDEN_COOLDOWN:
            return
        self.narrowed_at = now
        if self.pace > self.floor:
            narrowed = self.floor + (self.pace - self.floor) * 0.5
            # halving approaches the floor without ever reaching it; a
            # remainder this small is not a pace, it is arithmetic
            self.pace = self.floor if narrowed - self.floor < 0.05 else narrowed

    def send(self, system, user, estimated_tokens=0, attempts=6, report=None,
             temperature=0.0):
        """One request. ``report``, if given, is filled with how it went.

        The caller needs to tell a request that was answered at once from
        one that was refused five times and waited out a key penalty in
        between: they cost the same wall-clock time and are not the same
        event.

        ``temperature`` stays at zero for the work itself and is raised only
        to resample a reply the parser could not read; see ``readable``.
        """
        last = None
        parked = 0
        for attempt in range(1, attempts + 1):
            if report is not None:
                report['tries'] = attempt
            index = delay = pause = None
            queue_full = False
            while True:
                with self.lock:
                    index = self.pool.acquire(estimated_tokens)
                    if index is None:
                        pause = self.pool.wait_time()
                        break
                    delay = self._claim_slot()
                    if delay is not None:
                        # recorded only now: a key whose slot was refused was
                        # never used, and must not be charged for it
                        self.pool.record(index, estimated_tokens)
                        break
                    index = None
                if parked >= self.PARK_LIMIT:
                    queue_full = True
                    break
                parked += 1
                with self.lock:
                    self.parked += 1
                self.sleeper(self.SLOT_PARK)
                if report is not None:
                    report['waited'] = report.get('waited', 0.0) + self.SLOT_PARK
            if queue_full:
                raise RequestQueueFull(
                    'the request queue stayed full for %d seconds; this request '
                    'never got a slot' % int(self.PARK_LIMIT * self.SLOT_PARK))
            if index is None:
                if pause is None:
                    raise DailyQuotaExhausted(
                        'every key has spent its daily allowance; '
                        'the run can continue tomorrow where it stopped')
                self.rotations += 1
                self.sleeper(min(pause + 1, 65))
                continue
            if delay > 0:
                # outside the lock: another worker may claim its own slot and
                # wait for it at the same time
                self.sleeper(delay)
                if report is not None:
                    report['waited'] = report.get('waited', 0.0) + delay
            asked_at = self.now()
            with self.lock:
                self.attempted_at.append(asked_at)
                if report is not None:
                    # the pace this request actually went out at, not the one
                    # in force whenever its outcome happens to be recorded
                    report['pace'] = self.pace
            try:
                text, used_in, used_out = gemini_provider.call(
                    self.pool.keys[index], self.model, system, user,
                    temperature=temperature)
                if report is not None:
                    report['model'] = self.now() - asked_at
                with self.lock:
                    self.pool.save()
                    self._narrow()
                return text, used_in, used_out
            except Exception as error:                      # noqa: BLE001 - inspected below
                last = error
                if gemini_provider.is_overloaded(error):
                    # Google's server is busy. That is not our rate, so the pace
                    # stays where it is; another key answers at once. The key is
                    # held back only briefly, long enough not to pick it again
                    # on the very next try.
                    with self.lock:
                        self.overloaded += 1
                        self.pool.penalise(index, 5)
                        self.pool.save()
                    continue
                if gemini_provider.is_rate_limited(error):
                    with self.lock:
                        note = gemini_provider.quota_detail(error)
                        if note:
                            self.quota_notes[note] = self.quota_notes.get(note, 0) + 1
                        if gemini_provider.names_a_quota(error):
                            # a quota we really broke. Slow the whole run down,
                            # not just this key: rotating faster would only
                            # spend more keys on refusals.
                            self.throttled += 1
                            self._widen()
                            self.pool.penalise(index, 60)
                        else:
                            # no quota named, and our own counters say we are
                            # nowhere near one. This is the service shedding
                            # load, the same thing a 503 is, so it gets the
                            # same answer: another key, straight away.
                            self.shed += 1
                            self.pool.penalise(index, 5)
                            if self._shedding_hard():
                                self.throttled += 1
                                self._widen()
                        self.pool.save()
                    continue
                if gemini_provider.is_bad_key(error):
                    # the key is refused, not the request: retire it for this
                    # run. Said as itself, rather than by filling its daily
                    # count, so that rolling over to a new day does not hand
                    # the request back to a key that will only refuse it again.
                    with self.lock:
                        self.disabled.add(index)
                        self.pool.retire(index)
                        self.pool.save()
                    continue
                with self.lock:
                    self.pool.save()
                raise
        raise last or RuntimeError('no key could take the request')


def accept_compare_file(path, db_path=DEFAULT_DB, directories=None, namespace=None):
    """Write an already-validated comparison run into the database.

    A comparison run deliberately accepts nothing. Once the reader approves it,
    its lines should not be paid for a second time: each one is matched back to
    its packet, validated again, and accepted.
    """
    document = json.loads(Path(path).read_text(encoding='utf-8'))
    # a comparison row stores the translation under 'turkish' for reading
    answers = {row['uid']: dict(translation=row['turkish'],
                                uncertainties=row.get('uncertainties') or [])
               for row in document['lines']}
    groups = load_packets(namespace, directories)
    db = connect(db_path, writable=True)
    stats = Counter()
    problems = []
    try:
        db.execute('PRAGMA busy_timeout=120000')
        for packets in groups.values():
            for packet in packets:
                uid = packet['target']['uid']
                answer = answers.get(uid)
                if not answer:
                    continue
                response = response_for(packet, answer)
                verdict = validate_response(packet, response)
                if not verdict['valid']:
                    stats['invalid'] += 1
                    problems.append(dict(uid=uid, errors=verdict['errors']))
                    continue
                try:
                    saved = accept_response(db, packet, response)
                    stats['accepted'] += 1
                    stats['accepted_' + saved['status']] += 1
                except ValueError as error:
                    stats['refused'] += 1
                    problems.append(dict(uid=uid, error=str(error)[:200]))
    finally:
        db.close()
    return dict(model=document.get('model'), lines=len(answers), counts=dict(stats),
                problems=problems[:20])


def run(db_path=DEFAULT_DB, namespace=None, directories=None, send=False, key_file=None,
        model=None, budget_tokens=None, max_groups=None, max_lines=40, report=None,
        env_keys=False, group=None, compare_path=None, chunk_dirs=6, pace=None,
        parallel=1, skip_finished=True, resample=False):
    if send and not key_file:
        raise ValueError('--send needs --key-file')
    if send and not budget_tokens:
        raise ValueError('--send needs --budget-tokens: a run must not spend without a ceiling')
    key = provider = sender = None
    compare = [] if compare_path else None
    if send:
        if str(key_file).endswith('.env') or env_keys:
            keys, env_model = gemini_provider.load_keys(key_file)
            provider = 'gemini'
            model = model or env_model or DEFAULT_MODEL['gemini']
            sender = GeminiSender(keys, model, pace_floor=pace, workers=parallel)
        else:
            key, provider = read_key(key_file)
            model = model or DEFAULT_MODEL[provider]

    db = connect(db_path, writable=send)
    # Directories are taken a few at a time: the whole set does not fit in memory.
    if directories:
        chunks = [[Path(d) for d in directories]]
    else:
        every = sorted(p for p in BATCHES.glob('batch_%s_*' % (namespace or '*')) if p.is_dir())
        if skip_finished:
            # A finished directory costs a few thousand file reads to learn
            # nothing. Asking the manifests first takes seconds.
            before = len(every)
            every = densest_first(every, translated_uids(db))
            publish('bitmis_dizinler_atlandi', None, None,
                    skipped=before - len(every), remaining=len(every))
        chunks = [every[i:i + chunk_dirs] for i in range(0, len(every), chunk_dirs)] or [[]]
    stats = Counter()
    queue, per_group, events = [], [], []
    estimated_chars = 0
    try:
        db.execute('PRAGMA busy_timeout=120000')
        seen_groups = 0
        for chunk in chunks:
            if stats.get('stopped_on_budget') or stats.get('stopped_daily_quota'):
                break
            publish('paketler_yukleniyor', stats, sender,
                    chunk=stats['chunks'] + 1, chunks=len(chunks),
                    directories=[path.name for path in chunk])
            groups = load_packets(namespace, chunk)
            stats['chunks'] += 1
            names = sorted(groups)
            if group:
                names = [n for n in names if group in n]
                if not names:
                    continue
            if max_groups:
                names = names[:max(0, max_groups - seen_groups)]
            seen_groups += len(names)
            # Every request for this set of directories is built first, and then
            # they go out side by side. Measured: a 100-line request takes 9-11
            # seconds to answer while the run spends 24.7 seconds per request end
            # to end, so a serial run is mostly a run that is waiting. Nothing
            # local needs those seconds.
            jobs = []
            for name in names:
                packets = groups[name]
                # Resume exists so accepted work is not paid for twice. A comparison
                # run accepts nothing and is explicitly about redoing the same lines,
                # so it takes them all.
                done = set() if compare is not None else (
                    already_translated(db, [p['target']['uid'] for p in packets]) if packets else set())
                pending = [p for p in packets if p['target']['uid'] not in done]
                stats['records_total'] += len(packets)
                stats['records_already_done'] += len(packets) - len(pending)
                if not pending:
                    continue
                # a very large conversation is split so one reply stays manageable
                for start in range(0, len(pending), max_lines):
                    piece = pending[start:start + max_lines]
                    system, user, uids = build_request(piece)
                    estimated_chars += len(system) + len(user)
                    stats['requests'] += 1
                    stats['records_in_requests'] += len(piece)
                    per_group.append(dict(group=name, lines=len(piece),
                                          request_chars=len(system) + len(user)))
                    jobs.append(dict(group=name, packets=piece, system=system,
                                     user=user, uids=uids))
            if not send or not jobs:
                continue

            def deliver(job):
                """One request, with whatever came back attached to it.

                This is what runs in a worker thread, so it touches only the
                sender -- which guards its own pool and its own spacing -- and
                never the database, the statistics or the review queue.
                """
                started = time.time()
                report = {'tries': 1, 'waited': 0.0, 'model': 0.0}
                try:
                    if sender is not None:
                        estimated = (len(job['system']) + len(job['user'])) // 4
                        text, used_in, used_out = sender.send(
                            job['system'], job['user'],
                            estimated_tokens=estimated, report=report)
                        if resample and not readable(text, job['uids']):
                            # Off by default, and measured: on gui/emotes.stb
                            # 35 resamples rescued 2 requests, while costing a
                            # second ask for every failure. Those 35 asks would
                            # have carried ~875 lines of other work. The switch
                            # stays because the reasoning holds for a reply that
                            # fails by chance; emotes does not fail by chance.
                            report['resampled'] = True
                            again, more_in, more_out = sender.send(
                                job['system'], job['user'],
                                estimated_tokens=estimated, report=report,
                                temperature=RESAMPLE_TEMPERATURE)
                            # both asks were paid for, so both are counted
                            used_in, used_out = used_in + more_in, used_out + more_out
                            if readable(again, job['uids']):
                                text = again
                    else:
                        text, used_in, used_out = send_with_retry(
                            provider, key, model, job['system'], job['user'])
                except Exception as error:                  # noqa: BLE001 - handed back, not hidden
                    # no model time: it never answered. The waiting was ours.
                    return dict(job, text=None, used_in=0, used_out=0, error=error,
                                started=started, took=time.time() - started,
                                tries=report['tries'], model=None,
                                waited=report.get('waited') or 0.0,
                                sent_at_pace=report.get('pace'))
                return dict(job, text=text, used_in=used_in, used_out=used_out, error=None,
                            started=started, took=time.time() - started,
                            tries=report['tries'], waited=report.get('waited') or 0.0,
                            model=report.get('model') or 0.0,
                            resampled=bool(report.get('resampled')),
                            sent_at_pace=report.get('pace'))

            for outcome in send_in_waves(jobs, deliver, parallel):
                name = outcome['group']
                error = outcome['error']
                if isinstance(error, DailyQuotaExhausted):
                    # every key has spent its day: stopping is the answer, not
                    # queueing the rest of the game as failures. Only this one
                    # error stops the run -- a bare RuntimeError used to, and
                    # a full queue then read as a spent day.
                    stats['stopped_daily_quota'] = 1
                    result_note = str(error)
                    queue.append(dict(group=name, stopped=result_note))
                    note_event(events, outcome, 'kota bitti')
                    break
                if error is not None:
                    stats['request_failed'] += 1
                    if stats['request_failed'] <= 5 or stats['request_failed'] % 20 == 0:
                        print(json.dumps(dict(failure=type(error).__name__,
                                              detail=str(error)[:120],
                                              failures=stats['request_failed'],
                                              pace=round(sender.pace, 1) if sender else None)),
                              flush=True)
                    queue.append(dict(group=name,
                                      error=type(error).__name__ + ': ' + str(error)[:200]))
                    note_event(events, outcome, 'hata',
                               pace=round(sender.pace, 1) if sender else None)
                    continue
                stats['sent'] += 1
                if outcome.get('resampled'):
                    # asked twice because the first reply could not be read.
                    # Worth seeing on its own: it is the only place the run
                    # pays for the same lines twice.
                    stats['resampled'] += 1
                stats['input_tokens'] += outcome['used_in']
                stats['output_tokens'] += outcome['used_out']
                if stats['input_tokens'] >= budget_tokens:
                    stats['stopped_on_budget'] = 1
                try:
                    answers = parse_reply(outcome['text'], outcome['uids'])
                    if outcome.get('resampled'):
                        stats['resampled_rescued'] += 1
                except ValueError as error:
                    stats['reply_unusable'] += 1
                    queue.append(dict(group=name, error='reply: ' + str(error)[:200]))
                    note_event(events, outcome, 'bozuk cevap',
                               pace=round(sender.pace, 1) if sender else None)
                    continue
                publish('ceviri_gonderiliyor', stats, sender, chunks=len(chunks))
                if queue and stats['sent'] % 10 == 0:
                    save_queue(queue)
                if stats['sent'] % 5 == 0:
                    print(json.dumps(dict(
                        requests=stats['requests'], sent=stats['sent'],
                        accepted=stats.get('accepted', 0),
                        failed=stats.get('request_failed', 0),
                        unusable=stats.get('reply_unusable', 0),
                        invalid=stats.get('invalid_first_try', 0),
                        throttled=(sender.throttled if sender else 0),
                        overloaded=(sender.overloaded if sender else 0),
                        pace=round(sender.pace, 1) if sender else None,
                        tokens=stats.get('input_tokens', 0))), flush=True)
                before_accepted = stats['accepted']
                for packet, answer in zip(outcome['packets'], answers):
                    response = response_for(packet, answer)
                    verdict = validate_response(packet, response)
                    if compare is not None:
                        # A comparison run never writes: both models must see the
                        # same untranslated records, and the reader decides.
                        compare.append(dict(uid=response['uid'],
                                            english=(packet.get('target') or {}).get('source_text'),
                                            turkish=answer['translation'],
                                            uncertainties=answer['uncertainties'],
                                            valid=verdict['valid'], errors=verdict['errors'],
                                            needs_review=verdict['requires_context_review']))
                        stats['compared'] += 1
                        if not verdict['valid']:
                            stats['invalid'] += 1
                        continue
                    if not verdict['valid']:
                        stats['invalid_first_try'] += 1
                        queue.append(dict(uid=response['uid'], errors=verdict['errors'],
                                          translation=answer['translation'][:160]))
                        continue
                    try:
                        saved = accept_response(db, packet, response)
                        stats['accepted'] += 1
                        stats['accepted_' + saved['status']] += 1
                    except ValueError as error:
                        stats['accept_refused'] += 1
                        queue.append(dict(uid=response['uid'], error=str(error)[:200]))
                note_event(events, outcome, 'tamam',
                           accepted=stats['accepted'] - before_accepted,
                           pace=round(sender.pace, 1) if sender else None)
                if stats.get('stopped_on_budget') or stats.get('stopped_daily_quota'):
                    break
    finally:
        db.close()
        publish('bitti' if not (stats.get('stopped_on_budget') or
                                stats.get('stopped_daily_quota')) else 'durduruldu',
                stats, sender, chunks=len(chunks))

    result = dict(
        mode='sent' if send else 'dry_run', model=model if send else None,
        groups=seen_groups, groups_considered=len(per_group), chunks=len(chunks),
        counts=dict(stats),
        estimated_input_tokens_at_4_chars=round(estimated_chars / 4),
        largest_requests=sorted(per_group, key=lambda g: -g['request_chars'])[:5],
        review_queue_size=len(queue),
        key_pool=(sender.pool.report() if sender is not None else None),
        keys_refused=(sorted(gemini_provider.fingerprint(sender.pool.keys[i])
                             for i in sender.disabled) if sender is not None else None),
        key_rotations_waited=(sender.rotations if sender is not None else None),
        times_throttled=(sender.throttled if sender is not None else None),
        times_overloaded=(sender.overloaded if sender is not None else None),
        final_pace_seconds=(round(sender.pace, 2) if sender is not None else None),
        note=('A dry run sends nothing. Estimated tokens are request characters over four; the '
              'provider count in counts.input_tokens is the real one. A queued record stays '
              'untranslated: nothing is accepted that did not validate.'))
    out = Path(report) if report else REPORT
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if queue:
        QUEUE.write_text(json.dumps(queue, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if compare is not None:
        Path(compare_path).write_text(
            json.dumps(dict(model=model, lines=compare), ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8')
        result['compare_file'] = str(compare_path)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--namespace', help='cnv, content, ui, label, gamedata ...')
    parser.add_argument('--dir', action='append', dest='directories',
                        help='a specific batch directory; may be repeated')
    parser.add_argument('--send', action='store_true', help='actually call the API')
    parser.add_argument('--key-file', help='file holding the API key, one line')
    parser.add_argument('--model')
    parser.add_argument('--budget-tokens', type=int,
                        help='stop once this many input tokens have been spent')
    parser.add_argument('--max-groups', type=int)
    parser.add_argument('--max-lines', type=int, default=40, help='lines per request')
    parser.add_argument('--keep-finished', dest='skip_finished', action='store_false',
                        help='walk finished directories too, instead of asking the '
                             'manifests which ones still have work')
    parser.add_argument('--parallel', type=int, default=1,
                        help='how many requests may be in flight at once; the model takes '
                             'about ten seconds to answer and nothing local needs that time')
    parser.add_argument('--pace', type=float, default=None,
                        help='seconds between requests at best; the run widens this '
                             'on a refusal and narrows it back on a success')
    parser.add_argument('--chunk-dirs', type=int, default=6,
                        help='batch directories held in memory at once')
    parser.add_argument('--report', help='where to write the run report')
    parser.add_argument('--group', help='only groups whose name contains this')
    parser.add_argument('--accept-from', dest='accept_from',
                        help='accept the lines of a --compare file; sends nothing')
    parser.add_argument('--compare', dest='compare_path',
                        help='translate and validate but accept nothing; write results here')
    parser.add_argument('--env-keys', action='store_true',
                        help='--key-file is a .env holding GEMINI_API_KEYS (many keys, rotated)')
    parser.add_argument('--resample', action='store_true',
                        help='ask again at a higher temperature when a reply cannot be '
                             'read. Off by default: measured on gui/emotes.stb it rescued '
                             '2 of 35 and spent a second request on every failure')
    arguments = parser.parse_args()
    if arguments.accept_from:
        print(json.dumps(accept_compare_file(arguments.accept_from, arguments.db,
                                             arguments.directories, arguments.namespace),
                         ensure_ascii=False, indent=2))
        return
    result = run(arguments.db, arguments.namespace, arguments.directories, arguments.send,
                 arguments.key_file, arguments.model, arguments.budget_tokens,
                 arguments.max_groups, arguments.max_lines, arguments.report,
                 arguments.env_keys, arguments.group, arguments.compare_path,
                 arguments.chunk_dirs, arguments.pace, arguments.parallel,
                 arguments.skip_finished, arguments.resample)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
