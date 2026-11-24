"""Discord Rich Presence for wave over Discord's local IPC socket (no extra packages).

Shows "Listening to <song>" with artist, cover, a progress bar and a link; clears itself when paused.
"""
import json, os, socket, struct, threading, time, uuid

OP_HANDSHAKE, OP_FRAME, OP_CLOSE = 0, 1, 2

def _paths():
    bases = [os.environ.get(k) for k in ('XDG_RUNTIME_DIR', 'TMPDIR', 'TMP', 'TEMP')] + ['/tmp']
    out = []
    for b in filter(None, bases):
        for sub in ('', 'app/com.discordapp.Discord', 'app/com.discordapp.DiscordCanary', 'app/dev.vencord.Vesktop',
                    'app/xyz.armcord.ArmCord', 'snap.discord', '.flatpak/dev.vencord.Vesktop/xdg-run'):
            for i in range(10):
                out.append(os.path.join(b, sub, f'discord-ipc-{i}'))
    return out

class Presence:
    def __init__(self, client_id):
        self.client_id = str(client_id)
        self.sock = None
        self.lock = threading.Lock()
        self.want = None          # activity dict, or None to clear
        self.sent = object()
        self.dirty = threading.Event()
        self.enabled = True
        self.last_send = 0.0
        self.status = 'off'
        threading.Thread(target=self._loop, daemon=True).start()

    # ---- public
    def set(self, activity):
        self.want = activity
        self.dirty.set()

    def set_client(self, client_id):
        if str(client_id) != self.client_id:
            self.client_id = str(client_id)
            self._close(); self.sent = object(); self.dirty.set()

    def enable(self, on):
        self.enabled = bool(on)
        if not on:
            self.want = None
        self.dirty.set()

    # ---- ipc
    def _send(self, op, payload):
        data = json.dumps(payload).encode()
        self.sock.sendall(struct.pack('<II', op, len(data)) + data)

    def _recv(self):
        hdr = b''
        while len(hdr) < 8:
            c = self.sock.recv(8 - len(hdr))
            if not c: raise ConnectionError('closed')
            hdr += c
        op, n = struct.unpack('<II', hdr)
        body = b''
        while len(body) < n:
            c = self.sock.recv(n - len(body))
            if not c: raise ConnectionError('closed')
            body += c
        return op, json.loads(body or b'{}')

    def _connect(self):
        for p in _paths():
            if not os.path.exists(p): continue
            s = socket.socket(socket.AF_UNIX)
            s.settimeout(5)
            try:
                s.connect(p)
            except OSError:
                s.close(); continue
            self.sock = s
            try:
                self._send(OP_HANDSHAKE, {'v': 1, 'client_id': self.client_id})
                op, d = self._recv()
                if d.get('evt') == 'READY':
                    self.status = 'connected'
                    return True
                self.status = 'error: ' + str(d.get('message') or d)[:120]
            except Exception as e:
                self.status = f'error: {e}'
            self._close()
        if not self.status.startswith('error'): self.status = 'Discord not running'
        return False

    def _close(self):
        try:
            if self.sock: self.sock.close()
        except OSError:
            pass
        self.sock = None
        if self.status == 'connected': self.status = 'disconnected'

    def _loop(self):
        while True:
            self.dirty.wait(15)
            self.dirty.clear()
            want = self.want if self.enabled else None
            if want == self.sent and self.sock: continue
            # Discord allows ~5 activity updates per 20 s; keep a little slack
            wait = 2.5 - (time.monotonic() - self.last_send)
            if wait > 0:
                time.sleep(wait)
                want = self.want if self.enabled else None
            with self.lock:
                if not self.sock and (want is not None or self.sent is not None):
                    if not self._connect():
                        continue
                if not self.sock: continue
                try:
                    self._send(OP_FRAME, {'cmd': 'SET_ACTIVITY', 'args': {'pid': os.getpid(), 'activity': want},
                                          'nonce': str(uuid.uuid4())})
                    op, d = self._recv()
                    if d.get('evt') == 'ERROR':
                        self.status = 'error: ' + str(d.get('data', {}).get('message'))[:120]
                    self.sent = want
                    self.last_send = time.monotonic()
                except Exception:
                    self._close()
                    self.dirty.set(); time.sleep(5)


def activity_for(track, pos, dur, source_name=None):
    """Spotify-style listening card."""
    t = track
    title = (t.get('title') or '')[:128]
    artist = (t.get('artist') or 'Unknown artist')[:128]
    now = time.time()
    img = t.get('thumb') or ''
    if 'googleusercontent' in img or 'ggpht' in img:
        import re
        img = re.sub(r'=w\d+-h\d+', '=w512-h512', img)
    elif 'i.ytimg.com' in img:
        img = f"https://i.ytimg.com/vi/{t['id']}/hqdefault.jpg"
    album = (t.get('album') or {}).get('name') if isinstance(t.get('album'), dict) else None
    a = {
        'type': 2,                      # "Listening to"
        'status_display_type': 2,       # member list shows the song title, not the app name
        'details': title if len(title) >= 2 else title + '  ',
        'state': ('by ' + artist)[:128],
        'assets': {'large_image': img},
        'buttons': [{'label': 'Play on YouTube Music', 'url': f"https://music.youtube.com/watch?v={t['id']}"}],
    }
    # Discord prints large_text as a third line; only show it when it's a real album name, not the title again
    if album and album.strip().lower() != title.strip().lower():
        a['assets']['large_text'] = album[:128]
    if dur and dur > 0:
        a['timestamps'] = {'start': int((now - pos) * 1000), 'end': int((now - pos + dur) * 1000)}
    return a
