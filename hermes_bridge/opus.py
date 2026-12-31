"""Minimal Opus bindings via ctypes (no pip dependency).

The ESPVOCAT (xiaozhi firmware) speaks Opus:
  - microphone -> server : 16 kHz mono, 60 ms frames
  - server -> speaker    : 24 kHz mono, 60 ms frames
"""

from __future__ import annotations

import ctypes
import ctypes.util

__all__ = ["OpusError", "OpusDecoder", "OpusEncoder", "FRAME_MS"]

FRAME_MS = 60

OPUS_APPLICATION_VOIP = 2048
OPUS_SET_BITRATE_REQUEST = 4002
OPUS_SET_COMPLEXITY_REQUEST = 4010
OPUS_SET_INBAND_FEC_REQUEST = 4012
OPUS_SET_PACKET_LOSS_PERC_REQUEST = 4014
OPUS_SET_SIGNAL_REQUEST = 4024
OPUS_SET_VBR_REQUEST = 4006
OPUS_SET_DTX_REQUEST = 4016
OPUS_SIGNAL_VOICE = 3001


def _load() -> ctypes.CDLL:
    for name in ("libopus.so.0", "libopus.so", "libopus.dylib", "opus"):
        try:
            return ctypes.CDLL(name)
        except OSError:
            continue
    found = ctypes.util.find_library("opus")
    if found:
        return ctypes.CDLL(found)
    raise OpusError("libopus not found - install libopus0 (apt install libopus0)")


class OpusError(RuntimeError):
    pass


_lib = _load()

_lib.opus_decoder_create.restype = ctypes.c_void_p
_lib.opus_decoder_create.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
_lib.opus_decoder_destroy.restype = None
_lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
_lib.opus_decode.restype = ctypes.c_int
_lib.opus_decode.argtypes = [
    ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32, ctypes.POINTER(ctypes.c_int16),
    ctypes.c_int, ctypes.c_int,
]
_lib.opus_encoder_create.restype = ctypes.c_void_p
_lib.opus_encoder_create.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
_lib.opus_encoder_destroy.restype = None
_lib.opus_encoder_destroy.argtypes = [ctypes.c_void_p]
_lib.opus_encode.restype = ctypes.c_int32
_lib.opus_encode.argtypes = [
    ctypes.c_void_p, ctypes.POINTER(ctypes.c_int16), ctypes.c_int,
    ctypes.c_char_p, ctypes.c_int32,
]
# opus_encoder_ctl is variadic: without explicit argtypes ctypes truncates the
# handle to a 32-bit int and the call segfaults. Always spell the pointer out.
_lib.opus_encoder_ctl.restype = ctypes.c_int
_lib.opus_encoder_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]


def _ctl(enc: ctypes.c_void_p, request: int, value: int) -> None:
    rc = _lib.opus_encoder_ctl(ctypes.c_void_p(enc), request, value)
    if rc != 0:
        raise OpusError(f"opus_encoder_ctl({request}) failed ({rc})")


class OpusDecoder:
    def __init__(self, rate: int = 16000, channels: int = 1) -> None:
        err = ctypes.c_int(0)
        self.rate = rate
        self.channels = channels
        self._h = _lib.opus_decoder_create(rate, channels, ctypes.byref(err))
        if not self._h or err.value != 0:
            raise OpusError(f"opus_decoder_create failed ({err.value})")
        # 120 ms is the largest legal Opus frame
        self._max = rate * 120 // 1000
        self._pcm = (ctypes.c_int16 * (self._max * channels))()

    def decode(self, packet: bytes) -> bytes:
        n = _lib.opus_decode(self._h, packet, len(packet), self._pcm, self._max, 0)
        if n < 0:
            raise OpusError(f"opus_decode failed ({n})")
        return ctypes.string_at(self._pcm, n * 2 * self.channels)

    def close(self) -> None:
        if self._h:
            _lib.opus_decoder_destroy(self._h)
            self._h = None


class OpusEncoder:
    def __init__(self, rate: int = 24000, channels: int = 1, bitrate: int = 32000) -> None:
        err = ctypes.c_int(0)
        self.rate = rate
        self.channels = channels
        self.frame_size = rate * FRAME_MS // 1000
        self._h = _lib.opus_encoder_create(rate, channels, OPUS_APPLICATION_VOIP, ctypes.byref(err))
        if not self._h or err.value != 0:
            raise OpusError(f"opus_encoder_create failed ({err.value})")
        _ctl(self._h, OPUS_SET_SIGNAL_REQUEST, OPUS_SIGNAL_VOICE)
        _ctl(self._h, OPUS_SET_BITRATE_REQUEST, bitrate)
        _ctl(self._h, OPUS_SET_COMPLEXITY_REQUEST, 5)
        _ctl(self._h, OPUS_SET_VBR_REQUEST, 1)
        _ctl(self._h, OPUS_SET_DTX_REQUEST, 0)
        self._pcm = (ctypes.c_int16 * (self.frame_size * channels))()
        self._out = ctypes.create_string_buffer(4000)

    def encode(self, pcm: bytes) -> bytes:
        """Encode exactly one frame (frame_size samples, 16-bit LE mono)."""
        need = self.frame_size * 2 * self.channels
        if len(pcm) != need:
            raise OpusError(f"frame size mismatch: got {len(pcm)} want {need}")
        ctypes.memmove(self._pcm, pcm, need)
        n = _lib.opus_encode(self._h, self._pcm, self.frame_size, self._out, len(self._out))
        if n < 0:
            raise OpusError(f"opus_encode failed ({n})")
        return self._out.raw[:n]

    def close(self) -> None:
        if self._h:
            _lib.opus_encoder_destroy(self._h)
            self._h = None
