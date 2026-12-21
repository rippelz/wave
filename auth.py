"""YouTube Music sign-in for wave: reuse a browser's YouTube login, or cookies from wave's own sign-in window.

Only the Google sign-in cookies are kept (the full youtube.com jar is too big for a request header).
Stored in ~/.config/wave/auth.json (0600) plus a Netscape cookies.txt for yt-dlp.
"""
import configparser, glob, json, os, shutil, sqlite3, subprocess, sys, tempfile, time

IS_WIN = sys.platform == 'win32'
CONF = (os.path.join(os.environ.get('APPDATA') or os.path.expanduser('~'), 'wave') if IS_WIN
        else os.path.join(os.environ.get('XDG_CONFIG_HOME', os.path.expanduser('~/.config')), 'wave'))
AUTH = os.path.join(CONF, 'auth.json')
JAR = os.path.join(CONF, 'cookies.txt')
ORIGIN = 'https://music.youtube.com'
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0' if IS_WIN
      else 'Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0')
KEEP = {'SID', 'HSID', 'SSID', 'APISID', 'SAPISID', 'SIDCC', 'LOGIN_INFO', 'PREF', 'VISITOR_INFO1_LIVE',
        'VISITOR_PRIVACY_METADATA', 'YSC', '__Secure-1PSID', '__Secure-3PSID', '__Secure-1PAPISID',
        '__Secure-3PAPISID', '__Secure-1PSIDTS', '__Secure-3PSIDTS', '__Secure-1PSIDCC', '__Secure-3PSIDCC'}

if IS_WIN:
    _APPDATA = os.environ.get('APPDATA') or os.path.expanduser('~')
    _LOCAL = os.environ.get('LOCALAPPDATA') or _APPDATA
    FIREFOX_ROOTS = [
        ('LibreWolf', os.path.join(_APPDATA, 'LibreWolf')),
        ('Firefox', os.path.join(_APPDATA, 'Mozilla', 'Firefox')),
        ('Floorp', os.path.join(_APPDATA, 'Floorp')),
        ('Zen', os.path.join(_APPDATA, 'zen')),
        ('Waterfox', os.path.join(_APPDATA, 'Waterfox')),
    ]
    CHROMIUM_ROOTS = [
        ('Chrome', 'chrome', os.path.join(_LOCAL, 'Google', 'Chrome', 'User Data')),
        ('Edge', 'edge', os.path.join(_LOCAL, 'Microsoft', 'Edge', 'User Data')),
        ('Brave', 'brave', os.path.join(_LOCAL, 'BraveSoftware', 'Brave-Browser', 'User Data')),
        ('Vivaldi', 'vivaldi', os.path.join(_LOCAL, 'Vivaldi', 'User Data')),
        ('Chromium', 'chromium', os.path.join(_LOCAL, 'Chromium', 'User Data')),
        ('Opera', 'opera', os.path.join(_APPDATA, 'Opera Software', 'Opera Stable')),
    ]
else:
    FIREFOX_ROOTS = [
        ('LibreWolf', '~/.librewolf'),
        ('LibreWolf', '~/.config/librewolf/librewolf'),
        ('LibreWolf', '~/.var/app/io.gitlab.librewolf-community/.librewolf'),
        ('LibreWolf', '~/.var/app/io.gitlab.librewolf-community/.config/librewolf/librewolf'),
        ('Firefox', '~/.mozilla/firefox'),
        ('Firefox', '~/.config/mozilla/firefox'),
        ('Firefox', '~/.var/app/org.mozilla.firefox/.mozilla/firefox'),
        ('Firefox', '~/.var/app/org.mozilla.firefox/.config/mozilla/firefox'),
        ('Floorp', '~/.floorp'),
        ('Floorp', '~/.config/floorp'),
        ('Zen', '~/.zen'),
        ('Zen', '~/.config/zen'),
        ('Zen', '~/.var/app/app.zen_browser.zen/.zen'),
        ('Waterfox', '~/.waterfox'),
        ('Waterfox', '~/.config/waterfox'),
    ]
    CHROMIUM_ROOTS = [
        ('Chromium', 'chromium', '~/.config/chromium'),
        ('Chrome', 'chrome', '~/.config/google-chrome'),
        ('Brave', 'brave', '~/.config/BraveSoftware/Brave-Browser'),
        ('Vivaldi', 'vivaldi', '~/.config/vivaldi'),
        ('Edge', 'edge', '~/.config/microsoft-edge'),
        ('Opera', 'opera', '~/.config/opera'),
    ]

_DESKTOP_NAMES = [
    ('librewolf', 'LibreWolf'),
    ('firefox', 'Firefox'),
    ('floorp', 'Floorp'),
    ('zen', 'Zen'),
    ('waterfox', 'Waterfox'),
    ('google-chrome', 'Chrome'),
    ('chrome', 'Chrome'),
    ('chromium', 'Chromium'),
    ('brave', 'Brave'),
    ('vivaldi', 'Vivaldi'),
    ('microsoft-edge', 'Edge'),
    ('edge', 'Edge'),
    ('opera', 'Opera'),
]


def default_browser():
    """Return {'desktop': str, 'name': str} for the system's default web browser, if known."""
    if IS_WIN:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r'Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice') as k:
                prog_id, _ = winreg.QueryValueEx(k, 'ProgId')
            low = str(prog_id or '').lower()
            for key, label in _DESKTOP_NAMES:
                if key in low:
                    return {'desktop': prog_id, 'name': label}
            if prog_id:
                return {'desktop': prog_id, 'name': prog_id}
        except Exception:
            pass
        return None
    desktop = ''
    for cmd in (['xdg-settings', 'get', 'default-web-browser'],
                ['xdg-mime', 'query', 'default', 'x-scheme-handler/https']):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=2)
            out = (r.stdout or '').strip().splitlines()
            if r.returncode == 0 and out and out[0].strip():
                desktop = out[0].strip()
                break
        except Exception:
            continue
    if not desktop:
        return None
    low = desktop.lower()
    for key, label in _DESKTOP_NAMES:
        if key in low:
            return {'desktop': desktop, 'name': label}
    # Fallback: read Name= from the .desktop file if available
    for base in (os.path.expanduser('~/.local/share/applications'), '/usr/share/applications',
                 '/usr/local/share/applications'):
        p = os.path.join(base, desktop)
        if os.path.isfile(p):
            try:
                with open(p, errors='replace') as f:
                    for line in f:
                        if line.startswith('Name='):
                            nm = line.split('=', 1)[1].strip()
                            if nm:
                                return {'desktop': desktop, 'name': nm}
            except Exception:
                pass
    return {'desktop': desktop, 'name': desktop.removesuffix('.desktop')}


def _read_firefox_meta(db):
    tmp = tempfile.mkdtemp(prefix='wave-ck-')
    try:
        shutil.copy(db, os.path.join(tmp, 'c.sqlite'))
        if os.path.exists(db + '-wal'):
            shutil.copy(db + '-wal', os.path.join(tmp, 'c.sqlite-wal'))
        con = sqlite3.connect(os.path.join(tmp, 'c.sqlite'))
        cols = {r[1] for r in con.execute('pragma table_info(moz_cookies)').fetchall()}
        has_oa = 'originAttributes' in cols
        has_ut = 'updateTime' in cols
        order = "(originAttributes = '') asc, lastAccessed asc" if has_oa else "lastAccessed asc"
        ts_expr = "max(coalesce(lastAccessed, 0), coalesce(updateTime, 0))" if has_ut else "coalesce(lastAccessed, 0)"
        rows = con.execute(
            f"select name, value, {ts_expr} from moz_cookies "
            f"where host in ('.youtube.com', 'youtube.com', '.music.youtube.com', 'music.youtube.com') "
            f"order by {order}"
        ).fetchall()
        con.close()
        ck = {}
        max_ts = 0
        for n, v, ts in rows:
            ck[n] = v
            if ts and ts > max_ts:
                max_ts = ts
        return ck, max_ts
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _read_firefox(db):
    ck, _ = _read_firefox_meta(db)
    return ck


def _firefox_profiles_in(root_path):
    """Yield (db_path, profile_label) for active Firefox-family profiles in root_path."""
    seen = set()
    ini = os.path.join(root_path, 'profiles.ini')
    ordered = []
    if os.path.isfile(ini):
        cp = configparser.RawConfigParser()
        try:
            cp.read(ini)
            # Put [Install*] Default profile first
            install_defaults = []
            for sec in cp.sections():
                if sec.startswith('Install') and cp.has_option(sec, 'Default'):
                    install_defaults.append(cp.get(sec, 'Default').strip())
            profs = []
            for sec in cp.sections():
                if sec.startswith('Profile') and cp.has_option(sec, 'Path'):
                    rel = cp.get(sec, 'IsRelative', fallback='1').strip() != '0'
                    p = cp.get(sec, 'Path').strip()
                    full = os.path.join(root_path, p) if rel else p
                    label = cp.get(sec, 'Name', fallback=os.path.basename(full).split('.', 1)[-1]).strip()
                    prio = 0 if p in install_defaults else (1 if cp.get(sec, 'Default', fallback='0').strip() == '1' else 2)
                    profs.append((prio, full, label))
            profs.sort(key=lambda x: x[0])
            for _, full, label in profs:
                db = os.path.join(full, 'cookies.sqlite')
                if os.path.isfile(db):
                    ordered.append((db, label))
        except Exception:
            pass
    for db in sorted(glob.glob(os.path.join(root_path, '*', 'cookies.sqlite'))):
        dname = os.path.basename(os.path.dirname(db))
        if '.bak' in dname:
            continue
        ordered.append((db, dname.split('.', 1)[-1]))
    for db, label in ordered:
        rp = os.path.realpath(db)
        if rp in seen:
            continue
        seen.add(rp)
        yield db, label


def _chromium_cookie_file(root_path, prof):
    for rel in (os.path.join(prof, 'Network', 'Cookies'), os.path.join(prof, 'Cookies')):
        p = os.path.join(root_path, rel)
        if os.path.isfile(p):
            return p
    return None


def _read_chromium(browser_key, prof):
    from yt_dlp.cookies import extract_cookies_from_browser
    jar = extract_cookies_from_browser(browser_key, profile=prof)
    ck = {}
    for c in jar:
        dom = (c.domain or '').lstrip('.')
        if dom in ('youtube.com', 'music.youtube.com'):
            ck[c.name] = c.value
    return ck


def _has_ytdlp_cookies():
    try:
        import yt_dlp.cookies  # noqa: F401
        return True
    except Exception:
        return False


def all_profiles():
    """All readable browser profiles, with the default browser's profiles listed first."""
    defb = default_browser()
    def_name = (defb or {}).get('name', '').lower()
    out = []
    seen = set()

    for name, root in FIREFOX_ROOTS:
        root_path = os.path.expanduser(root)
        if not os.path.isdir(root_path):
            continue
        for db, label in _firefox_profiles_in(root_path):
            rp = os.path.realpath(db)
            if rp in seen:
                continue
            seen.add(rp)
            out.append({'id': db, 'name': name, 'profile': label, 'kind': 'firefox',
                        'default': bool(def_name and name.lower() == def_name)})

    if _has_ytdlp_cookies():
        for name, key, root in CHROMIUM_ROOTS:
            root_path = os.path.expanduser(root)
            if not os.path.isdir(root_path):
                continue
            try:
                entries = sorted(os.listdir(root_path))
            except OSError:
                continue
            for entry in entries:
                if entry != 'Default' and not entry.startswith('Profile '):
                    continue
                cf = _chromium_cookie_file(root_path, entry)
                if not cf:
                    continue
                sid = f'chromium:{key}:{entry}'
                if sid in seen:
                    continue
                seen.add(sid)
                out.append({'id': sid, 'name': name, 'profile': entry, 'kind': 'chromium',
                            'cookie_file': cf, 'default': bool(def_name and name.lower() == def_name)})

    out.sort(key=lambda p: (0 if p.get('default') else 1))
    return out


def sources():
    """Browser profiles that are signed in to YouTube."""
    out = []
    for p in all_profiles():
        try:
            ck = cookies_from_source(p['id'])
        except Exception:
            continue
        if ck.get('SAPISID') and ck.get('LOGIN_INFO'):
            out.append({'id': p['id'], 'name': p['name'], 'profile': p['profile'], 'default': p.get('default', False)})
    return out


def cookies_from_source(src):
    if isinstance(src, str) and src.startswith('chromium:'):
        _, key, prof = src.split(':', 2)
        return _read_chromium(key, prof)
    return _read_firefox(src)


def profile_state(src):
    """Return (has_auth, cookies_dict, fingerprint) for watching YouTube sign-in changes."""
    if isinstance(src, str) and src.startswith('chromium:'):
        _, key, prof = src.split(':', 2)
        ck = _read_chromium(key, prof)
        fp = tuple(sorted((k, v) for k, v in ck.items() if k in KEEP or k in ('YSC', 'PREF', 'SIDCC')))
        return bool(ck.get('SAPISID') and ck.get('LOGIN_INFO')), ck, fp

    ck, max_ts = _read_firefox_meta(src)
    fp = (tuple(sorted((k, v) for k, v in ck.items() if k in KEEP)), max_ts)
    return bool(ck.get('SAPISID') and ck.get('LOGIN_INFO')), ck, fp

def headers(ck, authuser='0', page_id=None):
    h = {'cookie': '; '.join(f'{n}={v}' for n, v in ck.items() if n in KEEP),
         'x-goog-authuser': str(authuser if authuser is not None else '0'),
         'authorization': 'SAPISIDHASH 0', 'user-agent': UA, 'origin': ORIGIN, 'x-origin': ORIGIN,
         'content-type': 'application/json', 'accept': '*/*', 'accept-language': 'en-US,en;q=0.5'}
    if page_id:
        h['x-goog-pageid'] = str(page_id)
    return h

def save(ck, source, account=None, authuser='0', page_id=None):
    ck = {n: v for n, v in ck.items() if n in KEEP}
    data = {'cookies': ck, 'source': source, 'account': account,
            'authuser': str(authuser if authuser is not None else '0'),
            'page_id': str(page_id) if page_id else None,
            'time': int(time.time())}
    os.makedirs(CONF, exist_ok=True)
    for path, text in ((AUTH, json.dumps(data, indent=1)), (JAR, jar(ck))):
        if IS_WIN:
            with open(path + '.tmp', 'w', encoding='utf-8') as f: f.write(text)
        else:
            fd = os.open(path + '.tmp', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as f: f.write(text)
        os.replace(path + '.tmp', path)
    return data

def jar(ck):
    lines = ['# Netscape HTTP Cookie File']
    exp = int(time.time()) + 180 * 86400
    for n, v in ck.items():
        lines.append('\t'.join(['.youtube.com', 'TRUE', '/', 'TRUE', str(exp), n, v]))
    return '\n'.join(lines) + '\n'

def load():
    try:
        with open(AUTH, encoding='utf-8') as f: return json.load(f)
    except Exception:
        return None

def refresh():
    """Re-read cookies from the browser profile the login came from (Google rotates some of them)."""
    d = load()
    src = str((d or {}).get('source', ''))
    is_firefox = src.endswith('cookies.sqlite') and os.path.exists(src)
    is_chromium = src.startswith('chromium:') and _has_ytdlp_cookies()
    if not d or not (is_firefox or is_chromium):
        return d
    try:
        ck = cookies_from_source(src)
        if ck.get('SAPISID'):
            return save(ck, src, d.get('account'), d.get('authuser', '0'), d.get('page_id'))
    except Exception:
        pass
    return d

def logout():
    for p in (AUTH, JAR):
        try: os.unlink(p)
        except FileNotFoundError: pass
