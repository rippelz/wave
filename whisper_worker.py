#!/usr/bin/env python3
"""On-demand local Whisper worker for wave (stdin/stdout JSON-lines).

Spawned lazily by wave.py using a Python interpreter that has faster-whisper
and numpy installed (e.g. ~/.local/share/whisper-venv/bin/python).
Keeps the model warm between requests and unloads it after idle timeout.
"""
import gc
import json
import os
import subprocess
import sys
import threading
import time

import numpy as np
from faster_whisper import WhisperModel

IDLE_SECONDS = int(os.environ.get('WAVE_WHISPER_IDLE', '600'))
FFMPEG = os.environ.get('WAVE_FFMPEG', 'ffmpeg')

_model = None
_model_key = None
_model_lock = threading.Lock()
_last_use = time.monotonic()
_write_lock = threading.Lock()


def emit(obj):
    line = json.dumps(obj, ensure_ascii=False) + '\n'
    with _write_lock:
        sys.stdout.write(line)
        sys.stdout.flush()


def decode_audio(path):
    res = subprocess.run(
        [FFMPEG, '-v', 'error', '-i', str(path), '-f', 'f32le', '-ac', '1', '-ar', '16000', '-'],
        capture_output=True,
    )
    if res.returncode != 0 or not res.stdout:
        err = (res.stderr or b'ffmpeg could not decode audio').decode('utf-8', 'replace')[:400]
        raise RuntimeError(err)
    return np.frombuffer(res.stdout, dtype=np.float32).copy()


def get_model(model_name, compute_type, job_id):
    global _model, _model_key, _last_use
    key = (model_name, compute_type)
    with _model_lock:
        if _model is not None and _model_key == key:
            _last_use = time.monotonic()
            return _model
        if _model is not None:
            _model = None
            _model_key = None
            gc.collect()
        emit({'event': 'status', 'job_id': job_id, 'phase': 'loading_model', 'model': model_name})
        _model = WhisperModel(model_name, device='cpu', compute_type=compute_type)
        _model_key = key
        _last_use = time.monotonic()
        return _model


def idle_loop():
    global _model, _model_key
    while True:
        time.sleep(30)
        if _model is None:
            continue
        if time.monotonic() - _last_use < IDLE_SECONDS:
            continue
        with _model_lock:
            if _model is not None and time.monotonic() - _last_use >= IDLE_SECONDS:
                _model = None
                _model_key = None
                gc.collect()


def run_transcribe(req):
    global _last_use
    job_id = req.get('job_id') or ''
    path = req.get('path') or ''
    model_name = (req.get('model') or 'medium.en').strip() or 'medium.en'
    compute_type = (req.get('compute') or 'int8').strip() or 'int8'
    beam_size = max(1, min(10, int(req.get('beam_size') or 5)))
    language = (req.get('language') or '').strip() or None
    if model_name.endswith('.en'):
        language = 'en'

    emit({'event': 'status', 'job_id': job_id, 'phase': 'decoding'})
    audio = decode_audio(path)
    audio_dur = len(audio) / 16000.0

    model = get_model(model_name, compute_type, job_id)
    emit({'event': 'status', 'job_id': job_id, 'phase': 'transcribing', 'pct': 0, 'model': model_name})

    started = time.monotonic()
    seg_iter, info = model.transcribe(
        audio,
        language=language,
        task='transcribe',
        beam_size=beam_size,
        word_timestamps=True,
        vad_filter=False,
        condition_on_previous_text=False,
    )
    total_dur = float(getattr(info, 'duration', 0) or audio_dur or 0.0)

    segments_out = []
    words_out = []
    text_parts = []
    last_pct = -1

    for seg in seg_iter:
        seg_text = (seg.text or '').strip()
        if seg_text:
            text_parts.append(seg_text)
        seg_words = []
        for w in (seg.words or []):
            raw = w.word or ''
            txt = raw.strip()
            if not txt:
                continue
            item = {
                'text': txt,
                'raw': raw,
                'start': round(float(w.start), 3),
                'end': round(float(w.end), 3),
                'prob': round(float(getattr(w, 'probability', 1.0) or 1.0), 4),
            }
            seg_words.append(item)
            words_out.append(item)

        segments_out.append({
            'start': round(float(seg.start), 3),
            'end': round(float(seg.end), 3),
            'text': seg_text,
            'no_speech_prob': round(float(getattr(seg, 'no_speech_prob', 0.0) or 0.0), 4),
            'avg_logprob': round(float(getattr(seg, 'avg_logprob', 0.0) or 0.0), 4),
            'words': seg_words,
        })

        if total_dur > 1.0:
            pct = max(0, min(99, int((float(seg.end) / total_dur) * 100)))
            if pct >= last_pct + 2:
                last_pct = pct
                emit({'event': 'progress', 'job_id': job_id, 'pct': pct, 'words': len(words_out)})

    _last_use = time.monotonic()
    emit({
        'event': 'result',
        'job_id': job_id,
        'ok': True,
        'model': model_name,
        'language': getattr(info, 'language', '') or (language or ''),
        'duration': round(total_dur, 3),
        'text': ' '.join(text_parts).strip(),
        'segments': segments_out,
        'words': words_out,
        'seconds': round(time.monotonic() - started, 2),
    })


def main():
    global _model, _model_key
    threading.Thread(target=idle_loop, daemon=True).start()
    emit({'event': 'ready'})
    for raw_line in sys.stdin:
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            req = json.loads(raw_line)
        except Exception:
            emit({'event': 'error', 'error': 'invalid json'})
            continue
        cmd = req.get('cmd')
        if cmd == 'ping':
            emit({'event': 'pong', 'model': _model_key[0] if _model_key else None, 'ready': _model is not None})
        elif cmd == 'unload':
            with _model_lock:
                _model = None
                _model_key = None
                gc.collect()
            emit({'event': 'unloaded'})
        elif cmd == 'transcribe':
            try:
                run_transcribe(req)
            except Exception as exc:
                emit({'event': 'result', 'job_id': req.get('job_id') or '', 'ok': False, 'error': str(exc)[:500]})
        elif cmd == 'quit':
            break


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
