"""Gemini requests across many keys, each with its own quota.

The project has 21 Gemini keys from separate accounts, so the quota that matters
is the sum of 21 separate free-tier allowances rather than one. For
gemini-*-flash-lite that is 15 requests/minute, 250K tokens/minute and 500
requests/day **per key**: 10,500 requests a day in total, which covers the
~21,000 requests the whole game needs in about two days.

``KeyPool`` is what makes that usable. It tracks each key's own minute and day
windows, hands out the key that is free right now, and when one is rate-limited
it moves to the next instead of sleeping. The day counter survives a restart so
an interrupted run does not spend a key's allowance twice.

Secrets never leave this module: a key is identified everywhere else -- in the
state file, in reports, in errors -- by the first 12 characters of its SHA-256,
which cannot be used to reconstruct it. The key itself travels in the
``x-goog-api-key`` header, never in the URL, so it cannot end up in a log or a
proxy's access record.
"""
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path

from context_build import ROOT

ENDPOINT = 'https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent'
STATE = ROOT / 'out/gemini_key_state.json'

# Free-tier limits for the flash-lite tier, per key.
LIMITS = dict(rpm=15, tpm=250000, rpd=500)
# The flash (non-lite) tier allows only 20 requests a day, which is why bulk
# work cannot use it; kept here so a caller can ask for the right numbers.
FLASH_LIMITS = dict(rpm=5, tpm=250000, rpd=20)


def fingerprint(key):
    """A stable, non-reversible name for a key, safe to write anywhere."""
    return hashlib.sha256(key.encode('utf-8')).hexdigest()[:12]


def load_keys(env_path, variable='GEMINI_API_KEYS'):
    """Read the key list from a .env file. Returns the keys and the model name."""
    text = Path(env_path).read_text(encoding='utf-8-sig')
    keys, model = [], None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        name, _, value = line.partition('=')
        value = value.strip().strip('"').strip("'")
        if name.strip() == variable:
            keys = [part for part in re.split(r'[,\s;]+', value) if part]
        elif name.strip() == 'GEMINI_MODEL':
            model = value
    if not keys:
        raise ValueError('%s holds no keys in %s' % (variable, env_path))
    if len(set(keys)) != len(keys):
        raise ValueError('the key list repeats a key; each key must appear once')
    return keys, model


class KeyPool:
    """Hands out whichever key is within its own limits right now."""

    def __init__(self, keys, limits=None, now=time.time, state_path=STATE, today=None):
        if not keys:
            raise ValueError('a pool needs at least one key')
        self.keys = list(keys)
        self.limits = dict(limits or LIMITS)
        self.now = now
        self.state_path = Path(state_path) if state_path else None
        self.day = today or time.strftime('%Y-%m-%d', time.gmtime(self.now()))
        #: a day given by the caller is the caller's business; only a day
        #: we worked out from the clock is ours to roll forward
        self.fixed_day = today is not None
        self.minute = [deque() for _ in self.keys]
        self.tokens = [deque() for _ in self.keys]
        self.used_today = [0] * len(self.keys)
        self.blocked_until = [0.0] * len(self.keys)
        #: keys the service refuses outright (401/403). Not a spent
        #: allowance, so a new day does not bring them back.
        self.retired = set()
        self._load()

    # ---- persistence -------------------------------------------------
    def _load(self):
        if not self.state_path or not self.state_path.exists():
            return
        try:
            state = json.loads(self.state_path.read_text(encoding='utf-8'))
        except ValueError:
            return
        if state.get('day') != self.day:
            return                       # a new day: every allowance is fresh
        counts = state.get('used_today') or {}
        for index, key in enumerate(self.keys):
            self.used_today[index] = int(counts.get(fingerprint(key), 0))

    def save(self):
        if not self.state_path:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(dict(
            day=self.day,
            note='Requests spent per key today. Keys appear as a SHA-256 prefix, never in full.',
            used_today={fingerprint(k): self.used_today[i] for i, k in enumerate(self.keys)},
        ), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    # ---- accounting --------------------------------------------------
    def _prune(self, index):
        cutoff = self.now() - 60
        while self.minute[index] and self.minute[index][0] <= cutoff:
            self.minute[index].popleft()
        while self.tokens[index] and self.tokens[index][0][0] <= cutoff:
            self.tokens[index].popleft()

    def _tokens_this_minute(self, index):
        return sum(amount for _, amount in self.tokens[index])

    def retire(self, index):
        """This key is refused, not spent. It stays out for good."""
        self.retired.add(index)

    def _roll_day(self):
        """Start a new day's allowance once the day has actually turned.

        Called before every decision about which key may go, because a run
        that lasts through the night outlives the day it was started in.
        Measured: a run begun at 20:23 was still charging the previous day at
        09:16 the next morning.
        """
        if self.fixed_day:
            return
        today = time.strftime('%Y-%m-%d', time.gmtime(self.now()))
        if today == self.day:
            return
        self.day = today
        self.used_today = [0] * len(self.keys)
        self.save()

    def available(self, index, estimated_tokens=0):
        self._prune(index)
        if index in self.retired:
            return False
        if self.used_today[index] >= self.limits['rpd']:
            return False
        if self.blocked_until[index] > self.now():
            return False
        if len(self.minute[index]) >= self.limits['rpm']:
            return False
        if self._tokens_this_minute(index) + estimated_tokens > self.limits['tpm']:
            return False
        return True

    def acquire(self, estimated_tokens=0):
        """The index of a usable key, or None when every key is busy or spent."""
        self._roll_day()
        order = sorted(range(len(self.keys)), key=lambda i: self.used_today[i])
        for index in order:
            if self.available(index, estimated_tokens):
                return index
        return None

    def record(self, index, tokens=0):
        moment = self.now()
        self.minute[index].append(moment)
        self.tokens[index].append((moment, tokens))
        self.used_today[index] += 1

    def penalise(self, index, seconds=60):
        """A key that answered 429: step over it for a while."""
        self.blocked_until[index] = self.now() + seconds

    def exhausted(self):
        """True when every key is spent or refused; waiting will not help."""
        self._roll_day()
        return all(index in self.retired or count >= self.limits['rpd']
                   for index, count in enumerate(self.used_today))

    def wait_time(self):
        """Seconds until some key frees up, or None when the day is spent."""
        if self.exhausted():
            return None
        soonest = None
        for index in range(len(self.keys)):
            if index in self.retired or self.used_today[index] >= self.limits['rpd']:
                continue
            self._prune(index)
            candidates = [self.blocked_until[index] - self.now()]
            if len(self.minute[index]) >= self.limits['rpm']:
                candidates.append(self.minute[index][0] + 60 - self.now())
            if self.tokens[index]:
                candidates.append(self.tokens[index][0][0] + 60 - self.now())
            best = max(0.0, min(c for c in candidates if c is not None))
            soonest = best if soonest is None else min(soonest, best)
        return soonest

    def report(self):
        return dict(keys=len(self.keys), day=self.day,
                    requests_spent=sum(self.used_today),
                    daily_capacity=self.limits['rpd'] * len(self.keys),
                    spent_per_key={fingerprint(k): self.used_today[i]
                                   for i, k in enumerate(self.keys)})


class ReplyTruncated(ValueError):
    """The model stopped because it ran out of output budget, not because it
    had finished.

    Its own type because a truncated reply is not a bad reply: the request was
    fine and the answer is simply incomplete, so the cure is a smaller request
    or a larger budget, never a different key. Measured 9 November: 107 of 972
    replies came back cut off, ~11,400 lines were lost, and because
    ``finishReason`` was never read they arrived as ordinary 200s whose JSON
    happened not to parse. The errors pointed at character 26,000-29,000 of the
    reply -- the 8,192-token ceiling, in Turkish.
    """


#: Was 8,192, which is what cut 107 replies short. The model accepts up to
#: 65,536 (probed 9 November against gemini-3.1-flash-lite: 8k, 16k, 32k and
#: 64k all answered 200). A 100-line reply of codex text needed a little over
#: 8,192; 32,768 leaves room for three times that without inviting a reply so
#: long that a single request holds half a chunk.
MAX_OUTPUT = 32768


def call(key, model, system, user, timeout=180, max_output=MAX_OUTPUT,
         temperature=0.0):
    """One generateContent request. Returns (text, input_tokens, output_tokens).

    The key goes in a header, never in the query string.
    ``responseMimeType`` asks for JSON, which is what the reply parser expects.

    Raises ``ReplyTruncated`` when the model ran out of output budget. Without
    that check the caller gets half a JSON document and blames the parser.

    ``temperature`` is zero for the work itself: the same lines must translate
    the same way whoever asks and whenever. It is raised only to ask a second
    time for a reply the parser could not read, because at zero the model is
    deterministic and asking again returns the same broken JSON, character for
    character. Measured 9 November on ``gui/emotes.stb``: 36 of 52 requests
    came back with an opening quote missing, and halving the request changed
    nothing.
    """
    payload = {
        'systemInstruction': {'parts': [{'text': system}]},
        'contents': [{'role': 'user', 'parts': [{'text': user}]}],
        'generationConfig': {'temperature': temperature,
                             'maxOutputTokens': max_output,
                             'responseMimeType': 'application/json'},
    }
    request = urllib.request.Request(
        ENDPOINT % model, method='POST',
        headers={'content-type': 'application/json', 'x-goog-api-key': key},
        data=json.dumps(payload).encode('utf-8'))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            body = json.loads(reply.read().decode('utf-8', 'replace'))
    except urllib.error.HTTPError as error:
        # The refusal names the quota it violated. Without reading it a 429
        # is only 'too many requests', which says nothing about which limit
        # was hit, and the run has no way to act on it.
        error.quota_detail = read_detail(error)
        raise
    candidates = body.get('candidates') or []
    if not candidates:
        reason = (body.get('promptFeedback') or {}).get('blockReason') or 'no candidate returned'
        raise ValueError('Gemini returned nothing usable: %s' % reason)
    parts = ((candidates[0].get('content') or {}).get('parts')) or []
    text = ''.join(part.get('text', '') for part in parts)
    usage = body.get('usageMetadata') or {}
    if candidates[0].get('finishReason') == 'MAX_TOKENS':
        raise ReplyTruncated(
            'the reply was cut off at %d output tokens; the request is too '
            'large for the budget' % usage.get('candidatesTokenCount', max_output))
    return text, usage.get('promptTokenCount', 0), usage.get('candidatesTokenCount', 0)


def read_detail(error, limit=400):
    """What the service said about a refusal. Never contains the key.

    The body is the only place Gemini names the violated quota, and it can be
    read once: the caller attaches it to the error so later code can look.
    """
    try:
        body = error.read().decode('utf-8', 'replace')
    except Exception:                                   # noqa: BLE001 - diagnostics only
        return ''
    try:
        reported = json.loads(body).get('error') or {}
    except ValueError:
        return body.strip()[:limit]
    parts = [str(reported.get('message') or '').strip()]
    for item in reported.get('details') or []:
        for violation in item.get('violations') or []:
            parts.append('kota=%s deger=%s' % (
                violation.get('quotaMetric') or violation.get('quotaId') or '?',
                violation.get('quotaValue') or '?'))
    return ' | '.join(part for part in parts if part)[:limit]


def quota_detail(error):
    """The refusal detail recorded by ``call``, or an empty string."""
    return getattr(error, 'quota_detail', '') or ''


def status_code(error):
    """The HTTP status of a urllib error, or None."""
    return getattr(error, 'code', None)


def is_rate_limited(error):
    """The service says we asked for too much. Whose limit is another question."""
    return status_code(error) == 429


def names_a_quota(error):
    """True when the refusal said which of our quotas we broke.

    ``read_detail`` adds a ``kota=`` part for every violation the body
    reports. A free-tier 429 carries none: the body is the bare sentence
    "Resource has been exhausted (e.g. check quota)", which names nothing and
    therefore proves nothing about our rate. Measured against Google's own
    dashboard at the time: 1 of 15 requests per minute, 98 of 500 per day.
    """
    return 'kota=' in quota_detail(error)


def is_overloaded(error):
    """Their capacity, not our rate.

    503 carries "This model is currently experiencing high demand"; 500, 502
    and 504 are the same kind of transient server fault. These were counted as
    rate limits at first, which was wrong and expensive: a 503 made the run
    double its own spacing and bench a healthy key for a minute, so Google
    being busy for one request slowed every later one. Measured: one request
    per key, 21 keys over 43 seconds -- no 429 at all, and one 503. At that
    rate nothing of ours was near a limit, so a 503 says nothing about our
    pace. The answer to one is another key, straight away.
    """
    return status_code(error) in (500, 502, 503, 504)


def is_bad_key(error):
    """401/403 is the key being refused, not the request being wrong.

    Found in the pilot: some of the 21 keys answer 401. A request must not die
    because it happened to draw one of them -- the key is taken out of the pool
    and the request goes to another.
    """
    return status_code(error) in (401, 403)


def check_key(key, timeout=30):
    """Is this key accepted? Lists models, which spends no tokens.

    Returns (ok, detail). The key never appears in the detail.
    """
    request = urllib.request.Request(
        'https://generativelanguage.googleapis.com/v1beta/models',
        headers={'x-goog-api-key': key})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            body = json.loads(reply.read().decode('utf-8', 'replace'))
        names = [m.get('name', '').removeprefix('models/') for m in body.get('models', [])]
        return True, dict(models=len(names),
                          flash_lite=sorted(n for n in names if 'flash-lite' in n)[:6])
    except urllib.error.HTTPError as error:
        return False, dict(status=error.code, reason=str(error.reason)[:80])
    except Exception as error:                               # noqa: BLE001 - reported
        return False, dict(error=type(error).__name__, detail=str(error)[:80])
