#!/usr/bin/env python3
import json, time, socket, wave, urllib.request, sys
import pathlib as _pl
sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
ROOT = _pl.Path(__file__).resolve().parent.parent
from tools.fake_device import ws_connect
from hermes_bridge.opus import OpusEncoder
from hermes_bridge.ws import OP_BIN, OP_TEXT

conn = ws_connect('127.0.0.1', 8003, '/xiaozhi/v1/')
conn.sock.settimeout(45)
conn.send_text(json.dumps({"type": "hello", "version": 1, "transport": "websocket",
    "features": {"mcp": True, "aec": True},
    "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60}}))
print('<-', conn.recv()[1][:80])
conn.send_text(json.dumps({"type": "listen", "state": "start", "mode": "manual"}))
enc = OpusEncoder(16000, 1, 24000)
w = wave.open(str(ROOT / 'data/test/q1.wav'))
pcm = w.readframes(w.getnframes())
fb = 960 * 2
for off in range(0, len(pcm) - fb + 1, fb):
    conn.send_binary(enc.encode(pcm[off:off + fb]))
for _ in range(25):
    conn.send_binary(enc.encode(b'\x00\x00' * 960))
said = False
t0 = time.time()
while time.time() - t0 < 45:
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
        print('<- tts', m.get('state'), (m.get('text') or '')[:60])
        if m.get('state') == 'sentence_start' and not said:
            said = True
            req = urllib.request.Request(
                'http://127.0.0.1:8003/say',
                data=json.dumps({'text': 'A senha do banco expira em dois minutos!'}).encode(),
                headers={'Content-Type': 'application/json'})
            try:
                print('SAY:', urllib.request.urlopen(req, timeout=5).read().decode())
            except Exception as e:
                print('SAY ERR', e)
    elif t == 'stt':
        print('<- stt', m.get('text'))
    elif t == 'llm':
        print('<- emo', m.get('emotion'))
conn.close()
