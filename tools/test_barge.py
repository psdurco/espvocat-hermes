#!/usr/bin/env python3
import json, time, socket, wave, threading, sys
import pathlib as _pl
sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
ROOT = _pl.Path(__file__).resolve().parent.parent
from tools.fake_device import ws_connect
from hermes_bridge.opus import OpusEncoder
from hermes_bridge.ws import OP_BIN, OP_TEXT

def read_wav(path):
    w = wave.open(path)
    return w.readframes(w.getnframes())

conn = ws_connect('127.0.0.1', 8003, '/xiaozhi/v1/')
conn.sock.settimeout(40)
conn.send_text(json.dumps({"type": "hello", "version": 1, "transport": "websocket",
    "features": {"mcp": True, "aec": True},
    "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60}}))
conn.recv()
conn.send_text(json.dumps({"type": "listen", "state": "start", "mode": "realtime"}))
enc = OpusEncoder(16000, 1, 24000)
fb = 960 * 2

def stream(pcm, tail_silence=15, pace=0.06):
    for off in range(0, len(pcm) - fb + 1, fb):
        conn.send_binary(enc.encode(pcm[off:off + fb]))
        time.sleep(pace)
    sil = b'\x00\x00' * 960
    for _ in range(tail_silence):
        conn.send_binary(enc.encode(sil))
        time.sleep(pace)

def barge_later():
    time.sleep(3.0)
    print('>> enviando segunda pergunta (barge-in)')
    stream(read_wav(str(ROOT / 'data/test/q2.wav')), 15, 0.05)

stream(read_wav(str(ROOT / 'data/test/q1.wav')), 20, 0.01)
threading.Thread(target=barge_later, daemon=True).start()
t0 = time.time(); events = []
while time.time() - t0 < 35:
    try:
        item = conn.recv()
    except socket.timeout:
        break
    if not item:
        break
    op, pl = item
    if op != OP_TEXT:
        continue
    m = json.loads(pl)
    t = m.get('type')
    if t == 'tts':
        print('<- tts', m.get('state'), (m.get('text') or '')[:50])
        events.append(('tts', m.get('state')))
    elif t == 'stt':
        print('<- stt', m.get('text'))
        events.append(('stt', m.get('text')))
    elif t == 'llm':
        pass
conn.close()
print('RESULT', events)
