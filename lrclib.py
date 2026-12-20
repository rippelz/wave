"""Synced lyrics from LRCLIB (lrclib.net, free, no account). Only the song title, artist and length are sent."""
import json, re, urllib.parse, urllib.request

UA = 'wave-player (https://github.com/)'
API = 'https://lrclib.net/api/'

# bits YouTube uploads add to titles that LRCLIB won't have
JUNK = re.compile(r'\s*[\(\[【][^)\]】]*\b(official|video|audio|lyrics?|lyric video|visuali[sz]er|mv|hd|hq|4k|slowed|reverb|sped|speed|nightcore|bass ?boost|extended|tiktok|8d|clean|explicit|instrumental|prod\.?)\b[^)\]】]*[\)\]】]', re.I)
FEAT = re.compile(r'\s*[\(\[]?\s*(feat\.?|ft\.?|featuring)\s+[^)\]]*[\)\]]?', re.I)


def _get(path, **q):
    url = API + path + '?' + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read())
    except Exception:
        return None


def clean(title, artist):
    """'Artist - Title (Official Video)' -> ('Title', 'Artist')."""
    t = JUNK.sub('', title or '').strip()
    t = re.sub(r'\s*\|.*$', '', t)               # "Song | Some Soundtrack"
    a = artist or ''
    if ' - ' in t:                                # uploader videos: "Artist - Title"
        left, right = t.split(' - ', 1)
        a, t = left.strip(), right.strip()
    t = FEAT.sub('', t).strip(' -')
    a = re.split(r'\s*(?:,|&| x | feat\.?| ft\.?)\s*', a, 1)[0].strip()
    a = re.sub(r'\s*-\s*Topic$', '', a)
    return t, a


def parse(lrc):
    out = []
    for line in (lrc or '').splitlines():
        stamps = re.findall(r'\[(\d+):(\d+(?:\.\d+)?)\]', line)
        text = re.sub(r'\[[^\]]*\]', '', line).strip()
        for m, s in stamps:
            out.append({'t': int(m) * 60 + float(s), 'text': text})
    out.sort(key=lambda x: x['t'])
    return out


def find(title, artist, dur=0):
    """Return {'lines', 'synced', 'source'} or None."""
    if re.search(r'\binstrumental\b|\bkaraoke\b|\bost\b|soundtrack', title or '', re.I): return None
    t, a = clean(title, artist)
    if not t: return None
    hits = []
    if a:
        q = {'track_name': t, 'artist_name': a}
        if dur: q['duration'] = int(dur)
        d = _get('get', **q)
        if isinstance(d, dict) and (d.get('syncedLyrics') or d.get('plainLyrics')): hits.append(d)
    if not hits or not hits[0].get('syncedLyrics'):
        r = _get('search', q=f'{t} {a}'.strip())
        if isinstance(r, list):
            tl = t.lower()
            def score(x):   # same title, synced, closest length
                s = 0
                if (x.get('trackName') or '').lower() == tl: s += 4
                if a and a.lower() in (x.get('artistName') or '').lower(): s += 3
                if x.get('syncedLyrics'): s += 2
                if dur and x.get('duration'): s -= min(abs(x['duration'] - dur) / 5, 4)
                return s
            good = [x for x in r if (x.get('trackName') or '').lower() == tl or tl in (x.get('trackName') or '').lower()]
            if good: hits.append(max(good, key=score))
    for d in hits:
        if d.get('syncedLyrics'):
            # slowed/sped-up uploads don't line up with the original timing
            if dur and d.get('duration') and abs(d['duration'] - dur) > 12: continue
            lines = parse(d['syncedLyrics'])
            if lines: return {'lines': lines, 'synced': True, 'source': 'LRCLIB'}
    for d in hits:
        if d.get('plainLyrics'):
            return {'lines': [{'t': None, 'text': s} for s in d['plainLyrics'].split('\n')], 'synced': False, 'source': 'LRCLIB'}
    return None


def search_all(title, artist='', dur=0, query=''):
    """Return candidate matches from LRCLIB so the user can pick an alternate match."""
    t, a = clean(title, artist)
    q = (query or '').strip() or f'{t} {a}'.strip()
    if not q: return []
    r = _get('search', q=q)
    if not isinstance(r, list): return []
    tl, al = t.lower(), a.lower()
    dur = float(dur or 0)
    def score(x):
        s = 0
        tn = (x.get('trackName') or '').lower()
        an = (x.get('artistName') or '').lower()
        if tn == tl: s += 4
        elif tl and tl in tn: s += 2
        if al and al in an: s += 3
        if x.get('syncedLyrics'): s += 2
        if dur and x.get('duration'): s -= min(abs(x['duration'] - dur) / 5, 4)
        return s
    out, seen = [], set()
    for x in sorted(r, key=score, reverse=True):
        if not (x.get('syncedLyrics') or x.get('plainLyrics')): continue
        xid = x.get('id')
        if xid in seen: continue
        seen.add(xid)
        if x.get('syncedLyrics'):
            lines = parse(x['syncedLyrics'])
            if not lines: continue
            synced = True
            prev = next((l['text'] for l in lines if l['text']), '')
        else:
            lines = [{'t': None, 'text': s} for s in x['plainLyrics'].split('\n')]
            synced = False
            prev = next((l['text'].strip() for l in lines if l['text'].strip()), '')
        out.append({
            'id': xid, 'title': x.get('trackName') or '', 'artist': x.get('artistName') or '',
            'album': x.get('albumName') or '', 'dur': int(x.get('duration') or 0),
            'synced': synced, 'source': 'LRCLIB', 'preview': prev[:90], 'lines': lines,
        })
        if len(out) >= 15: break
    return out
