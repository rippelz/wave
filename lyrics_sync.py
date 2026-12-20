"""Lyric generation, forced alignment, and auto-sync for wave.

Ported and adapted from riff-autosync for wave's native start-timed LRC format
and animated instrumental break markers, with Whisper lyric generation support.
"""
import json
import math
import re
import unicodedata
import urllib.parse
import urllib.request

GAP_THRESHOLD_SECONDS = 3.5
GAP_SCORE = -0.95
DIAG = 0
UP = 1
LEFT = 2

UA = 'wave-player (https://github.com/)'
LRCLIB_API = 'https://lrclib.net/api/'

_APOS_RE = re.compile(r"['’`]")
_NON_ALNUM_RE = re.compile(r'[^\w]+', re.UNICODE)
_CJK_SPLIT_RE = re.compile(r'([\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff])')
_BRACKET_TAG_RE = re.compile(r'^\s*\[[^\]]{1,120}\]\s*$')
_STAMP_RE = re.compile(r'\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]')
_WORD_STAMP_RE = re.compile(r'<(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?>([^<]*)')
_HEADER_TAG_RE = re.compile(r'\[(?!(?:\d+:\d+|instrumental|music|intro|outro|solo)\b)[^\]]*\]', re.I)
_INSTRUMENTAL_TEXT_RE = re.compile(
    r'^[\(\[]?\s*(?:instrumental|music|intro|outro|solo|interlude|break|♪+|♫+)\s*[\)\]]?$', re.I
)

# Common Whisper hallucinations on music / silence
_HALLUCINATION_EXACT = {
    'thank you', 'thank you.', 'thanks', 'thanks.', 'thank you for watching',
    'thank you for watching.', 'thanks for watching', 'thanks for watching.',
    'please subscribe', 'subscribe', 'like and subscribe', 'see you next time',
    'bye', 'bye.', 'goodbye', 'you', 'you.', 'the end', 'the end.',
    'music', 'instrumental', 'applause', 'silence', 'foreign', 'sigh',
}
_HALLUCINATION_SUBSTR = (
    'thanks for watching', 'thank you for watching', 'like and subscribe',
    'subtitles by', 'captions by', 'transcribed by', 'translated by',
    'amara.org', 'mbc 뉴스', 'all rights reserved', 'copyright',
)


# ---------------------------------------------------------------------------
# Text & LRC helpers
# ---------------------------------------------------------------------------

def fold_text(text):
    s = unicodedata.normalize('NFKD', str(text or ''))
    s = ''.join(ch for ch in s if not (0x0300 <= ord(ch) <= 0x036F))
    return unicodedata.normalize('NFC', s).lower()


def tokenize(text):
    folded = _APOS_RE.sub('', fold_text(text))
    out = []
    for part in _NON_ALNUM_RE.split(folded):
        part = part.replace('_', '')
        if not part:
            continue
        if _CJK_SPLIT_RE.search(part):
            for seg in _CJK_SPLIT_RE.split(part):
                if seg:
                    out.append(seg)
        else:
            out.append(part)
    return out


def norm_phrase(text):
    return ' '.join(tokenize(text))


def is_bracket_tag(text):
    s = str(text or '').strip()
    if not s:
        return True
    if _BRACKET_TAG_RE.match(s):
        return True
    return bool(_INSTRUMENTAL_TEXT_RE.match(s))


def parse_timestamp(m, s, frac=None):
    mins = int(m or 0)
    secs = int(s or 0)
    f = 0.0
    if frac:
        f = int(frac) / (10 ** len(str(frac)))
    return mins * 60.0 + secs + f


def parse_lrc(text):
    """Parse standard or enhanced (<mm:ss.xx>) LRC text into timed lines.

    Returns [{'t': float, 'text': str, 'words': [{'text', 'start'}]|None}].
    Preserves empty/instrumental timestamp lines so Wave renders break dots.
    """
    lines = []
    for raw in str(text or '').splitlines():
        stamps = [parse_timestamp(m.group(1), m.group(2), m.group(3)) for m in _STAMP_RE.finditer(raw)]
        if not stamps:
            continue
        body = _STAMP_RE.sub('', raw).strip()

        words = None
        for wm in _WORD_STAMP_RE.finditer(body):
            w_text = re.sub(r'<[^>]*>', '', wm.group(4))
            if not w_text.strip():
                continue
            if words is None:
                words = []
            words.append({'text': w_text, 'start': parse_timestamp(wm.group(1), wm.group(2), wm.group(3))})

        plain = re.sub(r'\s+', ' ', re.sub(r'<[^>]*>', '', body)).strip()
        if _INSTRUMENTAL_TEXT_RE.match(plain):
            plain = ''

        for start in stamps:
            lines.append({
                't': round(start, 3),
                'text': plain,
                'words': [dict(w) for w in words] if words else None,
            })

    lines.sort(key=lambda x: x['t'])
    return lines


def parse_plain_lines(raw):
    """Strip timestamps, section headers ([Verse 1]), and instrumental markers."""
    out = []
    for raw_line in str(raw or '').splitlines():
        text = _STAMP_RE.sub('', raw_line)
        text = _HEADER_TAG_RE.sub('', text)
        text = re.sub(r'<[^>]*>', '', text).strip()
        if not text:
            continue
        if _INSTRUMENTAL_TEXT_RE.match(text):
            continue
        out.append(text)
    return out


def parse_user_lyrics(raw):
    """Parse user-edited text (either LRC with timestamps or plain unsynced lyrics)."""
    text = str(raw or '').strip()
    if not text:
        return None
    if _STAMP_RE.search(text):
        parsed = parse_lrc(text)
        if parsed:
            clean = [{'t': round(float(l['t']), 3), 'text': l['text']} for l in parsed]
            return {'lines': clean, 'synced': True, 'source': 'Custom'}
    plain = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not plain:
        return None
    return {'lines': [{'t': None, 'text': ln} for ln in plain], 'synced': False, 'source': 'Custom'}


def lines_to_ref_tokens(lines):
    """Convert timed lines into an ordered stream of reference tokens: [{norm, time, end}]."""
    sorted_lines = []
    for l in (lines or []):
        if not isinstance(l, dict):
            continue
        t = l.get('t') if 't' in l else l.get('start')
        if t is None:
            continue
        try:
            start = float(t)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(start):
            continue
        sorted_lines.append({
            'start': start,
            'text': str(l.get('text') or ''),
            'words': l.get('words') if isinstance(l.get('words'), list) else None,
        })
    sorted_lines.sort(key=lambda x: x['start'])

    tokens = []
    n = len(sorted_lines)
    for i, line in enumerate(sorted_lines):
        if line['words']:
            words = []
            for w in line['words']:
                try:
                    ws = float(w.get('start'))
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(ws):
                    continue
                we = w.get('end')
                try:
                    we = float(we) if we is not None else float('nan')
                except (TypeError, ValueError):
                    we = float('nan')
                words.append((str(w.get('text') or ''), ws, we))
            for k, (w_text, ws, we) in enumerate(words):
                if not math.isfinite(we) or we <= ws:
                    nxt = words[k + 1][1] if k + 1 < len(words) else ws + 0.4
                    we = nxt if nxt > ws else ws + 0.4
                s0 = max(0.0, ws)
                e0 = max(s0 + 0.05, we)
                for norm in tokenize(w_text):
                    tokens.append({'norm': norm, 'time': s0, 'end': e0})
            continue

        toks = tokenize(line['text'])
        if not toks:
            continue
        next_start = sorted_lines[i + 1]['start'] if i + 1 < n else line['start'] + 4.0
        span = next_start - line['start']
        if span <= 0.2:
            span = 2.5
        span = min(span, max(1.2, len(toks) * 0.65))
        word_dur = span / len(toks)
        for k, tok in enumerate(toks):
            s0 = max(0.0, line['start'] + k * word_dur)
            tokens.append({'norm': tok, 'time': s0, 'end': s0 + word_dur})
    return tokens


def whisper_words_to_ref_tokens(words):
    """Convert Whisper word timestamps into reference tokens."""
    tokens = []
    for w in (words or []):
        try:
            start = float(w.get('start'))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(start):
            continue
        try:
            end = float(w.get('end'))
        except (TypeError, ValueError):
            end = start + 0.4
        if not math.isfinite(end) or end <= start:
            end = start + 0.4
        s0 = max(0.0, start)
        e0 = max(s0 + 0.05, end)
        for norm in tokenize(w.get('text') or w.get('word') or ''):
            tokens.append({'norm': norm, 'time': s0, 'end': e0})
    return tokens


# ---------------------------------------------------------------------------
# Monotonic Sequence Alignment
# ---------------------------------------------------------------------------

def token_score(a, b):
    if a == b:
        return 2.0
    if len(a) >= 4 and len(b) >= 4:
        if (a.startswith(b) if len(a) > len(b) else b.startswith(a)):
            return 1.3
        if a[:4] == b[:4]:
            return 1.0
    return -0.7


def align_sequences(target, ref):
    """Monotonic Needleman-Wunsch alignment. Returns matched [(target_idx, ref_idx)]."""
    n = len(target)
    m = len(ref)
    if not n or not m:
        return []

    width = m + 1
    dirs = bytearray((n + 1) * width)
    gap = GAP_SCORE

    prev = [j * gap for j in range(width)]
    for j in range(width):
        dirs[j] = LEFT

    t_norms = [x['norm'] for x in target]
    r_norms = [x['norm'] for x in ref]
    r_lens = [len(s) for s in r_norms]
    r_pre4 = [s[:4] if len(s) >= 4 else '' for s in r_norms]

    cur = [0.0] * width
    for i in range(1, n + 1):
        cur[0] = i * gap
        row = i * width
        dirs[row] = UP
        tn = t_norms[i - 1]
        tlen = len(tn)
        tpre4 = tn[:4] if tlen >= 4 else ''
        prev_row = prev
        cur_row = cur
        for j in range(1, width):
            rn = r_norms[j - 1]
            if tn == rn:
                sc = 2.0
            elif tlen >= 4 and r_lens[j - 1] >= 4:
                if tpre4 == r_pre4[j - 1]:
                    if (tn.startswith(rn) if tlen > r_lens[j - 1] else rn.startswith(tn)):
                        sc = 1.3
                    else:
                        sc = 1.0
                else:
                    sc = -0.7
            else:
                sc = -0.7

            best = prev_row[j - 1] + sc
            d = DIAG
            up = prev_row[j] + gap
            if up > best:
                best = up
                d = UP
            left = cur_row[j - 1] + gap
            if left > best:
                best = left
                d = LEFT
            cur_row[j] = best
            dirs[row + j] = d
        prev, cur = cur, prev

    pairs = []
    i, j = n, m
    while i > 0 and j > 0:
        d = dirs[i * width + j]
        if d == DIAG:
            if token_score(t_norms[i - 1], r_norms[j - 1]) > 0:
                pairs.append((i - 1, j - 1))
            i -= 1
            j -= 1
        elif d == UP:
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    return pairs


def estimate_line_duration(text):
    words = len(tokenize(text))
    return min(8.5, max(1.2, words * 0.42 + 0.55))


def _line_weight(text):
    return max(1, len(''.join(tokenize(text))))


def _filter_line_outliers(hits, prev_hint=None, next_hint=None):
    """Drop obvious single-word spurious outlier matches at the edges of a line."""
    if len(hits) <= 1:
        return hits
    pts = sorted(hits, key=lambda x: x[0])
    # For >= 3 words, drop leading/trailing singletons separated by > 6s from inner cluster
    if len(pts) >= 3:
        if pts[1][0] - pts[0][0] > 6.0 and (pts[-1][0] - pts[1][0]) < 8.0:
            pts = pts[1:]
        if len(pts) >= 3 and (pts[-1][0] - pts[-2][0] > 6.0) and (pts[-2][0] - pts[0][0]) < 8.0:
            pts = pts[:-1]
    elif len(pts) == 2 and (pts[1][0] - pts[0][0] > 9.0):
        # Pick whichever word is closer to neighboring anchors
        if prev_hint is not None and next_hint is not None:
            mid = 0.5 * (prev_hint + next_hint)
            pts = [min(pts, key=lambda p: abs(p[0] - mid))]
        elif prev_hint is not None:
            pts = [min(pts, key=lambda p: abs(p[0] - prev_hint))]
        elif next_hint is not None:
            pts = [min(pts, key=lambda p: abs(p[0] - next_hint))]
    return pts


def _fill_unmatched_times(starts, vocal_ends, line_texts, duration):
    """Fill unmatched lyric lines without corrupting real matched anchors."""
    n = len(starts)
    anchors = [i for i in range(n) if starts[i] is not None and math.isfinite(starts[i])]
    if not anchors:
        return starts

    # Ensure real anchors are strictly monotonic
    for k in range(1, len(anchors)):
        a, b = anchors[k - 1], anchors[k]
        if starts[b] <= starts[a] + 0.12:
            starts[b] = starts[a] + 0.12

    # 1. Lines before first anchor
    first = anchors[0]
    if first > 0 and starts[first] > 0.2:
        est_total = sum(estimate_line_duration(line_texts[i]) for i in range(first))
        start0 = max(0.0, starts[first] - min(est_total, first * 2.4))
        span = starts[first] - start0
        total_w = sum(_line_weight(line_texts[i]) for i in range(first)) or 1
        acc = 0.0
        for i in range(first):
            t = start0 + span * (acc / total_w)
            acc += _line_weight(line_texts[i])
            starts[i] = min(t, starts[first] - 0.15 * (first - i))
            if starts[i] < 0.0:
                starts[i] = 0.0
    elif first > 0:
        for i in range(first):
            starts[i] = max(0.0, starts[first] * (i / max(1, first)))

    # 2. Unmatched runs between anchors a and b
    for k in range(1, len(anchors)):
        a, b = anchors[k - 1], anchors[k]
        count = b - a - 1
        if count <= 0:
            continue
        prev_end = vocal_ends[a] if (vocal_ends[a] is not None and math.isfinite(vocal_ends[a])) else (
            starts[a] + estimate_line_duration(line_texts[a])
        )
        next_start = starts[b]
        run_durs = [estimate_line_duration(line_texts[i]) for i in range(a + 1, b)]
        est_run = sum(run_durs)
        avail = next_start - prev_end

        if avail >= est_run + GAP_THRESHOLD_SECONDS:
            # There is an instrumental break after this run: keep ad-libs/unmatched lines
            # right after anchor a instead of smearing them across the break.
            cur = max(starts[a] + 0.12, prev_end + 0.05)
            for idx, i in enumerate(range(a + 1, b)):
                rem = b - i
                cap = next_start - 0.15 * rem
                starts[i] = min(cur, cap)
                cur = starts[i] + run_durs[idx]
        else:
            # Distribute proportionally inside (low, next_start) without moving anchor b
            low = prev_end + 0.05 if prev_end + 0.05 < next_start - 0.15 * count else starts[a] + 0.12
            if low >= next_start - 0.08 * count:
                low = starts[a]
            span = max(0.05 * count, next_start - low)
            total_w = sum(_line_weight(line_texts[i]) for i in range(a + 1, b)) or 1
            acc = 0.0
            for idx, i in enumerate(range(a + 1, b)):
                t = low + span * (acc / total_w)
                acc += _line_weight(line_texts[i])
                rem = b - i
                starts[i] = min(t, next_start - 0.05 * rem)

    # 3. Lines after last anchor
    last = anchors[-1]
    if last < n - 1:
        cur = vocal_ends[last] if (vocal_ends[last] is not None and math.isfinite(vocal_ends[last])) else (
            starts[last] + estimate_line_duration(line_texts[last])
        )
        cur = max(starts[last] + 0.15, cur + 0.08)
        for i in range(last + 1, n):
            starts[i] = cur
            cur += estimate_line_duration(line_texts[i])

    # Clamp to [0, max_t] and ensure monotonic
    max_t = (duration - 0.1) if (duration and math.isfinite(duration) and duration > 1.0) else float('inf')
    prev_t = -1.0
    for i in range(n):
        if starts[i] is None:
            continue
        t = max(0.0, min(starts[i], max_t))
        if prev_t >= 0.0 and t < prev_t + 0.05:
            t = min(max_t, prev_t + 0.05)
        starts[i] = t
        prev_t = t
    return starts


def align_lines(line_texts, ref_tokens, duration=0.0):
    """Align plain lyric lines to reference tokens.

    Returns {starts, vocal_ends, confidence, matched_words, total_words}.
    """
    n = len(line_texts)
    starts = [None] * n
    vocal_ends = [None] * n
    no_fill = [not text or is_bracket_tag(text) for text in line_texts]

    target = []
    for idx, text in enumerate(line_texts):
        if no_fill[idx]:
            continue
        for norm in tokenize(text):
            target.append({'norm': norm, 'line': idx})

    if not target or not ref_tokens or len(ref_tokens) < 4:
        return {
            'starts': starts,
            'vocal_ends': vocal_ends,
            'confidence': 0.0,
            'matched_words': 0,
            'total_words': len(target),
        }

    pairs = align_sequences(target, ref_tokens)
    per_line = [[] for _ in range(n)]
    for ti, ri in pairs:
        line_idx = target[ti]['line']
        tok = ref_tokens[ri]
        t = tok['time']
        e = tok['end']
        if math.isfinite(t):
            per_line[line_idx].append((t, e if math.isfinite(e) and e > t else t + 0.35))

    # First pass: medians/hints for 2-word disambiguation
    rough = [pts[len(pts) // 2][0] if pts else None for pts in per_line]
    for i in range(n):
        if not per_line[i]:
            continue
        prev_h = next((rough[j] for j in range(i - 1, -1, -1) if rough[j] is not None), None)
        next_h = next((rough[j] for j in range(i + 1, n) if rough[j] is not None), None)
        clean_pts = _filter_line_outliers(per_line[i], prev_h, next_h)
        if clean_pts:
            starts[i] = min(p[0] for p in clean_pts)
            vocal_ends[i] = max(p[1] for p in clean_pts)

    _fill_unmatched_times(starts, vocal_ends, line_texts, duration)
    for i in range(n):
        if no_fill[i]:
            starts[i] = None
            vocal_ends[i] = None

    matched_words = len(pairs)
    total_words = len(target)
    confidence = (matched_words / total_words) if total_words else 0.0
    return {
        'starts': starts,
        'vocal_ends': vocal_ends,
        'confidence': confidence,
        'matched_words': matched_words,
        'total_words': total_words,
    }


def build_wave_synced_lines(line_texts, starts, vocal_ends, duration=0.0, gap_threshold=GAP_THRESHOLD_SECONDS, lead=0.0):
    """Build Wave start-timed synced lines with native empty-text instrumental break markers.

    Returns (lines, gap_count).
    """
    timed = [i for i in range(len(line_texts)) if not is_bracket_tag(line_texts[i]) and starts[i] is not None]
    if not timed:
        return [], 0

    out = []
    gaps = 0

    first_t = max(0.0, starts[timed[0]] - lead)
    if first_t >= gap_threshold:
        out.append({'t': 0.0, 'text': ''})
        gaps += 1

    for pos, idx in enumerate(timed):
        st = max(0.0, starts[idx] - lead)
        out.append({'t': round(st, 2), 'text': str(line_texts[idx]).strip()})

        vend = vocal_ends[idx]
        if vend is None or not math.isfinite(vend):
            vend = starts[idx] + estimate_line_duration(line_texts[idx])

        if pos + 1 < len(timed):
            nxt_idx = timed[pos + 1]
            nxt_start = max(0.0, starts[nxt_idx] - lead)
            eff_end = min(vend, nxt_start - 0.15)
            if nxt_start - eff_end >= gap_threshold:
                gap_t = max(st + 0.3, eff_end + 0.25)
                if nxt_start - gap_t >= 2.0:
                    out.append({'t': round(gap_t, 2), 'text': ''})
                    gaps += 1
        else:
            if duration and math.isfinite(duration) and duration > 1.0 and (duration - vend) >= gap_threshold:
                gap_t = max(st + 0.3, min(duration - 1.0, vend + 0.25))
                out.append({'t': round(gap_t, 2), 'text': ''})
                gaps += 1

    # Strict monotonicity
    prev_t = -1.0
    for item in out:
        if prev_t >= 0.0 and item['t'] < prev_t + 0.05:
            item['t'] = round(prev_t + 0.05, 2)
        prev_t = item['t']

    return out, gaps


# ---------------------------------------------------------------------------
# Whisper Lyric Generation (transcribe -> clean synced lines)
# ---------------------------------------------------------------------------

def _is_hallucination_segment(text, no_speech_prob, avg_logprob, words, start, duration):
    cleaned = re.sub(r'\s+', ' ', (text or '').strip())
    if not cleaned:
        return True
    low = cleaned.lower().strip(' .!?,♪♫[]()')
    if not low:
        return True
    if no_speech_prob > 0.78 and avg_logprob < -0.95:
        return True
    if low in _HALLUCINATION_EXACT:
        near_edge = (start < 6.0) or (duration > 10 and start > duration - 12.0)
        if near_edge or no_speech_prob >= 0.42 or avg_logprob <= -0.7:
            return True
    for sub in _HALLUCINATION_SUBSTR:
        if sub in low:
            return True
    if words and len(words) <= 3:
        avg_p = sum(float(w.get('prob', 1.0)) for w in words) / len(words)
        if avg_p < 0.15 and no_speech_prob > 0.5:
            return True
    return False


def _join_whisper_words(words):
    """Join faster-whisper word items into natural spacing without breaking contractions."""
    parts = []
    for w in words:
        raw = w.get('raw')
        if raw is not None:
            parts.append(str(raw))
        else:
            txt = str(w.get('text') or '').strip()
            if not txt:
                continue
            if parts and not re.match(r"^['’.,!?;:\)\]]", txt):
                parts.append(' ' + txt)
            else:
                parts.append(txt)
    line = ''.join(parts).strip()
    line = re.sub(r'\s+([.,!?;:])', r'\1', line)
    line = re.sub(r'\s{2,}', ' ', line)
    return line


def whisper_to_synced_lines(whisper_data, duration=0.0, gap_threshold=GAP_THRESHOLD_SECONDS):
    """Convert a Whisper transcription result into clean Wave synced lines.

    Splits overly long segments on pauses/punctuation, drops obvious instrumental
    hallucinations, and adds Wave instrumental break markers.
    """
    segments = whisper_data.get('segments') or []
    dur = float(duration or whisper_data.get('duration') or 0.0)
    raw_lines = []  # [{'start': float, 'end': float, 'text': str}]

    if segments:
        for seg in segments:
            text = (seg.get('text') or '').strip()
            nsp = float(seg.get('no_speech_prob') or 0.0)
            alp = float(seg.get('avg_logprob') or 0.0)
            s_start = float(seg.get('start') or 0.0)
            s_end = float(seg.get('end') or s_start)
            words = seg.get('words') or []
            if _is_hallucination_segment(text, nsp, alp, words, s_start, dur):
                continue

            if not words:
                raw_lines.append({'start': max(0.0, s_start), 'end': max(s_start + 0.3, s_end), 'text': text})
                continue

            # Split segment words into readable lyric lines
            buf = []
            for w in words:
                wt = (w.get('text') or '').strip()
                if not wt:
                    continue
                ws = max(0.0, float(w.get('start', s_start)))
                we = max(ws + 0.05, float(w.get('end', ws + 0.3)))
                item = {**w, 'start': ws, 'end': we, 'text': wt}

                if buf:
                    pause = ws - buf[-1]['end']
                    prev_txt = buf[-1]['text']
                    should_split = (
                        pause >= 0.75
                        or (len(buf) >= 12)
                        or (len(buf) >= 6 and prev_txt.endswith(('.', '!', '?')))
                        or (len(buf) >= 8 and prev_txt.endswith((',', ';')))
                    )
                    if should_split:
                        line_txt = _join_whisper_words(buf)
                        if line_txt:
                            raw_lines.append({'start': buf[0]['start'], 'end': buf[-1]['end'], 'text': line_txt})
                        buf = []
                buf.append(item)

            if buf:
                line_txt = _join_whisper_words(buf)
                if line_txt:
                    raw_lines.append({'start': buf[0]['start'], 'end': buf[-1]['end'], 'text': line_txt})
    else:
        # Fallback if only flat words list was provided
        words = whisper_data.get('words') or []
        buf = []
        for w in words:
            wt = (w.get('text') or '').strip()
            if not wt:
                continue
            ws = max(0.0, float(w.get('start', 0.0)))
            we = max(ws + 0.05, float(w.get('end', ws + 0.3)))
            item = {**w, 'start': ws, 'end': we, 'text': wt}
            if buf:
                pause = ws - buf[-1]['end']
                if pause >= 0.75 or len(buf) >= 10 or (len(buf) >= 5 and buf[-1]['text'].endswith(('.', '!', '?'))):
                    line_txt = _join_whisper_words(buf)
                    if line_txt:
                        raw_lines.append({'start': buf[0]['start'], 'end': buf[-1]['end'], 'text': line_txt})
                    buf = []
            buf.append(item)
        if buf:
            line_txt = _join_whisper_words(buf)
            if line_txt:
                raw_lines.append({'start': buf[0]['start'], 'end': buf[-1]['end'], 'text': line_txt})

    # Deduplicate pathological Whisper stutter loops (4+ identical short lines in a row)
    deduped = []
    repeat_run = 0
    for ln in raw_lines:
        if deduped and norm_phrase(ln['text']) == norm_phrase(deduped[-1]['text']) and len(tokenize(ln['text'])) <= 4:
            repeat_run += 1
            if repeat_run >= 3:
                continue
        else:
            repeat_run = 0
        deduped.append(ln)

    if not deduped:
        return [], 0

    texts = [ln['text'] for ln in deduped]
    starts = [ln['start'] for ln in deduped]
    ends = [ln['end'] for ln in deduped]
    return build_wave_synced_lines(texts, starts, ends, dur, gap_threshold=gap_threshold, lead=0.0)


# ---------------------------------------------------------------------------
# Online Timed Lyrics Reference Lookup (LRCLIB multi-variant + YTM)
# ---------------------------------------------------------------------------

_CLEAN_PARENS_RE = re.compile(
    r'\((?:[^)]*\b(?:official|lyrics?|audio|video|visuali[sz]er|hd|hq|4k|remaster(?:ed)?|explicit|clean|color\s*coded|prod|feat\.?|ft\.?)\b[^)]*)\)',
    re.I,
)
_CLEAN_TAIL_RE = re.compile(
    r'\s*[-–—]\s*(?:official\s*(?:music\s*)?(?:video|audio)|lyrics?|lyric\s*video|visuali[sz]er|audio|video|mv|clip\s*officiel|topic)\s*$',
    re.I,
)


def clean_title(title):
    s = str(title or '')
    s = re.sub(r'\[[^\]]*\]', ' ', s)
    s = _CLEAN_PARENS_RE.sub(' ', s)
    s = re.sub(r'["“”]', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip()
    for _ in range(3):
        before = s
        s = _CLEAN_TAIL_RE.sub(' ', s)
        s = re.sub(r'\s*[-–—]\s*$', ' ', s)
        s = re.sub(r'\s+', ' ', s).strip()
        if s == before:
            break
    return s


def clean_artist(artist):
    s = str(artist or '')
    s = re.sub(r'\s*[-–—]\s*topic\s*$', '', s, flags=re.I)
    return re.sub(r'\s+', ' ', s).strip()


def title_variants(title, artist=''):
    full = clean_title(title)
    if not full:
        return []
    out = []
    seen = set()

    def push(val):
        s = re.sub(r'\s+', ' ', str(val or '')).strip(' -–—')
        if len(s) < 2:
            return
        key = norm_phrase(s)
        if key and key not in seen:
            seen.add(key)
            out.append(s)

    before = re.split(r'[\(\[]', full, maxsplit=1)[0].rstrip(' -–—')
    push(before)

    parenless = re.sub(r'[\(\[][^\)\]]*[\)\]]', ' ', full)
    parenless = re.sub(r'\s+', ' ', parenless).strip()
    artist_toks = set(tokenize(artist))

    def strip_trailing_artist(val):
        toks = tokenize(val)
        end = len(toks)
        while end > 0 and toks[end - 1] in artist_toks:
            end -= 1
        return ' '.join(toks[:end]) if 0 < end < len(toks) else val

    if parenless:
        push(strip_trailing_artist(parenless))
        push(parenless)

    push(full)

    dash_parts = re.split(r'\s+[-–—]\s+', full)
    if len(dash_parts) >= 2:
        push(' - '.join(dash_parts[1:]))
        push(dash_parts[0])

    push(strip_trailing_artist(full))
    return out[:6]


def _rank_lrclib_candidate(cand, duration, title, artist):
    score = 0.0
    cdur = float(cand.get('duration') or 0)
    if duration > 1 and cdur > 1:
        score -= min(40.0, abs(cdur - duration)) * 2.0
    cand_title = norm_phrase(cand.get('trackName'))
    want_title = norm_phrase(title)
    if cand_title and want_title:
        if cand_title == want_title:
            score += 6.0
        elif cand_title in want_title or want_title in cand_title:
            score += 3.0
    cand_artist = norm_phrase(cand.get('artistName'))
    want_artist = norm_phrase(artist)
    if cand_artist and want_artist and (cand_artist in want_artist or want_artist in cand_artist):
        score += 2.0
    if cand.get('instrumental'):
        score -= 10.0
    return score


def _fetch_json(url, timeout=9):
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


def find_timed_reference(title, artist='', duration=0.0, plain_lines=None, yt_synced=None):
    """Search LRCLIB (and optional YTM synced lyrics) and return the best-aligning timed reference."""
    duration = float(duration or 0.0)
    best = None

    def try_candidate(tokens, source, ref_duration, meta=None):
        nonlocal best
        if not tokens or len(tokens) < 4:
            return
        if plain_lines:
            al = align_lines(plain_lines, tokens, duration)
            # Prefer highest word-match confidence; break ties by smaller duration drift
            drift = abs(duration - ref_duration) if (duration > 1 and ref_duration > 1) else 0.0
            rank = al['confidence'] - min(0.15, drift / 200.0)
            entry = {
                'tokens': tokens,
                'source': source,
                'ref_duration': ref_duration,
                'align': al,
                'rank': rank,
                'meta': meta or {},
            }
            if best is None or entry['rank'] > best['rank']:
                best = entry
        else:
            if best is None:
                best = {
                    'tokens': tokens,
                    'source': source,
                    'ref_duration': ref_duration,
                    'align': None,
                    'rank': 1.0,
                    'meta': meta or {},
                }

    if yt_synced and yt_synced.get('synced') and yt_synced.get('lines'):
        toks = lines_to_ref_tokens(yt_synced['lines'])
        try_candidate(toks, yt_synced.get('source') or 'YouTube Music', duration)
        if best and best.get('align') and best['align']['confidence'] >= 0.85:
            return best

    art = clean_artist(artist)
    variants = title_variants(title, artist)
    seen_ids = set()
    evaluated = 0

    for i, variant in enumerate(variants):
        urls = []
        if i == 0 and art:
            urls.append(LRCLIB_API + 'search?' + urllib.parse.urlencode({'track_name': variant, 'artist_name': art}))
        urls.append(LRCLIB_API + 'search?' + urllib.parse.urlencode({'q': f'{variant} {art}'.strip()}))
        if i < 2:
            urls.append(LRCLIB_API + 'search?' + urllib.parse.urlencode({'q': variant}))

        for url in urls:
            data = _fetch_json(url, timeout=9)
            if not isinstance(data, list) or not data:
                continue
            cands = [
                c for c in data
                if isinstance(c, dict) and not c.get('instrumental') and isinstance(c.get('syncedLyrics'), str) and c['syncedLyrics'].strip()
            ]
            cands.sort(key=lambda c: _rank_lrclib_candidate(c, duration, variant, art), reverse=True)
            for cand in cands[:4]:
                cid = cand.get('id')
                if cid is not None and cid in seen_ids:
                    continue
                if cid is not None:
                    seen_ids.add(cid)
                timed = parse_lrc(cand['syncedLyrics'])
                toks = lines_to_ref_tokens(timed)
                if len(toks) < 4:
                    continue
                ref_dur = float(cand.get('duration') or 0.0)
                meta = {
                    'title': cand.get('trackName') or variant,
                    'artist': cand.get('artistName') or art,
                    'duration': ref_dur,
                }
                try_candidate(toks, 'LRCLIB', ref_dur, meta)
                evaluated += 1
                # Early exit on a strong high-confidence match with close duration
                if best and best.get('align'):
                    conf = best['align']['confidence']
                    dur_ok = (duration <= 1 or ref_dur <= 1 or abs(ref_dur - duration) <= 6.0)
                    if conf >= 0.82 and dur_ok:
                        return best
                if evaluated >= 10:
                    return best
    return best
