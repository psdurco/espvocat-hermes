#!/usr/bin/env python3
"""Captura o log serial (console USB-JTAG) do ESPVOCAT por N segundos."""
import sys, time, serial
port = sys.argv[1] if len(sys.argv) > 1 else "/dev/ttyACM0"
secs = float(sys.argv[2]) if len(sys.argv) > 2 else 20.0
ser = serial.Serial(port, 115200, timeout=0.2)
end = time.time() + secs
buf = b""
while time.time() < end:
    buf += ser.read(4096)
ser.close()
sys.stdout.write(buf.decode("utf-8", "replace"))
