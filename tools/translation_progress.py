"""Live view of the translation run: a self-refreshing page and a terminal line.

Reads the index read-only while the run writes to it, so it can be left open
without touching anything. Every pass it rewrites one HTML file; the page
reloads itself, so a browser tab shows the run as it goes.

What it shows, in the order a person asks it:

* how far along, as a share of every record that has a packet;
* how fast right now, measured over a ten-minute window rather than between
  two passes. The first version compared one pass with the next and read zero
  about half the time: translations are committed in bursts of a hundred as a
  reply lands, and a reply takes seconds, so a fifteen-second gap often holds
  no commit at all. A number that keeps flicking to zero reads as a stalled
  run. The window also carries the last few readings, so a standstill can be
  told from a staircase by eye;
* when a line was last written, which is the plain answer to "is it stuck";
* how long that leaves, and a plain warning when the rate is too slow to finish;
* the day's key allowance, since that is the ceiling the run eventually hits;
* the last lines that were actually translated, English beside Turkish, so the
  work is visible and not just a number.
"""
import argparse
import collections
import html
import json
import os
import sqlite3
import time
from pathlib import Path

from context_build import DEFAULT_DB, ROOT

PAGE = ROOT / 'out/CEVIRI_DURUMU.html'
STATE = ROOT / 'out/gemini_key_state.json'
STATUS = ROOT / 'out/translation_status.json'
PHASES = {
    'paketler_yukleniyor': ('Paketler diskten yükleniyor', 'warn',
                            'Bu sırada çeviri gönderilmez ve sayaç ilerlemez. '
                            'Birkaç dakika sürer, normaldir.'),
    'ceviri_gonderiliyor': ('Çeviri gönderiliyor', 'good',
                            'Satırlar 100’erlik gruplar hâlinde geliyor.'),
    'bitti': ('Koşu bitti', 'good', ''),
    'durduruldu': ('Koşu durdu', 'bad', 'Bütçe veya günlük hak bitmiş olabilir.'),
}
TOTAL_QUERY = """SELECT count(*) FROM occurrences o WHERE o.byte_length>0 AND (
    EXISTS(SELECT 1 FROM ref_occurrences r WHERE r.occurrence_id=o.id)
    OR EXISTS(SELECT 1 FROM ui_ref_occurrences u WHERE u.occurrence_id=o.id)
    OR EXISTS(SELECT 1 FROM gamedata_ref_occurrences g WHERE g.occurrence_id=o.id)
    OR EXISTS(SELECT 1 FROM ui_surface_tables s WHERE s.table_asset_id=o.asset_id)
    OR EXISTS(SELECT 1 FROM facts f WHERE f.occurrence_id=o.id AND f.confidence='reviewed'))"""


EVENTS = ROOT / 'out/api_hareketi.json'
#: An estimate wants the longest stretch it can get; a speed readout wants to
#: be current. They are not the same number and should not share a window.
ETA_WINDOW = 3600.0


def api_events(path=None):
    """The requests the run has finished lately, newest last."""
    try:
        rows = json.loads(Path(path or EVENTS).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def api_busy_share(events, now=None, window=600.0):
    """How much of the last window had at least one request in flight.

    Overlapping requests count once: four at a time for ten seconds is ten
    seconds of work, not forty. What this answers is "was the API busy or was
    nothing happening", which is what a stalled-looking counter raises.
    """
    now = now if now is not None else time.time()
    spans = []
    for row in events:
        start, took = row.get('at'), row.get('took') or 0.0
        if not start:
            continue
        begin, end = max(start, now - window), min(start + took, now)
        if end > begin:
            spans.append((begin, end))
    if not spans:
        return 0.0
    spans.sort()
    busy, reach = 0.0, spans[0][0]
    for begin, end in spans:
        if begin > reach:
            reach = begin
        if end > reach:
            busy += end - max(begin, reach)
            reach = end
    return min(1.0, busy / window)


def connect(db_path):
    return sqlite3.connect('file:%s?mode=ro' % str(db_path).replace(os.sep, '/'), uri=True)


def snapshot(db, total, sample=12):
    # Records, not rows. A record can carry more than one packet translation
    # when it was translated under two different contexts -- 60 of them do,
    # from a comparison run that was accepted after production had already
    # translated the same lines. Counting rows overstates the progress.
    done = db.execute("SELECT count(DISTINCT occurrence_id) FROM translations "
                      "WHERE origin LIKE 'packet:%'").fetchone()[0]
    by_status = dict(db.execute(
        "SELECT status, count(*) FROM translations WHERE origin LIKE 'packet:%' GROUP BY status"))
    recent = db.execute("""SELECT x.text, t.target_text FROM translations t
        JOIN occurrences o ON o.id=t.occurrence_id
        JOIN texts x ON x.sha256=o.text_sha256
        WHERE t.origin LIKE 'packet:%' ORDER BY t.rowid DESC LIMIT ?""", (sample,)).fetchall()
    return dict(done=done, total=total, by_status=by_status, recent=recent)


def key_state():
    try:
        state = json.loads(STATE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    spent = list(state.get('used_today', {}).values())
    if not spent:
        return None
    return dict(day=state.get('day'), spent=sum(spent), keys=len(spent),
                capacity=len(spent) * 500, exhausted=sum(1 for v in spent if v >= 500))


WINDOW = 600.0


def windowed_rate(history, window=WINDOW):
    """Lines a minute over the window, and the readings it was taken from.

    Returns None while the window holds less than a minute of history: a rate
    guessed from a few seconds is noise, and saying so is better than drawing
    a number nobody should act on.
    """
    if len(history) < 2:
        return None, []
    newest_at, newest = history[-1]
    # only the readings inside the window. Returning the whole history was a
    # real defect, not a tidiness point: the caller computes "lines in the
    # last ten minutes" from readings[0], so the page showed an hour's growth
    # under a ten-minute label -- 15.094 where the honest answer was 1.800,
    # and it read as a speed-up that had not happened.
    inside = [(at, done) for at, done in history if newest_at - at <= window]
    if len(inside) < 2:
        return None, inside
    oldest_at, oldest = inside[0]
    span = newest_at - oldest_at
    if span < 60:
        return None, inside
    return max(0.0, (newest - oldest) / span * 60), inside


def run_status(path=None, stale_after=180):
    """What the run says it is doing, or None if nothing recent says anything.

    A heartbeat older than a few minutes is treated as absent: a stopped run
    leaves its last line behind, and showing that as the current phase would
    be worse than showing nothing.
    """
    try:
        payload = json.loads(Path(path or STATUS).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    age = time.time() - float(payload.get('at') or 0)
    payload['age_seconds'] = age
    payload['stale'] = age > stale_after
    return payload


def human_time(seconds):
    if seconds is None or seconds <= 0 or seconds != seconds:
        return 'bilinmiyor'
    if seconds < 5400:
        return '%d dakika' % round(seconds / 60)
    if seconds < 172800:
        return '%.1f saat' % (seconds / 3600)
    return '%.1f gün' % (seconds / 86400)


def render(now, rate_per_minute, keys, history=(), idle_seconds=None, window_gain=None,
           status=None, events=(), eta_rate=None, eta_span=None):
    done, total = now['done'], now['total']
    share = 100.0 * done / total if total else 0.0
    left = total - done
    # The estimate uses the longest measurement available rather than the last
    # ten minutes: the run alternates between sending and reading packets off
    # the disk, and a short window that lands in a quiet stretch turns two days
    # into twenty.
    steady = eta_rate if eta_rate else rate_per_minute
    eta = (left / steady * 60) if steady else None
    # Idle is measured from the last reading that differed, not from the rate:
    # the rate can read zero for a perfectly healthy minute, while a run that
    # has genuinely stopped writing shows a growing idle time and nothing else.
    loading = bool(status and not status.get('stale')
                   and status.get('phase') == 'paketler_yukleniyor')
    if loading:
        verdict, tone = (PHASES['paketler_yukleniyor'][0] + ' — sayaç bu sırada durur.', 'warn')
    elif rate_per_minute is None:
        verdict, tone = 'Hız ölçülüyor, bir dakika kadar sürer...', 'warn'
    elif status is not None and status.get('stale'):
        verdict, tone = ('Koşudan 3 dakikadan uzun süredir haber yok. '
                         'Durmuş olabilir.'), 'bad'
    elif idle_seconds is not None and idle_seconds > 300:
        verdict, tone = ('Beş dakikadan uzun süredir yeni satır yazılmadı. '
                         'Koşu durmuş olabilir.'), 'bad'
    elif not rate_per_minute:
        verdict, tone = 'Son on dakikada yeni çeviri gelmedi.', 'bad'
    elif eta and eta > 7 * 86400:
        verdict, tone = 'Bu hız çok yavaş: bitmesi bir haftadan uzun sürer.', 'bad'
    elif eta and eta > 3 * 86400:
        verdict, tone = 'Bu hız yavaş sayılır.', 'warn'
    else:
        verdict, tone = 'Hız iyi.', 'good'

    # The staircase. Translations land in bursts, so a single glance can show
    # the same number twice in a row while the run is fine; the readings make
    # the movement visible without having to trust a computed rate.
    steps = []
    for index in range(len(history) - 1, 0, -1):
        at, value = history[index]
        gain = value - history[index - 1][1]
        steps.append('<tr><td class="en">%s</td><td class="tr">%s</td>'
                     '<td class="tr" style="text-align:right">%s</td></tr>'
                     % (time.strftime('%H:%M:%S', time.localtime(at)),
                        '{:,}'.format(value).replace(',', '.'),
                        ('+' + '{:,}'.format(gain).replace(',', '.')) if gain else '—'))
        if len(steps) >= 10:
            break
    step_rows = ''.join(steps) or '<tr><td class="muted" colspan="3">ölçüm toplanıyor</td></tr>'

    if idle_seconds is None:
        idle_text = 'ölçülüyor'
    elif idle_seconds < 60:
        idle_text = '%d saniye önce' % round(idle_seconds)
    else:
        idle_text = '%d dakika önce' % round(idle_seconds / 60)
    gain_text = ('+' + '{:,}'.format(window_gain).replace(',', '.')) if window_gain else '0'

    phase_block = ''
    if status:
        label, phase_tone, note = PHASES.get(
            status.get('phase'), (str(status.get('phase') or 'bilinmiyor'), 'warn', ''))
        if status.get('stale'):
            label, phase_tone = label + ' (eski bilgi)', 'bad'
            note = 'Koşu %d dakikadır durum yazmıyor.' % round(status['age_seconds'] / 60)
        chips = []
        # 'sent' rises as replies land; 'requests' counts a whole batch of
        # work the moment it is prepared, so on its own it looks frozen for
        # minutes at a time and reads as a stall that is not there.
        for name, key in (('gönderilen istek', 'sent'), ('kabul', 'accepted'),
                          ('reddedilen', 'invalid'), ('sunucu meşgul', 'overloaded'),
                          # 'shed' is a 429 that named no quota: their capacity,
                          # not our rate. Kept apart from 'throttled' so a
                          # glance tells which of the two is happening.
                          ('kapasite reddi', 'shed'),
                          ('kota uyarısı', 'throttled'),
                          # a worker that found the queue booked past the
                          # horizon and waited instead of adding to it. Rising
                          # while work continues is the brake doing its job.
                          ('kuyrukta bekleme', 'parked'),
                          ('istek hatası', 'failed'),
                          # asked a second time because the first reply could
                          # not be read; 'kurtarılan' is how many of those the
                          # second ask saved. The gap between them is waste.
                          ('yeniden soruldu', 'resampled'),
                          ('kurtarılan', 'rescued'),
                          ('hazırlanan istek', 'requests')):
            if key in status:
                chips.append('<div class="chip"><b>%s</b><span>%s</span></div>'
                             % (name, '{:,}'.format(status[key]).replace(',', '.')))
        if status.get('chunk') and status.get('chunks'):
            chips.append('<div class="chip"><b>paket grubu</b><span>%d / %d</span></div>'
                         % (status['chunk'], status['chunks']))
        if status.get('pace'):
            chips.append('<div class="chip"><b>istek aralığı</b><span>%s sn</span></div>'
                         % status['pace'])
        phase_block = """
    <div class="card">
      <h2>Koşu şu an ne yapıyor</h2>
      <div class="verdict %s">%s</div>
      <p class="muted">%s</p>
      %s
    </div>""" % (phase_tone, html.escape(label), html.escape(note), ''.join(chips))

    rows = []
    for english, turkish in now['recent']:
        rows.append('<tr><td class="en">%s</td><td class="tr">%s</td></tr>'
                    % (html.escape((english or '')[:150]), html.escape((turkish or '')[:150])))

    status_rows = ''.join(
        '<div class="chip"><b>%s</b><span>%s</span></div>'
        % (html.escape(name.replace('draft_', '').replace('_', ' ')), '{:,}'.format(count).replace(',', '.'))
        for name, count in sorted(now['by_status'].items(), key=lambda kv: -kv[1]))

    # The API panel. A request per row, newest first: this is what answers
    # "is it actually working right now", which a jumping total cannot.
    busy = api_busy_share(events)
    recent = list(reversed(list(events)[-14:]))
    event_rows = []
    for row in recent:
        at = row.get('at')
        clock = time.strftime('%H:%M:%S', time.localtime(at)) if at else '—'
        verdict = str(row.get('result') or '?')
        colour = {'tamam': 'ok', 'hata': 'bad', 'bozuk cevap': 'warn',
                  'kota bitti': 'bad'}.get(verdict, 'muted')
        kept = row.get('accepted')
        tries = row.get('tries') or 1
        event_rows.append(
            '<tr><td>%s</td><td style="text-align:right">%s</td>'
            '<td style="text-align:right" class="muted">%.0f sn</td>'
            '<td style="text-align:right">%s satır</td>'
            '<td style="text-align:right">%s</td>'
            '<td style="text-align:right" class="%s">%s</td>'
            '<td class="%s">%s</td></tr>'
            % (clock,
               ('cevapsız' if row.get('model') is None
                else '%.1f sn' % (row.get('model') or row.get('took') or 0.0)),
               row.get('waited') or 0.0, row.get('lines') or 0,
               ('%d yazıldı' % kept) if kept is not None else '—',
               'bad' if tries > 2 else ('warn' if tries > 1 else 'muted'),
               ('%d. denemede' % tries) if tries > 1 else 'ilk denemede',
               colour, html.escape(verdict)))
    if event_rows:
        api_block = """
    <div class="stats">
      <div class="stat"><b>%%%.0f</b><span>ilk denemede geçen istek</span></div>
      <div class="stat"><b>%%%.0f</b><span>son 10 dakikada API meşgul</span></div>
      <div class="stat"><b>%s</b><span>en son istek</span></div>
    </div>
    <table>
      <tr><td class="muted">saat</td><td class="muted" style="text-align:right">model</td>
          <td class="muted" style="text-align:right">sıra beklemesi</td>
          <td class="muted" style="text-align:right">boyut</td>
          <td class="muted" style="text-align:right">kabul</td>
          <td class="muted" style="text-align:right">deneme</td>
          <td class="muted">sonuç</td></tr>
      %s
    </table>
    <p class="muted">Her satır bir API isteği. İstekler aynı anda gider, bu yüzden
       saatler üst üste binebilir. “API meşgul” oranı düşükse sorun hızda değil:
       koşu o sırada diskten paket okuyordur. Ama “meşgul” çalışmak demek değil:
       reddedilen bir istek 60 saniyelik anahtar cezasını beklerken de meşgul sayılır.
       Asıl bakılacak sayı “ilk denemede geçen istek” oranıdır; düşükse Gemini
       bizi geri çeviriyor demektir. “Model” Gemini'nin cevap süresi (normalde
       9–15 sn); “sıra beklemesi” bizim kendi aralığımız — büyükse koşu redlerden
       sonra kendini yavaşlatmış demektir, dakikalar içinde geri iner.</p>""" % (
            100.0 * sum(1 for r in recent if (r.get('tries') or 1) == 1) / len(recent),
            100.0 * busy,
            (time.strftime('%H:%M:%S', time.localtime(recent[0].get('at')))
             if recent[0].get('at') else '—'),
            ''.join(event_rows))
    else:
        api_block = ('<p class="muted">Henüz istek kaydı yok. Koşu yeni başladıysa '
                     'ilk istekler birkaç dakika içinde görünür.</p>')

    key_block = ''
    if keys:
        used = 100.0 * keys['spent'] / keys['capacity'] if keys['capacity'] else 0
        key_block = """
    <div class="card">
      <h2>Günlük anahtar hakkı</h2>
      <div class="bar"><i style="width:%.1f%%"></i></div>
      <p><b>%s</b> / %s istek kullanıldı · %d anahtar · %d tanesi dolmuş</p>
      <p class="muted">Gün: %s. Hak her gün sıfırlanır; koşu durursa kaldığı yerden devam eder.</p>
    </div>""" % (used, '{:,}'.format(keys['spent']).replace(',', '.'),
                 '{:,}'.format(keys['capacity']).replace(',', '.'),
                 keys['keys'], keys['exhausted'], html.escape(str(keys['day'])))

    return """<!doctype html>
<html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="15">
<title>Çeviri Durumu</title>
<style>
  :root { --bg:#14161a; --card:#1c1f25; --line:#2a2f37; --text:#e8eaed; --muted:#9aa2ad;
          --good:#4ade80; --warn:#fbbf24; --bad:#f87171; --accent:#60a5fa; }
  * { box-sizing:border-box; }
  body { margin:0; padding:16px; background:var(--bg); color:var(--text);
         font:15px/1.5 "Segoe UI",system-ui,sans-serif; }
  .wrap { max-width:1000px; margin:0 auto; }
  h1 { font-size:20px; margin:0 0 4px; }
  h2 { font-size:15px; margin:0 0 10px; color:var(--muted); font-weight:600; }
  .muted { color:var(--muted); font-size:13px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px;
          padding:16px; margin-bottom:14px; }
  .big { font-size:40px; font-weight:700; line-height:1.1; }
  .bar { height:14px; background:#0e1013; border-radius:7px; overflow:hidden; margin:10px 0; }
  .bar i { display:block; height:100%%; background:linear-gradient(90deg,var(--accent),var(--good)); }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:12px; }
  .stat b { display:block; font-size:22px; }
  .stat span { color:var(--muted); font-size:13px; }
  .verdict { padding:10px 12px; border-radius:8px; font-weight:600; }
  .good { background:rgba(74,222,128,.12); color:var(--good); }
  .warn { background:rgba(251,191,36,.12); color:var(--warn); }
  .bad  { background:rgba(248,113,113,.12); color:var(--bad); }
  table { width:100%%; border-collapse:collapse; font-size:13px; }
  td { padding:7px 8px; border-top:1px solid var(--line); vertical-align:top; }
  .en { color:var(--muted); width:50%%; }
  .tr { color:var(--text); }
  .chip { display:inline-block; background:#0e1013; border:1px solid var(--line);
          border-radius:8px; padding:6px 10px; margin:0 8px 8px 0; }
  .chip b { display:block; font-size:12px; color:var(--muted); font-weight:500; }
  .chip span { font-size:17px; font-weight:700; }
  @media (max-width:640px){ .big{font-size:30px} }
</style></head><body><div class="wrap">

  <h1>Çeviri Durumu</h1>
  <p class="muted">Bu sayfa 15 saniyede bir kendini yeniler. Son güncelleme: %s</p>

  <div class="card">
    <div class="big">%%%.2f</div>
    <div class="bar"><i style="width:%.3f%%"></i></div>
    <p><b>%s</b> satır çevrildi · toplam <b>%s</b> · kalan <b>%s</b></p>
    <div class="verdict %s">%s</div>
  </div>

%s
  <div class="card">
    <h2>Hız ve süre</h2>
    <div class="grid">
      <div class="stat"><b>%s</b><span>satır / dakika</span></div>
      <div class="stat"><b>%s</b><span>tahmini kalan süre</span></div>
      <div class="stat"><b>%s</b><span>son 10 dakikada satır</span></div>
      <div class="stat"><b>%s</b><span>en son satır yazıldı</span></div>
    </div>
    <p class="muted">%s Hız son 10 dakikadan hesaplanır. Çeviriler 100'erlik gruplar
       hâlinde kaydedilir, bu yüzden sayı bir süre durup sonra atlar — bu normaldir.
       Gerçekten durup durmadığını “en son satır yazıldı” söyler.</p>
  </div>

  <div class="card">
    <h2>Sayaç gerçekten ilerliyor mu?</h2>
    <table>
      <tr><td class="muted">saat</td><td class="muted">toplam</td>
          <td class="muted" style="text-align:right">artış</td></tr>
      %s
    </table>
    <p class="muted">Her satır 15 saniyelik bir ölçüm. Bazı satırların artışı “—”
       olabilir; birkaç satır sonra atlama görünür.</p>
  </div>
%s
  <div class="card">
    <h2>Kayıt durumu</h2>
    %s
    <p class="muted">“language review” = teknik doğrulamayı geçti, dil incelemesi bekliyor.
       “context review” = model bir belirsizlik bildirdi, insan bakmalı.</p>
  </div>

  <div class="card">
    <h2>API canlı hareket</h2>
    %s
  </div>

  <div class="card">
    <h2>Son çevrilen satırlar</h2>
    <table>%s</table>
  </div>

  <p class="muted">Oyun dosyalarına dokunulmaz; bu sayfa yalnızca okur.</p>
</div></body></html>""" % (
        time.strftime('%H:%M:%S'), share, share,
        '{:,}'.format(done).replace(',', '.'),
        '{:,}'.format(total).replace(',', '.'),
        '{:,}'.format(left).replace(',', '.'),
        tone, html.escape(verdict), phase_block,
        ('%.0f' % rate_per_minute) if rate_per_minute else ('?' if rate_per_minute is None else '0'),
        human_time(eta),
        gain_text, html.escape(idle_text),
        ('Tahmin %d dakikalık ölçüme dayanır.' % round(eta_span / 60)) if eta_span else
        'Tahmin ilk ölçümlere dayanır, oturdukça düzelir.',
        step_rows,
        key_block, status_rows, api_block,
        ''.join(rows) or '<tr><td class="muted" colspan="2">henüz yok</td></tr>')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--every', type=int, default=15, help='saniye')
    parser.add_argument('--out', default=str(PAGE))
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--window', type=float, default=WINDOW,
                        help='saniye: hızın ölçüldüğü pencere')
    args = parser.parse_args()

    db = connect(args.db)
    total = db.execute(TOTAL_QUERY).fetchone()[0]
    # Enough readings to cover the window at the given interval, with room to
    # spare, so the oldest reading in the window is always still held.
    history = collections.deque(maxlen=max(8, int(ETA_WINDOW / max(1, args.every)) + 4))
    last_change = None
    try:
        while True:
            now = snapshot(db, total)
            moment = time.time()
            if not history or history[-1][1] != now['done']:
                last_change = moment
            history.append((moment, now['done']))
            rate, readings = windowed_rate(history, args.window)
            eta_rate, long_readings = windowed_rate(history, ETA_WINDOW)
            eta_span = ((long_readings[-1][0] - long_readings[0][0])
                        if len(long_readings) > 1 else None)
            gain = None
            if readings:
                gain = now['done'] - readings[0][1]
            idle = (moment - last_change) if last_change is not None else None
            Path(args.out).write_text(
                render(now, rate, key_state(), history=readings,
                       idle_seconds=idle, window_gain=gain,
                       status=run_status(), events=api_events(),
                       eta_rate=eta_rate, eta_span=eta_span), encoding='utf-8')
            print('%s  %7d / %d  (%%%.2f)  %s satır/dk  son yazım %s' % (
                time.strftime('%H:%M:%S'), now['done'], total,
                100.0 * now['done'] / total if total else 0,
                ('%5.0f' % rate) if rate is not None else '    ?',
                ('%ds önce' % round(idle)) if idle is not None else '-'), flush=True)
            if args.once:
                break
            time.sleep(args.every)
    except KeyboardInterrupt:
        pass
    finally:
        db.close()


if __name__ == '__main__':
    main()
