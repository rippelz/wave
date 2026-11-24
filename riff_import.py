"""One-shot import of Riff liked songs (Electron localStorage, LevelDB) into wave."""
import glob, json, os, re, struct

def snappy(b):
    i = 0; n = 0; shift = 0
    while True:
        c = b[i]; i += 1; n |= (c & 0x7f) << shift; shift += 7
        if c < 0x80: break
    out = bytearray()
    while i < len(b):
        tag = b[i]; i += 1; t = tag & 3
        if t == 0:
            ln = tag >> 2
            if ln >= 60:
                k = ln - 59; ln = int.from_bytes(b[i:i+k], 'little'); i += k
            ln += 1; out += b[i:i+ln]; i += ln; continue
        if t == 1:
            ln = ((tag >> 2) & 7) + 4; off = ((tag >> 5) << 8) | b[i]; i += 1
        elif t == 2:
            ln = (tag >> 2) + 1; off = int.from_bytes(b[i:i+2], 'little'); i += 2
        else:
            ln = (tag >> 2) + 1; off = int.from_bytes(b[i:i+4], 'little'); i += 4
        for _ in range(ln): out.append(out[-off])
    return bytes(out)

def varint(b, i):
    n = 0; s = 0
    while True:
        c = b[i]; i += 1; n |= (c & 0x7f) << s; s += 7
        if c < 0x80: return n, i

def block(data, off, size):
    raw = data[off:off+size]
    return snappy(raw) if data[off+size] == 1 else raw

def entries(blk):
    nres = struct.unpack('<I', blk[-4:])[0]
    end = len(blk) - 4 - 4 * nres; i = 0; key = b''
    while i < end:
        shared, i = varint(blk, i); ns, i = varint(blk, i); vl, i = varint(blk, i)
        key = key[:shared] + blk[i:i+ns]; i += ns
        yield key, blk[i:i+vl]; i += vl

def ldb_values(path):
    d = open(path, 'rb').read()
    foot = d[-48:]
    _, j = varint(foot, 0); _, j = varint(foot, j)
    io, j = varint(foot, j); isz, j = varint(foot, j)
    for _, h in entries(block(d, io, isz)):
        o, k = varint(h, 0); s, _ = varint(h, k)
        yield from entries(block(d, o, s))

def decode(v):
    if not v: return ''
    return v[1:].decode('utf-16-le' if v[0] == 0 else 'latin-1', 'replace')

def riff_list(name):
    """Newest value of localStorage[name] in Riff's LevelDB (tables, then the write log)."""
    base = os.path.expanduser('~/.config/Riff/Local Storage/leveldb')
    want = b'\x01' + name.encode()
    best = (-1, None)
    for f in glob.glob(base + '/*.ldb'):
        try:
            for k, v in ldb_values(f):
                if k[:-8].endswith(want):
                    seq = int.from_bytes(k[-8:], 'little') >> 8
                    if seq > best[0]: best = (seq, decode(v))
        except Exception:
            pass
    for f in sorted(glob.glob(base + '/*.log')):
        b = open(f, 'rb').read()
        for m in re.finditer(re.escape(want), b):
            try:
                ln, i = varint(b, m.end())
                if ln > 2: best = (1 << 62, decode(b[i:i+ln]))  # log is newer than any table
            except Exception:
                pass
    try:
        arr, _ = json.JSONDecoder().raw_decode(best[1] or '')
        return arr if isinstance(arr, list) else []
    except Exception:
        return []

def to_tracks(arr):
    out = []
    for t in arr:
        vid = t.get('id') or ''
        if t.get('platform', 'youtube') not in ('youtube', 'ytmusic') or not re.fullmatch(r'[\w-]{11}', vid):
            continue
        out.append({'id': vid, 'title': t.get('title') or vid, 'artist': t.get('artist') or t.get('author') or '',
                    'dur': int(t.get('duration') or 0) if str(t.get('duration') or '0').isdigit() else 0,
                    'thumb': f'https://i.ytimg.com/vi/{vid}/mqdefault.jpg'})
    return out

if __name__ == '__main__':
    for n in ('devsize_favorites', 'devsize_history'):
        a = to_tracks(riff_list(n)); print(n, len(a), [t['title'][:30] for t in a[:5]])
