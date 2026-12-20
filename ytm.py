"""YouTube Music data for wave (ytmusicapi), normalized into small dicts the UI understands.

track:  {id, title, artist, artists:[{name,id}], album:{name,id}|None, dur, thumb, explicit, wide, views?}
card:   {type: song|album|single|playlist|artist|video, id, title, sub, img, ...}
"""
import concurrent.futures, re, threading, time, urllib.parse
from ytmusicapi import YTMusic
import ytmusicapi.parsers.playlists as _ytm_pl

# ytmusicapi's parse_playlist_item only reads the views column when is_album=True,
# dropping play counts on artist Popular songs and artist song playlists.
_orig_parse_playlist_item = _ytm_pl.parse_playlist_item
def _parse_playlist_item(data, is_album=False, is_collaborative=False):
    song = _orig_parse_playlist_item(data, is_album, is_collaborative)
    if song and not song.get('views') and 'flexColumns' in data:
        for i in range(len(data['flexColumns'])):
            fc = _ytm_pl.get_flex_column_item(data, i)
            if not _ytm_pl.nav(fc, [*_ytm_pl.TEXT_RUN, 'navigationEndpoint'], True):
                run = _ytm_pl.nav(fc, _ytm_pl.TEXT_RUN, True)
                if run and 'text' in run:
                    parsed = _ytm_pl.parse_song_run(run)
                    if parsed['type'] == 'views':
                        song['views'] = parsed['data']
                        break
    return song
_ytm_pl.parse_playlist_item = _parse_playlist_item

_local = threading.local()
_cache, _cache_lock = {}, threading.Lock()

_auth = {'headers': None, 'user': None, 'gen': 0}

def set_auth(headers, user=None):
    """headers from auth.headers(), or None to sign out. Drops every cached response."""
    _auth['headers'] = headers
    _auth['user'] = str(user) if user else None
    _auth['gen'] += 1
    with _cache_lock: _cache.clear()

def signed_in(): return bool(_auth['headers'])

def yt():
    if getattr(_local, 'gen', -1) != _auth['gen']:
        _local.y = YTMusic(auth=dict(_auth['headers']), user=_auth['user']) if _auth['headers'] else YTMusic()
        _local.gen = _auth['gen']
    return _local.y

def anon():
    if not hasattr(_local, 'anon'): _local.anon = YTMusic()
    return _local.anon

def cached(ttl):
    def deco(fn):
        def wrap(*a):
            k = (fn.__name__,) + a
            with _cache_lock:
                hit = _cache.get(k)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
            v = fn(*a)
            with _cache_lock:
                _cache[k] = (time.time(), v)
                if len(_cache) > 400:
                    for old in sorted(_cache, key=lambda x: _cache[x][0])[:100]: _cache.pop(old, None)
            return v
        def fresh(*a):   # skip the cache but store the new result
            v = fn(*a)
            with _cache_lock: _cache[(fn.__name__,) + a] = (time.time(), v)
            return v
        wrap.fresh = fresh
        return wrap
    return deco

SIZE = re.compile(r'=w\d+-h\d+')

def img(thumbs, size=300):
    if not thumbs: return ''
    if isinstance(thumbs, dict): thumbs = thumbs.get('thumbnails') or []
    u = thumbs[-1]['url'] if isinstance(thumbs, list) else str(thumbs)
    if u.startswith('//'): u = 'https:' + u
    if 'googleusercontent' in u or 'ggpht' in u:
        u = SIZE.sub(f'=w{size}-h{size}', u) if SIZE.search(u) else re.sub(r'=s\d+', f'=s{size}', u)
    elif 'i.ytimg.com' in u:
        u = re.sub(r'\?.*$', '', u)
    return u

def secs(s):
    n = 0
    for p in str(s or '').split(':'):
        if p.isdigit(): n = n * 60 + int(p)
    return n

VIEWS_TAIL = re.compile(r'\s*(?:plays?|views?)\s*$', re.I)

def clean_views(v):
    if v is None: return None
    if isinstance(v, (int, float)):
        n = int(v)
        if n <= 0: return None
        if n >= 1_000_000_000: return f'{n / 1_000_000_000:.1f}'.rstrip('0').rstrip('.') + 'B'
        if n >= 1_000_000: return f'{n / 1_000_000:.1f}'.rstrip('0').rstrip('.') + 'M'
        if n >= 1_000: return f'{n / 1_000:.1f}'.rstrip('0').rstrip('.') + 'K'
        return str(n)
    s = VIEWS_TAIL.sub('', str(v).strip()).strip()
    return s if s and re.search(r'\d', s) else None

def track(x, album=None, cover=None):
    vid = x.get('videoId')
    if not vid: return None
    artists = [{'name': a.get('name', ''), 'id': a.get('id')} for a in (x.get('artists') or []) if a.get('name')]
    al = x.get('album')
    if isinstance(al, str): al = {'name': al, 'id': album and album.get('id')}
    elif isinstance(al, dict): al = {'name': al.get('name'), 'id': al.get('id')}
    else: al = album
    th = x.get('thumbnails') or x.get('thumbnail') or cover
    u = img(th, 226) if th else f'https://i.ytimg.com/vi/{vid}/mqdefault.jpg'
    out = {'id': vid, 'title': x.get('title') or vid, 'artist': ', '.join(a['name'] for a in artists),
           'artists': artists, 'album': al if al and al.get('name') else None,
           'dur': int(x.get('duration_seconds') or secs(x.get('duration') or x.get('length'))),
           'thumb': u, 'explicit': bool(x.get('isExplicit')), 'wide': 'i.ytimg.com' in u}
    vw = clean_views(x.get('views'))
    if vw: out['views'] = vw
    return out

def tracks(xs, **kw):
    return [t for t in (track(x, **kw) for x in xs or []) if t]

def card(x, kind=None):
    k = kind or x.get('resultType')
    if not k:
        if x.get('videoId'): k = 'song'
        elif x.get('playlistId') and not x.get('browseId', '').startswith('MPRE'): k = 'playlist'
        elif str(x.get('browseId', '')).startswith('MPRE'): k = 'album'
        elif str(x.get('browseId', '')).startswith('UC') or x.get('subscribers'): k = 'artist'
        else: k = 'playlist'
    arts = ', '.join(a.get('name', '') for a in (x.get('artists') or []) if a.get('name'))
    if k in ('song', 'video'):
        t = track(x)
        if not t: return None
        parts = ['Video' if k == 'video' else 'Song']
        if t['artist']: parts.append(t['artist'])
        if t.get('views'): parts.append(t['views'] + (' view' if t['views'] == '1' else ' views'))
        return {'type': k, 'id': t['id'], 'title': t['title'], 'sub': ' • '.join(parts),
                'img': img(x.get('thumbnails'), 300) or t['thumb'], 'track': t, 'wide': k == 'video'}
    if k == 'artist':
        return {'type': 'artist', 'id': x.get('browseId') or (x.get('artists') or [{}])[0].get('id'),
                'title': x.get('artist') or x.get('title') or arts, 'sub': 'Artist', 'img': img(x.get('thumbnails'), 300)}
    if k in ('album', 'single', 'ep'):
        typ = x.get('type') or ('Single' if k == 'single' else 'Album')
        return {'type': 'album', 'id': x.get('browseId'), 'title': x.get('title'),
                'sub': ' • '.join(p for p in [str(x.get('year') or ''), arts or typ] if p), 'img': img(x.get('thumbnails'), 300),
                'kind': typ}
    pid = x.get('playlistId') or x.get('browseId') or ''
    if pid.startswith('VL'): pid = pid[2:]
    author = x.get('author')
    if isinstance(author, list): author = ', '.join(a.get('name', '') for a in author)
    sub = x.get('description') or (('By ' + (author or arts)) if (author or arts) else 'Playlist')
    return {'type': 'playlist', 'id': pid, 'title': x.get('title'), 'sub': sub, 'img': img(x.get('thumbnails'), 300)}

def cards(xs, kind=None):
    return [c for c in (card(x, kind) for x in xs or []) if c and c.get('id')]

# ---------------------------------------------------------------- endpoints
@cached(1800)
def home():
    out = []
    for sec in yt().get_home(limit=8):
        cs = cards(sec.get('contents'))
        if cs: out.append({'title': sec.get('title'), 'items': cs})
    return out

def search(q, f='all'):
    # Use unauthenticated client for public catalog search: signed-in YouTube Music
    # search can drop exact-match official tracks in favor of covers/slowed uploads.
    y = anon()
    if f == 'all':
        r = y.search(q, limit=20)
        top = next((x for x in r if x.get('category') == 'Top result'), None)
        try:
            songs = tracks(y.search(q, filter='songs', limit=10))[:8]
        except Exception:
            songs = tracks([x for x in r if x.get('resultType') == 'song'])[:8]
        res = {'top': card(top) if top else None, 'songs': songs}
        for k, t in (('artists', 'artist'), ('albums', 'album'), ('playlists', 'playlist'), ('videos', 'video')):
            res[k] = cards([x for x in r if x.get('resultType') == t], t)[:10]
        if not res['top'] and res['songs']:
            t = res['songs'][0]
            sub = ' • '.join(p for p in ['Song', t['artist'], (t['views'] + (' view' if t['views'] == '1' else ' views')) if t.get('views') else ''] if p)
            res['top'] = {'type': 'song', 'id': t['id'], 'title': t['title'], 'sub': sub, 'img': t['thumb'], 'track': t}
        if len(res['songs']) < 4:  # fall back to plain video search for fan uploads etc.
            res['songs'] += tracks(y.search(q, filter='videos', limit=10))[:8 - len(res['songs'])]
        return res
    filt = {'songs': 'songs', 'videos': 'videos', 'albums': 'albums', 'artists': 'artists', 'playlists': 'community_playlists'}[f]
    r = y.search(q, filter=filt, limit=40)
    if f in ('songs', 'videos'): return {'tracks': tracks(r)}
    return {'items': cards(r, {'albums': 'album', 'artists': 'artist', 'playlists': 'playlist'}[f])}

@cached(3600)
def channel(cid):
    """Plain YouTube channels (uploaders, not YT Music artists) have a different page that get_artist can't read."""
    y = yt()
    u = y.get_user(cid)
    th, subs = [], None
    try:
        h = y._send_request('browse', {'browseId': cid})['header']['musicVisualHeaderRenderer']
        th = (h.get('foregroundThumbnail') or h.get('thumbnail') or {}).get('musicThumbnailRenderer', {}).get('thumbnail', {}).get('thumbnails') or []
        subs = h['subscriptionButton']['subscribeButtonRenderer']['subscriberCountText']['runs'][0]['text']
    except Exception:
        pass
    vids = (u.get('videos') or {}).get('results')
    return {'id': cid, 'name': u.get('name'), 'img': img(th, 544), 'banner': '',
            'listeners': None, 'subscribers': subs, 'views': None, 'desc': '',
            'songs': tracks(vids), 'songsId': None,
            'albums': [], 'singles': [], 'videos': [], 'channel': True,
            'playlists': cards((u.get('playlists') or {}).get('results'), 'playlist'),
            'related': [], 'radioId': None, 'shuffleId': None}

@cached(3600)
def artist(cid):
    try:
        a = yt().get_artist(cid)
    except KeyError:
        return channel(cid)
    songs = tracks((a.get('songs') or {}).get('results'))
    songs_id = (a.get('songs') or {}).get('browseId')
    if songs_id:
        try:
            full = artist_songs(songs_id)
            if full:
                vmap = {t['id']: t['views'] for t in songs if t.get('id') and t.get('views')}
                for t in full:
                    if not t.get('views') and t.get('id') in vmap:
                        t['views'] = vmap[t['id']]
                songs = full
        except Exception:
            pass
    def sect(k, kind): return cards((a.get(k) or {}).get('results'), kind)
    th = a.get('thumbnails') or []
    return {'id': cid, 'name': a.get('name'), 'img': img(th, 544), 'banner': img(th, 1440) if th else '',
            'listeners': a.get('monthlyListeners'), 'subscribers': a.get('subscribers'), 'views': a.get('views'),
            'desc': a.get('description') or '', 'songs': songs,
            'songsId': songs_id,
            'albums': sect('albums', 'album'), 'singles': sect('singles', 'single'),
            'videos': sect('videos', 'video'), 'related': sect('related', 'artist'),
            'radioId': a.get('radioId'), 'shuffleId': a.get('shuffleId')}

@cached(3600)
def artist_songs(browse_id):
    p = yt().get_playlist(browse_id, limit=100)
    return tracks(p.get('tracks'))

@cached(3600)
def album(bid):
    a = yt().get_album(bid)
    cover = a.get('thumbnails')
    al = {'name': a.get('title'), 'id': bid}
    ts = tracks(a.get('tracks'), album=al, cover=cover)
    big = img(cover, 226)
    for t in ts:
        t['album'] = al
        if t['wide'] or not t['thumb']: t['thumb'], t['wide'] = big, False
    return {'id': bid, 'title': a.get('title'), 'kind': a.get('type') or 'Album', 'year': a.get('year'),
            'artists': [{'name': x.get('name'), 'id': x.get('id')} for x in a.get('artists') or []],
            'img': img(cover, 544), 'tracks': ts, 'desc': a.get('description') or '',
            'more': cards(a.get('other_versions') or [], 'album')}

@cached(1800)
def playlist(pid):
    p = yt().get_playlist(pid, limit=1000)
    author = p.get('author')
    if isinstance(author, dict): author = author.get('name')
    return {'id': pid, 'title': p.get('title'), 'author': author or 'YouTube Music', 'desc': p.get('description') or '',
            'img': img(p.get('thumbnails'), 544), 'tracks': tracks(p.get('tracks')), 'count': p.get('trackCount')}

def radio(vid, limit=40):
    w = yt().get_watch_playlist(videoId=vid, limit=limit, radio=True)
    return tracks(w.get('tracks'))

@cached(86400)
def lyrics(vid, title='', artist='', dur=0):
    """YouTube Music lyrics; when those aren't time-synced, try LRCLIB for a synced version."""
    yt_l = None
    try:
        yt_l = _yt_lyrics(vid)
    except Exception:
        pass
    if yt_l and yt_l['synced']: return yt_l
    if title:
        import lrclib
        lr = lrclib.find(title, artist, float(dur or 0))
        if lr and (lr['synced'] or not yt_l): return lr
    return yt_l

def _yt_lyrics(vid):
    w = yt().get_watch_playlist(videoId=vid, limit=1)
    if not w.get('lyrics'): return None
    try:
        l = yt().get_lyrics(w['lyrics'], timestamps=True)
    except Exception:
        l = yt().get_lyrics(w['lyrics'])
    if not l or not l.get('lyrics'): return None
    if l.get('hasTimestamps'):
        lines = [{'t': x.start_time / 1000, 'text': x.text} for x in l['lyrics']]
    else:
        lines = [{'t': None, 'text': s} for s in str(l['lyrics']).split('\n')]
    return {'lines': lines, 'synced': bool(l.get('hasTimestamps')), 'source': (l.get('source') or '').replace('Source: ', '')}

@cached(86400)
def moods():
    out = []
    for group, items in yt().get_mood_categories().items():
        out.append({'title': group, 'items': [{'title': i['title'], 'params': i['params']} for i in items]})
    return out

# ---------------------------------------------------------------- signed-in
def _runs_text(obj):
    if not isinstance(obj, dict): return ''
    return ''.join(r.get('text', '') for r in (obj.get('runs') or []) if isinstance(r, dict)).strip()

def _extract_account_items(obj, out):
    if isinstance(obj, dict):
        if 'accountItem' in obj and isinstance(obj['accountItem'], dict):
            out.append(obj['accountItem'])
        else:
            for v in obj.values(): _extract_account_items(v, out)
    elif isinstance(obj, list):
        for x in obj: _extract_account_items(x, out)

def list_accounts(ck):
    """Detect all signed-in Google accounts (x-goog-authuser 0..N) and Brand Accounts (page_id) in a cookie jar."""
    import auth
    def probe(au):
        try:
            y = YTMusic(auth=auth.headers(ck, authuser=str(au)))
            r = y._send_request('account/accounts_list', {})
        except Exception:
            return []
        raw = []
        _extract_account_items(r, raw)
        items = []
        for ai in raw:
            if ai.get('isDisabled'): continue
            name = _runs_text(ai.get('accountName'))
            if not name: continue
            handle = _runs_text(ai.get('channelHandle')) or None
            byline = _runs_text(ai.get('accountByline')) or ''
            photo = img(ai.get('accountPhoto'), 176)
            toks = ai.get('serviceEndpoint', {}).get('selectActiveIdentityEndpoint', {}).get('supportedTokens') or []
            page_id = next((str(t['pageIdToken']['pageId']) for t in toks if isinstance(t, dict) and 'pageIdToken' in t and t['pageIdToken'].get('pageId')), None)
            signin = next((t['accountSigninToken'].get('signinUrl') for t in toks if isinstance(t, dict) and 'accountSigninToken' in t), None)
            slot = str(au)
            if signin:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(signin).query)
                if qs.get('authuser'): slot = str(qs['authuser'][0])
            items.append({'name': name, 'handle': handle, 'byline': byline, 'photo': photo,
                          'authuser': slot, 'page_id': page_id, 'brand': bool(page_id),
                          'hasChannel': bool(ai.get('hasChannel'))})
        return items

    found, seen = [], set()
    def add_batch(indices):
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(indices)) as ex:
            results = list(ex.map(probe, indices))
        last_non_empty = False
        for batch in results:
            last_non_empty = bool(batch)
            for acc in batch:
                key = (acc['authuser'], acc['page_id'])
                if key not in seen:
                    seen.add(key); found.append(acc)
        return last_non_empty

    if add_batch(range(5)):
        add_batch(range(5, 10))
    if not found:
        try:
            a = YTMusic(auth=auth.headers(ck, authuser='0')).get_account_info()
            if a and a.get('accountName'):
                found.append({'name': a.get('accountName'), 'handle': a.get('channelHandle'),
                              'byline': '', 'photo': a.get('accountPhotoUrl') or '',
                              'authuser': '0', 'page_id': None, 'brand': False, 'hasChannel': True})
        except Exception:
            pass
    return found

@cached(3600)
def account():
    a = yt().get_account_info()
    return {'name': a.get('accountName'), 'handle': a.get('channelHandle'), 'photo': a.get('accountPhotoUrl')}

@cached(300)
def library():
    pls = []
    for p in yt().get_library_playlists(limit=200):
        pid = p.get('playlistId') or ''
        if pid.startswith('VL'): pid = pid[2:]
        if not pid: continue
        author = p.get('author')
        if isinstance(author, list): author = ', '.join(a.get('name', '') for a in author)
        pls.append({'id': pid, 'title': p.get('title'), 'img': img(p.get('thumbnails'), 300),
                    'count': p.get('count'), 'author': author or '', 'liked': pid == 'LM'})
    try:
        arts = [{'id': a.get('browseId'), 'title': a.get('artist'), 'img': img(a.get('thumbnails'), 300)}
                for a in yt().get_library_subscriptions(limit=200) if a.get('browseId')]
    except Exception:
        arts = []
    try:
        albs = [{'id': a.get('browseId'), 'title': a.get('title'), 'img': img(a.get('thumbnails'), 300),
                 'sub': ', '.join(x.get('name', '') for x in a.get('artists') or []), 'kind': a.get('type') or 'Album'}
                for a in yt().get_library_albums(limit=200) if a.get('browseId')]
    except Exception:
        albs = []
    return {'playlists': pls, 'artists': arts, 'albums': albs}

def playlist_add(pid, ids):
    r = yt().add_playlist_items(pid, ids, duplicates=False)
    with _cache_lock:
        for k in [k for k in _cache if k[0] in ('playlist', 'library')]: _cache.pop(k, None)
    return r if isinstance(r, str) else (r or {}).get('status')

def playlist_rename(pid, name):
    r = yt().edit_playlist(pid, title=name)
    with _cache_lock:
        for k in [k for k in _cache if k[0] in ('playlist', 'library')]: _cache.pop(k, None)
    return r if isinstance(r, str) else 'ok'

def rate(vid, like):
    return yt().rate_song(vid, 'LIKE' if like else 'INDIFFERENT')

@cached(3600)
def mood(params):
    return cards(yt().get_mood_playlists(params), 'playlist')
