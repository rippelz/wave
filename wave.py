#!/usr/bin/env python3
"""wave: a small YouTube music client. mpv plays audio, a WebKitGTK window draws the UI."""
import glob, json, os, urllib.error, random, re, shutil, socket, subprocess, sys, tempfile, threading, time, urllib.parse, urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

IS_WIN = sys.platform == 'win32'
SUBPROC_FLAGS = subprocess.CREATE_NO_WINDOW if IS_WIN else 0

HERE = os.path.dirname(os.path.realpath(__file__))
if IS_WIN:
    CONF = os.path.join(os.environ.get('APPDATA') or os.path.expanduser('~'), 'wave')
    _CACHE_BASE = os.path.join(os.environ.get('LOCALAPPDATA') or CONF, 'wave', 'cache')
    RUN = os.path.join(tempfile.gettempdir(), 'wave')
else:
    CONF = os.path.join(os.environ.get('XDG_CONFIG_HOME', os.path.expanduser('~/.config')), 'wave')
    _CACHE_BASE = os.path.join(os.environ.get('XDG_CACHE_HOME', os.path.expanduser('~/.cache')), 'wave')
    RUN = os.path.join(os.environ.get('XDG_RUNTIME_DIR', '/tmp'), 'wave')
os.makedirs(CONF, exist_ok=True); os.makedirs(RUN, exist_ok=True)
LIB = os.path.join(CONF, 'library.json')
SETTINGS = os.path.join(CONF, 'settings.json')
SESSION = os.path.join(CONF, 'session.json')
DOWNLOADS = os.path.join(CONF, 'downloads.json')
LYR_PREFS = os.path.join(CONF, 'lyrics_prefs.json')
MIX_PREFS = os.path.join(CONF, 'mixer_prefs.json')
STATS = os.path.join(CONF, 'stats.json')
USERCSS = os.path.join(CONF, 'user.css')

def _find_bin(name, fallback=None):
    exe = f'{name}.exe' if IS_WIN else name
    cands = [
        os.path.join(HERE, 'bin', exe),
        os.path.join(os.path.dirname(sys.executable), exe),
    ]
    if not IS_WIN:
        cands.append(os.path.expanduser(f'~/.local/bin/{name}'))
    else:
        local = os.environ.get('LOCALAPPDATA') or ''
        if local:
            cands.append(os.path.join(local, 'Microsoft', 'WinGet', 'Links', exe))
            cands.append(os.path.join(local, 'wave', 'bin', exe))
        if name == 'mpv':
            cands += [
                r'C:\Program Files\MPV Player\mpv.exe',
                r'C:\Program Files (x86)\MPV Player\mpv.exe',
                r'C:\Program Files\mpv\mpv.exe',
                os.path.join(local, 'Programs', 'MPV Player', 'mpv.exe') if local else '',
                os.path.join(local, 'Programs', 'mpv', 'mpv.exe') if local else '',
                r'C:\mpv\mpv.exe',
            ]
        elif name in ('ffmpeg', 'ffprobe'):
            cands += [
                rf'C:\Program Files\ffmpeg\bin\{exe}',
                rf'C:\ffmpeg\bin\{exe}',
            ]
        elif name == 'deno':
            cands.append(os.path.expanduser('~/.deno/bin/deno.exe'))
            if local:
                cands.append(os.path.join(local, 'Programs', 'deno', 'deno.exe'))
        elif name == 'node':
            cands.append(r'C:\Program Files\nodejs\node.exe')
        elif name == 'git':
            cands.append(r'C:\Program Files\Git\cmd\git.exe')
    for p in cands:
        if p and os.path.isfile(p):
            return p
    w = shutil.which(name)
    if w:
        return w
    if IS_WIN:
        local = os.environ.get('LOCALAPPDATA') or ''
        if local:
            for m in glob.glob(os.path.join(local, 'Microsoft', 'WinGet', 'Packages', '*', '**', exe), recursive=True):
                if os.path.isfile(m):
                    return m
    return fallback

MPV = _find_bin('mpv', 'mpv')
YTDLP = _find_bin('yt-dlp', 'yt-dlp')
FFMPEG = _find_bin('ffmpeg', 'ffmpeg')
FFPROBE = _find_bin('ffprobe', 'ffprobe')
DENO = _find_bin('deno', None)
NODE = _find_bin('node', None)
# signed-in requests make YouTube send a JS challenge; yt-dlp needs a JS runtime to solve it
_JS_PAIR = ('deno', DENO) if DENO else (('node', NODE) if NODE else None)
JSRT = ['--js-runtimes', f'{_JS_PAIR[0]}:{_JS_PAIR[1]}'] if _JS_PAIR else []
IMGCACHE = os.path.join(_CACHE_BASE, 'img')
WHISPERCACHE = os.path.join(_CACHE_BASE, 'whisper')
os.makedirs(IMGCACHE, exist_ok=True)
os.makedirs(WHISPERCACHE, exist_ok=True)

def _mpv_path(p):
    return p.replace('\\', '/') if (IS_WIN and p) else p

def open_path(target):
    if IS_WIN:
        try:
            os.startfile(target)
            return True
        except Exception:
            return False
    env = {k: v for k, v in os.environ.items() if k not in ('APPDIR', 'APPIMAGE', 'ARGV0', 'OWD')}
    if shutil.which('xdg-open'):
        subprocess.Popen(['xdg-open', target], env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    return False

_WIN_JOB = None
def _win_job_attach(proc):
    if not IS_WIN:
        return
    global _WIN_JOB
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        if _WIN_JOB is None:
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            job = k32.CreateJobObjectW(None, None)
            if job:
                class _IO_COUNTERS(ctypes.Structure):
                    _fields_ = [(n, ctypes.c_uint64) for n in ('r', 'w', 'o', 'rt', 'wt', 'ot')]
                class _BASIC(ctypes.Structure):
                    _fields_ = [
                        ('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64),
                        ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                        ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD),
                        ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD),
                        ('SchedulingClass', wintypes.DWORD),
                    ]
                class _EXT(ctypes.Structure):
                    _fields_ = [
                        ('BasicLimitInformation', _BASIC), ('IoInfo', _IO_COUNTERS),
                        ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
                        ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t),
                    ]
                info = _EXT()
                info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
                k32.SetInformationJobObject.restype = wintypes.BOOL
                k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
                _WIN_JOB = job
        if _WIN_JOB:
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.AssignProcessToJobObject.restype = wintypes.BOOL
            k32.AssignProcessToJobObject(_WIN_JOB, int(proc._handle))
    except Exception:
        pass

def _run(args, **kw):
    if kw.get('text'):
        kw.setdefault('encoding', 'utf-8')
        kw.setdefault('errors', 'replace')
    if IS_WIN:
        kw['creationflags'] = kw.get('creationflags', 0) | SUBPROC_FLAGS
    return subprocess.run(args, **kw)

def _popen(args, die=False, **kw):
    if kw.get('text'):
        kw.setdefault('encoding', 'utf-8')
        kw.setdefault('errors', 'replace')
    if IS_WIN:
        kw['creationflags'] = kw.get('creationflags', 0) | SUBPROC_FLAGS
    elif die:
        kw['preexec_fn'] = die_with_parent
    p = subprocess.Popen(args, **kw)
    if IS_WIN and die:
        _win_job_attach(p)
    return p

DEFAULTS = {
    'moonglass': False,
    'accent': '#1ed760', 'bg': '#000000', 'surface': '#121212', 'text': '#ffffff',
    'radius': 8, 'font': 'Figtree', 'scale': 100, 'compact': False, 'gradient': True,
    'volume': 70, 'cookies': '', 'shuffle': False, 'repeat': 'off', 'sidebar': 420, 'right': 420, 'details': False, 'gpu': False,
    'autoplay': True, 'rmode': 'npv', 'synclikes': False,
    # Discord "Listening to" status. The default app ID is the one Riff registered (Discord shows its name/icon);
    # put your own Discord application's ID here to show "wave" instead.
    'discord': True, 'discord_id': '1520100510877749358', 'libcollapsed': False, 'sort': 'recents', 'libhide': [],
    'download_dir': '~/Music/wave',
    'whisper_model': 'medium.en', 'whisper_lang': '', 'whisper_compute': 'int8',
    'auto_update': True, 'custom_topbar': True,
}

def load(path, default):
    try:
        with open(path, encoding='utf-8-sig') as f: return json.load(f)
    except Exception: return default

def save(path, data):
    tmp = f'{path}.{threading.get_ident()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f: json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)

saved_settings = load(SETTINGS, {})
# Preserve Moonglass for existing configs saved before the setting became toggleable.
if 'moonglass' not in saved_settings and saved_settings.get('layout_version'):
    saved_settings['moonglass'] = True
settings = {**DEFAULTS, **saved_settings}

# Use the same small shell artwork as the desktop when Moonglass is installed.
SHELL_ICONS = {
    'music': 'places/16/folder-music', 'album': 'devices/16/media-optical',
    'songs': 'mimetypes/16/audio-x-generic', 'artist': 'apps/16/user-info',
    'browse': 'categories/16/applications-internet', 'new': 'actions/16/folder-new',
    'stats': 'apps/16/utilities-system-monitor', 'options': 'apps/16/preferences-system',
    'search': 'actions/16/edit-find', 'folder': 'places/16/folder',
}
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
for k, v in (('artists', []), ('albums', []), ('saved_playlists', []), ('recent', {}), ('order', []), ('hidden', []), ('pins', [])): library.setdefault(k, v)
for _lst in [library['liked'], library['history']] + [p['tracks'] for p in library['playlists']]:
    for _t in _lst:
        if 'wide' not in _t and 'i.ytimg.com' in (_t.get('thumb') or ''): _t['wide'] = True
lib_lock = threading.Lock()
downloads = load(DOWNLOADS, {})
if not isinstance(downloads, dict): downloads = {}
dl_lock = threading.Lock()
dl_active = {}
dl_sem = threading.Semaphore(3)
lyr_prefs = load(LYR_PREFS, {})
if not isinstance(lyr_prefs, dict): lyr_prefs = {}
lyr_lock = threading.Lock()
mix_prefs = load(MIX_PREFS, {})
if not isinstance(mix_prefs, dict): mix_prefs = {}
mix_lock = threading.Lock()
MIX_DEFAULTS = {
    'speed': 1.0, 'pitch_keep': False, 'pitch': 0,
    'bass': 0, 'treble': 0, 'reverb': 0, 'stereo': 0, 'muffle': 0,
    'audio8d': False, 'norm': False,
}
def clean_mix(m):
    d = dict(MIX_DEFAULTS)
    if not isinstance(m, dict): return d
    d['speed'] = max(0.5, min(2.0, round(float(m.get('speed', 1.0)), 2)))
    d['pitch_keep'] = bool(m.get('pitch_keep', False))
    d['pitch'] = max(-6, min(6, int(round(float(m.get('pitch', 0))))))
    d['bass'] = max(-12, min(15, int(round(float(m.get('bass', 0))))))
    d['treble'] = max(-12, min(12, int(round(float(m.get('treble', 0))))))
    d['reverb'] = max(0, min(100, int(round(float(m.get('reverb', 0))))))
    d['stereo'] = max(0, min(100, int(round(float(m.get('stereo', 0))))))
    d['muffle'] = max(0, min(100, int(round(float(m.get('muffle', 0))))))
    d['audio8d'] = bool(m.get('audio8d', False))
    d['norm'] = bool(m.get('norm', False))
    return d
def mix_is_default(m):
    m = clean_mix(m)
    return (abs(m['speed'] - 1.0) < 0.005 and m['pitch'] == 0 and m['bass'] == 0 and m['treble'] == 0
            and m['reverb'] == 0 and m['stereo'] == 0 and m['muffle'] == 0
            and not m['audio8d'] and not m['norm'])
def build_af_list(m, for_ffmpeg=False, sr=44100):
    m = clean_mix(m)
    fs = []
    spd, pk, semi = m['speed'], m['pitch_keep'], m['pitch']
    if for_ffmpeg:
        if abs(spd - 1.0) >= 0.005 and not pk and semi == 0:
            fs.append(f'asetrate={int(sr)}*{spd:.4f}')
            fs.append(f'aresample={int(sr)}')
        elif abs(spd - 1.0) >= 0.005 or semi != 0:
            p_ratio = (2.0 ** (semi / 12.0)) * (1.0 if pk else spd)
            fs.append(f'rubberband=tempo={spd:.4f}:pitch={p_ratio:.5f}')
    else:
        if semi != 0:
            p_ratio = 2.0 ** (semi / 12.0)
            fs.append(f'rubberband=pitch={p_ratio:.5f}')
    if m['bass']: fs.append(f'bass=g={m["bass"]}:f=95:w=0.6')
    if m['treble']: fs.append(f'treble=g={m["treble"]}:f=4000:w=0.6')
    if m['muffle'] > 0:
        freq = int(round(18000 * ((450 / 18000) ** (m['muffle'] / 100.0))))
        fs.append(f'lowpass=f={freq}:p=2')
    if m['stereo'] > 0:
        fs.append(f'extrastereo=m={1.0 + (m["stereo"] / 100.0) * 1.5:.2f}')
    if m['reverb'] > 0:
        rv = m['reverb'] / 100.0
        d1, d2, d3 = round(0.18 + 0.34 * rv, 2), round(0.12 + 0.24 * rv, 2), round(0.06 + 0.16 * rv, 2)
        fs.append(f'aecho={round(0.86 - 0.16 * rv, 2)}:{round(0.9 - 0.08 * rv, 2)}:42|78|125:{d1}|{d2}|{d3}')
    if m['audio8d']: fs.append('apulsator=hz=0.125:amount=0.85')
    if m['norm']: fs.append('dynaudnorm=f=150:g=15')
    if m['bass'] > 0 or m['treble'] > 0 or m['reverb'] > 0 or m['stereo'] > 0:
        fs.append('alimiter=limit=0.95')
    return fs
def _blank_stats():
    return {'total_sec': 0.0, 'total_plays': 0, 'tracks': {}, 'artists': {}, 'albums': {}, 'daily': {}, 'hours': [0] * 24, 'events': []}
stats = load(STATS, None)
if not isinstance(stats, dict): stats = _blank_stats()
for _k, _v in _blank_stats().items(): stats.setdefault(_k, _v)
if len(stats.get('hours', [])) != 24: stats['hours'] = [0] * 24
stats_lock = threading.Lock()
import ytm, auth

def apply_auth(d=None):
    d = d if d is not None else auth.refresh()
    if d and d.get('cookies'):
        au = d.get('authuser', '0')
        pid = d.get('page_id')
        ytm.set_auth(auth.headers(d['cookies'], au, pid), user=pid)
    else:
        ytm.set_auth(None)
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

TRACK_KEYS = ('artists', 'album', 'explicit', 'wide', 'added', 'q', 'views', 'auto')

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
        item = {'id': v['videoId'], 'title': ''.join(r['text'] for r in v['title']['runs']),
                'artist': (v.get('ownerText', {}).get('runs') or [{}])[0].get('text', ''),
                'dur': parse_len(v['lengthText'].get('simpleText')), 'thumb': thumb(v['videoId'])}
        vw = ytm.clean_views((v.get('shortViewCountText') or v.get('viewCountText') or {}).get('simpleText'))
        if vw: item['views'] = vw
        out.append(item)
    return out

LINK = re.compile(r'(youtube\.com|youtu\.be)/', re.I)

def resolve_link(url):
    """A YouTube video or playlist link -> tracks (+ playlist title)."""
    m = re.search(r'(?:v=|youtu\.be/|shorts/)([\w-]{11})', url)
    if m and 'list=PL' not in url and 'list=OL' not in url:
        url = 'https://www.youtube.com/watch?v=' + m.group(1)
    p = _run([YTDLP, '--flat-playlist', '-J', '--no-warnings', url], capture_output=True, text=True, timeout=60)
    d = json.loads(p.stdout)
    entries = d.get('entries') or [d]
    tracks = []
    for e in entries:
        vid = e.get('id')
        if not vid or len(vid) != 11: continue
        item = {'id': vid, 'title': e.get('title') or vid,
                'artist': e.get('channel') or e.get('uploader') or '',
                'dur': int(e.get('duration') or 0), 'thumb': thumb(vid)}
        vw = ytm.clean_views(e.get('view_count'))
        if vw: item['views'] = vw
        tracks.append(item)
    return {'title': d.get('title') if d.get('entries') else None, 'tracks': tracks}

# ---------------------------------------------------------------- player
def die_with_parent():
    if IS_WIN:
        return
    try:
        import ctypes, signal
        ctypes.CDLL('libc.so.6').prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except Exception:
        pass

class _WinOverlappedPipe:
    """Duplex Windows named pipe client using overlapped I/O so reader and writer threads never deadlock."""
    def __init__(self, path):
        import ctypes
        from ctypes import wintypes
        self._ctypes = ctypes
        self._wintypes = wintypes
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        self._k32 = k32
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateEventW.restype = wintypes.HANDLE
        k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        k32.ReadFile.restype = wintypes.BOOL
        k32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        k32.WriteFile.restype = wintypes.BOOL
        k32.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL]
        k32.GetOverlappedResult.restype = wintypes.BOOL
        k32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        k32.CancelIoEx.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        self._INVALID = wintypes.HANDLE(-1).value
        h = k32.CreateFileW(path, 0xC0000000, 0, None, 3, 0x40000000, None)  # READ|WRITE, OPEN_EXISTING, FILE_FLAG_OVERLAPPED
        if h == self._INVALID:
            raise OSError(ctypes.get_last_error(), f'Cannot open pipe {path}')
        self.h = h
        self.r_ev = k32.CreateEventW(None, True, False, None)
        self.w_ev = k32.CreateEventW(None, True, False, None)

        class _OV(ctypes.Structure):
            _fields_ = [
                ('Internal', ctypes.c_size_t), ('InternalHigh', ctypes.c_size_t),
                ('Offset', wintypes.DWORD), ('OffsetHigh', wintypes.DWORD), ('hEvent', wintypes.HANDLE),
            ]
        self._OV = _OV

    def sendall(self, data):
        if not self.h:
            raise OSError('pipe closed')
        ctypes, wintypes = self._ctypes, self._wintypes
        mv = memoryview(data)
        off = 0
        while off < len(mv):
            buf = (ctypes.c_char * (len(mv) - off)).from_buffer_copy(mv[off:])
            ov = self._OV(hEvent=self.w_ev)
            n = wintypes.DWORD(0)
            ok = self._k32.WriteFile(self.h, buf, len(buf), ctypes.byref(n), ctypes.byref(ov))
            if not ok:
                err = ctypes.get_last_error()
                if err != 997:  # ERROR_IO_PENDING
                    raise OSError(err, 'pipe write failed')
                if not self._k32.GetOverlappedResult(self.h, ctypes.byref(ov), ctypes.byref(n), True):
                    raise OSError(ctypes.get_last_error(), 'pipe write wait failed')
            off += n.value

    def recv(self, size):
        if not self.h:
            return b''
        ctypes, wintypes = self._ctypes, self._wintypes
        buf = ctypes.create_string_buffer(size)
        ov = self._OV(hEvent=self.r_ev)
        n = wintypes.DWORD(0)
        ok = self._k32.ReadFile(self.h, buf, size, ctypes.byref(n), ctypes.byref(ov))
        if not ok:
            err = ctypes.get_last_error()
            if err != 997:
                raise OSError(err, 'pipe read failed')
            if not self._k32.GetOverlappedResult(self.h, ctypes.byref(ov), ctypes.byref(n), True):
                raise OSError(ctypes.get_last_error(), 'pipe read wait failed')
        return buf.raw[:n.value]

    def close(self):
        h = self.h
        self.h = None
        if h and h != self._INVALID:
            try: self._k32.CancelIoEx(h, None)
            except Exception: pass
            try: self._k32.CloseHandle(h)
            except Exception: pass
        for ev in (self.r_ev, self.w_ev):
            if ev:
                try: self._k32.CloseHandle(ev)
                except Exception: pass
        self.r_ev = self.w_ev = None

class Player:
    def __init__(self):
        self.sock_path = rf'\\.\pipe\wave-mpv-{os.getpid()}' if IS_WIN else os.path.join(RUN, f'mpv-{os.getpid()}.sock')
        self.queue, self.index = [], -1
        self.source = None       # {name, kind, id} the queue was started from
        self.order = []          # play order (indices into queue) when shuffled
        self.pos, self.dur, self.paused, self.loading = 0.0, 0.0, True, False
        self.local = False       # playing current track from local backup file
        self.base_mix = clean_mix(None)
        self.mix = clean_mix(None)
        self._last_af = ''
        self._st_vid, self._st_track, self._st_pos = None, None, None
        self._st_sec, self._st_pend, self._st_counted = 0.0, 0.0, False
        self._st_flush = time.monotonic()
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
        if not IS_WIN:
            try: os.unlink(self.sock_path)
            except FileNotFoundError: pass
        args = [MPV, '--idle=yes', '--no-video', '--no-terminal', '--no-config',
                f'--input-ipc-server={self.sock_path}', '--ytdl-format=bestaudio/best',
                f'--script-opts=ytdl_hook-ytdl_path={_mpv_path(YTDLP)}', f'--volume={settings["volume"]}',
                '--cache=yes', '--demuxer-max-bytes=8MiB', '--demuxer-max-back-bytes=2MiB', '--audio-display=no', '--gapless-audio=weak']
        self.fails = 0
        ro = self._raw_opts(self._cookies())
        if ro: args.append(f'--ytdl-raw-options={ro}')
        self.proc = _popen(args, die=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if IS_WIN:
            last_err = None
            for _ in range(120):
                if self.proc.poll() is not None:
                    raise RuntimeError(f'mpv exited early (code {self.proc.returncode}). Is mpv installed?')
                try:
                    self.sock = _WinOverlappedPipe(self.sock_path)
                    break
                except OSError as e:
                    last_err = e
                    time.sleep(0.05)
            else:
                raise RuntimeError(f'Could not connect to mpv IPC pipe ({last_err})')
        else:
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
        if ck: o.append(f'cookies={_mpv_path(ck)}')
        if _JS_PAIR: o.append(f'js-runtimes={_JS_PAIR[0]}:{_mpv_path(_JS_PAIR[1])}')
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
                t = self.current()
                if t: self._stat_tick(t, float(v))
                now = time.monotonic()   # mpv reports position many times a second; the UI needs ~4/s
                if now - getattr(self, '_last_tick', 0) >= .25:
                    self._last_tick = now; self.emit(light=True)
            elif n == 'duration' and v: self.dur = v; self.emit()
            elif n == 'pause':
                # mpv starts unpaused even when the restored track isn't loaded.
                self.paused = self.cold is not None or not self.current() or bool(v)
                if self.paused: self._stat_commit(False)
                self.emit()
            elif n == 'volume' and v is not None: settings['volume'] = round(v)
        elif e == 'end-file':
            reason = ev.get('reason')
            if reason == 'eof':
                self._stat_commit(True, eof=True)
                self.next(auto=True)
            elif reason == 'error':
                t = self.current()
                if t and self.local:                      # broken local copy -> fall back to stream
                    self.local = False
                    self._load(t, direct=False)
                elif t and self.urls.pop(t['id'], None):   # stale direct url -> let mpv's ytdl hook try
                    self._load(t, direct=False)
                elif t and getattr(self, '_retried', None) != t['id']:
                    # usually Google rotated the login cookies: re-read them from the browser and try this song once more
                    self._retried = t['id']
                    def again(t=t):
                        refresh_cookies()
                        with self.lock:
                            if self.current() is t: self._load(t, direct=False)
                    threading.Thread(target=again, daemon=True).start()
                elif t and self.fails == 1 and settings.get('auto_update', True) and not _upd_state.get('healed'):
                    # stream failed twice: try auto-updating yt-dlp once and retry
                    self.fails += 1
                    _upd_state['healed'] = True
                    def heal_and_retry(t=t):
                        updated = run_update_check(heal_ytdlp=True)
                        with self.lock:
                            if self.current() is t:
                                if updated: self._load(t, direct=False)
                                else: self.next(auto=True)
                    threading.Thread(target=heal_and_retry, daemon=True).start()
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
                have_m = {k for k in (dl_meta_key(t.get('title'), _track_artist(t)) for t in self.queue) if k}
                more = []
                for t in ytm.radio(seed['id']):
                    mk = dl_meta_key(t.get('title'), _track_artist(t))
                    if t['id'] in have or (mk and mk in have_m): continue
                    have.add(t['id'])
                    if mk: have_m.add(mk)
                    more.append(t)
                    if len(more) >= 25: break
            except Exception:
                more = []
            with self.lock:
                if not self.current() or self.current().get('id') != seed['id']: return
                if not more: self.paused = True; self.emit(); return
                if not (self.source and self.source.get('kind') == 'radio'):
                    nm = (self.source.get('name') + ' Radio') if (self.source and self.source.get('name')) else 'Autoplay'
                    self.source = {'key': 'autoplay:' + seed['id'], 'name': nm, 'kind': 'radio'}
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
            if auto:
                have = {t['id'] for t in self.queue}
                have_m = {k for k in (dl_meta_key(t.get('title'), _track_artist(t)) for t in self.queue) if k}
                uniq = []
                for t in tracks:
                    mk = dl_meta_key(t.get('title'), _track_artist(t))
                    if not t.get('id') or t['id'] in have or (mk and mk in have_m): continue
                    have.add(t['id'])
                    if mk: have_m.add(mk)
                    uniq.append(t)
                tracks = uniq
                if not tracks: return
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
    def _stat_tick(self, t, pos):
        vid = t.get('id')
        if not vid: return
        if vid != self._st_vid:
            self._stat_commit(True)
            self._st_vid, self._st_track, self._st_pos = vid, t, pos
            self._st_sec, self._st_pend, self._st_counted = 0.0, 0.0, False
            self._st_flush = time.monotonic()
            return
        self._st_track = t
        if not self.paused and self._st_pos is not None:
            delta = pos - self._st_pos
            if 0 < delta < 5.0:
                self._st_sec += delta
                self._st_pend += delta
                dur = self.dur or float(t.get('dur') or 0)
                thresh = min(30.0, dur * 0.5) if dur > 0 else 20.0
                if not self._st_counted and self._st_sec >= max(5.0, thresh):
                    self._st_counted = True
                    record_stat(t, self._st_pend, play=True)
                    self._st_pend = 0.0
                    self._st_flush = time.monotonic()
                elif self._st_pend >= 15.0 and time.monotonic() - self._st_flush >= 20.0:
                    self._stat_commit(False)
        self._st_pos = pos

    def _stat_commit(self, reset=False, eof=False):
        t = self._st_track
        if t and self._st_vid:
            play = False
            if eof and not self._st_counted and self._st_sec >= 5.0:
                self._st_counted = True; play = True
            if self._st_pend >= 1.0 or play:
                record_stat(t, self._st_pend, play=play)
                self._st_pend = 0.0
                self._st_flush = time.monotonic()
        if reset:
            self._st_vid, self._st_track, self._st_pos = None, None, None
            self._st_sec, self._st_pend, self._st_counted = 0.0, 0.0, False

    def apply_mix(self, m=None, emit=True):
        if m is not None: self.mix = clean_mix(m)
        mx = self.mix
        self.cmd('set_property', 'speed', mx['speed'])
        self.cmd('set_property', 'audio-pitch-correction', bool(mx['pitch_keep']))
        fs = build_af_list(mx, for_ffmpeg=False)
        af = ('lavfi=[' + ','.join(fs) + ']') if fs else ''
        if af != self._last_af:
            self._last_af = af
            self.cmd('set_property', 'af', af)
        if emit: self.emit()

    def set_mix(self, patch, is_base=True):
        with self.lock:
            merged = clean_mix({**self.mix, **(patch or {})})
            if is_base: self.base_mix = dict(merged)
            self.apply_mix(merged)

    def _load(self, t, direct=True, start=0.0):
        self._stat_commit(True)
        self.cold = None
        self.pos, self.dur, self.loading, self.paused = start, float(t.get('dur') or 0), True, False
        saved_m = mix_pref_for(t)
        self.apply_mix(saved_m if saved_m else self.base_mix, emit=False)
        opts = f'start={start:.1f}' if start > 1 else ''
        local = local_file(t['id'], t) if direct else None
        if local:
            self.local = True
            self.cmd('loadfile', local, 'replace', -1, opts)
        else:
            self.local = False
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
        if t['id'] in self.urls or local_file(t['id'], t): return
        def work(vid=t['id']):
            args = [YTDLP, '-f', 'bestaudio/best', '-g', '--no-playlist', '--no-warnings'] + JSRT
            ck = os.path.join(RUN, 'cookies.txt')
            if os.path.isfile(ck): args += ['--cookies', ck]
            try:
                p = _run(args + ['https://www.youtube.com/watch?v=' + vid], capture_output=True, text=True, timeout=40)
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
        t = self.current()
        s = {'pos': self.pos, 'dur': self.dur, 'paused': self.paused, 'loading': self.loading,
             'local': self.local, 'dl': dl_status(t['id'], t) if t else None}
        if getattr(self, 'error', None): s['error'] = self.error
        if light: return s
        upnext = []
        if self.order:
            try: k = self.order.index(self.index) + 1
            except ValueError: k = 0
            upnext = self.order[k:k + 80]
        s.update(queue=self.queue, index=self.index, upnext=upnext, track=t, source=self.source,
                 shuffle=settings['shuffle'], repeat=settings['repeat'], volume=settings['volume'],
                 mix=self.mix, mix_saved=bool(t and mix_pref_for(t)), mix_active=not mix_is_default(self.mix))
        return s

    def emit(self, light=False):
        st = self.state(light)
        for fn in list(self.listeners):
            try: fn(st, light)
            except Exception: pass

    def emit_dl(self, ev, light=False):
        st = self.state(light)
        st['dl_ev'] = ev
        for fn in list(self.listeners):
            try: fn(st, light)
            except Exception: pass

    def emit_lyr(self, ev):
        st = self.state(light=True)
        st['lyr_ev'] = ev
        for fn in list(self.listeners):
            try: fn(st, True)
            except Exception: pass

    def emit_upd(self, ev):
        st = self.state(light=True)
        st['upd_ev'] = ev
        for fn in list(self.listeners):
            try: fn(st, True)
            except Exception: pass

    def quit(self):
        try: whisper_client.stop()
        except Exception: pass
        try: self._stat_commit(True)
        except Exception: pass
        try: self.save_session()
        except Exception: pass
        try: self.cmd('quit')
        except Exception: pass
        try: self.sock.close()
        except Exception: pass
        try: self.proc.wait(2)
        except Exception: self.proc.kill()
        if not IS_WIN:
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
        elif op in ('follow', 'save_album', 'save_playlist'):
            key = 'artists' if op == 'follow' else 'albums' if op == 'save_album' else 'saved_playlists'
            it = {k: a['item'].get(k) for k in ('id', 'title', 'img', 'sub', 'kind', 'author') if a['item'].get(k) is not None}
            now = int(time.time())
            it['added'] = now
            L[key] = [x for x in L[key] if x['id'] != it['id']]; L[key].insert(0, it)
            if op in ('save_album', 'save_playlist'):
                lk = ('al:' if op == 'save_album' else 'yp:') + it['id']
                L['recent'][lk] = now
                L['order'] = [lk] + [k for k in L['order'] if k != lk]
                L['hidden'] = [k for k in L['hidden'] if k != lk]
        elif op in ('unfollow', 'unsave_album', 'unsave_playlist'):
            key = 'artists' if op == 'unfollow' else 'albums' if op == 'unsave_album' else 'saved_playlists'
            L[key] = [x for x in L[key] if x['id'] != a['id']]
            if op in ('unsave_album', 'unsave_playlist'):
                lk = ('al:' if op == 'unsave_album' else 'yp:') + a['id']
                L['order'] = [k for k in L['order'] if k != lk]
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
            now = int(time.time())
            pl = {'id': 'p%x' % int(time.time() * 1000), 'name': a.get('name') or f'My Playlist #{len(L["playlists"]) + 1}',
                  'tracks': [stamp(t) for t in a.get('tracks', [])], 'desc': a.get('desc', ''), 'created': now}
            if a.get('img'): pl['img'] = a['img']
            if a.get('author'): pl['author'] = a['author']
            lk = 'pl:' + pl['id']
            L['recent'][lk] = now
            L['order'] = [lk] + [k for k in L['order'] if k != lk]
            L['playlists'].insert(0, pl); save(LIB, L); return pl
        else:
            pl = next((p for p in L['playlists'] if p['id'] == a.get('pl')), None)
            if not pl: return None
            if op == 'pl_rename':
                pl['name'] = a['name'][:100]
                if 'desc' in a: pl['desc'] = a['desc'][:300]
            elif op == 'pl_delete':
                lk = 'pl:' + pl['id']
                L['playlists'].remove(pl)
                for lst in ('order', 'pins', 'hidden'): L[lst] = [k for k in L[lst] if k != lk]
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

# ---------------------------------------------------------------- downloads
def download_dir():
    d = os.path.expanduser((settings.get('download_dir') or DEFAULTS['download_dir']).strip() or DEFAULTS['download_dir'])
    os.makedirs(d, exist_ok=True)
    return d

def safe_name(s, limit=140):
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', str(s or ''))
    s = re.sub(r'\s+', ' ', s).strip(' .')
    return s[:limit].rstrip(' .') or 'Unknown'

def _track_artist(t):
    if not isinstance(t, dict): return ''
    arts = [a.get('name') for a in (t.get('artists') or []) if a.get('name')]
    return ', '.join(arts) if arts else (t.get('artist') or '')

def dl_meta_key(title, artist):
    t = re.sub(r'\s+', ' ', (title or '').strip().lower())
    a = re.sub(r'\s+', ' ', (artist or '').strip().lower())
    return (t, a) if t and a else None

def _check_entry(vid, entry):
    p = entry.get('path') if isinstance(entry, dict) else entry
    if p and os.path.isfile(p):
        return p
    if p:
        alt = os.path.join(download_dir(), os.path.basename(p))
        if os.path.isfile(alt):
            with dl_lock:
                if isinstance(downloads.get(vid), dict): downloads[vid]['path'] = alt
                else: downloads[vid] = {'path': alt, 'at': int(time.time())}
                save(DOWNLOADS, downloads)
            return alt
        with dl_lock:
            downloads.pop(vid, None)
            save(DOWNLOADS, downloads)
    return None

def _resolve_dl(vid, track=None):
    with dl_lock:
        entry = downloads.get(vid) if vid else None
    if entry:
        p = _check_entry(vid, entry)
        if p: return vid, p, entry if isinstance(entry, dict) else {'path': p}
    if track:
        mk = dl_meta_key(track.get('title'), _track_artist(track))
        tdur = float(track.get('dur') or 0)
        if mk:
            with dl_lock:
                items = list(downloads.items())
            for k, e in items:
                if not isinstance(e, dict): continue
                if dl_meta_key(e.get('title'), e.get('artist')) != mk: continue
                edur = float(e.get('dur') or 0)
                if tdur > 0 and edur > 0 and abs(tdur - edur) > 10: continue
                p = _check_entry(k, e)
                if p: return k, p, e
    return None, None, None

def local_file(vid, track=None):
    _, p, _ = _resolve_dl(vid, track)
    return p

def dl_status(vid, track=None):
    if not vid and not track: return None
    mk = dl_meta_key(track.get('title'), _track_artist(track)) if track else None
    with dl_lock:
        act = dl_active.get(vid) if vid else None
        if not act and mk:
            for a in dl_active.values():
                if dl_meta_key(a.get('title'), a.get('artist')) == mk:
                    act = a; break
        if act: return dict(act)
    k, p, e = _resolve_dl(vid, track)
    if p: return {'state': 'done', 'path': p, 'name': os.path.basename(p), 'title': e.get('title') or '', 'artist': e.get('artist') or ''}
    return None

def _lib_track_lookup():
    by_id, by_mk = {}, {}
    with lib_lock:
        lists_all = [library['history'], library['liked']] + [p['tracks'] for p in library['playlists']]
        for lst in lists_all:
            for t in lst:
                tid = t.get('id')
                if tid and tid not in by_id: by_id[tid] = t
                mk = dl_meta_key(t.get('title'), _track_artist(t))
                if mk and mk not in by_mk: by_mk[mk] = t
    return by_id, by_mk

def _dl_entry_payload(k, p, ed, by_id=None, by_mk=None):
    src = None
    if by_id is not None:
        src = by_id.get(k) or by_mk.get(dl_meta_key(ed.get('title'), ed.get('artist')))
    size = ed.get('size')
    if not size:
        try: size = os.path.getsize(p)
        except OSError: size = 0
    thumb = ed.get('thumb') or (src or {}).get('thumb') or ''
    dur = int(ed.get('dur') or (src or {}).get('dur') or 0)
    artists = ed.get('artists') or (src or {}).get('artists')
    album = ed.get('album') or (src or {}).get('album')
    wide = ed.get('wide') if 'wide' in ed else bool((src or {}).get('wide') or ('i.ytimg.com' in thumb))
    return {
        'state': 'done', 'path': p, 'name': os.path.basename(p), 'id': k,
        'title': ed.get('title') or (src or {}).get('title') or os.path.splitext(os.path.basename(p))[0],
        'artist': ed.get('artist') or _track_artist(src) or '',
        'artists': artists, 'album': album, 'dur': dur, 'thumb': thumb, 'wide': wide,
        'at': ed.get('at') or 0, 'size': size,
    }

def dl_all_status():
    out = {}
    with dl_lock:
        items = list(downloads.items())
        act = {k: dict(v) for k, v in dl_active.items()}
    by_id, by_mk = _lib_track_lookup()
    for k, e in items:
        p = _check_entry(k, e)
        if p:
            ed = e if isinstance(e, dict) else {}
            out[k] = _dl_entry_payload(k, p, ed, by_id, by_mk)
    out.update(act)
    return out

def dl_dest(vid, title, artist, ext='m4a'):
    d = download_dir()
    base = f'{safe_name(artist, 70)} - {safe_name(title, 100)}' if artist else safe_name(title, 140)
    cand = os.path.join(d, f'{base}.{ext}')
    with dl_lock:
        cur = downloads.get(vid)
        cur_p = cur.get('path') if isinstance(cur, dict) else cur
    if cur_p and os.path.abspath(cur_p) == os.path.abspath(cand):
        return cand
    if os.path.exists(cand):
        cand = os.path.join(d, f'{base} [{vid}].{ext}')
    return cand

def format_lrc(lyr):
    if not lyr or not lyr.get('lines'): return ''
    if lyr.get('synced'):
        out = []
        for ln in lyr['lines']:
            t = ln.get('t')
            if t is None: continue
            m = int(t // 60); s = t - m * 60
            out.append(f'[{m:02d}:{s:05.2f}]{ln.get("text") or ""}')
        return '\n'.join(out)
    return '\n'.join(ln.get('text') or '' for ln in lyr['lines'])

def parse_lyrics_text(text):
    text = (text or '').strip()
    if not text: return None
    if re.search(r'\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\]', text):
        import lyrics_sync
        parsed = lyrics_sync.parse_lrc(text)
        if parsed:
            return {'lines': [{'t': l['t'], 'text': l['text']} for l in parsed], 'synced': True, 'source': 'Local file'}
    return {'lines': [{'t': None, 'text': s} for s in text.splitlines()], 'synced': False, 'source': 'Local file'}

def local_lyrics(vid, title='', artist=''):
    p = local_file(vid, {'title': title, 'artist': artist} if title and artist else None)
    if not p: return None
    lrc_path = os.path.splitext(p)[0] + '.lrc'
    if os.path.isfile(lrc_path):
        try:
            with open(lrc_path, encoding='utf-8', errors='replace') as f:
                res = parse_lyrics_text(f.read())
            if res: return res
        except OSError:
            pass
    try:
        r = _run([FFPROBE, '-v', 'error', '-show_entries', 'format_tags=lyrics', '-of', 'json', p],
                 capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            tags = (json.loads(r.stdout).get('format') or {}).get('tags') or {}
            txt = tags.get('lyrics') or tags.get('LYRICS') or ''
            return parse_lyrics_text(txt)
    except Exception:
        pass
    return None

def start_download(track, force=False):
    if not track or not track.get('id'):
        return {'error': 'No track selected'}
    vid = track['id']
    t_title = (track.get('title') or '').strip()
    t_artist = _track_artist(track).strip()
    if not force:
        k, p, e = _resolve_dl(vid, track)
        if p: return {'ok': True, 'state': 'done', 'path': p, 'name': os.path.basename(p), 'title': e.get('title') or t_title, 'artist': e.get('artist') or t_artist}
    with dl_lock:
        if vid in dl_active:
            return {'ok': True, **dl_active[vid]}
        dl_active[vid] = {'state': 'downloading', 'pct': 0, 'phase': 'downloading', 'title': t_title, 'artist': t_artist}
    if player: player.emit_dl({'id': vid, 'state': 'downloading', 'pct': 0, 'phase': 'downloading', 'title': t_title, 'artist': t_artist}, light=True)

    def work():
        import tempfile
        with dl_sem:
            tmp_dir = tempfile.mkdtemp(prefix='wave-dl-', dir=RUN)
            tmp_out = None
            lyr_box = {'data': None}
            def fetch_lyr():
                try:
                    t_artists = [a.get('name') for a in (track.get('artists') or []) if a.get('name')]
                    t_art = ', '.join(t_artists) if t_artists else (track.get('artist') or '')
                    lyr_box['data'] = ytm.lyrics(vid, track.get('title') or '', t_art, float(track.get('dur') or 0))
                except Exception:
                    pass
            lyr_th = threading.Thread(target=fetch_lyr, daemon=True)
            lyr_th.start()
            try:
                out_tpl = os.path.join(tmp_dir, 'audio.%(ext)s')
                args = [
                    YTDLP, '-f', 'bestaudio[ext=m4a]/bestaudio/best',
                    '--no-playlist', '--progress', '--newline', '--no-warnings',
                    '--progress-template', 'download:%(progress._percent_str)s',
                    '--write-info-json', '-o', out_tpl,
                ] + JSRT
                ck = os.path.join(RUN, 'cookies.txt')
                if os.path.isfile(ck): args += ['--cookies', ck]
                args.append('https://www.youtube.com/watch?v=' + vid)

                proc = _popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                last_pct = -1
                for line in proc.stdout:
                    m = re.search(r'(\d+(?:\.\d+)?)%', line)
                    if m:
                        pct = min(99, int(float(m.group(1))))
                        if pct >= last_pct + 2 or pct == 99:
                            last_pct = pct
                            with dl_lock:
                                if vid in dl_active: dl_active[vid]['pct'] = pct
                            if player:
                                player.emit_dl({'id': vid, 'state': 'downloading', 'pct': pct, 'phase': 'downloading', 'title': t_title, 'artist': t_artist}, light=True)
                err_out = proc.stderr.read()
                if proc.wait() != 0:
                    raise RuntimeError((err_out.strip().splitlines() or ['Download failed'])[-1][:140])

                audio_in, info = None, {}
                for fn in os.listdir(tmp_dir):
                    fp = os.path.join(tmp_dir, fn)
                    if fn.endswith('.info.json'):
                        try:
                            with open(fp, encoding='utf-8') as f: info = json.load(f)
                        except Exception: pass
                    elif fn.startswith('audio.') and not fn.endswith('.part'):
                        audio_in = fp
                if not audio_in:
                    raise RuntimeError('Downloaded audio file missing')

                with dl_lock:
                    if vid in dl_active: dl_active[vid].update(pct=99, phase='tagging')
                if player:
                    player.emit_dl({'id': vid, 'state': 'downloading', 'pct': 99, 'phase': 'tagging', 'title': t_title, 'artist': t_artist}, light=True)

                title = (track.get('title') or info.get('track') or info.get('title') or vid).strip()
                artists_list = [a.get('name') for a in (track.get('artists') or []) if a.get('name')]
                raw_up = re.sub(r'\s*-\s*Topic$', '', info.get('uploader') or '')
                artist = ', '.join(artists_list) if artists_list else (track.get('artist') or info.get('artist') or raw_up or '').strip()
                album_artist = artists_list[0] if artists_list else (info.get('album_artist') or artist)
                album = ((track.get('album') or {}).get('name') if isinstance(track.get('album'), dict) else track.get('album')) or info.get('album') or ''
                year = str(info.get('release_year') or (info.get('release_date') or '')[:4] or (info.get('upload_date') or '')[:4] or '')
                track_num = info.get('track_number')
                disc_num = info.get('disc_number')
                cats = info.get('categories')
                genre = info.get('genre') or (cats[0] if isinstance(cats, list) and cats else '')

                cover_path = None
                thumb_url = track.get('thumb') or info.get('thumbnail') or ''
                if thumb_url:
                    if 'googleusercontent' in thumb_url or 'ggpht' in thumb_url:
                        thumb_url = re.sub(r'=w\d+-h\d+', '=w800-h800', thumb_url)
                    elif 'i.ytimg.com' in thumb_url:
                        thumb_url = re.sub(r'/(mq|hq|sd)default\.jpg', '/hqdefault.jpg', thumb_url)
                    cover_path = fetch_image(thumb_url)
                    if not cover_path and info.get('thumbnail') and info['thumbnail'] != thumb_url:
                        cover_path = fetch_image(info['thumbnail'])

                lyr_th.join(timeout=8)
                lyr_text = format_lrc(lyr_box['data']).replace('\x00', '')
                if not lyr_text and not track.get('title'):
                    try: lyr_text = format_lrc(ytm.lyrics(vid, title, artist, float(info.get('duration') or 0))).replace('\x00', '')
                    except Exception: pass

                dest = dl_dest(vid, title, artist, 'm4a')
                tmp_out = dest + '.tmp.m4a'
                in_ext = os.path.splitext(audio_in)[1].lower()
                copy_audio = in_ext in ('.m4a', '.mp4', '.aac')
                meta = {
                    'title': title, 'artist': artist, 'album_artist': album_artist, 'album': album,
                    'date': year, 'genre': genre,
                    'comment': f'https://music.youtube.com/watch?v={vid}',
                    'purl': f'https://music.youtube.com/watch?v={vid}',
                }
                if track_num: meta['track'] = str(track_num)
                if disc_num: meta['disc'] = str(disc_num)
                if lyr_text and len(lyr_text) < 100000: meta['lyrics'] = lyr_text

                def build_ff(with_cover):
                    cmd = [FFMPEG, '-y', '-v', 'error', '-i', audio_in]
                    if with_cover: cmd += ['-i', cover_path, '-map', '0:a:0', '-map', '1:v:0']
                    else: cmd += ['-map', '0:a:0']
                    cmd += ['-c:a', 'copy'] if copy_audio else ['-c:a', 'aac', '-b:a', '256k']
                    if with_cover: cmd += ['-c:v', 'mjpeg', '-disposition:v:0', 'attached_pic']
                    cmd += ['-movflags', '+faststart']
                    for mk, mv in meta.items():
                        if mv: cmd += ['-metadata', f'{mk}={mv}']
                    cmd.append(tmp_out)
                    return cmd

                has_cover = bool(cover_path and os.path.isfile(cover_path))
                r = _run(build_ff(has_cover), capture_output=True, text=True, timeout=120)
                if r.returncode != 0 and has_cover:
                    r = _run(build_ff(False), capture_output=True, text=True, timeout=120)
                if r.returncode != 0:
                    raise RuntimeError((r.stderr.strip().splitlines() or ['ffmpeg failed'])[-1][:140])

                os.replace(tmp_out, dest)
                tmp_out = None
                fsize = 0
                try: fsize = os.path.getsize(dest)
                except OSError: pass
                now_ts = int(time.time())
                alb_obj = track.get('album') if isinstance(track.get('album'), dict) else ({'name': album} if album else None)
                entry = {
                    'path': dest, 'at': now_ts, 'title': title, 'artist': artist,
                    'artists': track.get('artists'), 'album': alb_obj,
                    'dur': int(track.get('dur') or info.get('duration') or 0),
                    'thumb': track.get('thumb') or info.get('thumbnail') or '',
                    'wide': bool(track.get('wide')), 'size': fsize,
                }
                with dl_lock:
                    old = downloads.get(vid)
                    old_p = old.get('path') if isinstance(old, dict) else old
                    downloads[vid] = entry
                    save(DOWNLOADS, downloads)
                    dl_active.pop(vid, None)
                if old_p and os.path.abspath(old_p) != os.path.abspath(dest) and os.path.isfile(old_p):
                    try: os.unlink(old_p)
                    except OSError: pass
                if player:
                    player.emit_dl(_dl_entry_payload(vid, dest, entry))
            except Exception as e:
                with dl_lock:
                    dl_active.pop(vid, None)
                if tmp_out and os.path.exists(tmp_out):
                    try: os.unlink(tmp_out)
                    except OSError: pass
                if player:
                    player.emit_dl({'id': vid, 'state': 'error', 'error': str(e), 'title': t_title or vid, 'artist': t_artist})
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    threading.Thread(target=work, daemon=True).start()
    return {'ok': True, 'state': 'downloading', 'id': vid}

def delete_download(vid, track=None):
    if not vid and not track: return False
    k, p, e = _resolve_dl(vid, track)
    key = k or vid
    with dl_lock:
        entry = downloads.pop(key, None)
        save(DOWNLOADS, downloads)
    fp = p or (entry.get('path') if isinstance(entry, dict) else entry)
    if fp and os.path.isfile(fp):
        try: os.unlink(fp)
        except OSError: pass
    ed = e or (entry if isinstance(entry, dict) else {})
    if player: player.emit_dl({'id': key, 'state': 'deleted', 'title': ed.get('title') or (track or {}).get('title') or '', 'artist': ed.get('artist') or _track_artist(track)})
    return True

# ---------------------------------------------------------------- lyrics prefs
def get_lyrics_with_prefs(vid, title='', artist='', dur=0):
    with lyr_lock:
        pref = dict(lyr_prefs.get(vid) or {})
    off = float(pref.get('offset') or 0)
    spd = float(pref.get('speed') or 1.0)
    if pref.get('override'):
        return {**pref['override'], 'offset': off, 'speed': spd}
    res = local_lyrics(vid, title, artist) or ytm.lyrics(vid, title, artist, dur)
    if res:
        res = {**res, 'offset': off, 'speed': spd}
    return res

def lyrics_search(vid, title='', artist='', dur=0, query=''):
    import lrclib
    out = []
    if not (query or '').strip() and vid:
        try:
            yt_l = ytm._yt_lyrics(vid)
            if yt_l and yt_l.get('lines'):
                prev = next((l.get('text') or '' for l in yt_l['lines'] if (l.get('text') or '').strip()), '')
                out.append({
                    'id': 'yt:' + vid, 'title': title or vid, 'artist': artist or '', 'album': '',
                    'dur': int(float(dur or 0)), 'synced': bool(yt_l.get('synced')),
                    'source': yt_l.get('source') or 'YouTube Music', 'preview': prev[:90], 'lines': yt_l['lines'],
                })
        except Exception:
            pass
    out += lrclib.search_all(title, artist, dur, query)
    return out


# ---------------------------------------------------------------- lyrics gen & sync (Whisper + timed align)
class WhisperClient:
    """Manages the on-demand local whisper_worker.py subprocess."""

    def __init__(self):
        self._lock = threading.Lock()
        self._proc = None
        self._py = None
        self._py_checked = False
        self._loaded_model = None
        self._busy_job = None

    def find_python(self, refresh=False):
        if self._py_checked and not refresh:
            return self._py
        cands = []
        env_py = os.environ.get('WAVE_WHISPER_PYTHON')
        if env_py:
            cands.append(os.path.expanduser(env_py))
        riff_venv = os.path.expanduser(os.environ.get('RIFF_WHISPER_VENV', os.path.join(CONF, 'whisper-venv') if IS_WIN else '~/.local/share/whisper-venv'))
        cands.append(os.path.join(riff_venv, 'Scripts' if IS_WIN else 'bin', 'python.exe' if IS_WIN else 'python'))
        cands.append(sys.executable)
        sys_py = shutil.which('python' if IS_WIN else 'python3')
        if sys_py:
            cands.append(sys_py)
        seen = set()
        found = None
        for py in cands:
            if not py:
                continue
            rp = os.path.abspath(py)
            if rp in seen or not os.path.isfile(py) or (not IS_WIN and not os.access(py, os.X_OK)):
                continue
            seen.add(rp)
            try:
                r = _run([py, '-c', 'import faster_whisper, numpy'], capture_output=True, timeout=6)
                if r.returncode == 0:
                    found = py
                    break
            except Exception:
                pass
        self._py = found
        self._py_checked = True
        return found

    def status(self):
        py = self.find_python()
        running = bool(self._proc and self._proc.poll() is None)
        return {
            'available': bool(py),
            'python': py,
            'running': running,
            'loaded_model': self._loaded_model if running else None,
            'model': settings.get('whisper_model') or DEFAULTS['whisper_model'],
            'lang': settings.get('whisper_lang') or '',
            'compute': settings.get('whisper_compute') or DEFAULTS['whisper_compute'],
        }

    def _ensure_proc(self):
        if self._proc and self._proc.poll() is None:
            return self._proc
        py = self.find_python()
        if not py:
            raise RuntimeError('Local Whisper is not installed (expected faster-whisper in ~/.local/share/whisper-venv).')
        env = dict(os.environ)
        env['WAVE_FFMPEG'] = FFMPEG
        worker = os.path.join(HERE, 'whisper_worker.py')
        proc = _popen(
            [py, '-u', worker], die=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=sys.stderr,
            text=True, bufsize=1, env=env,
        )
        line = proc.stdout.readline()
        if not line:
            proc.kill()
            raise RuntimeError('Whisper worker exited before becoming ready.')
        try:
            ev = json.loads(line)
        except ValueError:
            proc.kill()
            raise RuntimeError('Whisper worker sent invalid startup response.')
        if ev.get('event') != 'ready':
            proc.kill()
            raise RuntimeError('Whisper worker failed to initialize.')
        self._proc = proc
        return proc

    def stop(self, force=False):
        proc = self._proc
        self._proc = None
        self._loaded_model = None
        if proc and proc.poll() is None:
            if not force:
                try:
                    proc.stdin.write('{"cmd":"quit"}\n')
                    proc.stdin.flush()
                    proc.wait(2)
                    return
                except Exception:
                    pass
            try:
                proc.terminate()
                proc.wait(2)
            except Exception:
                try: proc.kill()
                except Exception: pass

    def cancel_if_busy(self, job_id=None):
        if job_id is None or self._busy_job == job_id:
            self.stop(force=True)

    def transcribe(self, job_id, audio_path, model, language='', compute='int8', beam_size=5, on_event=None, is_cancelled=None):
        with self._lock:
            if is_cancelled and is_cancelled():
                raise RuntimeError('cancelled')
            self._busy_job = job_id
            try:
                proc = self._ensure_proc()
                req = {
                    'cmd': 'transcribe', 'job_id': job_id, 'path': str(audio_path),
                    'model': model, 'language': language or '', 'compute': compute, 'beam_size': beam_size,
                }
                proc.stdin.write(json.dumps(req, ensure_ascii=False) + '\n')
                proc.stdin.flush()
                while True:
                    line = proc.stdout.readline()
                    if not line:
                        self._proc = None
                        self._loaded_model = None
                        if is_cancelled and is_cancelled():
                            raise RuntimeError('cancelled')
                        raise RuntimeError('Whisper worker stopped unexpectedly.')
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    etype = ev.get('event')
                    if etype in ('status', 'progress'):
                        if etype == 'status' and ev.get('phase') == 'transcribing':
                            self._loaded_model = ev.get('model') or model
                        if on_event:
                            on_event(ev)
                    elif etype == 'result':
                        if not ev.get('ok'):
                            raise RuntimeError(ev.get('error') or 'Whisper transcription failed.')
                        self._loaded_model = ev.get('model') or model
                        return ev
            finally:
                if self._busy_job == job_id:
                    self._busy_job = None


whisper_client = WhisperClient()
lyr_jobs = {}
lyr_jobs_lock = threading.Lock()
_lyr_active_job = None


def _whisper_cache_path(key_str):
    import hashlib
    h = hashlib.sha1(key_str.encode('utf-8')).hexdigest()
    return os.path.join(WHISPERCACHE, f'{h}.json')


def _find_riff_cached_audio(vid):
    if not vid or '/' in vid or '\\' in vid or vid.startswith('.'):
        return None
    base = os.path.join(os.path.expanduser('~/.cache/devsize'), 'tracks')
    for ext in ('opus', 'm4a', 'webm', 'mp3', 'flac', 'wav', 'ogg', 'aac'):
        p = os.path.join(base, f'{vid}.{ext}')
        if os.path.isfile(p):
            return p
    return None


def _acquire_audio_for_whisper(vid, track, tmp_dir, is_cancelled, on_dl_proc=None):
    """Return (audio_path, is_local_file). Downloads via yt-dlp if not cached locally."""
    lp = local_file(vid, track)
    if lp and os.path.isfile(lp):
        return lp, True
    rp = _find_riff_cached_audio(vid)
    if rp:
        return rp, False
    if not vid or vid.startswith('mix_'):
        raise RuntimeError('Local audio file not found for this track.')

    out_tpl = os.path.join(tmp_dir, 'audio.%(ext)s')
    args = [YTDLP, '-f', 'bestaudio/best', '--no-playlist', '--no-warnings', '-o', out_tpl] + JSRT
    ck = os.path.join(RUN, 'cookies.txt')
    if os.path.isfile(ck):
        args += ['--cookies', ck]
    args.append('https://www.youtube.com/watch?v=' + vid)
    proc = _popen(args, die=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if on_dl_proc:
        on_dl_proc(proc)
    _, stderr = proc.communicate()
    if is_cancelled():
        raise RuntimeError('cancelled')
    if proc.returncode != 0:
        err = ((stderr or '').strip().splitlines() or ['Could not download audio for transcription'])[-1][:180]
        raise RuntimeError(err)
    for fn in os.listdir(tmp_dir):
        if fn.startswith('audio.') and not fn.endswith('.part'):
            return os.path.join(tmp_dir, fn), False
    raise RuntimeError('Downloaded audio file missing.')


def _save_lyrics_override(vid, clean_d, reset_timing=True, speed=None):
    with lyr_lock:
        pref = lyr_prefs.setdefault(vid, {})
        pref['override'] = clean_d
        if reset_timing:
            pref.pop('offset', None)
            pref.pop('speed', None)
        if speed is not None:
            spd = max(0.5, min(2.0, round(float(speed), 2)))
            if abs(spd - 1.0) < 0.005: pref.pop('speed', None)
            else: pref['speed'] = spd
        off = float(pref.get('offset') or 0)
        spd = float(pref.get('speed') or 1.0)
        save(LYR_PREFS, lyr_prefs)
    return {**clean_d, 'offset': off, 'speed': spd}


def _extract_plain_lines(a):
    import lyrics_sync
    if isinstance(a.get('raw'), str):
        return lyrics_sync.parse_plain_lines(a['raw'])
    if isinstance(a.get('lines'), list):
        raw = '\n'.join(
            (l.get('text') if isinstance(l, dict) else str(l)) or ''
            for l in a['lines']
        )
        return lyrics_sync.parse_plain_lines(raw)
    return []


def autosync_timed_lyrics(a):
    import lyrics_sync
    vid = a.get('id') or ''
    title = (a.get('title') or '').strip()
    artist = (a.get('artist') or '').strip()
    dur = float(a.get('dur') or 0)
    plain = _extract_plain_lines(a)
    if not plain:
        return {'ok': False, 'error': 'Add or paste lyrics first before syncing.'}

    yt_l = None
    if vid:
        try:
            cand = ytm._yt_lyrics(vid)
            if cand and cand.get('synced') and cand.get('lines'):
                yt_l = cand
        except Exception:
            pass

    best = lyrics_sync.find_timed_reference(title, artist, dur, plain_lines=plain, yt_synced=yt_l)
    if not best or not best.get('align'):
        return {'ok': False, 'error': 'No online timed lyrics found for this track. Try Whisper instead.'}

    al = best['align']
    pct = round(al['confidence'] * 100)
    if al['confidence'] < 0.28:
        return {
            'ok': False,
            'error': f'{best["source"]} timings did not match these lyrics ({pct}% words matched). Try Whisper instead.',
        }

    synced_lines, gap_count = lyrics_sync.build_wave_synced_lines(plain, al['starts'], al['vocal_ends'], dur)
    if not synced_lines:
        return {'ok': False, 'error': 'Could not build synced lines from reference.'}

    ref_dur = float(best.get('ref_duration') or 0)
    drift = abs(dur - ref_dur) if (dur > 1 and ref_dur > 1) else 0.0
    return {
        'ok': True,
        'mode': 'timed',
        'id': vid,
        'lines': synced_lines,
        'synced': True,
        'source': best['source'],
        'confidence': round(al['confidence'], 4),
        'matched_words': al['matched_words'],
        'total_words': al['total_words'],
        'gap_count': gap_count,
        'ref_duration': round(ref_dur, 1),
        'drift': round(drift, 1),
    }


def start_whisper_job(a):
    global _lyr_active_job
    import lyrics_sync, tempfile

    vid = (a.get('id') or '').strip()
    if not vid:
        return {'ok': False, 'error': 'No track selected.'}
    mode = a.get('mode') or 'generate'
    if mode not in ('generate', 'align'):
        return {'ok': False, 'error': 'Invalid mode.'}

    plain = _extract_plain_lines(a) if mode == 'align' else []
    if mode == 'align' and not plain:
        return {'ok': False, 'error': 'Add or paste lyrics first before syncing with Whisper.'}

    if not whisper_client.find_python():
        return {'ok': False, 'error': 'Local Whisper is not installed (expected faster-whisper in ~/.local/share/whisper-venv).'}

    title = (a.get('title') or '').strip()
    artist = (a.get('artist') or '').strip()
    dur = float(a.get('dur') or 0)
    model = (a.get('model') or settings.get('whisper_model') or DEFAULTS['whisper_model']).strip()
    lang = (a.get('lang') if 'lang' in a else settings.get('whisper_lang') or '').strip()
    compute = (settings.get('whisper_compute') or DEFAULTS['whisper_compute']).strip()
    track_obj = {'id': vid, 'title': title, 'artist': artist, 'dur': dur}

    with lyr_jobs_lock:
        if _lyr_active_job:
            prev = lyr_jobs.get(_lyr_active_job)
            if prev and prev.get('state') == 'running':
                return {'ok': False, 'error': 'A Whisper job is already running. Cancel it first.'}
        job_id = 'w%x' % int(time.time() * 1000)
        job = {
            'job_id': job_id, 'id': vid, 'title': title, 'artist': artist,
            'mode': mode, 'state': 'running', 'phase': 'starting', 'pct': 0,
            'model': model, 'cancelled': False, 'dl_proc': None,
        }
        lyr_jobs[job_id] = job
        _lyr_active_job = job_id

    def push_ev(**kw):
        with lyr_jobs_lock:
            job.update(kw)
            snap = {k: v for k, v in job.items() if k not in ('cancelled', 'dl_proc')}
        if player:
            player.emit_lyr(snap)

    def is_cancelled():
        with lyr_jobs_lock:
            return bool(job.get('cancelled'))

    def work():
        tmp_dir = tempfile.mkdtemp(prefix='wave-whisp-', dir=RUN)
        try:
            # Check cache before downloading audio if we don't have a local file
            lp = local_file(vid, track_obj)
            if lp and os.path.isfile(lp):
                st = os.stat(lp)
                ckey = f'file:{os.path.abspath(lp)}|{st.st_size}|{st.st_mtime_ns}|{model}|{lang}|{compute}|5'
            else:
                ckey = f'yt:{vid}|{model}|{lang}|{compute}|5'
            cpath = _whisper_cache_path(ckey)

            wdata = None
            cached = False
            if os.path.isfile(cpath):
                try:
                    with open(cpath, encoding='utf-8') as f:
                        cand = json.load(f)
                    if isinstance(cand, dict) and cand.get('ok') and cand.get('words'):
                        wdata = cand
                        cached = True
                except Exception:
                    wdata = None

            if wdata is None:
                if not lp:
                    push_ev(phase='downloading', pct=0, message=f'Fetching audio for “{title or vid}”…')

                def set_dl_proc(p):
                    with lyr_jobs_lock:
                        job['dl_proc'] = p

                audio_path, _ = _acquire_audio_for_whisper(vid, track_obj, tmp_dir, is_cancelled, on_dl_proc=set_dl_proc)
                with lyr_jobs_lock:
                    job['dl_proc'] = None
                if is_cancelled():
                    push_ev(state='cancelled', message='Cancelled')
                    return

                def on_w_event(ev):
                    if is_cancelled():
                        return
                    et = ev.get('event')
                    if et == 'status':
                        ph = ev.get('phase')
                        if ph == 'loading_model':
                            push_ev(phase='loading_model', pct=0, message=f'Loading Whisper model ({model})…')
                        elif ph == 'decoding':
                            push_ev(phase='decoding', pct=0, message='Decoding audio…')
                        elif ph == 'transcribing':
                            push_ev(phase='transcribing', pct=0, message=f'Transcribing “{title or vid}”…')
                    elif et == 'progress':
                        pct = int(ev.get('pct') or 0)
                        push_ev(phase='transcribing', pct=pct, message=f'Transcribing “{title or vid}”… {pct}%')

                wdata = whisper_client.transcribe(
                    job_id, audio_path, model=model, language=lang, compute=compute,
                    on_event=on_w_event, is_cancelled=is_cancelled,
                )
                try:
                    save(cpath, wdata)
                except Exception:
                    pass

            if is_cancelled():
                push_ev(state='cancelled', message='Cancelled')
                return

            eff_dur = dur or float(wdata.get('duration') or 0.0)
            src_lbl = f'Whisper ({wdata.get("model") or model})'
            words = wdata.get('words') or []

            if mode == 'generate':
                push_ev(phase='formatting', pct=100, message='Formatting synced lyrics…')
                synced_lines, gap_count = lyrics_sync.whisper_to_synced_lines(wdata, eff_dur)
                if not synced_lines:
                    push_ev(state='error', error='Whisper did not hear any lyrics in this track.')
                    return
                sung_count = sum(1 for l in synced_lines if l.get('text'))
                push_ev(
                    state='done', phase='done', pct=100,
                    lines=synced_lines, synced=True, source=src_lbl,
                    line_count=sung_count, word_count=len(words), gap_count=gap_count,
                    language=wdata.get('language') or '', cached=cached,
                    seconds=float(wdata.get('seconds') or 0),
                )
            else:
                push_ev(phase='aligning', pct=100, message='Aligning lyrics to transcript…')
                ref_tokens = lyrics_sync.whisper_words_to_ref_tokens(words)
                if len(ref_tokens) < 4:
                    push_ev(state='error', error='Whisper did not hear enough words in this track.')
                    return
                al = lyrics_sync.align_lines(plain, ref_tokens, eff_dur)
                pct = round(al['confidence'] * 100)
                if al['confidence'] < 0.28:
                    push_ev(state='error', error=f'Whisper transcript does not match these lyrics ({pct}% words matched).')
                    return
                synced_lines, gap_count = lyrics_sync.build_wave_synced_lines(plain, al['starts'], al['vocal_ends'], eff_dur)
                push_ev(
                    state='done', phase='done', pct=100,
                    lines=synced_lines, synced=True, source=src_lbl,
                    confidence=round(al['confidence'], 4),
                    matched_words=al['matched_words'], total_words=al['total_words'],
                    word_count=len(words), gap_count=gap_count,
                    language=wdata.get('language') or '', cached=cached,
                    seconds=float(wdata.get('seconds') or 0),
                )
        except Exception as e:
            if is_cancelled() or str(e) == 'cancelled':
                push_ev(state='cancelled', message='Cancelled')
            else:
                push_ev(state='error', error=str(e))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    threading.Thread(target=work, daemon=True).start()
    return {'ok': True, 'job_id': job_id, 'id': vid, 'mode': mode, 'model': model}


def cancel_whisper_job(job_id=None):
    with lyr_jobs_lock:
        jid = job_id or _lyr_active_job
        job = lyr_jobs.get(jid) if jid else None
        if not job or job.get('state') != 'running':
            return {'ok': False}
        job['cancelled'] = True
        dl_proc = job.get('dl_proc')
    if dl_proc and dl_proc.poll() is None:
        try: dl_proc.terminate()
        except Exception: pass
    whisper_client.cancel_if_busy(jid)
    return {'ok': True, 'job_id': jid}

# ---------------------------------------------------------------- mixer prefs & export
def mix_pref_for(t):
    if not isinstance(t, dict): return None
    vid = t.get('id')
    mk = dl_meta_key(t.get('title'), _track_artist(t))
    with mix_lock:
        if vid and vid in mix_prefs:
            e = mix_prefs[vid]
            return clean_mix(e.get('mix') if isinstance(e, dict) and 'mix' in e else e)
        if mk:
            for e in mix_prefs.values():
                if isinstance(e, dict) and dl_meta_key(e.get('title'), e.get('artist')) == mk:
                    return clean_mix(e.get('mix') if 'mix' in e else e)
    return None

def save_mix_pref(t, m):
    if not isinstance(t, dict) or not t.get('id'): return None
    cm = clean_mix(m)
    vid = t['id']
    with mix_lock:
        if mix_is_default(cm):
            mix_prefs.pop(vid, None)
        else:
            mix_prefs[vid] = {'mix': cm, 'title': t.get('title') or '', 'artist': _track_artist(t)}
        save(MIX_PREFS, mix_prefs)
    return cm

def clear_mix_pref(t):
    if not isinstance(t, dict): return False
    vid = t.get('id')
    mk = dl_meta_key(t.get('title'), _track_artist(t))
    with mix_lock:
        removed = mix_prefs.pop(vid, None) is not None
        if mk:
            for k in [k for k, e in mix_prefs.items() if isinstance(e, dict) and dl_meta_key(e.get('title'), e.get('artist')) == mk]:
                mix_prefs.pop(k, None); removed = True
        if removed: save(MIX_PREFS, mix_prefs)
    return removed

def rescale_lyrics(lyr, speed=1.0, offset=0.0):
    if not lyr or not lyr.get('lines'): return None
    if not lyr.get('synced'): return lyr
    spd = float(speed or 1.0) or 1.0
    off = float(offset or 0.0)
    lines = []
    for ln in lyr['lines']:
        t = ln.get('t')
        if t is None: continue
        nt = max(0.0, (float(t) - off) / spd)
        lines.append({'t': nt, 'text': ln.get('text') or ''})
    return {'lines': lines, 'synced': True, 'source': lyr.get('source') or 'Local file'}

def export_mix_song(track, mix, new_title='', add_liked=False):
    if not track or not track.get('id'):
        return {'error': 'No track selected'}
    vid = track['id']
    cm = clean_mix(mix)
    new_id = 'mix_%x' % int(time.time() * 1000)
    orig_title = (track.get('title') or vid).strip()
    artist = _track_artist(track).strip()
    title = (new_title or '').strip() or f'{orig_title} (Mix)'
    with dl_lock:
        dl_active[new_id] = {'state': 'downloading', 'pct': 10, 'phase': 'rendering', 'title': title, 'artist': artist}
    if player:
        player.emit_dl({'id': new_id, 'state': 'downloading', 'pct': 10, 'phase': 'rendering', 'title': title, 'artist': artist}, light=True)

    def work():
        import tempfile
        tmp_dir = tempfile.mkdtemp(prefix='wave-mix-', dir=RUN)
        tmp_out = None
        try:
            # 1. Source audio: reuse local copy if available, else fetch via yt-dlp
            src_audio = local_file(vid, track)
            info = {}
            if not src_audio:
                out_tpl = os.path.join(tmp_dir, 'src.%(ext)s')
                args = [YTDLP, '-f', 'bestaudio[ext=m4a]/bestaudio/best', '--no-playlist', '--no-warnings',
                        '--write-info-json', '-o', out_tpl] + JSRT
                ck = os.path.join(RUN, 'cookies.txt')
                if os.path.isfile(ck): args += ['--cookies', ck]
                p_dl = _run(args + ['https://www.youtube.com/watch?v=' + vid], capture_output=True, text=True, timeout=180)
                if p_dl.returncode != 0:
                    raise RuntimeError((p_dl.stderr.strip().splitlines() or ['Download failed'])[-1][:140])
                for fn in os.listdir(tmp_dir):
                    fp = os.path.join(tmp_dir, fn)
                    if fn.endswith('.info.json'):
                        try:
                            with open(fp, encoding='utf-8') as f: info = json.load(f)
                        except Exception: pass
                    elif fn.startswith('src.') and not fn.endswith('.part'):
                        src_audio = fp
            if not src_audio or not os.path.isfile(src_audio):
                raise RuntimeError('Source audio unavailable')

            # 2. Probe sample rate & duration
            sr, src_dur = 44100, float(track.get('dur') or info.get('duration') or 0)
            try:
                pr = _run([FFPROBE, '-v', 'error', '-select_streams', 'a:0',
                           '-show_entries', 'stream=sample_rate:format=duration', '-of', 'json', src_audio],
                          capture_output=True, text=True, timeout=10)
                if pr.returncode == 0:
                    pd = json.loads(pr.stdout)
                    sr_v = (pd.get('streams') or [{}])[0].get('sample_rate')
                    if sr_v: sr = int(sr_v)
                    dur_v = (pd.get('format') or {}).get('duration')
                    if dur_v: src_dur = float(dur_v)
            except Exception:
                pass

            # 3. Fetch & rescale lyrics to match baked speed + offset!
            lyr_raw = None
            try: lyr_raw = get_lyrics_with_prefs(vid, orig_title, artist, src_dur)
            except Exception: pass
            lyr_baked = rescale_lyrics(lyr_raw, speed=cm['speed'] * float((lyr_raw or {}).get('speed') or 1.0), offset=float((lyr_raw or {}).get('offset') or 0.0)) if lyr_raw else None
            lyr_text = format_lrc(lyr_baked).replace('\x00', '') if lyr_baked else ''

            # 4. Cover art
            cover_path = None
            thumb_url = track.get('thumb') or info.get('thumbnail') or ''
            if thumb_url:
                u = re.sub(r'=w\d+-h\d+', '=w800-h800', thumb_url) if ('googleusercontent' in thumb_url or 'ggpht' in thumb_url) else thumb_url
                cover_path = fetch_image(u)

            # 5. Render audio with ffmpeg filter graph
            dest = dl_dest(new_id, title, artist, 'm4a')
            tmp_out = dest + '.tmp.m4a'
            af_list = build_af_list(cm, for_ffmpeg=True, sr=sr)
            album = ((track.get('album') or {}).get('name') if isinstance(track.get('album'), dict) else track.get('album')) or info.get('album') or ''
            alb_art = (track.get('artists') or [{}])[0].get('name') or artist
            meta = {
                'title': title, 'artist': artist, 'album_artist': alb_art, 'album': album,
                'comment': f'Mixed in wave from https://music.youtube.com/watch?v={vid}',
            }
            if lyr_text and len(lyr_text) < 100000: meta['lyrics'] = lyr_text

            def build_cmd(with_cover):
                cmd = [FFMPEG, '-y', '-v', 'error', '-i', src_audio]
                if with_cover: cmd += ['-i', cover_path, '-map', '0:a:0', '-map', '1:v:0']
                else: cmd += ['-map', '0:a:0']
                if af_list: cmd += ['-af', ','.join(af_list)]
                cmd += ['-c:a', 'aac', '-b:a', '256k']
                if with_cover: cmd += ['-c:v', 'mjpeg', '-disposition:v:0', 'attached_pic']
                cmd += ['-movflags', '+faststart']
                for mk, mv in meta.items():
                    if mv: cmd += ['-metadata', f'{mk}={mv}']
                cmd.append(tmp_out)
                return cmd

            has_cover = bool(cover_path and os.path.isfile(cover_path))
            r = _run(build_cmd(has_cover), capture_output=True, text=True, timeout=300)
            if r.returncode != 0 and has_cover:
                r = _run(build_cmd(False), capture_output=True, text=True, timeout=300)
            if r.returncode != 0:
                raise RuntimeError((r.stderr.strip().splitlines() or ['ffmpeg mix failed'])[-1][:140])

            os.replace(tmp_out, dest)
            tmp_out = None
            new_dur = int(round(src_dur / cm['speed'])) if src_dur else int(track.get('dur') or 0)
            fsize = os.path.getsize(dest) if os.path.isfile(dest) else 0
            now_ts = int(time.time())
            alb_obj = track.get('album') if isinstance(track.get('album'), dict) else ({'name': album} if album else None)
            entry = {
                'path': dest, 'at': now_ts, 'title': title, 'artist': artist,
                'artists': track.get('artists'), 'album': alb_obj,
                'dur': new_dur, 'thumb': track.get('thumb') or info.get('thumbnail') or '',
                'wide': bool(track.get('wide')), 'size': fsize, 'local_only': True,
            }
            with dl_lock:
                downloads[new_id] = entry
                save(DOWNLOADS, downloads)
                dl_active.pop(new_id, None)
            if add_liked:
                with lib_lock:
                    lt = clean_track({'id': new_id, 'title': title, 'artist': artist, 'artists': track.get('artists'),
                                      'album': alb_obj, 'dur': new_dur, 'thumb': entry['thumb'], 'wide': entry['wide'], 'added': now_ts})
                    if not any(x['id'] == new_id for x in library['liked']):
                        library['liked'].insert(0, lt)
                        save(LIB, library)
            payload = _dl_entry_payload(new_id, dest, entry)
            payload['exported'] = True
            if player: player.emit_dl(payload)
        except Exception as e:
            with dl_lock: dl_active.pop(new_id, None)
            if tmp_out and os.path.exists(tmp_out):
                try: os.unlink(tmp_out)
                except OSError: pass
            if player: player.emit_dl({'id': new_id, 'state': 'error', 'error': str(e), 'title': title, 'artist': artist})
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    threading.Thread(target=work, daemon=True).start()
    return {'ok': True, 'id': new_id, 'title': title}

# ---------------------------------------------------------------- listening stats
def record_stat(t, sec=0.0, play=False):
    if not t or not t.get('id'): return
    vid = t['id']
    sec = max(0.0, float(sec or 0.0))
    now = int(time.time())
    lt = time.localtime(now)
    day = time.strftime('%Y-%m-%d', lt)
    hr = lt.tm_hour
    title = (t.get('title') or vid).strip()
    art_list = [a for a in (t.get('artists') or []) if a.get('name')]
    artist = ', '.join(a['name'] for a in art_list) if art_list else (t.get('artist') or '').strip()
    alb = t.get('album') if isinstance(t.get('album'), dict) else ({'name': t['album']} if t.get('album') else None)

    with stats_lock:
        stats['total_sec'] = round(float(stats.get('total_sec') or 0) + sec, 1)
        if play: stats['total_plays'] = int(stats.get('total_plays') or 0) + 1

        tr = stats['tracks'].get(vid)
        if not tr:
            tr = {'id': vid, 'title': title, 'artist': artist, 'artists': art_list or None,
                  'album': alb, 'thumb': t.get('thumb') or '', 'wide': bool(t.get('wide')),
                  'dur': int(t.get('dur') or 0), 'plays': 0, 'sec': 0.0, 'first': now, 'last': now}
            stats['tracks'][vid] = tr
        else:
            if t.get('thumb'): tr['thumb'] = t['thumb']
            if t.get('dur'): tr['dur'] = int(t['dur'])
            if alb and not tr.get('album'): tr['album'] = alb
            if art_list and not tr.get('artists'): tr['artists'] = art_list
            tr['last'] = now
        tr['sec'] = round(float(tr.get('sec') or 0) + sec, 1)
        if play: tr['plays'] = int(tr.get('plays') or 0) + 1

        names = art_list if art_list else ([{'name': artist, 'id': None}] if artist else [])
        for a in names:
            aname = a['name'].strip()
            ak = aname.lower()
            if not ak: continue
            ae = stats['artists'].get(ak)
            if not ae:
                ae = {'name': aname, 'id': a.get('id'), 'plays': 0, 'sec': 0.0, 'last': now, 'thumb': t.get('thumb') or ''}
                stats['artists'][ak] = ae
            else:
                if a.get('id') and not ae.get('id'): ae['id'] = a['id']
                if t.get('thumb') and not ae.get('thumb'): ae['thumb'] = t['thumb']
                ae['last'] = now
            ae['sec'] = round(float(ae.get('sec') or 0) + sec, 1)
            if play: ae['plays'] = int(ae.get('plays') or 0) + 1

        if alb and alb.get('name'):
            alk = alb.get('id') or (alb['name'].strip().lower() + '::' + artist.lower())
            albe = stats['albums'].get(alk)
            if not albe:
                albe = {'id': alb.get('id'), 'name': alb['name'], 'artist': artist, 'thumb': t.get('thumb') or '',
                        'plays': 0, 'sec': 0.0, 'last': now}
                stats['albums'][alk] = albe
            else:
                if t.get('thumb'): albe['thumb'] = t['thumb']
                albe['last'] = now
            albe['sec'] = round(float(albe.get('sec') or 0) + sec, 1)
            if play: albe['plays'] = int(albe.get('plays') or 0) + 1

        d = stats['daily'].setdefault(day, {'sec': 0.0, 'plays': 0})
        d['sec'] = round(float(d.get('sec') or 0) + sec, 1)
        if play: d['plays'] = int(d.get('plays') or 0) + 1
        stats['hours'][hr] = round(float(stats['hours'][hr]) + sec, 1)

        evs = stats['events']
        if evs and evs[-1].get('id') == vid and now - evs[-1].get('ts', 0) < 300 and not (play and evs[-1].get('play')):
            evs[-1]['sec'] = round(float(evs[-1].get('sec') or 0) + sec, 1)
            if play: evs[-1]['play'] = True
            evs[-1]['ts'] = now
        else:
            evs.append({'ts': now, 'id': vid, 'sec': round(sec, 1), 'play': bool(play)})
            if len(evs) > 5000: del evs[:-5000]
        save(STATS, stats)

def build_stats(rng='all'):
    import datetime
    with stats_lock:
        st = json.loads(json.dumps(stats))
    today = datetime.date.today()
    days_map = st.get('daily') or {}
    # Streak (consecutive days up to today or yesterday)
    streak = 0
    cur = today if (days_map.get(today.isoformat(), {}).get('sec', 0) >= 10) else (today - datetime.timedelta(days=1))
    while days_map.get(cur.isoformat(), {}).get('sec', 0) >= 10:
        streak += 1; cur -= datetime.timedelta(days=1)

    # Last 14 days activity chart
    daily_14 = []
    for i in range(13, -1, -1):
        d = today - datetime.timedelta(days=i)
        ds = d.isoformat()
        v = days_map.get(ds) or {}
        daily_14.append({'day': ds, 'lbl': d.strftime('%a')[0], 'full': d.strftime('%b %d'), 'sec': round(float(v.get('sec') or 0)), 'plays': int(v.get('plays') or 0)})

    tracks_map = st.get('tracks') or {}
    if rng in ('7d', '30d'):
        days_n = 7 if rng == '7d' else 30
        cutoff = int(time.time()) - days_n * 86400
        tr_agg, ar_agg, al_agg = {}, {}, {}
        tot_sec, tot_plays = 0.0, 0
        hours = [0.0] * 24
        for ev in st.get('events') or []:
            if (ev.get('ts') or 0) < cutoff: continue
            s = float(ev.get('sec') or 0)
            pl = 1 if ev.get('play') else 0
            tot_sec += s; tot_plays += pl
            hours[time.localtime(ev['ts']).tm_hour] += s
            vid = ev.get('id')
            base = tracks_map.get(vid)
            if not base: continue
            te = tr_agg.setdefault(vid, {**base, 'sec': 0.0, 'plays': 0})
            te['sec'] += s; te['plays'] += pl
            names = base.get('artists') or ([{'name': base['artist'], 'id': None}] if base.get('artist') else [])
            for a in names:
                ak = (a.get('name') or '').strip().lower()
                if not ak: continue
                ae = ar_agg.setdefault(ak, {'name': a['name'], 'id': a.get('id'), 'thumb': base.get('thumb') or '', 'sec': 0.0, 'plays': 0})
                ae['sec'] += s; ae['plays'] += pl
            alb = base.get('album')
            if isinstance(alb, dict) and alb.get('name'):
                alk = alb.get('id') or (alb['name'].lower() + '::' + (base.get('artist') or '').lower())
                ale = al_agg.setdefault(alk, {'id': alb.get('id'), 'name': alb['name'], 'artist': base.get('artist') or '', 'thumb': base.get('thumb') or '', 'sec': 0.0, 'plays': 0})
                ale['sec'] += s; ale['plays'] += pl
        tr_list = list(tr_agg.values()); ar_list = list(ar_agg.values()); al_list = list(al_agg.values())
    else:
        tot_sec = float(st.get('total_sec') or 0)
        tot_plays = int(st.get('total_plays') or 0)
        hours = [float(x) for x in (st.get('hours') or [0] * 24)]
        tr_list = list(tracks_map.values())
        ar_list = list((st.get('artists') or {}).values())
        al_list = list((st.get('albums') or {}).values())

    top_tracks = sorted(tr_list, key=lambda x: (x.get('sec', 0), x.get('plays', 0)), reverse=True)[:25]
    top_artists = sorted(ar_list, key=lambda x: (x.get('sec', 0), x.get('plays', 0)), reverse=True)[:12]
    top_albums = sorted(al_list, key=lambda x: (x.get('sec', 0), x.get('plays', 0)), reverse=True)[:12]
    peak_hr = max(range(24), key=lambda h: hours[h]) if any(hours) else None
    return {
        'range': rng, 'total_sec': round(tot_sec), 'total_plays': tot_plays,
        'unique_tracks': len(tr_list), 'unique_artists': len(ar_list),
        'streak': streak, 'peak_hour': peak_hr, 'daily': daily_14,
        'top_tracks': top_tracks, 'top_artists': top_artists, 'top_albums': top_albums,
    }

# ---------------------------------------------------------------- auto-update (wave + yt-dlp + ytmusicapi)
UPD_STATE_FILE = os.path.join(_CACHE_BASE, 'update_state.json')
_upd_lock = threading.Lock()
_upd_state = {
    'checking': False, 'app_updated': False, 'app_commit': '', 'app_msg': '',
    'ytdlp_updated': False, 'ytdlp_ver': '', 'dirty': False, 'healed': False,
    'last_check': 0, 'error': None,
}

def _in_venv():
    return sys.prefix != getattr(sys, 'base_prefix', sys.prefix)

def _git_bin():
    return _find_bin('git', None)

def _current_commit():
    git = _git_bin()
    if not git or not os.path.isdir(os.path.join(HERE, '.git')):
        return ''
    try:
        r = _run([git, '-C', HERE, 'rev-parse', '--short', 'HEAD'], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() if r.returncode == 0 else ''
    except Exception:
        return ''

def _ytdlp_version():
    try:
        r = _run([YTDLP, '--version'], capture_output=True, text=True, timeout=6)
        return r.stdout.strip().splitlines()[0] if r.returncode == 0 and r.stdout.strip() else ''
    except Exception:
        return ''

def update_status():
    if not _upd_state['app_commit']:
        _upd_state['app_commit'] = _current_commit()
    if not _upd_state['ytdlp_ver']:
        _upd_state['ytdlp_ver'] = _ytdlp_version()
    return dict(_upd_state)

def run_update_check(manual=False, heal_ytdlp=False):
    """Silently check & apply yt-dlp/ytmusicapi upgrades and clean fast-forward git updates."""
    if not _upd_lock.acquire(blocking=False):
        return False
    changed_any = False
    try:
        _upd_state.update(checking=True, error=None)
        persisted = load(UPD_STATE_FILE, {})
        now = time.time()
        last_pip = float(persisted.get('last_pip') or 0)
        last_app = float(persisted.get('last_app') or 0)

        # 1. Upgrade yt-dlp + ytmusicapi (at most once per 24h unless manual/heal)
        if manual or heal_ytdlp or now - last_pip >= 86400:
            before_ver = _ytdlp_version()
            venv_dir = os.path.dirname(os.path.abspath(sys.executable))
            ytdlp_abs = os.path.abspath(YTDLP) if os.path.isfile(YTDLP) else ''
            ytdlp_in_venv = bool(ytdlp_abs and ytdlp_abs.startswith(venv_dir))
            ok_any = False
            if _in_venv():
                pkgs = ['ytmusicapi']
                if IS_WIN or ytdlp_in_venv:
                    pkgs.insert(0, 'yt-dlp')
                try:
                    r = _run([sys.executable, '-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', '--upgrade'] + pkgs,
                             capture_output=True, text=True, timeout=90)
                    if r.returncode == 0:
                        ok_any = True
                    elif manual:
                        _upd_state['error'] = (r.stderr or 'pip upgrade failed').strip().splitlines()[-1][:140]
                except Exception as e:
                    if manual:
                        _upd_state['error'] = str(e)[:140]
            # On Linux, if yt-dlp is a user-writable standalone binary (e.g. ~/.local/bin/yt-dlp), self-update it with -U
            if not IS_WIN and ytdlp_abs and not ytdlp_in_venv and os.access(ytdlp_abs, os.W_OK):
                try:
                    r = _run([YTDLP, '-U'], capture_output=True, text=True, timeout=90)
                    if r.returncode == 0:
                        ok_any = True
                except Exception:
                    pass
            if ok_any:
                persisted['last_pip'] = now
                after_ver = _ytdlp_version()
                _upd_state['ytdlp_ver'] = after_ver or before_ver
                if before_ver and after_ver and after_ver != before_ver:
                    _upd_state['ytdlp_updated'] = True
                    changed_any = True
                    if globals().get('player'):
                        player.urls.clear()

        # 2. Fast-forward wave repo from origin/main if clean (at most once per 6h unless manual)
        git = _git_bin()
        if not heal_ytdlp and git and os.path.isdir(os.path.join(HERE, '.git')) and (manual or now - last_app >= 21600):
            try:
                st_r = _run([git, '-C', HERE, 'status', '--porcelain', '-uno'], capture_output=True, text=True, timeout=8)
                dirty = bool(st_r.returncode == 0 and st_r.stdout.strip())
                _upd_state['dirty'] = dirty
                if not dirty:
                    br = _run([git, '-C', HERE, 'rev-parse', '--abbrev-ref', 'HEAD'], capture_output=True, text=True, timeout=5)
                    branch = (br.stdout or '').strip()
                    if br.returncode == 0 and branch and branch != 'HEAD':
                        fr = _run([git, '-C', HERE, 'fetch', '--quiet', 'origin', branch], capture_output=True, text=True, timeout=25)
                        if fr.returncode == 0:
                            persisted['last_app'] = now
                            cnt = _run([git, '-C', HERE, 'rev-list', '--count', f'HEAD..origin/{branch}'], capture_output=True, text=True, timeout=5)
                            behind = int((cnt.stdout or '0').strip() or 0) if cnt.returncode == 0 else 0
                            if behind > 0:
                                old_head = _current_commit()
                                pr = _run([git, '-C', HERE, 'pull', '--ff-only', '--quiet', 'origin', branch], capture_output=True, text=True, timeout=25)
                                if pr.returncode == 0:
                                    new_head = _current_commit()
                                    log_r = _run([git, '-C', HERE, 'log', '-1', '--format=%s'], capture_output=True, text=True, timeout=5)
                                    # Re-install requirements if they changed
                                    if _in_venv() and old_head:
                                        dr = _run([git, '-C', HERE, 'diff', '--name-only', f'{old_head}..HEAD'], capture_output=True, text=True, timeout=5)
                                        changed_files = set((dr.stdout or '').splitlines())
                                        req_args = []
                                        if 'requirements.txt' in changed_files:
                                            req_args += ['-r', os.path.join(HERE, 'requirements.txt')]
                                        if IS_WIN and 'requirements-win.txt' in changed_files:
                                            req_args += ['-r', os.path.join(HERE, 'requirements-win.txt')]
                                        if req_args:
                                            _run([sys.executable, '-m', 'pip', 'install', '--quiet', '--disable-pip-version-check'] + req_args,
                                                 capture_output=True, text=True, timeout=120)
                                    _upd_state['app_updated'] = True
                                    _upd_state['app_commit'] = new_head
                                    _upd_state['app_msg'] = (log_r.stdout or '').strip()[:120]
                                    changed_any = True
                                elif manual:
                                    _upd_state['error'] = (pr.stderr or 'git pull failed').strip().splitlines()[-1][:140]
            except Exception as e:
                if manual:
                    _upd_state['error'] = str(e)[:140]

        _upd_state['last_check'] = int(now)
        try: save(UPD_STATE_FILE, persisted)
        except Exception: pass
    finally:
        _upd_state['checking'] = False
        _upd_lock.release()
    if globals().get('player') and (manual or changed_any):
        player.emit_upd(update_status())
    return changed_any

def _update_loop():
    time.sleep(8)
    while True:
        if settings.get('auto_update', True):
            try: run_update_check(manual=False)
            except Exception as e: print('auto-update check failed:', e, file=sys.stderr)
        time.sleep(6 * 3600)

def restart_app():
    """Launch a fresh instance of wave and quit the current one."""
    try: os.unlink(os.path.join(RUN, 'port'))
    except OSError: pass
    exe = sys.executable
    if IS_WIN:
        pyw = os.path.join(os.path.dirname(exe), 'pythonw.exe')
        if os.path.isfile(pyw) and '--dev' not in sys.argv and '--browser' not in sys.argv:
            exe = pyw
    args = [exe, os.path.join(HERE, 'wave.py'), '--new-instance'] + [a for a in sys.argv[1:] if a != '--new-instance']
    def _go():
        time.sleep(0.25)
        try:
            if IS_WIN:
                subprocess.Popen(args, cwd=HERE, creationflags=0x00000008 | SUBPROC_FLAGS)  # DETACHED_PROCESS
            else:
                subprocess.Popen(args, cwd=HERE, start_new_session=True)
        except Exception as e:
            print('restart spawn failed:', e, file=sys.stderr)
            return
        if QUIT_APP: QUIT_APP()
        else:
            try: player.quit()
            except Exception: pass
            os._exit(0)
    threading.Thread(target=_go, daemon=True).start()

# ---------------------------------------------------------------- sign-in
LOGIN_WINDOW = None   # set by the desktop front end
QUIT_APP = None
PICK_FOLDER = None
RAISE_WINDOW = None
WINDOW_MODE = None
DESKTOP_MODE = False

SIGNIN_URL = (
    'https://accounts.google.com/ServiceLogin?service=youtube&continue='
    + urllib.parse.quote('https://www.youtube.com/signin?action_handle_signin=true&next=https%3A%2F%2Fmusic.youtube.com%2F')
)

_pending_login = {'data': None}  # {'cookies': dict, 'source': str, 'accounts': list} when sign-in finds multiple accounts
_browser_login = {'token': 0, 'active': False, 'browser': None, 'error': None}
_auth_seq = 0

def open_external_url(url):
    if open_path(url):
        return True
    import webbrowser
    return bool(webbrowser.open(url))

def cancel_browser_login():
    _browser_login['token'] += 1
    _browser_login['active'] = False
    _browser_login['error'] = None

def start_browser_login():
    _pending_login['data'] = None
    _browser_login['token'] += 1
    tok = _browser_login['token']
    defb = auth.default_browser()
    bname = (defb or {}).get('name') or 'your default browser'
    _browser_login.update(active=True, browser=bname, error=None)

    baseline = {}
    for p in auth.all_profiles():
        try:
            has_auth, _, fp = auth.profile_state(p['id'])
            baseline[p['id']] = (has_auth, fp)
        except Exception:
            pass

    if not open_external_url(SIGNIN_URL):
        _browser_login.update(active=False, error='Could not open your default browser.')
        raise RuntimeError('Could not open your default browser.')

    def watch():
        deadline = time.monotonic() + 300
        while _browser_login['token'] == tok and _browser_login['active'] and time.monotonic() < deadline:
            time.sleep(1.2)
            if _browser_login['token'] != tok or not _browser_login['active']:
                return
            for p in auth.all_profiles():
                if _browser_login['token'] != tok or not _browser_login['active']:
                    return
                try:
                    has_auth, ck, fp = auth.profile_state(p['id'])
                except Exception:
                    continue
                if not has_auth:
                    continue
                prev = baseline.get(p['id'])
                if prev is not None and prev[0] and prev[1] == fp:
                    continue
                # New or updated YouTube login detected in this browser profile
                try:
                    accts = ytm.list_accounts(ck)
                    if _browser_login['token'] != tok or not _browser_login['active']:
                        return
                    if len(accts) > 1:
                        _pending_login['data'] = {'cookies': ck, 'source': p['id'], 'accounts': accts}
                    elif len(accts) == 1:
                        finish_login(ck, p['id'], accts[0]['authuser'], accts[0].get('page_id'), accts[0])
                    else:
                        finish_login(ck, p['id'])
                    _browser_login['active'] = False
                    return
                except Exception as e:
                    print('browser sign-in check failed:', e, file=sys.stderr)
                    # Keep watching in case cookies were still mid-write
                    baseline[p['id']] = (True, fp)
        if _browser_login['token'] == tok:
            _browser_login['active'] = False

    threading.Thread(target=watch, daemon=True).start()
    return {'ok': True, 'browser': bname}

def auth_state():
    d = auth.load()
    st = {'signedIn': bool(d and d.get('cookies')), 'account': (d or {}).get('account'),
          'source': (d or {}).get('source'), 'authuser': (d or {}).get('authuser', '0'),
          'pageId': (d or {}).get('page_id'), 'seq': _auth_seq}
    if _pending_login['data']:
        st['pendingAccounts'] = _pending_login['data']['accounts']
    if _browser_login['active'] or _browser_login['error']:
        st['browserLogin'] = {'active': _browser_login['active'], 'browser': _browser_login['browser'],
                              'error': _browser_login['error']}
    return st

def finish_login(ck, source, authuser='0', page_id=None, acct_hint=None):
    global _auth_seq
    if not ck.get('SAPISID'): raise RuntimeError('That browser is not signed in to YouTube')
    au = str(authuser if authuser is not None else '0')
    pid = str(page_id) if page_id else None
    ytm.set_auth(auth.headers(ck, au, pid), user=pid)
    try:
        acct = ytm.account()
    except Exception as e:
        if acct_hint and acct_hint.get('name'):
            acct = {'name': acct_hint.get('name'), 'handle': acct_hint.get('handle'), 'photo': acct_hint.get('photo')}
        else:
            ytm.set_auth(None)
            raise RuntimeError(f'YouTube rejected the login ({e})')
    cancel_browser_login()
    _pending_login['data'] = None
    _auth_seq += 1
    d = auth.save(ck, source, acct, authuser=au, page_id=pid)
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
        if p in ('/moonglass.css', '/icon.png'):
            with open(os.path.join(HERE, p[1:]), 'rb') as f:
                return self.send(200, f.read(), 'text/css' if p.endswith('.css') else 'image/png')
        if p.startswith('/shell/') and p[7:] in SHELL_ICONS:
            base = os.environ.get('XDG_DATA_HOME') or os.path.expanduser('~/.local/share')
            icon = os.path.join(base, 'icons', 'MoonglassAero', SHELL_ICONS[p[7:]] + '.png')
            if os.path.isfile(icon):
                with open(icon, 'rb') as f:
                    return self.send(200, f.read(), 'image/png')
            return self.send(404, b'')
        if p == '/user.css':
            css = open(USERCSS, encoding='utf-8').read() if os.path.exists(USERCSS) else ''
            return self.send(200, css, 'text/css')
        if p == '/api/init':
            with lib_lock: lib = json.loads(json.dumps(library))
            return self.send(200, {'settings': settings, 'library': lib, 'player': player.state(), 'downloads': dl_all_status(), 'usercss': USERCSS, 'auth': auth_state(), 'desktop': DESKTOP_MODE, 'platform': sys.platform, 'confDir': CONF})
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
                      'radio': lambda: ytm.radio(q['id']), 'lyrics': lambda: get_lyrics_with_prefs(q['id'], q.get('title', ''), q.get('artist', ''), q.get('dur', '0')),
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
        if p == '/api/update':
            return self.send(200, update_status())
        if p == '/api/stats':
            return self.send(200, build_stats(q.get('range', 'all')))
        if p == '/api/auth':
            st = auth_state()
            if q.get('sources'):
                st['sources'] = auth.sources()
                st['defaultBrowser'] = auth.default_browser()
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
                if light and q and q[-1][1] and not q[-1][0].get('dl_ev') and not st.get('dl_ev') and not q[-1][0].get('lyr_ev') and not st.get('lyr_ev'): q[-1] = (st, True)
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
                if act == 'accounts':
                    src = a.get('source')
                    if src:
                        ck = auth.cookies_from_source(src)
                    else:
                        d = auth.refresh() or auth.load()
                        if not d or not d.get('cookies'): return self.send(200, {'accounts': []})
                        ck, src = d['cookies'], d.get('source')
                    return self.send(200, {'accounts': ytm.list_accounts(ck), 'source': src})
                if act == 'import':
                    ck = auth.cookies_from_source(a['source'])
                    if not ck.get('SAPISID'): raise RuntimeError('That browser is not signed in to YouTube')
                    if 'authuser' not in a:
                        accts = ytm.list_accounts(ck)
                        if len(accts) > 1:
                            return self.send(200, {'choose': True, 'accounts': accts, 'source': a['source']})
                        if len(accts) == 1:
                            c0 = accts[0]
                            return self.send(200, finish_login(ck, a['source'], c0['authuser'], c0.get('page_id'), c0))
                    return self.send(200, finish_login(ck, a['source'], a.get('authuser', '0'), a.get('page_id'), a.get('account')))
                if act == 'switch':
                    d = auth.refresh() or auth.load()
                    if not d or not d.get('cookies'): raise RuntimeError('Not signed in')
                    return self.send(200, finish_login(d['cookies'], d.get('source'), a.get('authuser', '0'), a.get('page_id'), a.get('account')))
                if act == 'complete_window':
                    pl = _pending_login['data']
                    if not pl: raise RuntimeError('No pending sign-in found')
                    return self.send(200, finish_login(pl['cookies'], pl['source'], a.get('authuser', '0'), a.get('page_id'), a.get('account')))
                if act == 'browser':
                    return self.send(200, start_browser_login())
                if act == 'cancel':
                    cancel_browser_login()
                    return self.send(200, {'ok': True})
                if act == 'window':
                    if not LOGIN_WINDOW: return self.send(200, {'error': 'The sign-in window needs the desktop app.'})
                    cancel_browser_login()
                    _pending_login['data'] = None
                    LOGIN_WINDOW()
                    return self.send(200, {'ok': True})
                if act == 'logout':
                    cancel_browser_login()
                    _pending_login['data'] = None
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
        if p == '/api/download':
            op = a.get('op', 'start')
            if op == 'start':
                return self.send(200, start_download(a.get('track') or player.current(), force=bool(a.get('force'))))
            if op == 'batch':
                tracks = a.get('tracks') or []
                force = bool(a.get('force'))
                queued = 0
                for t in tracks:
                    if not isinstance(t, dict) or not t.get('id'): continue
                    if not force and local_file(t['id'], t): continue
                    start_download(t, force=force)
                    queued += 1
                return self.send(200, {'ok': True, 'queued': queued})
            if op == 'delete':
                return self.send(200, {'ok': delete_download(a.get('id'), a.get('track'))})
            if op == 'delete_batch':
                tracks = a.get('tracks') or []
                removed = 0
                for t in tracks:
                    if isinstance(t, dict) and t.get('id') and delete_download(t['id'], t): removed += 1
                return self.send(200, {'ok': True, 'removed': removed})
            if op == 'open_dir':
                d = download_dir()
                open_path(d)
                return self.send(200, {'ok': True, 'dir': d})
            if op == 'pick_dir':
                if not PICK_FOLDER:
                    return self.send(200, {'error': 'Folder picker needs the desktop app. Type the path directly.'})
                chosen = PICK_FOLDER(download_dir())
                if chosen:
                    home = os.path.expanduser('~')
                    disp = '~' + chosen[len(home):] if chosen == home or chosen.startswith(home + os.sep) else chosen
                    settings['download_dir'] = disp
                    save(SETTINGS, settings)
                    return self.send(200, {'ok': True, 'dir': disp, 'settings': settings})
                return self.send(200, {'ok': False})
            return self.send(400, {'error': 'op'})
        if p == '/api/lyrics':
            op = a.get('op')
            vid = a.get('id') or ''
            if op == 'offset' and vid:
                off = max(-30.0, min(30.0, round(float(a.get('offset') or 0), 2)))
                with lyr_lock:
                    pref = lyr_prefs.setdefault(vid, {})
                    if abs(off) < 0.01: pref.pop('offset', None)
                    else: pref['offset'] = off
                    if not pref: lyr_prefs.pop(vid, None)
                    save(LYR_PREFS, lyr_prefs)
                return self.send(200, {'ok': True, 'offset': 0.0 if abs(off) < 0.01 else off})
            if op == 'speed' and vid:
                spd = max(0.5, min(2.0, round(float(a.get('speed') or 1.0), 2)))
                with lyr_lock:
                    pref = lyr_prefs.setdefault(vid, {})
                    if abs(spd - 1.0) < 0.005: pref.pop('speed', None)
                    else: pref['speed'] = spd
                    if not pref: lyr_prefs.pop(vid, None)
                    save(LYR_PREFS, lyr_prefs)
                return self.send(200, {'ok': True, 'speed': 1.0 if abs(spd - 1.0) < 0.005 else spd})
            if op == 'search':
                try:
                    cands = lyrics_search(vid, a.get('title', ''), a.get('artist', ''), a.get('dur', 0), a.get('q', ''))
                    return self.send(200, {'ok': True, 'items': cands})
                except Exception as e:
                    return self.send(200, {'error': str(e), 'items': []})
            if op == 'select' and vid:
                data = a.get('data')
                if not isinstance(data, dict) or not data.get('lines'):
                    return self.send(400, {'error': 'bad lyrics'})
                clean_d = {'lines': data['lines'], 'synced': bool(data.get('synced')), 'source': data.get('source') or 'LRCLIB'}
                with lyr_lock:
                    pref = lyr_prefs.setdefault(vid, {})
                    pref['override'] = clean_d
                    if 'speed' in a and a['speed'] is not None:
                        spd = max(0.5, min(2.0, round(float(a['speed']), 2)))
                        if abs(spd - 1.0) < 0.005: pref.pop('speed', None)
                        else: pref['speed'] = spd
                    off = float(pref.get('offset') or 0)
                    spd = float(pref.get('speed') or 1.0)
                    save(LYR_PREFS, lyr_prefs)
                return self.send(200, {'ok': True, 'data': {**clean_d, 'offset': off, 'speed': spd}})
            if op == 'save' and vid:
                import lyrics_sync
                if isinstance(a.get('raw'), str):
                    clean_d = lyrics_sync.parse_user_lyrics(a['raw'])
                    if not clean_d:
                        return self.send(200, {'ok': False, 'error': 'Lyrics cannot be empty.'})
                    if a.get('source'):
                        clean_d['source'] = str(a['source'])
                else:
                    raw_lines = a.get('lines')
                    if not isinstance(raw_lines, list) or not raw_lines:
                        return self.send(200, {'ok': False, 'error': 'No lyric lines to save.'})
                    synced = bool(a.get('synced'))
                    norm = []
                    for ln in raw_lines:
                        if not isinstance(ln, dict): continue
                        t_val = ln.get('t')
                        txt = str(ln.get('text') or '').strip()
                        if t_val is not None:
                            try: t_val = max(0.0, round(float(t_val), 2))
                            except (TypeError, ValueError): t_val = None
                        if synced and t_val is None and not txt:
                            continue
                        norm.append({'t': t_val, 'text': txt})
                    if not norm:
                        return self.send(200, {'ok': False, 'error': 'No valid lyric lines to save.'})
                    if synced:
                        has_any_t = any(l['t'] is not None for l in norm)
                        synced = has_any_t
                        if synced:
                            norm = [l for l in norm if l['t'] is not None]
                            norm.sort(key=lambda x: x['t'])
                    clean_d = {'lines': norm, 'synced': synced, 'source': str(a.get('source') or 'Custom')}
                saved = _save_lyrics_override(vid, clean_d, reset_timing=not bool(a.get('keep_timing')))
                return self.send(200, {'ok': True, 'data': saved})
            if op == 'whisper_status':
                st = whisper_client.status()
                with lyr_jobs_lock:
                    act = lyr_jobs.get(_lyr_active_job) if _lyr_active_job else None
                    if act and act.get('state') == 'running':
                        st['active_job'] = {k: v for k, v in act.items() if k not in ('cancelled', 'dl_proc')}
                    else:
                        st['active_job'] = None
                return self.send(200, {'ok': True, **st})
            if op == 'autosync_timed':
                try:
                    return self.send(200, autosync_timed_lyrics(a))
                except Exception as e:
                    return self.send(200, {'ok': False, 'error': str(e)})
            if op == 'whisper_start':
                try:
                    return self.send(200, start_whisper_job(a))
                except Exception as e:
                    return self.send(200, {'ok': False, 'error': str(e)})
            if op == 'whisper_cancel':
                return self.send(200, cancel_whisper_job(a.get('job_id')))
            if op == 'job_status':
                jid = a.get('job_id') or _lyr_active_job
                with lyr_jobs_lock:
                    j = lyr_jobs.get(jid) if jid else None
                    snap = {k: v for k, v in j.items() if k not in ('cancelled', 'dl_proc')} if j else None
                return self.send(200, {'ok': True, 'job': snap})
            if op == 'reset' and vid:
                with lyr_lock:
                    lyr_prefs.pop(vid, None)
                    save(LYR_PREFS, lyr_prefs)
                return self.send(200, {'ok': True})
            return self.send(400, {'error': 'op'})
        if p == '/api/stats':
            if a.get('op') == 'reset':
                with stats_lock:
                    stats.clear(); stats.update(_blank_stats())
                    save(STATS, stats)
                return self.send(200, {'ok': True})
            return self.send(400, {'error': 'op'})
        if p == '/api/mixer':
            op = a.get('op', 'set')
            if op == 'set':
                player.set_mix(a.get('mix') or {}, is_base=not bool(a.get('temp')))
                return self.send(200, {'ok': True, 'mix': player.mix})
            if op == 'reset':
                player.set_mix(MIX_DEFAULTS, is_base=True)
                return self.send(200, {'ok': True, 'mix': player.mix})
            if op == 'save_song':
                t = a.get('track') or player.current()
                if not t: return self.send(400, {'error': 'No track playing'})
                cm = save_mix_pref(t, a.get('mix') or player.mix)
                player.base_mix = clean_mix(None)
                player.apply_mix(cm)
                return self.send(200, {'ok': True, 'mix': cm, 'mix_saved': not mix_is_default(cm)})
            if op == 'clear_song':
                t = a.get('track') or player.current()
                if t: clear_mix_pref(t)
                player.apply_mix(player.base_mix)
                return self.send(200, {'ok': True, 'mix': player.mix, 'mix_saved': False})
            if op == 'export':
                t = a.get('track') or player.current()
                return self.send(200, export_mix_song(t, a.get('mix') or player.mix, a.get('title', ''), bool(a.get('add_liked'))))
            return self.send(400, {'error': 'op'})
        if p == '/api/update':
            op = a.get('op', 'check')
            if op == 'check':
                threading.Thread(target=run_update_check, kwargs={'manual': True}, daemon=True).start()
                return self.send(200, {'ok': True, **update_status()})
            if op == 'restart':
                restart_app()
                return self.send(200, {'ok': True})
            return self.send(400, {'error': 'op'})
        if p == '/api/raise':
            if RAISE_WINDOW: RAISE_WINDOW()
            return self.send(200, {'ok': True})
        if p == '/api/window':
            if WINDOW_MODE: WINDOW_MODE(str(a.get('mode') or ''))
            return self.send(200, {'ok': True})
        if p == '/api/quit':
            self.send(200, {'ok': True})
            if QUIT_APP: QUIT_APP()
            else: threading.Timer(.2, lambda: (player.quit(), os._exit(0))).start()
            return
        if p == '/api/usercss':
            if not os.path.exists(USERCSS):
                with open(USERCSS, 'w', encoding='utf-8') as f:
                    f.write('/* wave custom CSS: loaded after the built-in theme. Reopen wave or press Ctrl+R to apply. */\n')
            open_path(USERCSS)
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

def _hypr_client():
    if not os.environ.get('HYPRLAND_INSTANCE_SIGNATURE'):
        return None
    try:
        r = subprocess.run(['hyprctl', 'clients', '-j'], capture_output=True, text=True, timeout=2)
        if r.returncode != 0:
            return None
        for c in json.loads(r.stdout or '[]'):
            if c.get('pid') == os.getpid():
                return c
    except Exception:
        pass
    return None

def _hypr_dispatch(lua_cmd, legacy_cmd=None):
    try:
        r = subprocess.run(['hyprctl', 'dispatch', lua_cmd], capture_output=True, text=True, timeout=2)
        if r.returncode == 0 and (r.stdout or '').strip() == 'ok':
            return True
        if legacy_cmd:
            r2 = subprocess.run(['hyprctl', 'dispatch', *legacy_cmd], capture_output=True, text=True, timeout=2)
            return r2.returncode == 0 and (r2.stdout or '').strip() == 'ok'
    except Exception:
        pass
    return False

# The desktop bridge accepts only named layouts from Wave's own WebView.
def bind_window_modes(win, view, url, GLib, Gdk, *, on_minimize=None, on_close=None):
    normal = None
    maximized = False
    was_floating = True
    hypr_sized_mini = False
    mode = 'full'
    seq = 0
    hypr_lock = threading.Lock()
    manager = view.get_user_content_manager()
    last_press = [0, 0, Gdk.CURRENT_TIME]
    def _on_press(_w, ev):
        if getattr(ev, 'button', 0) == 1:
            last_press[0] = int(ev.x_root)
            last_press[1] = int(ev.y_root)
            last_press[2] = int(ev.time)
        return False
    view.connect('button-press-event', _on_press)

    def set_limits(min_w, min_h, max_h=None):
        win.set_size_request(min_w, min_h)
        geom = Gdk.Geometry()
        geom.min_width = min_w
        geom.min_height = min_h
        mask = Gdk.WindowHints.MIN_SIZE
        if max_h is not None:
            geom.max_width = 4096
            geom.max_height = max_h
            mask |= Gdk.WindowHints.MAX_SIZE
        win.set_geometry_hints(None, geom, mask)
        win.queue_resize()
        disp = Gdk.Display.get_default()
        if disp:
            disp.flush()

    def hypr_set_pin(want):
        if not os.environ.get('HYPRLAND_INSTANCE_SIGNATURE'):
            return
        def work():
            with hypr_lock:
                c = _hypr_client()
                if not c or not c.get('floating'):
                    return
                addr = c['address']
                if bool(c.get('pinned')) == bool(want):
                    return
                action = 'on' if want else 'off'
                _hypr_dispatch(
                    f'hl.dsp.window.pin({{action = "{action}", window = "address:{addr}"}})',
                    ['pin', f'address:{addr}'],
                )
        threading.Thread(target=work, daemon=True).start()

    def hypr_apply(my_seq, target_mode, target_size, restore_tiled=False, unpin=False):
        if not os.environ.get('HYPRLAND_INSTANCE_SIGNATURE'):
            return
        def work():
            nonlocal hypr_sized_mini
            with hypr_lock:
                if my_seq != seq:
                    return
                c = _hypr_client()
                if not c:
                    return
                addr = c['address']
                if unpin and c.get('pinned'):
                    _hypr_dispatch(
                        f'hl.dsp.window.pin({{action = "off", window = "address:{addr}"}})',
                        ['pin', f'address:{addr}'],
                    )
                if target_mode == 'full':
                    hypr_sized_mini = False
                    if restore_tiled and c.get('floating'):
                        _hypr_dispatch(
                            f'hl.dsp.window.float({{action = "off", window = "address:{addr}"}})',
                            ['settiled', f'address:{addr}'],
                        )
                    elif target_size and c.get('floating'):
                        w, h = int(target_size[0]), int(target_size[1])
                        _hypr_dispatch(
                            f'hl.dsp.window.resize({{x = {w}, y = {h}, window = "address:{addr}"}})',
                            ['resizewindowpixel', f'exact {w} {h},address:{addr}'],
                        )
                    return
                if not c.get('floating'):
                    _hypr_dispatch(
                        f'hl.dsp.window.float({{action = "on", window = "address:{addr}"}})',
                        ['setfloating', f'address:{addr}'],
                    )
                cur_w = (c.get('size') or [426, 164])[0]
                w = max(392, int(cur_w)) if hypr_sized_mini else int(target_size[0])
                h = int(target_size[1])
                if _hypr_dispatch(
                    f'hl.dsp.window.resize({{x = {w}, y = {h}, window = "address:{addr}"}})',
                    ['resizewindowpixel', f'exact {w} {h},address:{addr}'],
                ):
                    hypr_sized_mini = True
        threading.Thread(target=work, daemon=True).start()

    def on_mode(_manager, message):
        nonlocal normal, maximized, was_floating, mode, seq
        if not (view.get_uri() or '').startswith(url):
            return
        requested = message.get_js_value().to_string()
        if requested == 'drag':
            win.begin_move_drag(1, last_press[0], last_press[1], last_press[2])
            return
        if requested == 'minimize':
            if on_minimize:
                on_minimize()
            else:
                win.iconify()
            return
        if requested == 'maximize':
            if mode == 'full':
                if win.is_maximized():
                    win.unmaximize()
                else:
                    win.maximize()
            return
        if requested == 'close':
            if on_close:
                on_close()
            else:
                win.hide()
            return
        if requested in ('chrome_on', 'chrome_off'):
            win.set_decorated(requested == 'chrome_off')
            return
        if requested in ('pin', 'unpin'):
            want = requested == 'pin' and mode != 'full'
            win.set_keep_above(want)
            hypr_set_pin(want)
            return
        if requested not in ('full', 'mini', 'drawer') or requested == mode:
            return
        if mode == 'full':
            c = _hypr_client()
            if c and c.get('size'):
                normal = (int(c['size'][0]), int(c['size'][1]))
                was_floating = bool(c.get('floating', True))
            else:
                normal = win.get_size()
                was_floating = True
            maximized = win.is_maximized()
        mode = requested
        seq += 1
        my_seq = seq
        if mode == 'full':
            win.set_keep_above(False)
            set_limits(520, 360, max_h=None)
            if maximized:
                win.maximize()
            elif normal:
                win.resize(*normal)
            def restore():
                if my_seq == seq:
                    hypr_apply(my_seq, 'full', None if maximized else normal, restore_tiled=not was_floating, unpin=True)
                return False
            GLib.timeout_add(50, restore)
            return

        height = 164 if mode == 'mini' else 506
        set_limits(392, 164 if mode == 'mini' else 340, max_h=164 if mode == 'mini' else None)
        def resize():
            if my_seq == seq:
                win.resize(426, height)
                hypr_apply(my_seq, mode, (426, height))
            return False
        if win.is_maximized():
            win.unmaximize()
            # Let the compositor restore the unmaximized geometry first.
            GLib.timeout_add(160, resize)
        else:
            win.resize(426, height)
            GLib.timeout_add(50, resize)

    manager.connect('script-message-received::waveWindow', on_mode)
    manager.register_script_message_handler('waveWindow')

# ---------------------------------------------------------------- main
def _try_raise_existing():
    port_file = os.path.join(RUN, 'port')
    if not os.path.isfile(port_file):
        return False
    try:
        port = int(open(port_file, encoding='utf-8').read().strip())
        req = urllib.request.Request(f'http://127.0.0.1:{port}/api/raise', data=b'{}',
                                     headers={'Content-Type': 'application/json'}, method='POST')
        with urllib.request.urlopen(req, timeout=0.6) as resp:
            return resp.status == 200
    except Exception:
        return False

def _handle_window_login_cookies(ck, source='wave sign-in window'):
    accts = ytm.list_accounts(ck)
    if len(accts) > 1:
        _pending_login['data'] = {'cookies': ck, 'source': source, 'accounts': accts}
    elif len(accts) == 1:
        finish_login(ck, source, accts[0]['authuser'], accts[0].get('page_id'), accts[0])
    else:
        finish_login(ck, source)

def main():
    global player, DESKTOP_MODE, QUIT_APP, PICK_FOLDER, LOGIN_WINDOW, RAISE_WINDOW, WINDOW_MODE
    headless = '--browser' in sys.argv or bool(os.environ.get('WAVE_HEADLESS'))
    if not headless and '--new-instance' not in sys.argv and _try_raise_existing():
        return
    player = Player()
    srv = ThreadingHTTPServer(('127.0.0.1', int(os.environ.get('WAVE_PORT', 0))), H)
    srv.daemon_threads = True
    port = srv.server_address[1]
    port_file = os.path.join(RUN, 'port')
    if not headless:
        try:
            with open(port_file, 'w', encoding='utf-8') as f:
                f.write(str(port))
        except OSError:
            pass
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    threading.Thread(target=prune_images, daemon=True).start()
    threading.Thread(target=_cookie_loop, daemon=True).start()
    threading.Thread(target=_update_loop, daemon=True).start()
    try: setup_discord()
    except Exception as e: print('discord presence off:', e, file=sys.stderr)
    url = f'http://127.0.0.1:{port}/'

    if headless:
        print(url, flush=True)
        try: threading.Event().wait()
        except KeyboardInterrupt: pass
        player.quit(); return

    if IS_WIN:
        DESKTOP_MODE = True
        import win_shell
        def _set_hooks(quit_app=None, pick_folder=None, login_window=None, raise_window=None, window_mode=None):
            global QUIT_APP, PICK_FOLDER, LOGIN_WINDOW, RAISE_WINDOW, WINDOW_MODE
            QUIT_APP, PICK_FOLDER, LOGIN_WINDOW, RAISE_WINDOW, WINDOW_MODE = quit_app, pick_folder, login_window, raise_window, window_mode
        try:
            win_shell.run(
                url, here=HERE, conf=CONF, settings=settings, player=player,
                signin_url=SIGNIN_URL, on_login_cookies=_handle_window_login_cookies,
                set_hooks=_set_hooks, open_url=open_external_url, debug='--dev' in sys.argv,
            )
        finally:
            try: os.unlink(port_file)
            except OSError: pass
        return

    DESKTOP_MODE = True
    import gi
    gi.require_version('Gtk', '3.0'); gi.require_version('WebKit2', '4.1')
    from gi.repository import Gtk, WebKit2, GLib, Gdk
    GLib.set_prgname('wave'); GLib.set_application_name('wave')
    win = Gtk.Window(title='Wave')
    win.set_default_size(1280, 800)
    win.set_decorated(not settings.get('custom_topbar', True))
    try: Gtk.Window.set_default_icon_from_file(os.path.join(HERE, 'icon.png'))
    except Exception: pass
    accelerated = bool(settings.get('gpu') or os.environ.get('WAVE_GPU'))
    # Software WebKit repaints only damaged rectangles on Wayland. A transparent
    # app-painted GTK surface can lose the rest of the frame between updates.
    screen = win.get_screen()
    glass = screen.get_rgba_visual() if accelerated and screen.is_composited() else None
    if glass:
        win.set_visual(glass)
        win.set_app_paintable(True)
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
    policy = WebKit2.HardwareAccelerationPolicy
    s.set_hardware_acceleration_policy(policy.ALWAYS if accelerated else policy.NEVER)
    s.set_enable_webgl(False); s.set_enable_webaudio(False); s.set_enable_media(False)
    s.set_enable_page_cache(False); s.set_enable_write_console_messages_to_stdout('--dev' in sys.argv)
    s.set_enable_smooth_scrolling(True)
    s.set_enable_back_forward_navigation_gestures(False)
    bind_window_modes(win, view, url, GLib, Gdk, on_minimize=lambda: to_dock(), on_close=lambda: win.hide())
    win.set_size_request(520, 360)
    if glass:
        view.set_background_color(Gdk.RGBA(0, 0, 0, 0))
    elif settings.get('moonglass'):
        view.set_background_color(Gdk.RGBA(0.114, 0.137, 0.165, 1))
    else:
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
    my_client = _hypr_client
    def to_dock():
        c = my_client()
        if c and os.path.exists(winbar_sock):
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
                s.sendto(('minimize-addr ' + c['address']).encode(), winbar_sock); s.close()
                return
            except Exception:
                pass
        GLib.idle_add(lambda: (win.iconify(), False)[1])   # no dock running: standard minimize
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
    QUIT_APP = lambda: GLib.idle_add(lambda: (really_quit(), False)[1])
    RAISE_WINDOW = lambda: GLib.idle_add(lambda: (raise_win(), False)[1])
    def pick_folder(initial):
        res, ev = {'path': None}, threading.Event()
        def _ask():
            dlg = Gtk.FileChooserDialog(title='Choose downloads folder', parent=win, action=Gtk.FileChooserAction.SELECT_FOLDER)
            dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, Gtk.STOCK_OPEN, Gtk.ResponseType.OK)
            if initial and os.path.isdir(initial): dlg.set_current_folder(initial)
            if dlg.run() == Gtk.ResponseType.OK: res['path'] = dlg.get_filename()
            dlg.destroy(); ev.set()
            return False
        GLib.idle_add(_ask)
        ev.wait(120)
        return res['path']
    PICK_FOLDER = pick_folder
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
                        accts = ytm.list_accounts(ck)
                        if len(accts) > 1:
                            _pending_login['data'] = {'cookies': ck, 'source': 'wave sign-in window', 'accounts': accts}
                        elif len(accts) == 1:
                            finish_login(ck, 'wave sign-in window', accts[0]['authuser'], accts[0].get('page_id'), accts[0])
                        else:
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
            lv.load_uri(SIGNIN_URL)
            lw.show_all()
            return False
        GLib.idle_add(_open)
    LOGIN_WINDOW = open_login
    view.load_uri(url)
    win.show_all()
    try: Gtk.main()
    except KeyboardInterrupt: quit_all()
    finally:
        try: os.unlink(port_file)
        except OSError: pass

if __name__ == '__main__':
    main()
