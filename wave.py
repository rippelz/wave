#!/usr/bin/env python3
"""wave: a small YouTube music client. mpv plays audio, a WebKitGTK window draws the UI."""
import json, os, urllib.error, random, re, shutil, socket, subprocess, sys, threading, time, urllib.parse, urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.realpath(__file__))
CONF = os.path.join(os.environ.get('XDG_CONFIG_HOME', os.path.expanduser('~/.config')), 'wave')
RUN = os.path.join(os.environ.get('XDG_RUNTIME_DIR', '/tmp'), 'wave')
os.makedirs(CONF, exist_ok=True); os.makedirs(RUN, exist_ok=True)
LIB = os.path.join(CONF, 'library.json')
SETTINGS = os.path.join(CONF, 'settings.json')
SESSION = os.path.join(CONF, 'session.json')
USERCSS = os.path.join(CONF, 'user.css')
YTDLP = shutil.which('yt-dlp') or 'yt-dlp'
NODE = shutil.which('node') or (os.path.expanduser('~/.local/bin/node') if os.path.exists(os.path.expanduser('~/.local/bin/node')) else None)
# signed-in requests make YouTube send a JS challenge; yt-dlp needs a JS runtime to solve it
JSRT = ['--js-runtimes', f'node:{NODE}'] if NODE else []
IMGCACHE = os.path.join(os.environ.get('XDG_CACHE_HOME', os.path.expanduser('~/.cache')), 'wave', 'img')
os.makedirs(IMGCACHE, exist_ok=True)

DEFAULTS = {
    'accent': '#1ed760', 'bg': '#000000', 'surface': '#121212', 'text': '#ffffff',
    'radius': 8, 'font': 'Inter', 'scale': 100, 'compact': False, 'gradient': True,
    'volume': 70, 'cookies': '', 'shuffle': False, 'repeat': 'off', 'sidebar': 420, 'right': 420, 'gpu': False,
    'autoplay': True, 'rmode': 'npv', 'synclikes': False,
    # Discord "Listening to" status. The default app ID is the one Riff registered (Discord shows its name/icon);
    # put your own Discord application's ID here to show "wave" instead.
    'discord': True, 'discord_id': '1520100510877749358', 'libcollapsed': False, 'sort': 'recents',
}

def load(path, default):
    try:
        with open(path) as f: return json.load(f)
    except Exception: return default

def save(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f: json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)

settings = {**DEFAULTS, **load(SETTINGS, {})}
library = load(LIB, None)
if library is None:
    library = {'liked': [], 'playlists': [], 'history': [], 'artists': [], 'albums': [], 'recent': {}}
    try:  # first run: bring over Riff's liked songs + history
        sys.path.insert(0, HERE)
        import riff_import as ri
        library['liked'] = ri.to_tracks(ri.riff_list('devsize_favorites'))
        seen = set()
        for t in ri.to_tracks(ri.riff_list('devsize_history')):
            if t['id'] not in seen: seen.add(t['id']); library['history'].append(t)
    except Exception as e:
        print('riff import skipped:', e, file=sys.stderr)
    save(LIB, library)
for k, v in (('artists', []), ('albums', []), ('recent', {}), ('order', []), ('hidden', []), ('pins', [])): library.setdefault(k, v)
for _lst in [library['liked'], library['history']] + [p['tracks'] for p in library['playlists']]:
    for _t in _lst:
        if 'wide' not in _t and 'i.ytimg.com' in (_t.get('thumb') or ''): _t['wide'] = True
lib_lock = threading.Lock()
import ytm, auth

def apply_auth(d=None):
    d = d if d is not None else auth.refresh()
    ytm.set_auth(auth.headers(d['cookies']) if d and d.get('cookies') else None)
    return d
apply_auth()

_ck_lock = threading.Lock()
def refresh_cookies():
    """Pull fresh cookies from the browser the login came from and hand them to ytmusicapi, yt-dlp and mpv."""
    with _ck_lock:
        apply_auth()
        if globals().get('player'): player._cookies()

def _cookie_loop():
    while True:
        time.sleep(20 * 60)
        try: refresh_cookies()
        except Exception as e: print('cookie refresh failed:', e, file=sys.stderr)

def thumb(vid): return f'https://i.ytimg.com/vi/{vid}/mqdefault.jpg'

TRACK_KEYS = ('artists', 'album', 'explicit', 'wide', 'added', 'q')

def clean_track(t):
    out = {'id': t['id'], 'title': t.get('title') or t['id'], 'artist': t.get('artist') or '',
           'dur': int(t.get('dur') or 0), 'thumb': t.get('thumb') or thumb(t['id'])}
    if 'wide' not in t and 'i.ytimg.com' in out['thumb']: out['wide'] = True
    for k in TRACK_KEYS:
        if t.get(k) is not None: out[k] = t[k]
    return out

# ---------------------------------------------------------------- search
def parse_len(s):
    n = 0
    for p in (s or '').split(':'):
        if p.isdigit(): n = n * 60 + int(p)
    return n

def walk(o, key):
    if isinstance(o, dict):
        if key in o: yield o[key]
        for v in o.values(): yield from walk(v, key)
    elif isinstance(o, list):
        for v in o: yield from walk(v, key)

def search(q):
    body = {'context': {'client': {'clientName': 'WEB', 'clientVersion': '2.20250101.00.00', 'hl': 'en'}},
            'query': q, 'params': 'EgIQAQ%3D%3D'}  # videos only
    req = urllib.request.Request('https://www.youtube.com/youtubei/v1/search?prettyPrint=false',
                                 data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
    data = json.load(urllib.request.urlopen(req, timeout=10))
    out = []
    for v in walk(data, 'videoRenderer'):
        if 'lengthText' not in v: continue  # live streams
        out.append({'id': v['videoId'], 'title': ''.join(r['text'] for r in v['title']['runs']),
                    'artist': (v.get('ownerText', {}).get('runs') or [{}])[0].get('text', ''),
                    'dur': parse_len(v['lengthText'].get('simpleText')), 'thumb': thumb(v['videoId'])})
    return out

LINK = re.compile(r'(youtube\.com|youtu\.be)/', re.I)

def resolve_link(url):
    """A YouTube video or playlist link -> tracks (+ playlist title)."""
    m = re.search(r'(?:v=|youtu\.be/|shorts/)([\w-]{11})', url)
    if m and 'list=PL' not in url and 'list=OL' not in url:
        url = 'https://www.youtube.com/watch?v=' + m.group(1)
    p = subprocess.run([YTDLP, '--flat-playlist', '-J', '--no-warnings', url], capture_output=True, text=True, timeout=60)
    d = json.loads(p.stdout)
    entries = d.get('entries') or [d]
    tracks = []
    for e in entries:
        vid = e.get('id')
        if not vid or len(vid) != 11: continue
        tracks.append({'id': vid, 'title': e.get('title') or vid,
                       'artist': e.get('channel') or e.get('uploader') or '',
                       'dur': int(e.get('duration') or 0), 'thumb': thumb(vid)})
    return {'title': d.get('title') if d.get('entries') else None, 'tracks': tracks}

# ---------------------------------------------------------------- player
def die_with_parent():
    try:
        import ctypes, signal
        ctypes.CDLL('libc.so.6').prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except Exception:
        pass

class Player:
    def __init__(self):
        self.sock_path = os.path.join(RUN, f'mpv-{os.getpid()}.sock')
        self.queue, self.index = [], -1
        self.source = None       # {name, kind, id} the queue was started from
        self.order = []          # play order (indices into queue) when shuffled
        self.pos, self.dur, self.paused, self.loading = 0.0, 0.0, True, False
        self.listeners = []      # callables(state_dict)
        self.urls = {}           # id -> (url, time) pre-resolved stream urls
        self.req_id = 0
        self.lock = threading.RLock()
        self.cold = None         # restored track not loaded into mpv yet: resume position
        self._start_mpv()
        self._restore()
        self._saved = 0
        self.listeners.append(self._autosave)

    # -- session (queue + position survive restarts)
    def _restore(self):
        d = load(SESSION, {})
        q = [clean_track(t) for t in d.get('queue', []) if t.get('id')]
        if not q: return
        self.queue, self.index = q, max(0, min(int(d.get('index', 0)), len(q) - 1))
        self._reorder()
        t = self.current(); self.cold = float(d.get('pos') or 0); self.source = d.get('source')
        self.pos, self.dur, self.paused = self.cold, float(t.get('dur') or 0), True

    def save_session(self):
        save(SESSION, {'queue': self.queue, 'index': self.index, 'source': self.source, 'pos': self.cold if self.cold is not None else self.pos})

    def _autosave(self, st, light):
        if not light or time.time() - self._saved > 15:
            self._saved = time.time()
            try: self.save_session()
            except Exception: pass

    # -- mpv process / ipc
    def _start_mpv(self):
        try: os.unlink(self.sock_path)
        except FileNotFoundError: pass
        args = ['mpv', '--idle=yes', '--no-video', '--no-terminal', '--no-config',
                f'--input-ipc-server={self.sock_path}', '--ytdl-format=bestaudio/best',
                f'--script-opts=ytdl_hook-ytdl_path={YTDLP}', f'--volume={settings["volume"]}',
                '--cache=yes', '--demuxer-max-bytes=8MiB', '--demuxer-max-back-bytes=2MiB', '--audio-display=no', '--gapless-audio=weak']
        self.fails = 0
        ro = self._raw_opts(self._cookies())
        if ro: args.append(f'--ytdl-raw-options={ro}')
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     preexec_fn=die_with_parent)
        for _ in range(100):
            if os.path.exists(self.sock_path): break
            time.sleep(0.05)
        self.sock = socket.socket(socket.AF_UNIX); self.sock.connect(self.sock_path)
        self.wlock = threading.Lock()
        threading.Thread(target=self._reader, daemon=True).start()
        for i, p in enumerate(('time-pos', 'duration', 'pause', 'volume')):
            self.cmd('observe_property', i + 1, p)

    @staticmethod
    def _raw_opts(ck):
        o = []
        if ck: o.append(f'cookies={ck}')
        if NODE: o.append(f'js-runtimes=node:{NODE}')
        return ','.join(o)

    def _cookies(self):
        src = os.path.expanduser(settings.get('cookies') or '') or (auth.JAR if os.path.exists(auth.JAR) else '')
        dst = os.path.join(RUN, 'cookies.txt')  # yt-dlp rewrites the jar; never touch the original
        if not src or not os.path.isfile(src):
            try: os.unlink(dst)
            except FileNotFoundError: pass
            if hasattr(self, 'sock'): self.cmd('set_property', 'ytdl-raw-options', self._raw_opts(None))
            return None
        shutil.copyfile(src, dst)
        if hasattr(self, 'sock'): self.cmd('set_property', 'ytdl-raw-options', self._raw_opts(dst))
        self.urls.clear()
        return dst

    def cmd(self, *args):
        msg = json.dumps({'command': list(args)}) + '\n'
        with self.wlock:
            try: self.sock.sendall(msg.encode())
            except OSError: pass

    def _reader(self):
        buf = b''
        while True:
            try: chunk = self.sock.recv(65536)
            except OSError: return
            if not chunk: return
            buf += chunk
            while b'\n' in buf:
                line, buf = buf.split(b'\n', 1)
                try: ev = json.loads(line)
                except ValueError: continue
                self._event(ev)

    def _event(self, ev):
        e = ev.get('event')
        if e == 'property-change':
            n, v = ev.get('name'), ev.get('data')
            if n == 'time-pos' and v is not None:
                self.pos = v; self.fails = 0; self._retried = None
                if self.loading: self.loading = False; self.emit()
                now = time.monotonic()   # mpv reports position many times a second; the UI needs ~4/s
                if now - getattr(self, '_last_tick', 0) >= .25:
                    self._last_tick = now; self.emit(light=True)
            elif n == 'duration' and v: self.dur = v; self.emit()
            elif n == 'pause': self.paused = bool(v); self.emit()
            elif n == 'volume' and v is not None: settings['volume'] = round(v)
        elif e == 'end-file':
            reason = ev.get('reason')
            if reason == 'eof':
                self.next(auto=True)
            elif reason == 'error':
                t = self.current()
                if t and self.urls.pop(t['id'], None):   # stale direct url -> let mpv's ytdl hook try
                    self._load(t, direct=False)
                elif t and getattr(self, '_retried', None) != t['id']:
                    # usually Google rotated the login cookies: re-read them from the browser and try this song once more
                    self._retried = t['id']
                    def again(t=t):
                        refresh_cookies()
                        with self.lock:
                            if self.current() is t: self._load(t, direct=False)
                    threading.Thread(target=again, daemon=True).start()
                else:
                    self.fails += 1
                    self.loading = False
                    if self.fails >= 3:   # something is broken for every song: stop instead of skipping through everything
                        self.paused = True; self.error = "Couldn't play these songs. Check your connection or sign-in."
                        self.emit(); self.error = None; self.fails = 0
                        return
                    self.emit(); self.next(auto=True)

    # -- queue
    def current(self):
        return self.queue[self.index] if 0 <= self.index < len(self.queue) else None

    def _reorder(self):
        n = len(self.queue)
        if settings['shuffle'] and n:
            rest = [i for i in range(n) if i != self.index]; random.shuffle(rest)
            self.order = ([self.index] if self.index >= 0 else []) + rest
        else:
            self.order = list(range(n))

    def play(self, tracks, index=0, source=None):
        with self.lock:
            self.source = source
            if source and source.get('key'):
                with lib_lock: library['recent'][source['key']] = int(time.time())
            self.queue = [clean_track({**t, 'q': None}) for t in tracks]
            self.index = max(0, min(index, len(self.queue) - 1)) if self.queue else -1
            self._reorder()
            if self.current(): self._load(self.current())

    def jump(self, i):
        with self.lock:
            if 0 <= i < len(self.queue): self.index = i; self._load(self.current())

    def _step(self, d):
        if not self.order: return None
        try: k = self.order.index(self.index)
        except ValueError: k = 0
        k += d
        if 0 <= k < len(self.order): return self.order[k]
        if settings['repeat'] == 'all': return self.order[k % len(self.order)]
        return None

    def next(self, auto=False):
        with self.lock:
            if auto and settings['repeat'] == 'one' and self.current():
                return self._load(self.current())
            i = self._step(1)
            if i is None:
                if settings.get('autoplay') and self.current():
                    return self._autoplay()
                if auto: self.paused = True; self.pos = 0; self.emit()
                return
            self.index = i; self._load(self.current())

    def _autoplay(self):
        seed = self.current()
        def work():
            try:
                have = {t['id'] for t in self.queue}
                more = [t for t in ytm.radio(seed['id']) if t['id'] not in have][:25]
            except Exception:
                more = []
            with self.lock:
                if not more: self.paused = True; self.emit(); return
                start = len(self.queue)
                self.queue += [clean_track({**t, 'auto': True}) for t in more]
                self.order += list(range(start, len(self.queue)))
                self.index = start; self._load(self.current())
        self.loading = True; self.emit()
        threading.Thread(target=work, daemon=True).start()

    def prev(self):
        with self.lock:
            if self.pos > 4 or self._step(-1) is None: return self.seek(0)
            self.index = self._step(-1); self._load(self.current())

    def add(self, tracks, nxt=False, auto=False):
        with self.lock:
            tracks = [clean_track({**t, 'q': None if auto else True}) for t in tracks]
            if self.index >= 0 and not auto:
                # manual queue goes after the current song and any earlier manual entries
                k = self.order.index(self.index) + 1 if self.index in self.order else 0
                if not nxt:
                    while k < len(self.order) and self.queue[self.order[k]].get('q'): k += 1
                at = self.order[k] if k < len(self.order) else len(self.queue)
                if settings['shuffle']: at = len(self.queue)
                self.queue[at:at] = tracks
                self.order = [o + len(tracks) if o >= at else o for o in self.order]
                self.order[k:k] = list(range(at, at + len(tracks)))
                if self.index >= at: self.index += len(tracks)
            else:
                start = len(self.queue); self.queue += tracks
                self.order += list(range(start, len(self.queue)))
            if self.index < 0 and self.queue: self.index = 0; self._load(self.current())
            self.emit()
            self._prefetch()

    def remove(self, i):
        with self.lock:
            if not (0 <= i < len(self.queue)) or i == self.index: return
            del self.queue[i]
            self.order = [o - 1 if o > i else o for o in self.order if o != i]
            if i < self.index: self.index -= 1
            self.emit()

    def move(self, a, b):
        with self.lock:
            n = len(self.queue)
            if not (0 <= a < n and 0 <= b < n) or a == b: return
            cur = self.current()
            t = self.queue.pop(a); self.queue.insert(b, t)
            self.index = self.queue.index(cur) if cur else -1
            self._reorder(); self.emit()

    # -- playback
    def _load(self, t, direct=True, start=0.0):
        self.cold = None
        self.pos, self.dur, self.loading, self.paused = start, float(t.get('dur') or 0), True, False
        opts = f'start={start:.1f}' if start > 1 else ''
        u = self.urls.get(t['id']) if direct else None
        if u and time.time() - u[1] < 3 * 3600:
            self.cmd('loadfile', u[0], 'replace', -1, opts)
        else:
            self.cmd('loadfile', 'https://www.youtube.com/watch?v=' + t['id'], 'replace', -1, opts)
        self.cmd('set_property', 'pause', False)
        add_history(t)
        self.emit()
        self._prefetch()

    def _prefetch(self):
        i = self._step(1)
        if i is None: return
        t = self.queue[i]
        if t['id'] in self.urls: return
        def work(vid=t['id']):
            args = [YTDLP, '-f', 'bestaudio/best', '-g', '--no-playlist', '--no-warnings'] + JSRT
            ck = os.path.join(RUN, 'cookies.txt')
            if os.path.isfile(ck): args += ['--cookies', ck]
            try:
                p = subprocess.run(args + ['https://www.youtube.com/watch?v=' + vid], capture_output=True, text=True, timeout=40)
                url = p.stdout.strip().splitlines()[0] if p.returncode == 0 and p.stdout.strip() else None
                if url: self.urls[vid] = (url, time.time())
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    def toggle(self):
        if self.index < 0 and self.queue: return self.jump(0)
        if self.cold is not None: return self.set_pause(False)
        self.cmd('cycle', 'pause')

    def set_pause(self, p):
        if not p and self.cold is not None and self.current():
            return self._load(self.current(), start=self.cold)
        self.cmd('set_property', 'pause', bool(p))
    def seek(self, s):
        self.pos = max(0.0, float(s))
        if self.cold is not None: self.cold = self.pos
        else: self.cmd('seek', self.pos, 'absolute')
        self.emit()
    def volume(self, v): settings['volume'] = int(v); self.cmd('set_property', 'volume', int(v)); save(SETTINGS, settings)

    def shuffle(self, on=None):
        settings['shuffle'] = (not settings['shuffle']) if on is None else bool(on)
        self._reorder(); save(SETTINGS, settings); self.emit()

    def repeat(self, mode=None):
        modes = ['off', 'all', 'one']
        settings['repeat'] = mode if mode in modes else modes[(modes.index(settings['repeat']) + 1) % 3]
        save(SETTINGS, settings); self.emit()

    # -- state
    def state(self, light=False):
        s = {'pos': self.pos, 'dur': self.dur, 'paused': self.paused, 'loading': self.loading}
        if getattr(self, 'error', None): s['error'] = self.error
        if light: return s
        upnext = []
        if self.order:
            try: k = self.order.index(self.index) + 1
            except ValueError: k = 0
            upnext = self.order[k:k + 80]
        s.update(queue=self.queue, index=self.index, upnext=upnext, track=self.current(), source=self.source,
                 shuffle=settings['shuffle'], repeat=settings['repeat'], volume=settings['volume'])
        return s

    def emit(self, light=False):
        st = self.state(light)
        for fn in list(self.listeners):
            try: fn(st, light)
            except Exception: pass

    def quit(self):
        try: self.save_session()
        except Exception: pass
        try: self.cmd('quit')
        except Exception: pass
        try: self.proc.wait(2)
        except Exception: self.proc.kill()
        try: os.unlink(self.sock_path)
        except OSError: pass

def add_history(t):
    with lib_lock:
        h = [x for x in library['history'] if x['id'] != t['id']]
        x = clean_track(t); x.pop('q', None); x['added'] = int(time.time())
        h.insert(0, x); library['history'] = h[:200]
        save(LIB, library)

player = None

# ---------------------------------------------------------------- library ops
def lib_op(op, a):
    with lib_lock:
        L = library
        def stamp(t):
            x = clean_track(t); x.pop('q', None); x['added'] = int(time.time()); return x
        if op in ('like', 'unlike') and settings.get('synclikes') and ytm.signed_in():
            vid = a['track']['id'] if op == 'like' else a['id']
            threading.Thread(target=lambda: ytm.rate(vid, op == 'like'), daemon=True).start()
        if op == 'like':
            t = stamp(a['track'])
            if not any(x['id'] == t['id'] for x in L['liked']): L['liked'].insert(0, t)
        elif op in ('follow', 'save_album'):
            key = 'artists' if op == 'follow' else 'albums'
            it = {k: a['item'].get(k) for k in ('id', 'title', 'img', 'sub', 'kind')}
            it['added'] = int(time.time())
            L[key] = [x for x in L[key] if x['id'] != it['id']]; L[key].insert(0, it)
        elif op in ('unfollow', 'unsave_album'):
            key = 'artists' if op == 'unfollow' else 'albums'
            L[key] = [x for x in L[key] if x['id'] != a['id']]
        elif op == 'lib_order':          # sidebar drag-and-drop (custom order)
            L['order'] = [str(k) for k in a['keys']][:2000]
        elif op in ('hide', 'unhide', 'pin', 'unpin'):
            lst = 'hidden' if op in ('hide', 'unhide') else 'pins'
            L[lst] = [k for k in L[lst] if k != a['key']]
            if op in ('hide', 'pin'): L[lst].insert(0, a['key'])
        elif op == 'hist_remove':
            L['history'] = [x for x in L['history'] if x['id'] != a['id']]
        elif op == 'touch':
            L['recent'][a['key']] = int(time.time())
        elif op == 'unlike':
            L['liked'] = [x for x in L['liked'] if x['id'] != a['id']]
        elif op == 'pl_create':
            pl = {'id': 'p%x' % int(time.time() * 1000), 'name': a.get('name') or f'My Playlist #{len(L["playlists"]) + 1}',
                  'tracks': [stamp(t) for t in a.get('tracks', [])], 'desc': a.get('desc', ''), 'created': int(time.time())}
            L['recent']['pl:' + pl['id']] = int(time.time())
            L['playlists'].append(pl); save(LIB, L); return pl
        else:
            pl = next((p for p in L['playlists'] if p['id'] == a.get('pl')), None)
            if not pl: return None
            if op == 'pl_rename':
                pl['name'] = a['name'][:100]
                if 'desc' in a: pl['desc'] = a['desc'][:300]
            elif op == 'pl_delete': L['playlists'].remove(pl)
            elif op == 'pl_add':
                have = {x['id'] for x in pl['tracks']}
                pl['tracks'] += [stamp(t) for t in a['tracks'] if t['id'] not in have]
            elif op == 'pl_remove': pl['tracks'] = [x for x in pl['tracks'] if x['id'] != a['id']]
            elif op == 'pl_move':
                t = pl['tracks'].pop(a['from']); pl['tracks'].insert(a['to'], t)
        save(LIB, L)
        return True

# ---------------------------------------------------------------- images
IMG_OK = re.compile(r'https://(i\d?\.ytimg\.com|[\w.-]*googleusercontent\.com|[\w.-]*ggpht\.com)/')
img_sem = threading.Semaphore(6)
img_locks, img_locks_lock = {}, threading.Lock()

def fetch_image(url):
    import hashlib
    if not IMG_OK.match(url): return None
    f = os.path.join(IMGCACHE, hashlib.sha1(url.encode()).hexdigest())
    if os.path.exists(f): return f
    with img_locks_lock: lk = img_locks.setdefault(f, threading.Lock())
    with lk:
        if os.path.exists(f): return f
        with img_sem:
            for delay in (0, .4, 1, 2, 4):
                time.sleep(delay)
                try:
                    data = urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=10).read()
                    break
                except urllib.error.HTTPError as e:
                    if e.code not in (429, 500, 502, 503): return None
                except Exception:
                    pass
            else:
                return None
        with open(f + '.tmp', 'wb') as fh: fh.write(data)
        os.replace(f + '.tmp', f)
    with img_locks_lock: img_locks.pop(f, None)
    return f

def prune_images(limit=300 << 20):
    try:
        files = [(e.stat().st_atime, e.stat().st_size, e.path) for e in os.scandir(IMGCACHE) if e.is_file()]
        total = sum(x[1] for x in files)
        for _, size, path in sorted(files):
            if total <= limit: break
            os.unlink(path); total -= size
    except OSError:
        pass

# ---------------------------------------------------------------- sign-in
LOGIN_WINDOW = None   # set by the GTK front end
QUIT_APP = None

def auth_state():
    d = auth.load()
    return {'signedIn': bool(d and d.get('cookies')), 'account': (d or {}).get('account'), 'source': (d or {}).get('source')}

def finish_login(ck, source):
    if not ck.get('SAPISID'): raise RuntimeError('That browser is not signed in to YouTube')
    ytm.set_auth(auth.headers(ck))
    try:
        acct = ytm.account()
    except Exception as e:
        ytm.set_auth(None)
        raise RuntimeError(f'YouTube rejected the login ({e})')
    d = auth.save(ck, source, acct)
    apply_auth(d); player._cookies()
    return auth_state()

# ---------------------------------------------------------------- http
class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *a): pass

    def send(self, code, body, ctype='application/json'):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, ensure_ascii=False).encode() if ctype == 'application/json' else body.encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype + ('; charset=utf-8' if 'text' in ctype or 'json' in ctype else ''))
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path); q = dict(urllib.parse.parse_qsl(u.query))
        p = u.path
        if p in ('/', '/index.html'):
            with open(os.path.join(HERE, 'ui.html'), 'rb') as f: return self.send(200, f.read(), 'text/html')
        if p == '/user.css':
            css = open(USERCSS).read() if os.path.exists(USERCSS) else ''
            return self.send(200, css, 'text/css')
        if p == '/api/init':
            with lib_lock: lib = json.loads(json.dumps(library))
            return self.send(200, {'settings': settings, 'library': lib, 'player': player.state(), 'usercss': USERCSS, 'auth': auth_state()})
        if p == '/api/search':
            text = q.get('q', '').strip()
            try:
                if LINK.search(text):
                    return self.send(200, {'link': True, **resolve_link(text)})
                return self.send(200, {'tracks': search(text)})
            except Exception as e:
                return self.send(200, {'tracks': [], 'error': str(e)})
        if p.startswith('/api/ytm/'):
            what = p[9:]
            try:
                fn = {'home': lambda: ytm.home(), 'search': lambda: ytm.search(q.get('q', ''), q.get('f', 'all')),
                      'artist': lambda: ytm.artist(q['id']), 'artist_songs': lambda: ytm.artist_songs(q['id']),
                      'album': lambda: ytm.album(q['id']), 'playlist': lambda: (ytm.playlist.fresh if q.get('fresh') else ytm.playlist)(q['id']),
                      'radio': lambda: ytm.radio(q['id']), 'lyrics': lambda: ytm.lyrics(q['id'], q.get('title', ''), q.get('artist', ''), q.get('dur', '0')),
                      'moods': lambda: ytm.moods(), 'mood': lambda: ytm.mood(q['params'])[:60],
                      'library': lambda: ytm.library() if ytm.signed_in() else None}[what]
                return self.send(200, {'data': fn()})
            except Exception as e:
                return self.send(200, {'error': f'{type(e).__name__}: {e}'})
        if p == '/img':
            return self.image(q.get('u', ''))
        if p.startswith('/fonts/'):
            f = os.path.join(HERE, 'fonts', os.path.basename(p))
            if os.path.isfile(f):
                with open(f, 'rb') as fh: return self.send(200, fh.read(), 'font/ttf')
        if p == '/api/events':
            return self.events()
        if p == '/api/discord':
            return self.send(200, {'status': presence.status if presence else 'off'})
        if p == '/api/auth':
            st = auth_state()
            if q.get('sources'): st['sources'] = auth.sources()
            return self.send(200, st)
        self.send(404, {'error': 'not found'})

    def image(self, url):
        # same-origin, disk-cached covers: Google's image CDN answers 429 to bursts, and the UI reads colors from these
        f = fetch_image(url)
        if not f: return self.send(404, {'error': 'image'})
        with open(f, 'rb') as fh: data = fh.read()
        ctype = 'image/webp' if data[8:12] == b'WEBP' else 'image/png' if data[:4] == b'\x89PNG' else 'image/jpeg'
        self.send_response(200); self.send_header('Content-Type', ctype); self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'max-age=604800'); self.end_headers(); self.wfile.write(data)

    def events(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream'); self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        q, cv = [], threading.Condition()
        def push(st, light):
            with cv:
                if light and q and q[-1][1]: q[-1] = (st, True)
                else: q.append((st, light))
                cv.notify()
        player.listeners.append(push)
        try:
            self.wfile.write(b'data: ' + json.dumps(player.state()).encode() + b'\n\n'); self.wfile.flush()
            while True:
                with cv:
                    if not q: cv.wait(15)
                    items, q[:] = list(q), []
                if not items: self.wfile.write(b': ping\n\n')
                for st, light in items:
                    self.wfile.write(b'data: ' + json.dumps(st, ensure_ascii=False).encode() + b'\n\n')
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            if push in player.listeners: player.listeners.remove(push)

    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        try: a = json.loads(self.rfile.read(n) or b'{}')
        except ValueError: return self.send(400, {'error': 'bad json'})
        p = self.path
        if p == '/api/player':
            act = a.get('action'); P = player
            {'play': lambda: P.play(a['tracks'], a.get('index', 0), a.get('source')), 'toggle': P.toggle,
             'pause': lambda: P.set_pause(a.get('paused', True)),
             'next': P.next, 'prev': P.prev, 'seek': lambda: P.seek(a['pos']), 'volume': lambda: P.volume(a['value']),
             'shuffle': lambda: P.shuffle(a.get('on')), 'repeat': lambda: P.repeat(a.get('mode')),
             'jump': lambda: P.jump(a['index']), 'add': lambda: P.add(a['tracks'], a.get('next', False), a.get('auto', False)),
             'remove': lambda: P.remove(a['index']), 'move': lambda: P.move(a['from'], a['to']),
             }.get(act, lambda: None)()
            return self.send(200, {'ok': True})
        if p == '/api/library':
            r = lib_op(a.get('op'), a)
            with lib_lock: lib = json.loads(json.dumps(library))
            return self.send(200, {'result': r, 'library': lib})
        if p == '/api/settings':
            old_ck = settings.get('cookies')
            for k, v in a.items():
                if k in DEFAULTS: settings[k] = v
            save(SETTINGS, settings)
            if settings.get('cookies') != old_ck: player._cookies()
            if presence:
                presence.set_client(settings.get('discord_id') or DEFAULTS['discord_id'])
                presence.enable(settings.get('discord'))
                if settings.get('discord'): player.emit()
            return self.send(200, {'settings': settings})
        if p == '/api/auth':
            act = a.get('action')
            try:
                if act == 'import':
                    ck = auth.cookies_from_source(a['source'])
                    return self.send(200, finish_login(ck, a['source']))
                if act == 'window':
                    if not LOGIN_WINDOW: return self.send(200, {'error': 'The sign-in window needs the desktop app.'})
                    LOGIN_WINDOW()
                    return self.send(200, {'ok': True})
                if act == 'logout':
                    auth.logout(); apply_auth(False); player._cookies()
                    return self.send(200, auth_state())
            except Exception as e:
                return self.send(200, {'error': f'{type(e).__name__}: {e}'})
            return self.send(400, {'error': 'action'})
        if p == '/api/ytm_rename':
            try: return self.send(200, {'result': ytm.playlist_rename(a['pl'], a['name'])})
            except Exception as e: return self.send(200, {'error': str(e)})
        if p == '/api/ytm_add':
            try: return self.send(200, {'result': ytm.playlist_add(a['pl'], a['ids'])})
            except Exception as e: return self.send(200, {'error': str(e)})
        if p == '/api/quit':
            self.send(200, {'ok': True})
            if QUIT_APP: QUIT_APP()
            else: threading.Timer(.2, lambda: (player.quit(), os._exit(0))).start()
            return
        if p == '/api/usercss':
            if not os.path.exists(USERCSS):
                open(USERCSS, 'w').write('/* wave custom CSS: loaded after the built-in theme. Reopen wave or press Ctrl+R to apply. */\n')
            subprocess.Popen(['xdg-open', USERCSS], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return self.send(200, {'ok': True})
        self.send(404, {'error': 'not found'})

# ---------------------------------------------------------------- mpris (media keys / playerctl)
MPRIS_XML = '''<node>
<interface name="org.mpris.MediaPlayer2">
 <method name="Raise"/><method name="Quit"/>
 <property name="CanQuit" type="b" access="read"/><property name="CanRaise" type="b" access="read"/>
 <property name="HasTrackList" type="b" access="read"/><property name="Identity" type="s" access="read"/>
 <property name="DesktopEntry" type="s" access="read"/>
 <property name="SupportedUriSchemes" type="as" access="read"/><property name="SupportedMimeTypes" type="as" access="read"/>
</interface>
<interface name="org.mpris.MediaPlayer2.Player">
 <method name="Next"/><method name="Previous"/><method name="Pause"/><method name="PlayPause"/>
 <method name="Stop"/><method name="Play"/>
 <method name="Seek"><arg direction="in" type="x"/></method>
 <method name="SetPosition"><arg direction="in" type="o"/><arg direction="in" type="x"/></method>
 <property name="PlaybackStatus" type="s" access="read"/><property name="Metadata" type="a{sv}" access="read"/>
 <property name="Volume" type="d" access="readwrite"/><property name="Position" type="x" access="read"/>
 <property name="Rate" type="d" access="read"/><property name="MinimumRate" type="d" access="read"/>
 <property name="MaximumRate" type="d" access="read"/>
 <property name="CanGoNext" type="b" access="read"/><property name="CanGoPrevious" type="b" access="read"/>
 <property name="CanPlay" type="b" access="read"/><property name="CanPause" type="b" access="read"/>
 <property name="CanSeek" type="b" access="read"/><property name="CanControl" type="b" access="read"/>
</interface></node>'''

def setup_mpris(win_raise, quit_fn):
    from gi.repository import Gio, GLib
    V = GLib.Variant
    node = Gio.DBusNodeInfo.new_for_xml(MPRIS_XML)
    conn_box = {}
    last = {}

    def meta():
        t = player.current()
        if not t: return V('a{sv}', {'mpris:trackid': V('o', '/org/mpris/MediaPlayer2/TrackList/NoTrack')})
        return V('a{sv}', {
            'mpris:trackid': V('o', '/wave/track/' + re.sub(r'\W', '_', t['id'])),
            'xesam:title': V('s', t['title']), 'xesam:artist': V('as', [t['artist'] or '']),
            'mpris:length': V('x', int((player.dur or t['dur']) * 1e6)),
            'mpris:artUrl': V('s', t['thumb']), 'xesam:url': V('s', 'https://youtu.be/' + t['id'])})

    def status(): return 'Stopped' if not player.current() else ('Paused' if player.paused else 'Playing')

    def prop(name):
        return {
            'CanQuit': V('b', True), 'CanRaise': V('b', True), 'HasTrackList': V('b', False),
            'Identity': V('s', 'wave'), 'DesktopEntry': V('s', 'wave'),
            'SupportedUriSchemes': V('as', []), 'SupportedMimeTypes': V('as', []),
            'PlaybackStatus': V('s', status()), 'Metadata': meta(),
            'Volume': V('d', settings['volume'] / 100), 'Position': V('x', int(player.pos * 1e6)),
            'Rate': V('d', 1.0), 'MinimumRate': V('d', 1.0), 'MaximumRate': V('d', 1.0),
            'CanGoNext': V('b', True), 'CanGoPrevious': V('b', True), 'CanPlay': V('b', True),
            'CanPause': V('b', True), 'CanSeek': V('b', True), 'CanControl': V('b', True)}.get(name)

    def on_call(conn, sender, path, iface, method, params, inv):
        P = player
        acts = {'Raise': win_raise, 'Quit': quit_fn, 'Next': P.next, 'Previous': P.prev,
                'Pause': lambda: P.set_pause(True), 'Play': lambda: P.set_pause(False), 'PlayPause': P.toggle,
                'Stop': lambda: P.set_pause(True),
                'Seek': lambda: P.seek(P.pos + params.unpack()[0] / 1e6),
                'SetPosition': lambda: P.seek(params.unpack()[1] / 1e6)}
        GLib.idle_add(lambda: (acts.get(method, lambda: None)(), False)[1])
        inv.return_value(None)

    def on_get(conn, sender, path, iface, name): return prop(name)
    def on_set(conn, sender, path, iface, name, value):
        if name == 'Volume': player.volume(max(0, min(100, round(value.unpack() * 100))))
        return True

    def on_bus(conn, name):
        for iface in node.interfaces:
            conn.register_object('/org/mpris/MediaPlayer2', iface, on_call, on_get, on_set)
        conn_box['c'] = conn

    Gio.bus_own_name(Gio.BusType.SESSION, 'org.mpris.MediaPlayer2.wave', Gio.BusNameOwnerFlags.NONE, on_bus, None, None)

    def changed(st, light):
        if light: return
        def emit():
            c = conn_box.get('c')
            if not c: return False
            cur = {'PlaybackStatus': status(), 'Metadata': (player.current() or {}).get('id'), 'dur': player.dur}
            if cur == last: return False
            last.clear(); last.update(cur)
            c.emit_signal(None, '/org/mpris/MediaPlayer2', 'org.freedesktop.DBus.Properties', 'PropertiesChanged',
                          V('(sa{sv}as)', ('org.mpris.MediaPlayer2.Player',
                                           {'PlaybackStatus': prop('PlaybackStatus'), 'Metadata': meta()}, [])))
            return False
        GLib.idle_add(emit)
    player.listeners.append(changed)

# ---------------------------------------------------------------- discord
presence = None

def setup_discord():
    global presence
    import discord_rpc
    presence = discord_rpc.Presence(settings.get('discord_id') or DEFAULTS['discord_id'])
    presence.enable(settings.get('discord', True))
    last = {'sig': None, 'anchor': 0.0}
    def changed(st, light):
        t = player.current()
        if not t or player.paused or player.loading:
            if last['sig'] is not None: last['sig'] = None; presence.set(None)
            return
        now = time.time()
        # progress bar anchor: when the song "started"; re-send only on a new song, resume or seek
        anchor = now - player.pos
        sig = (t['id'], round(player.dur))
        if sig == last['sig'] and abs(anchor - last['anchor']) < 3: return
        last['sig'], last['anchor'] = sig, anchor
        presence.set(discord_rpc.activity_for(t, player.pos, player.dur, (player.source or {}).get('name')))
    player.listeners.append(changed)

# ---------------------------------------------------------------- main
def main():
    global player
    player = Player()
    srv = ThreadingHTTPServer(('127.0.0.1', int(os.environ.get('WAVE_PORT', 0))), H)
    srv.daemon_threads = True
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    threading.Thread(target=prune_images, daemon=True).start()
    threading.Thread(target=_cookie_loop, daemon=True).start()
    try: setup_discord()
    except Exception as e: print('discord presence off:', e, file=sys.stderr)
    url = f'http://127.0.0.1:{port}/'

    if '--browser' in sys.argv or os.environ.get('WAVE_HEADLESS'):
        print(url, flush=True)
        try: threading.Event().wait()
        except KeyboardInterrupt: pass
        player.quit(); return

    import gi
    gi.require_version('Gtk', '3.0'); gi.require_version('WebKit2', '4.1')
    from gi.repository import Gtk, WebKit2, GLib, Gdk
    GLib.set_prgname('wave'); GLib.set_application_name('wave')
    win = Gtk.Window(title='wave')
    win.set_default_size(1280, 800)
    try: Gtk.Window.set_default_icon_from_file(os.path.join(HERE, 'icon.png'))
    except Exception: pass
    win.set_icon_name('wave')
    st = win.get_screen().get_rgba_visual()
    if st: win.set_visual(st)
    try:  # keep the renderer small: trim caches early under memory pressure
        mp = WebKit2.MemoryPressureSettings.new()
        mp.set_memory_limit(160); mp.set_conservative_threshold(0.33); mp.set_strict_threshold(0.5); mp.set_poll_interval(10)
        WebKit2.WebContext.set_memory_pressure_settings(mp)
    except Exception:
        pass
    ctx = WebKit2.WebContext.get_default()
    ctx.set_cache_model(WebKit2.CacheModel.DOCUMENT_BROWSER)  # keeps decoded covers in memory between pages
    view = WebKit2.WebView.new_with_context(ctx)
    s = view.get_settings()
    s.set_enable_developer_extras('--dev' in sys.argv)
    if not (settings.get('gpu') or os.environ.get('WAVE_GPU')):
        s.set_hardware_acceleration_policy(WebKit2.HardwareAccelerationPolicy.NEVER)
    s.set_enable_webgl(False); s.set_enable_webaudio(False); s.set_enable_media(False)
    s.set_enable_page_cache(False); s.set_enable_write_console_messages_to_stdout('--dev' in sys.argv)
    s.set_enable_smooth_scrolling(True)
    s.set_enable_back_forward_navigation_gestures(False)
    view.set_background_color(Gdk.RGBA(0, 0, 0, 1))
    # links (e.g. "open on YouTube") go to the real browser
    def on_policy(v, decision, kind):
        if kind == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            uri = decision.get_navigation_action().get_request().get_uri()
            subprocess.Popen(['xdg-open', uri]); decision.ignore(); return True
        return False
    view.connect('decide-policy', on_policy)
    view.connect('context-menu', lambda *a: True)  # our own menus only
    win.add(view)

    def quit_all(*_):
        player.quit(); Gtk.main_quit()
    win.connect('destroy', quit_all)

    # ---- closing the window parks it in the dock (winbar minimize) instead of quitting; music keeps playing
    state = {'quitting': False}
    winbar_sock = os.path.join(os.environ.get('XDG_RUNTIME_DIR', '/tmp'), 'winbar-dock.sock')
    def my_client():
        try:
            for c in json.loads(subprocess.run(['hyprctl', 'clients', '-j'], capture_output=True, text=True, timeout=3).stdout):
                if c.get('pid') == os.getpid(): return c
        except Exception:
            pass
        return None
    def to_dock():
        c = my_client()
        if c and os.path.exists(winbar_sock):
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
                s.sendto(('minimize-addr ' + c['address']).encode(), winbar_sock); s.close()
                return
            except Exception:
                pass
        GLib.idle_add(lambda: (win.hide(), False)[1])   # no dock running: just hide; `wave` brings it back
    def on_delete(*_):
        # closing hides wave to the system tray; music keeps playing
        if state['quitting']: return False
        win.hide()
        return True
    win.connect('delete-event', on_delete)
    def really_quit():
        state['quitting'] = True; win.destroy()
    def raise_win():
        if not win.get_visible():
            win.show_all(); win.present(); return
        def work():
            c = my_client()
            if not c: return
            addr = c['address']
            parked = str(c.get('workspace', {}).get('name', '')).endswith('minimized')
            if parked and os.path.exists(winbar_sock):
                s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); s.sendto(('restore-addr ' + addr).encode(), winbar_sock); s.close()
                return
            # Hyprland's Lua dispatch syntax (0.56+)
            if parked:
                ws = json.loads(subprocess.run(['hyprctl', 'activeworkspace', '-j'], capture_output=True, text=True).stdout or '{}').get('id')
                if ws is not None:
                    subprocess.run(['hyprctl', 'dispatch', f'hl.dsp.window.move({{workspace = {int(ws)}, window = "address:{addr}"}})'], capture_output=True)
            subprocess.run(['hyprctl', 'dispatch', f'hl.dsp.focus({{window = "address:{addr}"}})'], capture_output=True)
        threading.Thread(target=work, daemon=True).start()
        win.present()
    global QUIT_APP
    QUIT_APP = lambda: GLib.idle_add(lambda: (really_quit(), False)[1])
    import signal
    try:
        gi.require_version('GLibUnix', '2.0'); from gi.repository import GLibUnix
        add_sig = lambda n, f: GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, n, f)
    except (ValueError, ImportError):
        add_sig = lambda n, f: GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, n, f)
    for n in (signal.SIGTERM, signal.SIGINT): add_sig(n, lambda *a: (really_quit(), False)[1])
    setup_mpris(raise_win, really_quit)

    # ---- system tray icon
    try:
        import tray as tray_mod
        def on_screen(c):
            # is the window's workspace actually shown on some monitor right now?
            try:
                mons = json.loads(subprocess.run(['hyprctl', 'monitors', '-j'], capture_output=True, text=True, timeout=3).stdout)
            except Exception:
                return True
            ws = (c.get('workspace') or {}).get('name')
            return any(ws in ((m.get('activeWorkspace') or {}).get('name'), (m.get('specialWorkspace') or {}).get('name')) for m in mons)
        def toggle_win():
            if win.get_visible():
                c = my_client()
                if not c or on_screen(c):
                    win.hide(); return
            raise_win()
        def now_title():
            t = player.current()
            return f"{t['title']} — {t['artist']}" if t else 'wave'
        tr = tray_mod.Tray(toggle_win, [
            ('Show wave', raise_win), None,
            (lambda: 'Play' if player.paused else 'Pause', player.toggle),
            ('Next', player.next), ('Previous', player.prev), None,
            ('Quit wave', really_quit)], now_title)
        tsig = {'v': None}
        def tray_changed(st, light):
            if light: return
            sig = ((player.current() or {}).get('id'), player.paused)
            if sig != tsig['v']:
                tsig['v'] = sig; GLib.idle_add(lambda: (tr.update(), False)[1])
        player.listeners.append(tray_changed)
    except Exception as e:
        print('tray off:', e, file=sys.stderr)

    # ---- "Sign in with Google" window: its own cookie store; harvest the YouTube cookies once signed in
    global LOGIN_WINDOW
    login = {}
    def open_login():
        def _open():
            if login.get('win'):
                login['win'].present(); return False
            base = os.path.join(os.environ.get('XDG_DATA_HOME', os.path.expanduser('~/.local/share')), 'wave', 'login')
            os.makedirs(base, exist_ok=True)
            dm = WebKit2.WebsiteDataManager(base_data_directory=base, base_cache_directory=os.path.join(base, 'cache'))
            lctx = WebKit2.WebContext.new_with_website_data_manager(dm)
            cm = dm.get_cookie_manager()
            cm.set_persistent_storage(os.path.join(base, 'cookies.sqlite'), WebKit2.CookiePersistentStorage.SQLITE)
            lv = WebKit2.WebView.new_with_context(lctx)
            lw = Gtk.Window(title='Sign in to YouTube Music')
            lw.set_default_size(520, 720); lw.set_transient_for(win); lw.add(lv)
            login.update(win=lw, done=False)
            def got(mgr, res):
                if login.get('done'): return
                try: cks = mgr.get_cookies_finish(res)
                except Exception: return
                ck = {c.get_name(): c.get_value() for c in cks}
                if not (ck.get('SAPISID') and ck.get('LOGIN_INFO')): return
                login['done'] = True
                def work():
                    try:
                        finish_login(ck, 'wave sign-in window')
                    except Exception as e:
                        print('sign-in failed:', e, file=sys.stderr); login['done'] = False; return
                    GLib.idle_add(lambda: (lw.destroy(), False)[1])
                threading.Thread(target=work, daemon=True).start()
            def check(*_):
                if login.get('win') is not lw: return False
                cm.get_cookies('https://www.youtube.com/', None, got)
                return True
            lv.connect('load-changed', lambda v, ev: ev == WebKit2.LoadEvent.FINISHED and check())
            GLib.timeout_add(1500, check)
            lw.connect('destroy', lambda *_: login.update(win=None))
            lv.load_uri('https://accounts.google.com/ServiceLogin?service=youtube&passive=true&continue='
                        + urllib.parse.quote('https://www.youtube.com/signin?action_handle_signin=true&next=https%3A%2F%2Fmusic.youtube.com%2F'))
            lw.show_all()
            return False
        GLib.idle_add(_open)
    LOGIN_WINDOW = open_login
    view.load_uri(url)
    win.show_all()
    try: Gtk.main()
    except KeyboardInterrupt: quit_all()

if __name__ == '__main__':
    main()
