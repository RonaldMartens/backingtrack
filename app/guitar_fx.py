"""Natuurgetrouwere gitaarklank: versterker- en speakerkastsimulatie op een cleane gitaaropname.

De General-MIDI-klanken 'overdrive' en 'distortion' klinken synthetisch. Daarom renderen we de gitaar
clean (zonder galm) en sturen die door een eigen keten, zoals bij een echte opname:
  input-EQ -> buizen-achtige vervorming (4x oversampled) -> speakerkast (minimum-fase FIR) ->
  compressie -> eventueel delay -> kleine ruimte / stereo.
Alles in numpy, blok voor blok, zodat ook lange nummers weinig geheugen kosten.
Uitzetten kan met BACKINGTRACK_GUITAR_FX=0 (dan blijft de oude General-MIDI-klank).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

import numpy as np

from .config import SAMPLE_RATE as SR

ENABLED = os.environ.get("BACKINGTRACK_GUITAR_FX", "1") != "0"


@dataclass(frozen=True)
class Amp:
    drive: float          # versterking vóór de vervorming (1 = nauwelijks)
    asym: float           # asymmetrie (even harmonischen, 'buis')
    mid_hz: float         # middenboost vóór de vervorming (tube-screamer-achtig)
    mid_db: float
    tight_hz: float       # laag wegfilteren vóór de vervorming (strakker)
    cab_lp: float         # bovengrens van de speaker
    cab_lp_order: int
    presence_db: float    # presence-piek rond 2,5 kHz
    low_db: float         # body rond 110 Hz
    comp: float           # compressieratio
    room: float           # hoeveelheid ruimte (0..1)
    out_db: float = 0.0


AMPS: dict[str, Amp] = {
    # rock-slag en zware riffs
    "drive":    Amp(26.0, 0.18, 850, 6.0, 140, 4800, 6, 3.0, 2.0, 2.0, 0.16, 1.5),
    # bluesy edge-of-breakup
    "crunch":   Amp(5.5, 0.12, 750, 4.0, 100, 5400, 5, 2.0, 1.5, 2.5, 0.22),
    # solo's
    "lead":     Amp(34.0, 0.2, 800, 7.0, 150, 5000, 6, 3.5, 1.0, 2.0, 0.30, 1.0),
    "lead_od":  Amp(10.0, 0.15, 800, 6.0, 120, 5200, 5, 3.0, 1.0, 2.5, 0.30, 1.0),
    # cleane elektrische gitaar door een kast
    "clean":    Amp(1.3, 0.05, 900, 1.0, 70, 7000, 3, 2.0, 1.0, 2.5, 0.24),
    "funk":     Amp(1.4, 0.04, 1200, 2.0, 120, 8000, 3, 3.5, -1.0, 4.0, 0.12),
    "jazz":     Amp(1.15, 0.06, 500, 1.5, 60, 3200, 3, -2.0, 2.0, 2.0, 0.22),
    # akoestisch: geen versterker, wel EQ, compressie en ruimte
    "acoustic": Amp(1.0, 0.0, 250, -2.5, 80, 15000, 2, 1.5, -1.0, 3.0, 0.20),
}

BLOCK = 1 << 16


# --------------------------------------------------------------------------- #
# Bouwstenen
# --------------------------------------------------------------------------- #
def _freqs(n: int) -> np.ndarray:
    return np.maximum(np.fft.rfftfreq(n, 1 / SR), 1.0)


def _peak(f: np.ndarray, fc: float, db: float, q: float = 0.9) -> np.ndarray:
    """Klokvormige piek/dip (in lineaire versterking) rond fc."""
    x = np.log2(f / fc) * q * 2.0
    return 10 ** (db * np.exp(-x * x) / 20)


def _hp(f, fc, order=2):
    return 1.0 / np.sqrt(1.0 + (fc / f) ** (2 * order))


def _lp(f, fc, order=2):
    return 1.0 / np.sqrt(1.0 + (f / fc) ** (2 * order))


def _min_phase_fir(mag: np.ndarray, n: int) -> np.ndarray:
    """Minimum-fase FIR uit een amplituderespons (via het reële cepstrum): geen voor-echo op aanslagen."""
    logm = np.log(np.maximum(mag, 1e-6))
    cep = np.fft.irfft(logm, n)
    fold = np.zeros(n)
    fold[0] = cep[0]
    fold[1:n // 2] = 2 * cep[1:n // 2]
    fold[n // 2] = cep[n // 2]
    h = np.fft.irfft(np.exp(np.fft.rfft(fold)), n)
    w = np.ones(n)
    tail = n // 4
    w[-tail:] = np.cos(np.linspace(0, np.pi / 2, tail)) ** 2
    return (h * w).astype(np.float32)


def _conv(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    """Overlap-add convolutie (mono of stereo x, mono h), lengte blijft gelijk aan x."""
    m = len(h)
    nfft = 1 << int(np.ceil(np.log2(BLOCK + m)))
    H = np.fft.rfft(h, nfft)
    out = np.zeros((len(x) + m,) + x.shape[1:], dtype=np.float32)
    for a in range(0, len(x), BLOCK):
        seg = x[a:a + BLOCK]
        if x.ndim == 2:
            y = np.fft.irfft(np.fft.rfft(seg, nfft, axis=0) * H[:, None], nfft, axis=0)
        else:
            y = np.fft.irfft(np.fft.rfft(seg, nfft) * H, nfft)
        k = min(len(seg) + m, nfft)
        out[a:a + k] += y[:k]
    return out[:len(x)]


@lru_cache(maxsize=32)
def _eq_fir(kind: str, a: Amp, n: int = 4096) -> np.ndarray:
    f = _freqs(n)
    if kind == "pre":
        mag = _hp(f, a.tight_hz, 1) * _peak(f, a.mid_hz, a.mid_db, 0.7) * _lp(f, 9000, 1)
    else:   # speakerkast
        mag = (_hp(f, 75, 2) * _peak(f, 110, a.low_db + 2.0, 1.2) * _peak(f, 420, -3.0, 0.8)
               * _peak(f, 2500, a.presence_db, 0.9) * _lp(f, a.cab_lp, a.cab_lp_order))
        if a.cab_lp < 10000:
            mag *= _peak(f, 6500, -6.0, 0.6)     # speakerkegel-rolloff, geen fizz
    return _min_phase_fir(mag, n)


def _shape(x: np.ndarray, a: Amp) -> np.ndarray:
    """Asymmetrische zachte clipping, gecorrigeerd voor DC."""
    g = a.drive
    y = np.tanh(g * x + a.asym) - np.tanh(a.asym)
    return y / np.tanh(g * 0.5 + 0.0001) * 0.5


def _saturate(x: np.ndarray, a: Amp, factor: int = 4) -> np.ndarray:
    """Vervorming met 4x oversampling per blok (FFT-interpolatie) tegen aliasing."""
    if a.drive <= 1.05:
        return x
    margin = 2048
    out = np.zeros_like(x)
    for start in range(0, len(x), BLOCK):
        lo = max(0, start - margin)
        hi = min(len(x), start + BLOCK + margin)
        seg = x[lo:hi]
        n = len(seg)
        win = np.ones(n, dtype=np.float32)
        S = np.fft.rfft(seg * win)
        up = np.zeros(n * factor // 2 + 1, dtype=np.complex128)
        up[:len(S)] = S
        xs = np.fft.irfft(up, n * factor) * factor
        ys = _shape(xs, a)
        Y = np.fft.rfft(ys)[:len(S)] / factor
        y = np.fft.irfft(Y, n)
        a0 = start - lo
        out[start:min(start + BLOCK, len(x))] = y[a0:a0 + min(BLOCK, len(x) - start)]
    return out


def _compress(x: np.ndarray, ratio: float, thresh_db: float = -22.0, frame: float = 0.005) -> np.ndarray:
    """Eenvoudige RMS-compressor (snelle attack, ~120 ms release), vectorieel over frames."""
    if ratio <= 1.0:
        return x
    hop = max(1, int(frame * SR))
    n = len(x)
    pad = (-n) % hop
    xm = np.abs(x if x.ndim == 1 else x.mean(axis=1))
    fr = np.sqrt(np.mean(np.pad(xm, (0, pad)).reshape(-1, hop) ** 2, axis=1) + 1e-12)
    lvl = 20 * np.log10(fr)
    over = np.maximum(0.0, lvl - thresh_db)
    gain_db = -over * (1 - 1 / ratio)
    # release: een minimum mag alleen langzaam terugveren
    rel = np.exp(-frame / 0.12)
    sm = np.empty_like(gain_db)
    g = 0.0
    for i, v in enumerate(gain_db):        # ~200 frames per seconde: snel genoeg
        g = v if v < g else v + (g - v) * rel
        sm[i] = g
    makeup = (thresh_db * (1 / ratio - 1)) * -0.35
    gs = 10 ** ((np.repeat(sm, hop)[:n] + makeup) / 20)
    return (x * (gs if x.ndim == 1 else gs[:, None])).astype(np.float32)


@lru_cache(maxsize=4)
def _room_ir(seconds: float = 0.9, seed: int = 7) -> np.ndarray:
    """Kleine, warme ruimte (stereo): vroege reflecties + korte gedempte galmstaart."""
    rng = np.random.default_rng(seed)
    m = int(seconds * SR)
    t = np.arange(m) / SR
    ir = rng.standard_normal((m, 2)) * np.exp(-6.9 * t / seconds)[:, None]
    ir[: int(0.012 * SR)] = 0
    for ms, gl, gr in ((7, 0.5, 0.2), (11, 0.2, 0.45), (17, 0.35, 0.15), (23, 0.12, 0.3), (31, 0.2, 0.18)):
        k = int(ms * SR / 1000)
        ir[k, 0] += gl * 6
        ir[k, 1] += gr * 6
    n = 1 << int(np.ceil(np.log2(m)))
    F = np.fft.rfft(ir, n, axis=0)
    F *= (_lp(_freqs(n), 5000, 1) * _hp(_freqs(n), 200, 1))[:, None]
    ir = np.fft.irfft(F, n, axis=0)[:m]
    ir /= np.sqrt(np.sum(ir ** 2, axis=0, keepdims=True)) + 1e-9
    return ir.astype(np.float32)


def _place(mono: np.ndarray, pan: float) -> np.ndarray:
    """Mono naar stereo met constant-power panning (pan -1..1)."""
    ang = (pan + 1) * np.pi / 4
    return np.stack([mono * np.cos(ang), mono * np.sin(ang)], axis=1).astype(np.float32)


def _delay(stereo: np.ndarray, delay_s: float, feedback: float = 0.38, mix: float = 0.32,
           repeats: int = 5) -> np.ndarray:
    """Ping-pong delay; elke herhaling iets donkerder (zoals een analoge/tape-delay)."""
    d = int(delay_s * SR)
    if d <= 0:
        return stereo
    mono = stereo.mean(axis=1)
    n = len(mono)
    h_dark = _min_phase_fir(_lp(_freqs(1024), 3500, 1) * _hp(_freqs(1024), 250, 1), 1024)
    out = stereo.copy()
    tap = mono
    for r in range(1, repeats + 1):
        tap = _conv(tap, h_dark)
        k = r * d
        if k >= n:
            break
        g = mix * feedback ** (r - 1)
        side = 0 if r % 2 else 1
        out[k:, side] += tap[:n - k] * g
    return out


# --------------------------------------------------------------------------- #
# Publieke functies
# --------------------------------------------------------------------------- #
def _level(x: np.ndarray) -> float:
    """Speelsterkte als RMS van de luide delen (stilte telt niet mee)."""
    a = np.abs(x)
    loud = a[a > max(1e-4, float(np.percentile(a, 99)) * 0.05)]
    return float(np.sqrt(np.mean(loud ** 2))) if loud.size else 0.0


def amp_mono(mono: np.ndarray, amp: str) -> np.ndarray:
    """Versterker + speakerkast op een mono-signaal (nog zonder ruimte)."""
    a = AMPS[amp]
    lvl = _level(mono)
    if lvl < 1e-6:
        return mono
    x = (mono / lvl * 0.25).astype(np.float32)          # vaste ingangsniveau: drive klinkt altijd gelijk
    x = _conv(x, _eq_fir("pre", a))
    x = _saturate(x, a)
    x = _conv(x, _eq_fir("cab", a))
    x = _compress(x, a.comp)
    # Even luid als de bron (RMS over het hele spoor) + de eigen correctie van de versterker
    rms_in = float(np.sqrt(np.mean(mono.astype(np.float64) ** 2)))
    rms_out = float(np.sqrt(np.mean(x.astype(np.float64) ** 2))) + 1e-12
    return (x * (rms_in / rms_out) * 10 ** (a.out_db / 20)).astype(np.float32)


def process(takes: list[np.ndarray], amp: str, pan: float = 0.0, delay_s: Optional[float] = None) -> np.ndarray:
    """Eén of twee opnames (stereo arrays uit FluidSynth, zonder galm) -> verwerkte stereo-stem.

    Twee opnames = dubbel ingespeelde slaggitaar: hard links en rechts, zoals in een echte productie.
    """
    a = AMPS[amp]
    monos = [amp_mono(t.mean(axis=1).astype(np.float32), amp) for t in takes]
    if len(monos) >= 2:
        n = min(len(m) for m in monos)
        dry = _place(monos[0][:n], -0.8) + _place(monos[1][:n], 0.8)
        dry *= 0.8
    else:
        dry = _place(monos[0], pan)
    if delay_s:
        dry = _delay(dry, delay_s)
    if a.room > 0:
        wet = _conv(dry.mean(axis=1), _room_ir()[:, 0])
        wet_r = _conv(dry.mean(axis=1), _room_ir()[:, 1])
        dry = dry + np.stack([wet, wet_r], axis=1) * a.room
    return dry.astype(np.float32)


def amp_for(style: str, program: int) -> Optional[str]:
    """Welke versterker hoort bij deze gitaarstijl / dit General-MIDI-programma."""
    if not ENABLED:
        return None
    if program == 30:
        return "drive"
    if style == "power_8":
        return "drive"
    if program == 29:
        return "crunch"
    if style == "blues_shuffle":
        return "crunch"
    if style == "funk_chops":
        return "funk"
    if style == "jazz_quarters" or program == 26:
        return "jazz"
    if program in (24, 25):
        return "acoustic"
    return "clean"


def render_program(amp: str, program: int) -> int:
    """Het cleane bronprogramma dat door de versterker gaat."""
    if amp == "acoustic":
        return program
    if amp == "jazz":
        return 26
    return 27
