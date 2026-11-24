"""YouTube Music sign-in for wave: reuse a browser's YouTube login, or cookies from wave's own sign-in window.

Only the Google sign-in cookies are kept (the full youtube.com jar is too big for a request header).
Stored in ~/.config/wave/auth.json (0600) plus a Netscape cookies.txt for yt-dlp.
"""
import glob, json, os, shutil, sqlite3, tempfile, time

CONF = os.path.join(os.environ.get('XDG_CONFIG_HOME', os.path.expanduser('~/.config')), 'wave')
AUTH = os.path.join(CONF, 'auth.json')
JAR = os.path.join(CONF, 'cookies.txt')
ORIGIN = 'https://music.youtube.com'
UA = 'Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0'
KEEP = {'SID', 'HSID', 'SSID', 'APISID', 'SAPISID', 'SIDCC', 'LOGIN_INFO', 'PREF', 'VISITOR_INFO1_LIVE',
        'VISITOR_PRIVACY_METADATA', 'YSC', '__Secure-1PSID', '__Secure-3PSID', '__Secure-1PAPISID',
        '__Secure-3PAPISID', '__Secure-1PSIDTS', '__Secure-3PSIDTS', '__Secure-1PSIDCC', '__Secure-3PSIDCC'}

FIREFOX_ROOTS = [('LibreWolf', '~/.librewolf'), ('Firefox', '~/.mozilla/firefox'), ('Floorp', '~/.floorp'),
                 ('Zen', '~/.zen'), ('Waterfox', '~/.waterfox')]

def _read_firefox(db):
    tmp = tempfile.mkdtemp(prefix='wave-ck-')
    try:
        shutil.copy(db, os.path.join(tmp, 'c.sqlite'))
        if os.path.exists(db + '-wal'): shutil.copy(db + '-wal', os.path.join(tmp, 'c.sqlite-wal'))
        con = sqlite3.connect(os.path.join(tmp, 'c.sqlite'))
        rows = con.execute("select name, value from moz_cookies where host in ('.youtube.com', 'youtube.com') "
                           "order by lastAccessed").fetchall()
        con.close()
        return {n: v for n, v in rows}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def sources():
    """Browser profiles that are signed in to YouTube."""
    out = []
    for name, root in FIREFOX_ROOTS:
        for db in sorted(glob.glob(os.path.join(os.path.expanduser(root), '*', 'cookies.sqlite'))):
            try:
                ck = _read_firefox(db)
            except Exception:
                continue
            if ck.get('SAPISID') and ck.get('LOGIN_INFO'):
                prof = os.path.basename(os.path.dirname(db))
                out.append({'id': db, 'name': name, 'profile': prof.split('.', 1)[-1]})
    return out

def cookies_from_source(src):
    return _read_firefox(src)

def headers(ck):
    return {'cookie': '; '.join(f'{n}={v}' for n, v in ck.items() if n in KEEP), 'x-goog-authuser': '0',
            'authorization': 'SAPISIDHASH 0', 'user-agent': UA, 'origin': ORIGIN, 'x-origin': ORIGIN,
            'content-type': 'application/json', 'accept': '*/*', 'accept-language': 'en-US,en;q=0.5'}

def save(ck, source, account=None):
    ck = {n: v for n, v in ck.items() if n in KEEP}
    data = {'cookies': ck, 'source': source, 'account': account, 'time': int(time.time())}
    os.makedirs(CONF, exist_ok=True)
    for path, text in ((AUTH, json.dumps(data, indent=1)), (JAR, jar(ck))):
        fd = os.open(path + '.tmp', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f: f.write(text)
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
        with open(AUTH) as f: return json.load(f)
    except Exception:
        return None

def refresh():
    """Re-read cookies from the browser profile the login came from (Google rotates some of them)."""
    d = load()
    if not d or not str(d.get('source', '')).endswith('cookies.sqlite') or not os.path.exists(d['source']):
        return d
    try:
        ck = cookies_from_source(d['source'])
        if ck.get('SAPISID'): return save(ck, d['source'], d.get('account'))
    except Exception:
        pass
    return d

def logout():
    for p in (AUTH, JAR):
        try: os.unlink(p)
        except FileNotFoundError: pass
