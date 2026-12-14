"""Geluidseffecten voor backingtracks: een grote bibliotheek, in te voegen op een deel/maat/tel (net als solo's).

Drie bronnen:
- SoundFont (GeneralUser GS): de GM/GS-effectklanken (dieren, voertuigen, deuren, explosies, applaus, onweer,
  bekkens, bellen, FX-klanken ...), gerenderd met FluidSynth.
- Zelf gesynthetiseerd (numpy): whooshes, risers, downlifters, impacts, booms, braams, stingers, drones,
  sci-fi, UI-piepjes, vinyl, 8-bit ... Toonhoogte-effecten klinken in de toonsoort van het nummer.
- Eigen effecten: elk audiobestand in ~/Music/BackingTrack/Effecten (submap = categorie), bv. gedownload van
  Epidemic Sound (met abonnement), Freesound of een eigen opname.

Elk effect wordt op een vaste luidheid gezet (losse klap: piek, doorlopend geluid: gemiddeld niveau), zodat
de volumeknop in de app voorspelbaar werkt. Renders worden bewaard in een cache.
"""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import soundfile as sf

from . import renderer
from .config import OUTPUT_DIR, SAMPLE_RATE as SR, find_afconvert, find_fluidsynth, find_soundfont

USER_DIR = OUTPUT_DIR / "Effecten"
CACHE_DIR = OUTPUT_DIR / ".sfx_cache"
CACHE_VERSION = 3
USER_EXT = {".wav", ".aif", ".aiff", ".flac", ".ogg", ".mp3", ".m4a", ".caf"}
TAU = 2 * np.pi

CATEGORIES = [
    ("overgang", "Overgangen: whoosh, swoosh, risers", "🌬️"),
    ("impact", "Impacts, booms & hits", "💥"),
    ("designed", "Filmisch: braams, stingers, drones", "🎬"),
    ("scifi", "Sci-fi & lasers", "🛸"),
    ("ui", "Elektronica, UI & piepjes", "📟"),
    ("retro", "Retro, vinyl & 8-bit", "📼"),
    ("muziek", "Muzikaal: bekkens, roffels, bellen", "🥁"),
    ("fxpad", "FX-klanken in de toonsoort", "✨"),
    ("natuur", "Natuur & weer", "🌧️"),
    ("dieren", "Dieren", "🐦"),
    ("mensen", "Mensen & publiek", "👏"),
    ("voertuig", "Voertuigen", "🚗"),
    ("huis", "Huis, deuren & telefoons", "🚪"),
    ("wapens", "Wapens & explosies", "💣"),
    ("instrument", "Instrumentgeluiden", "🎸"),
    ("eigen", "Eigen effecten (map Effecten)", "📁"),
]

# --------------------------------------------------------------------------- #
# DSP-hulpjes
# --------------------------------------------------------------------------- #

def _n(dur: float) -> int:
    return max(1, int(round(dur * SR)))


def _t(dur: float) -> np.ndarray:
    return np.arange(_n(dur), dtype=np.float64) / SR


def _noise(rng, n: int, ch: int = 1) -> np.ndarray:
    x = rng.standard_normal((n, ch)) if ch > 1 else rng.standard_normal(n)
    return x.astype(np.float32)


def _st_noise(rng, n: int, corr: float = 0.4) -> np.ndarray:
    base = rng.standard_normal(n)
    out = np.empty((n, 2), np.float32)
    for c in range(2):
        out[:, c] = math.sqrt(corr) * base + math.sqrt(1 - corr) * rng.standard_normal(n)
    return out


def _filt(x: np.ndarray, shape: Callable) -> np.ndarray:
    """Vast filter via FFT. shape(f) geeft de versterking per frequentie."""
    n = len(x)
    f = np.maximum(np.fft.rfftfreq(n, 1 / SR), 1.0)
    h = shape(f)
    X = np.fft.rfft(x, axis=0)
    X *= h[:, None] if x.ndim == 2 else h
    return np.fft.irfft(X, n, axis=0).astype(np.float32)


def _lp(f, fc, order=2):
    return 1.0 / np.sqrt(1.0 + (f / fc) ** (2 * order))


def _hp(f, fc, order=2):
    return 1.0 / np.sqrt(1.0 + (fc / f) ** (2 * order))


def _bp(f, fc, width=0.7):
    return np.exp(-(np.log(f / fc) ** 2) / (2 * width ** 2))


_FRAME, _HOP = 2048, 1024
_WIN = np.sqrt(np.hanning(_FRAME + 1)[:-1]).astype(np.float32)
_FREQS = np.maximum(np.fft.rfftfreq(_FRAME, 1 / SR), 1.0).astype(np.float32)


def _tv(x: np.ndarray, fc_of_t: Callable, kind: str = "lp", width: float = 0.8) -> np.ndarray:
    """Tijdsafhankelijk filter (STFT): fc_of_t(tijden in s) -> middenfrequentie per frame."""
    mono = x.ndim == 1
    xs = x[:, None] if mono else x
    L = len(xs)
    nf = L // _HOP + 2
    pad = np.zeros((nf * _HOP + _FRAME, xs.shape[1]), np.float32)
    pad[_FRAME // 2:_FRAME // 2 + L] = xs
    fc = np.maximum(np.asarray(fc_of_t(np.arange(nf) * _HOP / SR), np.float32), 20.0)[:, None]
    f = _FREQS[None, :]
    if kind == "lp":
        q = (f / fc) ** 2
        g = 1.0 / (1.0 + q)
    elif kind == "hp":
        q = (fc / f) ** 2
        g = 1.0 / (1.0 + q)
    else:
        g = np.exp(-(np.log(f / fc) ** 2) / (2 * width ** 2))
    idx = _HOP * np.arange(nf)[:, None] + np.arange(_FRAME)
    out = np.zeros_like(pad)
    for c in range(xs.shape[1]):
        spec = np.fft.rfft(pad[idx, c] * _WIN, axis=1) * g
        y = (np.fft.irfft(spec, _FRAME, axis=1) * _WIN).astype(np.float32)
        for k in range(_FRAME // _HOP):
            part = y[k::_FRAME // _HOP].reshape(-1)
            s = k * _HOP
            m = min(len(part), len(out) - s)
            out[s:s + m, c] += part[:m]
    res = out[_FRAME // 2:_FRAME // 2 + L]
    return res[:, 0] if mono else res


def _osc(freq, n: int, kind: str = "sine", phase0: float = 0.0) -> np.ndarray:
    f = np.broadcast_to(np.asarray(freq, np.float64), (n,))
    ph = phase0 + TAU * np.cumsum(f) / SR
    if kind == "sine":
        return np.sin(ph).astype(np.float32)
    if kind == "saw":
        return (2 * ((ph / TAU) % 1.0) - 1).astype(np.float32)
    if kind == "square":
        return np.sign(np.sin(ph)).astype(np.float32)
    if kind == "tri":
        return (2 * np.abs(2 * ((ph / TAU) % 1.0) - 1) - 1).astype(np.float32)
    raise ValueError(kind)


def _pan(x: np.ndarray, p) -> np.ndarray:
    """Mono -> stereo met (eventueel bewegende) panning, gelijke energie."""
    th = (np.clip(np.asarray(p, np.float64), -1, 1) + 1) * np.pi / 4
    out = np.empty((len(x), 2), np.float32)
    out[:, 0] = x * np.cos(th) * math.sqrt(2)
    out[:, 1] = x * np.sin(th) * math.sqrt(2)
    return out


def _st(x: np.ndarray) -> np.ndarray:
    return x if x.ndim == 2 else np.repeat(x[:, None], 2, axis=1)


def _fades(x: np.ndarray, a: float = 0.005, b: float = 0.02) -> np.ndarray:
    x = x.copy()
    ka, kb = min(len(x), _n(a)), min(len(x), _n(b))
    ramp_a = np.linspace(0, 1, ka, dtype=np.float32)
    ramp_b = np.linspace(1, 0, kb, dtype=np.float32)
    if x.ndim == 2:
        ramp_a, ramp_b = ramp_a[:, None], ramp_b[:, None]
    x[:ka] *= ramp_a
    x[len(x) - kb:] *= ramp_b
    return x


def _reverb(x: np.ndarray, rng, rt: float = 2.0, mix: float = 0.3, damp: float = 6000) -> np.ndarray:
    """Eenvoudige galm: convolutie met uitstervende, gefilterde ruis (stereo). Voegt de staart toe."""
    x = _st(x)
    m = _n(rt)
    t = np.arange(m) / SR
    ir = rng.standard_normal((m, 2)) * np.exp(-6.9 * t / rt)[:, None]
    ir[: _n(0.008)] = 0
    ir = _filt(ir.astype(np.float32), lambda f: _lp(f, damp, 1))
    ir /= np.sqrt(np.sum(ir ** 2, axis=0, keepdims=True)) + 1e-9
    n = len(x) + m
    nfft = 1 << (n - 1).bit_length()
    wet = np.fft.irfft(np.fft.rfft(x, nfft, axis=0) * np.fft.rfft(ir, nfft, axis=0), nfft, axis=0)[:n]
    dry = np.zeros((n, 2), np.float32)
    dry[:len(x)] = x
    wet *= (np.sqrt(np.mean(x ** 2)) + 1e-9) / (np.sqrt(np.mean(wet[:len(x)] ** 2)) + 1e-9)
    return (dry * (1 - mix) + wet.astype(np.float32) * mix).astype(np.float32)


def _bell(u: np.ndarray, peak: float = 0.5, a: float = 2.0, b: float = 2.0) -> np.ndarray:
    u = np.clip(u, 0, 1)
    up = (u / peak) ** a
    down = ((1 - u) / (1 - peak)) ** b
    return np.where(u < peak, up, down).astype(np.float32)


def _smooth_noise(rng, n: int, rate: float) -> np.ndarray:
    """Vloeiende toevalscurve (±1) met ongeveer `rate` veranderingen per seconde."""
    m = int(n / SR * rate) + 4
    v = rng.standard_normal(m)
    xs = np.arange(n) / SR * rate
    return np.interp(xs, np.arange(m), v).astype(np.float32)


def _impulses(rng, n: int, rate: float, decay: float, amp_spread: float = 1.5) -> np.ndarray:
    """Spaarzame tikjes (Poisson), elk met korte uitsterving: vinylkraak, knisperend vuur."""
    cnt = rng.poisson(rate * n / SR)
    out = np.zeros(n, np.float32)
    pos = rng.integers(0, n, cnt)
    out[pos] = (rng.choice([-1, 1], cnt) * 10 ** (-rng.uniform(0, amp_spread, cnt))).astype(np.float32)
    k = _n(decay * 6)
    ker = np.exp(-np.arange(k) / (decay * SR)).astype(np.float32)
    return np.convolve(out, ker)[:n]


# --------------------------------------------------------------------------- #
# Gesynthetiseerde effecten: fn(rng, dur, root_hz, ctx) -> audio (mono of stereo)
# --------------------------------------------------------------------------- #

def _whoosh(rng, dur, root, ctx, lo=250, hi=3500, peak=0.6, width=0.9, sub=False, rev=False):
    n = _n(dur)
    u = np.arange(n) / n
    x = _st_noise(rng, n, 0.5)
    y = _tv(x, lambda tt: lo * (hi / lo) ** _bell(tt / dur, peak, 1.6, 1.4), "bp", width)
    env = _bell(u, peak, 2.2, 1.6)
    y = y * env[:, None]
    p = np.linspace(-0.6, 0.6, n)
    y[:, 0] *= np.cos((p + 1) * np.pi / 4) * 1.41
    y[:, 1] *= np.sin((p + 1) * np.pi / 4) * 1.41
    if sub:
        y += _st(_osc(60 + 40 * env, n) * env * 0.6)
    if rev:
        y = y[::-1].copy()
    return _fades(y, 0.01, 0.03)


def _riser(rng, dur, root, ctx, tone=False):
    n = _n(dur)
    u = np.arange(n) / n
    x = _st_noise(rng, n, 0.3)
    y = _tv(x, lambda tt: 200 * (9000 / 200) ** np.clip(tt / dur, 0, 1) ** 1.5, "lp")
    trem_f = 2 + 14 * u ** 2
    trem = 1 - 0.25 * (0.5 + 0.5 * np.cos(TAU * np.cumsum(trem_f) / SR))
    y = y * (0.08 + 0.92 * u ** 2.2 * trem)[:, None].astype(np.float32)
    if tone:
        glide = 2 ** (u ** 2)
        tone = np.zeros(n, np.float32)
        for mult, det in ((2, 1.0), (2, 1.004), (2, 0.996), (3, 1.002), (4, 0.999)):
            tone += _osc(root * mult * det * glide, n, "saw") * (0.5 if mult == 3 else 1.0)
        tone = _tv(tone, lambda tt: 300 * (8000 / 300) ** np.clip(tt / dur, 0, 1) ** 1.3, "lp")
        y = 0.5 * y + _st(tone * (0.05 + 0.95 * u ** 1.8) * 0.25)
    return _fades(y, 0.02, 0.008)


def _uplifter(rng, dur, root, ctx):
    n = _n(dur)
    u = np.arange(n) / n
    y = _riser(rng, dur, root, ctx) * 0.7
    y += _st(_osc(200 * (10 ** u), n) * u ** 2 * 0.25)
    return _fades(y, 0.01, 0.008)


def _downlifter(rng, dur, root, ctx):
    n = _n(dur)
    u = np.arange(n) / n
    x = _st_noise(rng, n, 0.3)
    y = _tv(x, lambda tt: 8000 * (150 / 8000) ** np.clip(tt / dur, 0, 1) ** 0.6, "lp")
    env = np.minimum(1, u / 0.01) * (1 - u) ** 1.6
    y = y * env[:, None].astype(np.float32)
    y += _st(_osc(900 * (60 / 900) ** u, n) * env * 0.25)
    return _fades(y, 0.002, 0.05)


def _cymbal_noise(rng, n):
    x = np.zeros(n, np.float32)
    t = np.arange(n) / SR
    for _ in range(40):
        f = rng.uniform(3000, 12000)
        x += np.sin(TAU * f * t + rng.uniform(0, TAU)).astype(np.float32) * rng.uniform(0.2, 1)
    x = x / 40 + _filt(_noise(rng, n), lambda f: _hp(f, 5000)) * 0.6
    return x


def _reverse_cymbal(rng, dur, root, ctx):
    n = _n(dur)
    u = np.arange(n) / n
    x = _cymbal_noise(rng, n)
    env = (np.exp(5 * u) - 1) / (np.e ** 5 - 1)
    y = _st(x * env)
    y[:, 1] = np.roll(y[:, 1], 300)
    return _fades(y, 0.01, 0.006)


def _cymbal_swell(rng, dur, root, ctx):
    n = _n(dur)
    u = np.arange(n) / n
    y = _st(_cymbal_noise(rng, n) * _bell(u, 0.6, 1.8, 1.2))
    y[:, 1] = np.roll(y[:, 1], 300)
    return _fades(y, 0.05, 0.2)


def _impact(rng, dur, root, ctx, big=True):
    t = _t(1.8)
    n = len(t)
    sub = _osc(48 * (1 + 1.6 * np.exp(-t / 0.05)), n) * np.exp(-t / (0.9 if big else 0.4))
    burst = _filt(_noise(rng, n), lambda f: _lp(f, 3500)) * np.exp(-t / 0.12).astype(np.float32)
    click = _noise(rng, n) * np.exp(-t / 0.004).astype(np.float32)
    x = np.tanh(1.6 * (sub * 0.9 + burst * 0.6 + click * 0.3))
    return _reverb(x, rng, rt=2.8 if big else 1.4, mix=0.35)


def _boom(rng, dur, root, ctx):
    t = _t(3.5)
    n = len(t)
    sub = _osc(42 * (1 + 0.8 * np.exp(-t / 0.08)), n) * np.exp(-t / 1.6)
    rum = _filt(_noise(rng, n), lambda f: _lp(f, 140)) * np.exp(-t / 1.2).astype(np.float32) * 3
    return _reverb(np.tanh(1.3 * (sub + 0.5 * rum)), rng, rt=3.0, mix=0.3, damp=2500)


def _sub_drop(rng, dur, root, ctx):
    t = _t(dur)
    f = 30 + 90 * np.exp(-t / (dur * 0.25))
    return _st(np.tanh(1.8 * _osc(f, len(t)) * np.exp(-t / (dur * 0.6))) * 0.9)


def _hit_metal(rng, dur, root, ctx):
    t = _t(3.0)
    n = len(t)
    f0 = rng.uniform(280, 420)
    x = np.zeros(n, np.float32)
    for r_, d in ((1, 1.2), (2.76, 0.8), (5.40, 0.5), (8.93, 0.3), (13.34, 0.2)):
        x += np.sin(TAU * f0 * r_ * t).astype(np.float32) * np.exp(-t / d).astype(np.float32) / r_ ** 0.3
    x += _noise(rng, n) * np.exp(-t / 0.006).astype(np.float32)
    return _reverb(x, rng, rt=2.0, mix=0.3)


def _slam(rng, dur, root, ctx):
    t = _t(1.2)
    n = len(t)
    x = _filt(_noise(rng, n), lambda f: _lp(f, 2500)) * np.exp(-t / 0.05).astype(np.float32)
    x += _osc(70, n) * np.exp(-t / 0.15).astype(np.float32)
    return _reverb(np.tanh(2 * x), rng, rt=1.2, mix=0.25)


def _braam(rng, dur, root, ctx):
    t = _t(dur)
    n = len(t)
    f0 = root / 2
    x = np.zeros(n, np.float32)
    for mult, det in ((1, 1.0), (1, 1.004), (1, 0.996), (2, 1.002), (1.5, 1.001), (0.5, 1.0)):
        x += _osc(f0 * mult * det, n, "saw")
    env = np.minimum(1, t / 0.06) * np.exp(-t / (dur * 0.55))
    x = _tv(x * env.astype(np.float32), lambda tt: 180 + 2600 * np.exp(-tt / (dur * 0.35)) * np.minimum(1, tt / 0.08), "lp")
    return _reverb(np.tanh(1.8 * x * 0.4), rng, rt=3.0, mix=0.3, damp=4000)


def _stinger(rng, dur, root, ctx, minor=True):
    t = _t(dur)
    n = len(t)
    ivs = (0, 3 if minor else 4, 7, 12)
    x = np.zeros(n, np.float32)
    for iv in ivs:
        f = root * 2 * 2 ** (iv / 12)
        x += _osc(f * 1.003, n, "saw") * 0.5 + _osc(f, n) * 0.5
    env = np.minimum(1, t / 0.01) * np.exp(-t / (dur * 0.3))
    x = _filt(x * env.astype(np.float32), lambda f: _lp(f, 4000))
    x += _filt(_noise(rng, n), lambda f: _hp(f, 6000)) * np.exp(-t / 0.3).astype(np.float32) * 0.4
    return _reverb(x, rng, rt=2.5, mix=0.35)


def _drone(rng, dur, root, ctx, dark=True):
    t = _t(dur)
    n = len(t)
    if dark:
        parts = [(root / 2, 1.0), (root / 2 * 1.003, 0.8), (root * 0.75, 0.6), (root, 0.3)]
        x = sum(_osc(f, n, "saw") * a for f, a in parts)
        x = _filt(x, lambda f: _lp(f, 500))
    else:   # spanning: cluster met zwevingen
        parts = [(root, 1.0), (root * 2 ** (1 / 12), 0.7), (root * 2 ** (6 / 12), 0.6), (root * 2, 0.4)]
        x = sum(_osc(f * (1 + 0.002 * rng.standard_normal()), n) * a for f, a in parts)
        x += _filt(_noise(rng, n), lambda f: _lp(f, 400)) * 0.3
    lfo = 1 + 0.25 * _smooth_noise(rng, n, 0.4)
    y = _st(x.astype(np.float32) * lfo)
    y[:, 1] = np.roll(y[:, 1], 441)
    return _fades(y, min(1.5, dur / 4), min(2.0, dur / 4))


def _rumble(rng, dur, root, ctx):
    n = _n(dur)
    x = _filt(_st_noise(rng, n, 0.6), lambda f: _lp(f, 130) * _hp(f, 20))
    x *= (1 + 0.35 * _smooth_noise(rng, n, 0.6))[:, None]
    return _fades(x, min(1.0, dur / 4), min(1.5, dur / 4))


def _shimmer(rng, dur, root, ctx):
    t = _t(dur)
    n = len(t)
    x = np.zeros((n, 2), np.float32)
    for mult in (4, 6, 8, 10, 12, 16):
        a = np.clip(0.5 + 0.6 * _smooth_noise(rng, n, 1.2), 0, 1) ** 2
        x += _pan(_osc(root * mult * (1 + 0.001 * rng.standard_normal()), n) * a / mult ** 0.5, rng.uniform(-0.7, 0.7))
    return _fades(_reverb(x, rng, rt=4.0, mix=0.5)[:n], min(1.0, dur / 4), min(1.5, dur / 4))


def _laser(rng, dur, root, ctx, f0=3000.0, f1=250.0):
    t = _t(dur)
    n = len(t)
    f = f0 * (f1 / f0) ** (t / dur)
    x = 0.6 * _osc(f * (1 + 0.05 * np.sin(TAU * 40 * t)), n, "square") * 0.4 + 0.6 * _osc(f, n)
    x = _filt(x, lambda fr: _lp(fr, 6000)) * np.exp(-t / (dur * 0.6)).astype(np.float32)
    return _reverb(_fades(x, 0.002, 0.02), rng, rt=0.8, mix=0.2)


def _power(rng, dur, root, ctx, up=True):
    t = _t(dur)
    n = len(t)
    u = t / dur
    f = 100 * 12 ** u if up else 1200 * (60 / 1200) ** (u ** 0.7)
    vib = 1 + (0.02 + 0.05 * u) * np.sin(TAU * (6 + 10 * u) * t)
    x = _osc(f * vib, n, "saw") * 0.5 + _osc(f * 2 * vib, n) * 0.3
    x = _filt(x, lambda fr: _lp(fr, 5000))
    env = np.minimum(1, u / 0.05) * (np.minimum(1, (1 - u) / 0.05) if up else (1 - u) ** 1.2)
    return _st(_fades(x * env.astype(np.float32)))


def _teleport(rng, dur, root, ctx):
    n = _n(dur)
    t = np.arange(n) / SR
    step = _n(0.045)
    freqs = []
    base = root * 4
    scale = [0, 2, 4, 7, 9, 12, 14, 16, 19, 21, 24]
    for i in range(n // step + 1):
        freqs.append(base * 2 ** (scale[(i * 3) % len(scale)] / 12) * (1 + i / (n / step)))
    f = np.repeat(freqs, step)[:n]
    x = _osc(f, n) * (0.6 + 0.4 * np.sin(TAU * 30 * t))
    env = _bell(t / dur, 0.4, 1.0, 1.5)
    return _reverb(_pan(x * env, np.sin(TAU * 0.7 * t) * 0.7), rng, rt=2.5, mix=0.45)


def _warp(rng, dur, root, ctx):
    n = _n(dur)
    t = np.arange(n) / SR
    u = t / dur
    x = _tv(_noise(rng, n), lambda tt: 300 * 20 ** _bell(tt / dur, 0.5, 1.2, 1.2), "bp", 0.3)
    tone = _osc(root * 2 * 4 ** u, n) + _osc(root * 2 * 4 ** u * 1.01, n)
    y = (x * 2 + 0.3 * tone) * _bell(u, 0.5, 1.5, 1.5)
    return _reverb(_pan(y, np.sin(TAU * 1.5 * t) * 0.8), rng, rt=1.5, mix=0.3)


def _alarm(rng, dur, root, ctx):
    n = _n(dur)
    t = np.arange(n) / SR
    f = np.where((t // 0.25) % 2 == 0, 880, 660)
    x = _filt(_osc(f, n, "square"), lambda fr: _lp(fr, 3000)) * 0.6
    return _st(_fades(x))


def _blips(rng, dur, root, ctx):
    n = _n(dur)
    x = np.zeros(n, np.float32)
    pos = 0
    while pos < n:
        ln = _n(rng.uniform(0.04, 0.1))
        f = rng.uniform(400, 2200)
        seg = _osc(f, ln, "square" if rng.random() < 0.5 else "sine") * 0.5
        x[pos:pos + ln] += _fades(seg[: n - pos], 0.002, 0.005)
        pos += ln + _n(rng.uniform(0.01, 0.06))
    return _pan(_filt(x, lambda fr: _lp(fr, 5000)), 0.0)


def _beep(rng, dur, root, ctx, freqs=(1000,), each=0.12, gap=0.05, kind="sine"):
    parts = []
    for f in freqs:
        parts.append(_fades(_osc(f, _n(each), kind) * (0.5 if kind != "sine" else 1.0), 0.003, 0.01))
        parts.append(np.zeros(_n(gap), np.float32))
    return _st(np.concatenate(parts))


def _notify(rng, dur, root, ctx):
    t = _t(0.6)
    x = np.zeros(len(t), np.float32)
    for i, f in enumerate((880, 1320)):
        s = _n(0.12 * i)
        tt = t[: len(t) - s]
        x[s:] += (np.sin(TAU * f * tt) * np.exp(-tt / 0.18)).astype(np.float32)
    return _st(_fades(x))


def _click(rng, dur, root, ctx):
    t = _t(0.04)
    x = _filt(_noise(rng, len(t)), lambda f: _bp(f, 3000, 0.5)) * np.exp(-t / 0.003).astype(np.float32)
    return _st(x)


def _glitch(rng, dur, root, ctx):
    n = _n(dur)
    out = np.zeros(n, np.float32)
    pos = 0
    while pos < n:
        ln = _n(rng.uniform(0.02, 0.07))
        kind = rng.integers(0, 4)
        if kind == 0:
            seg = _noise(rng, ln) * 0.5
        elif kind == 1:
            seg = _osc(rng.uniform(80, 3000), ln, "square") * 0.4
        elif kind == 2:
            seg = np.zeros(ln, np.float32)
        else:
            seg = np.round(_noise(rng, ln) * 2) / 4
        reps = int(rng.integers(1, 4))
        for _ in range(reps):
            m = min(ln, n - pos)
            if m <= 0:
                break
            out[pos:pos + m] = seg[:m]
            pos += m
    return _pan(out, _smooth_noise(rng, n, 10) * 0.6)


def _static(rng, dur, root, ctx, tune=False):
    n = _n(dur)
    t = np.arange(n) / SR
    x = _filt(_noise(rng, n), lambda f: _bp(f, 1500, 0.8)) * 0.5
    x += _filt(_impulses(rng, n, 40, 0.0005), lambda f: _hp(f, 800)) * 0.8
    if tune:
        f = 300 + 2700 * _bell(t / dur, 0.45, 1.5, 1.5)
        x += _osc(f, n) * 0.25
    else:
        x += _osc(900 + 300 * _smooth_noise(rng, n, 0.3), n) * 0.05
    return _st(_fades(x, 0.02, 0.05))


def _tone(rng, dur, root, ctx, f=425.0, on=None):
    n = _n(dur)
    x = _osc(f, n) * 0.5
    if on:
        t = np.arange(n) / SR
        x = x * ((t % (2 * on)) < on)
        x = _filt(x, lambda fr: _lp(fr, 3000))
    return _st(_fades(x))


def _countdown(rng, dur, root, ctx):
    spb = ctx["spb"]
    n = _n(spb * 3 + 0.7)
    x = np.zeros(n, np.float32)
    for i in range(4):
        f, ln = (1000, 0.15) if i < 3 else (1500, 0.6)
        s = _n(spb * i)
        seg = _fades(_osc(f, _n(ln)), 0.003, 0.03)
        x[s:s + len(seg)] += seg[: n - s]
    return _st(x)


def _clock(rng, dur, root, ctx):
    spb = ctx["spb"]
    n = _n(dur)
    x = np.zeros(n, np.float32)
    k = _n(0.05)
    tt = np.arange(k) / SR
    for i, s in enumerate(range(0, n, _n(spb))):
        f = 3200 if i % 2 == 0 else 2400
        seg = (np.sin(TAU * f * tt) * np.exp(-tt / 0.004)).astype(np.float32)
        seg += _noise(rng, k) * np.exp(-tt / 0.001).astype(np.float32) * 0.5
        x[s:s + k] += seg[: n - s]
    return _pan(x, 0.1)


def _heartbeat(rng, dur, root, ctx):
    n = _n(dur)
    x = np.zeros(n, np.float32)
    k = _n(0.25)
    tt = np.arange(k) / SR
    thump = (np.sin(TAU * (55 + 30 * np.exp(-tt / 0.03)) * tt) * np.exp(-tt / 0.06)).astype(np.float32)
    period = _n(60 / 68)
    for s in range(0, n, period):
        for off, a in ((0, 1.0), (_n(0.28), 0.65)):
            p = s + off
            if p < n:
                x[p:p + k] += thump[: n - p] * a
    return _st(np.tanh(1.5 * x))


def _vinyl(rng, dur, root, ctx):
    n = _n(dur)
    x = _filt(_impulses(rng, n, 25, 0.0003, 1.8), lambda f: _hp(f, 1200)) * 1.2
    x += _filt(_impulses(rng, n, 1.5, 0.002, 0.5), lambda f: _lp(f, 1500)) * 0.8
    x += _filt(_noise(rng, n), lambda f: _hp(f, 2000) * _lp(f, 9000)) * 0.02
    y = _st(x)
    y[:, 1] = _filt(_impulses(rng, n, 25, 0.0003, 1.8), lambda f: _hp(f, 1200)) * 1.2 + x * 0.3
    return _fades(y, 0.2, 0.3)


def _scratch(rng, dur, root, ctx):
    src_t = _t(0.6)
    src = np.zeros(len(src_t), np.float32)
    for mult in (1, 1.5, 2, 3):
        src += _osc(root * mult, len(src_t), "saw") * (1 / mult)
    src = src * 0.4 + _filt(_noise(rng, len(src_t)), lambda f: _bp(f, 2000, 1.0)) * 0.6
    n = _n(dur)
    t = np.arange(n) / SR
    pos = (0.25 + 0.2 * np.sin(TAU * 3.2 * t) * np.sin(TAU * 0.9 * t + 1)) * SR
    pos = np.clip(pos, 0, len(src) - 2)
    y = np.interp(pos, np.arange(len(src)), src).astype(np.float32)
    speed = np.abs(np.gradient(pos)) / 1.0
    y *= np.clip(speed / (speed.max() + 1e-9) * 1.5, 0, 1).astype(np.float32)
    return _st(_fades(_filt(y, lambda f: _hp(f, 150)), 0.005, 0.03))


def _hiss(rng, dur, root, ctx):
    n = _n(dur)
    return _fades(_filt(_st_noise(rng, n, 0.2), lambda f: _hp(f, 2500, 1) * _lp(f, 12000)) * 0.15, 0.3, 0.3)


def _chip(rng, dur, root, ctx, notes=(988, 1319), step=0.08, kind="square", glide=None):
    if glide:
        t = _t(dur)
        f = glide[0] + (glide[1] - glide[0]) * (t / dur)
        x = _osc(f, len(t), kind) * 0.4 * np.exp(-t / (dur * 0.8)).astype(np.float32)
        return _st(_fades(x))
    parts = []
    for i, f in enumerate(notes):
        ln = step if i < len(notes) - 1 else step * 3
        tt = _t(ln)
        parts.append(_osc(f, len(tt), kind) * 0.4 * (np.exp(-tt / ln).astype(np.float32) if i == len(notes) - 1 else 1))
    return _st(_fades(np.concatenate(parts)))


def _explosion_8bit(rng, dur, root, ctx):
    n = _n(dur)
    t = np.arange(n) / SR
    hold = (8 + 120 * t / dur).astype(int)
    x = np.zeros(n, np.float32)
    v, k = 0.0, 0
    noise = rng.uniform(-1, 1, n)
    for i in range(n):
        if k <= 0:
            v = noise[i]
            k = hold[i]
        x[i] = v
        k -= 1
    x = np.round(x * 4) / 4
    return _st(x * np.exp(-t / (dur * 0.35)).astype(np.float32) * 0.6)


def _gong(rng, dur, root, ctx):
    t = _t(dur)
    n = len(t)
    f0 = root / 2 * 1.4
    x = np.zeros(n, np.float32)
    for r_ in (1, 1.52, 2.0, 2.51, 2.93, 3.6, 4.2, 5.1, 6.3, 7.4, 8.8):
        bloom = 1 - np.exp(-t / (0.05 + 0.15 * r_))
        d = dur * 0.5 / r_ ** 0.4
        x += (np.sin(TAU * f0 * r_ * (1 + 0.001 * rng.standard_normal()) * t) * bloom * np.exp(-t / d) / r_ ** 0.5).astype(np.float32)
    x += _filt(_noise(rng, n), lambda f: _lp(f, 300)) * np.exp(-t / 0.05).astype(np.float32)
    return _reverb(x, rng, rt=3.5, mix=0.25)


def _bowl(rng, dur, root, ctx):
    t = _t(dur)
    n = len(t)
    f0 = root * 2
    x = np.zeros((n, 2), np.float32)
    for r_, a, d in ((1, 1, 0.5), (2.71, 0.5, 0.35), (5.15, 0.25, 0.2), (8.3, 0.12, 0.12)):
        for c, det in ((0, 1.0), (1, 1.0 + 0.6 / (f0 * r_))):
            x[:, c] += (a * np.sin(TAU * f0 * r_ * det * t) * np.exp(-t / (dur * d))).astype(np.float32)
    x += _st(_noise(rng, n) * np.exp(-t / 0.003).astype(np.float32) * 0.2)
    return x


def _fire(rng, dur, root, ctx):
    n = _n(dur)
    roar = _filt(_st_noise(rng, n, 0.5), lambda f: _lp(f, 500) * _hp(f, 40)) * (1 + 0.4 * _smooth_noise(rng, n, 2))[:, None]
    crack = np.stack([_filt(_impulses(rng, n, 12, 0.0015, 1.5), lambda f: _bp(f, 2500, 1.0)) for _ in range(2)], 1)
    return _fades(roar * 0.5 + crack * 2.5, 0.5, 0.8)


def _nature(rng, dur, root, ctx, kind="rain"):
    from .nature import KINDS
    layer = KINDS[kind](int(rng.integers(1, 1 << 30)))
    x = layer.read(_n(dur))
    return _fades(x, min(1.0, dur / 4), min(1.5, dur / 4))


# --------------------------------------------------------------------------- #
# Catalogus
# --------------------------------------------------------------------------- #
# Velden: label, cat, src ("synth"/"sf"), fn (synth), sf-gegevens, dur (s) of bars (instelbare lengte in maten),
# anchor ("start" of "end": eindigt op de gekozen tel, voor risers), sus (doorlopend), tonal (in de toonsoort).
CATALOG: dict[str, dict] = {}


def _syn(eid, label, cat, fn, dur=None, bars=None, anchor="start", sus=False, tonal=False, **kw):
    CATALOG[eid] = dict(label=label, cat=cat, src="synth", fn=fn, kw=kw, dur=dur, bars=bars, anchor=anchor,
                        sus=sus, tonal=tonal)


def _sf(eid, label, cat, bank, prog, dur=None, bars=None, ch=0, note=60, tonal=False, oct=0, hold=0.3,
        roll=None, tail=4.0, vel=110, rev=20, anchor="start", sus=False):
    CATALOG[eid] = dict(label=label, cat=cat, src="sf", bank=bank, prog=prog, ch=ch, note=note, tonal=tonal,
                        oct=oct, hold=hold, roll=roll, tail=tail, vel=vel, rev=rev, dur=dur, bars=bars,
                        anchor=anchor, sus=sus)


# Overgangen
_syn("whoosh", "Whoosh", "overgang", _whoosh, dur=0.9)
_syn("whoosh_lang", "Whoosh, lang", "overgang", _whoosh, dur=2.2, lo=200, hi=2800)
_syn("swish", "Swish (snel, licht)", "overgang", _whoosh, dur=0.3, lo=1500, hi=7500, peak=0.5)
_syn("swoosh_zwaar", "Swoosh, zwaar (met sub)", "overgang", _whoosh, dur=1.5, lo=120, hi=1800, sub=True)
_syn("whoosh_omgekeerd", "Omgekeerde whoosh (naar de tel toe)", "overgang", _whoosh, dur=1.6, rev=True, anchor="end")
_syn("riser", "Riser (ruis)", "overgang", _riser, bars=4, anchor="end")
_syn("riser_tonaal", "Riser, tonaal (in toonsoort)", "overgang", _riser, bars=4, anchor="end", tonal=True, tone=True)
_syn("uplifter", "Uplifter (kort)", "overgang", _uplifter, bars=1, anchor="end")
_syn("downlifter", "Downlifter", "overgang", _downlifter, bars=2)
_syn("reverse_bekken", "Omgekeerd bekken (synth)", "overgang", _reverse_cymbal, bars=1, anchor="end")
_syn("bekken_swell", "Bekken-swell", "overgang", _cymbal_swell, bars=2)
_sf("sf_reverse_cymbal", "Omgekeerd bekken (SoundFont)", "overgang", 0, 119, anchor="end", hold=2.5, tail=0.5)
# Impacts
_syn("impact", "Impact, filmisch", "impact", _impact, dur=3)
_syn("impact_kort", "Impact, kort", "impact", _impact, dur=2, big=False)
_syn("boom", "Boom (diep)", "impact", _boom, dur=4)
_syn("sub_drop", "Sub drop", "impact", _sub_drop, dur=2.0)
_syn("metaal_hit", "Metalen hit", "impact", _hit_metal, dur=3)
_syn("slam", "Slam", "impact", _slam, dur=1.5)
_sf("sf_explosie_hit", "Explosie-hit", "impact", 3, 127, hold=1.5)
_sf("sf_taiko", "Taiko-slag", "impact", 0, 116, note=48, hold=1.0)
_sf("sf_concert_bd", "Concert-basdrum", "impact", 8, 116, note=48, hold=1.5)
_sf("sf_orchestra_hit", "Orkest-hit (in toonsoort)", "impact", 0, 55, tonal=True, hold=0.6)
# Filmisch
_syn("braam", "Braam (in toonsoort)", "designed", _braam, dur=3.0, tonal=True)
_syn("stinger_mineur", "Stinger, mineur", "designed", _stinger, dur=3.0, tonal=True)
_syn("stinger_majeur", "Stinger, majeur", "designed", _stinger, dur=3.0, tonal=True, minor=False)
_syn("drone_donker", "Drone, donker", "designed", _drone, bars=4, sus=True, tonal=True)
_syn("drone_spanning", "Drone, spanning", "designed", _drone, bars=4, sus=True, tonal=True, dark=False)
_syn("rumble", "Rumble (laag gerommel)", "designed", _rumble, bars=4, sus=True)
_syn("shimmer", "Shimmer (glinstering)", "designed", _shimmer, bars=4, sus=True, tonal=True)
_syn("gong", "Gong", "designed", _gong, dur=7.0, tonal=True)
# Sci-fi
_syn("laser", "Laser-zap", "scifi", _laser, dur=0.35)
_syn("laser_omhoog", "Laser omhoog", "scifi", _laser, dur=0.45, f0=250.0, f1=3200.0)
_syn("power_up", "Power-up", "scifi", _power, dur=1.6)
_syn("power_down", "Power-down", "scifi", _power, dur=1.8, up=False)
_syn("teleport", "Teleport", "scifi", _teleport, dur=1.6, tonal=True)
_syn("warp", "Warp", "scifi", _warp, dur=2.0, tonal=True)
_syn("alarm_scifi", "Alarm (ruimteschip)", "scifi", _alarm, bars=2, sus=True)
_syn("robot_blips", "Robot-blips", "scifi", _blips, dur=1.5)
_sf("sf_starship", "Ruimteschip", "scifi", 8, 125, bars=2, sus=True)
_sf("sf_shooting_star", "Vallende ster", "scifi", 12, 127, hold=1.5)
_sf("sf_interference", "Storing", "scifi", 11, 127, bars=1, sus=True)
_sf("sf_lasergun", "Laserpistool", "scifi", 2, 127, hold=0.5)
# UI
_syn("beep", "Piep", "ui", _beep, dur=0.2)
_syn("beep_dubbel", "Dubbele piep", "ui", _beep, dur=0.4, freqs=(1000, 1000))
_syn("melding", "Melding (twee tonen)", "ui", _notify, dur=0.6)
_syn("bevestiging", "Bevestiging (oplopend)", "ui", _beep, dur=0.5, freqs=(1047, 1319, 1568), each=0.08, gap=0.01)
_syn("fout", "Foutmelding (zoem)", "ui", _beep, dur=0.8, freqs=(150, 150), each=0.3, gap=0.08, kind="square")
_syn("klik", "Klik", "ui", _click, dur=0.04)
_syn("glitch", "Glitch / stotter", "ui", _glitch, dur=0.8)
_syn("radio_ruis", "Radioruis", "ui", _static, bars=2, sus=True)
_syn("radio_afstemmen", "Radio afstemmen", "ui", _static, dur=2.5, tune=True)
_syn("kiestoon", "Kiestoon", "ui", _tone, bars=1, sus=True)
_syn("ingesprek", "In gesprek-toon", "ui", _tone, bars=2, sus=True, on=0.5)
_syn("aftellen", "Aftellen (3-2-1-piep, op de tel)", "ui", _countdown, dur=None)
_syn("klok", "Klok tikt (op de tel)", "ui", _clock, bars=2, sus=True)
_sf("sf_filter_snap", "Filter-snap", "ui", 11, 121, hold=0.3)
_sf("sf_white_noise", "Witte-ruisgolf", "ui", 12, 122, bars=1, sus=True)
# Retro
_syn("vinyl", "Vinylgekraak", "retro", _vinyl, bars=4, sus=True)
_syn("scratch", "Platenscratch", "retro", _scratch, dur=0.9, tonal=True)
_syn("bandruis", "Bandruis", "retro", _hiss, bars=4, sus=True)
_syn("8bit_munt", "8-bit munt", "retro", _chip, dur=0.35)
_syn("8bit_sprong", "8-bit sprong", "retro", _chip, dur=0.3, glide=(300, 900))
_syn("8bit_powerup", "8-bit power-up", "retro", _chip, dur=0.6, notes=(523, 659, 784, 1047, 1319, 1568), step=0.05)
_syn("8bit_laser", "8-bit laser", "retro", _chip, dur=0.25, glide=(1500, 200))
_syn("8bit_explosie", "8-bit explosie", "retro", _explosion_8bit, dur=1.0)
_syn("8bit_game_over", "8-bit game over", "retro", _chip, dur=1.2, notes=(784, 740, 698, 659), step=0.22, kind="tri")
# Muzikaal
_sf("crash", "Crashbekken", "muziek", 0, 0, ch=9, note=49, hold=0.5, tail=4)
_sf("crash_china", "China-bekken", "muziek", 0, 0, ch=9, note=52, hold=0.5, tail=4)
_sf("splash", "Splash-bekken", "muziek", 0, 0, ch=9, note=55, hold=0.5, tail=3)
_sf("sf_cymbal_crash2", "Bekken, groot", "muziek", 11, 119, hold=1.0)
_sf("roffel_snare", "Snareroffel (crescendo)", "muziek", 0, 0, ch=9, note=38, bars=1, anchor="end", roll=0.055, tail=1)
_sf("roffel_tom", "Tomroffel (crescendo)", "muziek", 0, 0, ch=9, note=45, bars=1, anchor="end", roll=0.08, tail=1)
_sf("roffel_pauken", "Paukenroffel (in toonsoort)", "muziek", 0, 47, tonal=True, oct=-1, bars=2, anchor="end", roll=0.06, tail=2)
_sf("pauk", "Pauk-slag (in toonsoort)", "muziek", 0, 47, tonal=True, oct=-1, hold=1.0)
_sf("roffel_bekken", "Bekkenroffel (crescendo)", "muziek", 0, 0, ch=9, note=51, bars=2, anchor="end", roll=0.06, tail=2)
_sf("sf_synth_drum", "Synth-drum ('pew', disco)", "muziek", 0, 118, note=60, hold=0.5)
_sf("sf_808_tom", "808-tom", "muziek", 8, 118, note=50, hold=0.6)
_sf("sf_melodic_tom", "Melodische tom", "muziek", 0, 117, note=55, hold=0.6)
_sf("sf_woodblock", "Woodblock", "muziek", 0, 115, note=72, hold=0.2)
_sf("sf_castagnetten", "Castagnetten", "muziek", 8, 115, note=60, hold=0.3)
_sf("sf_agogo", "Agogo", "muziek", 0, 113, note=72, hold=0.3)
_sf("vibraslap", "Vibraslap", "muziek", 0, 0, ch=9, note=58, hold=0.8)
_sf("sf_kerkklokken", "Kerkklokken (in toonsoort)", "muziek", 8, 14, tonal=True, hold=2.0, tail=6)
_sf("sf_beiaard", "Beiaard (in toonsoort)", "muziek", 9, 14, tonal=True, oct=1, hold=1.5, tail=5)
_sf("sf_klokkentoren", "Klokkentoren (in toonsoort)", "muziek", 11, 14, tonal=True, hold=2.0, tail=6)
_sf("sf_tinker_bell", "Tinkelbel (in toonsoort)", "muziek", 0, 112, tonal=True, oct=1, hold=1.0, tail=3)
_sf("sf_kerstbellen", "Kerstbellen (in toonsoort)", "muziek", 12, 10, tonal=True, oct=1, hold=1.5, tail=3)
_sf("sf_rinkelbellen", "Rinkelende belletjes", "muziek", 11, 8, tonal=True, oct=1, hold=1.5, tail=3)
_sf("sf_windgong", "Windgong (chimes)", "muziek", 5, 124, hold=3.0)
_syn("klankschaal", "Klankschaal (in toonsoort)", "muziek", _bowl, dur=8.0, tonal=True)
# FX-klanken (GM 96-103 en GS-varianten), in de toonsoort, aanhoudend
for _eid, _lab, _b, _p in (("fx_ijsregen", "IJsregen", 0, 96), ("fx_soundtrack", "Soundtrack", 0, 97),
                           ("fx_kristal", "Kristal", 0, 98), ("fx_atmosfeer", "Atmosfeer", 0, 99),
                           ("fx_helderheid", "Helderheid", 0, 100), ("fx_goblin", "Goblin", 0, 101),
                           ("fx_echo_drops", "Echo-druppels", 0, 102), ("fx_echo_pan", "Echo-pan", 2, 102),
                           ("fx_sterrenthema", "Sterrenthema", 0, 103), ("fx_zonnewind", "Zonnewind", 11, 89),
                           ("fx_mysterie", "Mysterie-pad", 11, 96), ("fx_synth_chime", "Synth-chime", 11, 98)):
    _sf(_eid, _lab, "fxpad", _b, _p, tonal=True, bars=2, sus=True, tail=4)
# Natuur & weer
_syn("bed_regen", "Regen (zacht, levendig)", "natuur", _nature, bars=8, sus=True, kind="rain")
_syn("bed_zee", "Zee (aanrollende golven)", "natuur", _nature, bars=8, sus=True, kind="ocean")
_syn("bed_wind", "Wind (vlagen)", "natuur", _nature, bars=8, sus=True, kind="wind")
_syn("vuur", "Knisperend vuur", "natuur", _fire, bars=4, sus=True)
_sf("sf_regen", "Regenbui", "natuur", 1, 122, bars=4, sus=True)
_sf("sf_onweer", "Onweer / donder", "natuur", 2, 122, hold=3.0, tail=5)
_sf("sf_wind", "Wind (SoundFont)", "natuur", 3, 122, bars=4, sus=True)
_sf("sf_huilende_wind", "Huilende wind", "natuur", 11, 122, bars=4, sus=True)
_sf("sf_beekje", "Kabbelend beekje", "natuur", 4, 122, bars=4, sus=True)
_sf("sf_bubbels", "Bubbels", "natuur", 5, 122, bars=2, sus=True)
_sf("sf_branding", "Branding", "natuur", 0, 122, bars=4, sus=True)
# Dieren
_sf("sf_vogels", "Vogels", "dieren", 0, 123, bars=4, sus=True)
_sf("sf_vogel2", "Vogel (fluiten)", "dieren", 3, 123, bars=2, sus=True)
_sf("sf_hond", "Hond (blaffen)", "dieren", 1, 123, hold=1.0)
_sf("sf_paard", "Galopperend paard", "dieren", 2, 123, bars=2, sus=True)
# Mensen
_sf("sf_applaus", "Applaus", "mensen", 0, 126, bars=4, sus=True)
_sf("sf_lachen", "Lachen", "mensen", 1, 126, hold=2.0)
_sf("sf_schreeuw", "Schreeuw", "mensen", 2, 126, hold=1.5)
_sf("sf_stoot", "Stoot / klap", "mensen", 3, 126, hold=0.4)
_sf("sf_hartslag", "Hartslag (SoundFont)", "mensen", 4, 126, bars=2, sus=True)
_syn("hartslag", "Hartslag (synth)", "mensen", _heartbeat, bars=2, sus=True)
_sf("sf_voetstappen", "Voetstappen", "mensen", 5, 126, bars=2, sus=True)
_sf("sf_adem", "Ademgeluid", "mensen", 0, 121, hold=1.5)
# Voertuigen
_sf("sf_helikopter", "Helikopter", "voertuig", 0, 125, bars=4, sus=True)
_sf("sf_motor", "Automotor", "voertuig", 1, 125, bars=2, sus=True)
_sf("sf_remmen", "Auto remt", "voertuig", 2, 125, hold=2.0)
_sf("sf_auto_voorbij", "Auto rijdt voorbij", "voertuig", 3, 125, hold=3.0)
_sf("sf_auto_crash", "Auto-crash", "voertuig", 4, 125, hold=2.0)
_sf("sf_sirene", "Sirene", "voertuig", 5, 125, bars=4, sus=True)
_sf("sf_trein", "Trein", "voertuig", 6, 125, bars=4, sus=True)
_sf("sf_straaljager", "Straalvliegtuig", "voertuig", 7, 125, hold=4.0)
# Huis
_sf("sf_telefoon1", "Telefoon (oud)", "huis", 0, 124, bars=2, sus=True)
_sf("sf_telefoon2", "Telefoon (elektronisch)", "huis", 1, 124, bars=2, sus=True)
_sf("sf_deur_kraakt", "Krakende deur", "huis", 2, 124, hold=2.0)
_sf("sf_deur", "Deur dicht", "huis", 3, 124, hold=0.8)
_sf("sf_kras", "Kras", "huis", 4, 124, hold=0.8)
# Wapens & explosies
_sf("sf_geweerschot", "Geweerschot", "wapens", 0, 127, hold=0.5)
_sf("sf_machinegeweer", "Machinegeweer", "wapens", 1, 127, bars=1, sus=True)
_sf("sf_explosie", "Explosie", "wapens", 3, 127, hold=2.0, tail=5)
_sf("sf_burst", "Ruisstoot (burst)", "wapens", 9, 125, hold=1.0)
# Instrumentgeluiden
_sf("sf_fret_noise", "Gitaar: fretgeluid", "instrument", 0, 120, hold=0.5)
_sf("sf_cut_noise", "Gitaar: snaren afdempen", "instrument", 1, 120, hold=0.3)
_sf("sf_string_slap", "Bas: string slap", "instrument", 2, 120, hold=0.3)
_sf("sf_feedback", "Gitaar-feedback (in toonsoort)", "instrument", 8, 31, tonal=True, oct=1, bars=2, sus=True)
_sf("sf_feedback_gitaar", "Feedbackgitaar (in toonsoort)", "instrument", 8, 30, tonal=True, bars=2, sus=True)
_sf("sf_fluit_klik", "Fluit: kleppen", "instrument", 1, 121, hold=0.3)


# --------------------------------------------------------------------------- #
# Eigen effecten
# --------------------------------------------------------------------------- #

def ensure_user_dir() -> Path:
    USER_DIR.mkdir(parents=True, exist_ok=True)
    readme = USER_DIR / "LEES MIJ.txt"
    if not readme.exists():
        readme.write_text(
            "Eigen geluidseffecten voor BackingTrack\n"
            "=======================================\n\n"
            "Zet hier audiobestanden neer (WAV, AIFF, FLAC, MP3, M4A, OGG). Ze verschijnen in de app onder\n"
            "'Eigen effecten'. Een submap wordt een eigen categorie, bijvoorbeeld:\n\n"
            "  Effecten/Whooshes/whoosh_01.wav\n"
            "  Effecten/Publiek/stadion.mp3\n\n"
            "Bronnen: je eigen opnames, Epidemic Sound (met abonnement; let op hun licentie),\n"
            "Freesound.org (let per geluid op de licentie, bv. CC0), Pixabay Sound Effects.\n\n"
            "Klik in de app op 'Vernieuwen' nadat je bestanden hebt toegevoegd.\n", encoding="utf-8")
    return USER_DIR


def user_effects() -> list[dict]:
    if not USER_DIR.exists():
        return []
    out = []
    for p in sorted(USER_DIR.rglob("*")):
        if len(out) >= 3000:
            break
        if not p.is_file() or p.suffix.lower() not in USER_EXT or any(x.startswith(".") for x in p.parts):
            continue
        rel = p.relative_to(USER_DIR).as_posix()
        sub = rel.split("/")[0] if "/" in rel else ""
        out.append({"id": "user:" + rel, "label": p.stem.replace("_", " "), "cat": "eigen", "group": sub,
                    "src": "user", "anchor": "start", "sus": False, "tonal": False, "bars": None,
                    "adjustable": True})
    return out


def _user_path(eid: str) -> Path:
    rel = eid[len("user:"):]
    p = (USER_DIR / rel).resolve()
    if USER_DIR.resolve() not in p.parents or not p.is_file():
        raise ValueError(f"Eigen effect niet gevonden: {rel}")
    return p


def _load_any(path: Path) -> np.ndarray:
    try:
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception:
        af = find_afconvert()
        if not af:
            raise ValueError(f"Kan {path.name} niet lezen (afconvert ontbreekt).")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "x.wav"
            proc = subprocess.run([af, "-f", "WAVE", "-d", f"LEF32@{SR}", str(path), str(out)],
                                  capture_output=True, text=True, timeout=120)
            if proc.returncode != 0:
                raise ValueError(f"Kan {path.name} niet lezen.")
            data, sr = sf.read(str(out), dtype="float32", always_2d=True)
    if sr != SR:
        n = int(round(len(data) * SR / sr))
        xs = np.linspace(0, len(data) - 1, n)
        data = np.stack([np.interp(xs, np.arange(len(data)), data[:, c]) for c in range(data.shape[1])], 1)
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    return data[:, :2].astype(np.float32)


# --------------------------------------------------------------------------- #
# Renderen
# --------------------------------------------------------------------------- #

def spec(eid: str) -> dict:
    if eid.startswith("user:"):
        _user_path(eid)
        return {"label": Path(eid).stem.replace("_", " "), "cat": "eigen", "src": "user", "anchor": "start",
                "sus": False, "tonal": False, "bars": None, "dur": None}
    if eid not in CATALOG:
        raise ValueError(f"Onbekend effect: {eid}")
    return CATALOG[eid]


def adjustable(s: dict) -> bool:
    return s.get("bars") is not None or s.get("src") == "user"


def _duration(s: dict, bars: Optional[float], spb: float) -> Optional[float]:
    if s.get("src") == "user":
        return bars * 4 * spb if bars else None
    if s.get("bars") is not None:
        return (bars or s["bars"]) * 4 * spb
    return s.get("dur")


def _root_hz(root_pc: int) -> float:
    return 440.0 * 2 ** ((root_pc - 9) / 12) / 2          # rond C3–B3


def _trim(x: np.ndarray, lead: bool = True) -> np.ndarray:
    a = np.max(np.abs(x), axis=1) if x.ndim == 2 else np.abs(x)
    thr = 1e-4 * (float(a.max()) or 1.0) + 1e-6
    idx = np.nonzero(a > thr)[0]
    if not len(idx):
        return x[:1]
    start = max(0, idx[0] - _n(0.002)) if lead else 0
    return _fades(x[start: idx[-1] + _n(0.01)], 0.0, 0.03)


def _level(x: np.ndarray, sus: bool) -> np.ndarray:
    x = _st(x).astype(np.float32)
    if sus:
        rms = float(np.sqrt(np.mean(x ** 2))) or 1.0
        x = x * (0.07 / rms)
        peak = float(np.max(np.abs(x)))
        if peak > 0.6:
            x = 0.6 * np.tanh(x / 0.6)
    else:
        peak = float(np.max(np.abs(x))) or 1.0
        x = x * (0.42 / peak)
    return x.astype(np.float32)


def _sf_render(s: dict, dur: Optional[float], root_pc: int, work: Path) -> np.ndarray:
    import mido
    fs, sf2 = find_fluidsynth(), find_soundfont()
    if not fs or not sf2:
        raise ValueError("FluidSynth of de SoundFont ontbreekt: SoundFont-effecten zijn niet beschikbaar.")
    tpb, sec = 480, 960                                   # tempo 120: 1 s = 960 ticks
    ch = s["ch"]
    note = 48 + root_pc + 12 * s["oct"] if s["tonal"] else s["note"]
    mf = mido.MidiFile(ticks_per_beat=tpb)
    tr = mido.MidiTrack()
    mf.tracks.append(tr)
    tr.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
    if ch != 9:
        tr.append(mido.Message("control_change", channel=ch, control=0, value=s["bank"], time=0))
        tr.append(mido.Message("control_change", channel=ch, control=32, value=0, time=0))
    tr.append(mido.Message("program_change", channel=ch, program=s["prog"], time=0))
    for cc, v in ((7, 110), (10, 64), (91, s["rev"]), (93, 0)):
        tr.append(mido.Message("control_change", channel=ch, control=cc, value=v, time=0))
    hold = dur if (s["sus"] or s["roll"]) and dur else s["hold"]
    events = []                                           # (tick, msg)
    if s["roll"]:
        step = s["roll"]                                  # seconden tussen de slagen
        k = max(2, int(hold / step))
        for i in range(k):
            vel = int(30 + 95 * (i / max(1, k - 1)) ** 1.5)
            t0 = int(i * step * sec)
            events.append((t0, mido.Message("note_on", channel=ch, note=note, velocity=vel)))
            events.append((t0 + int(step * 0.8 * sec), mido.Message("note_off", channel=ch, note=note, velocity=0)))
    else:
        events.append((0, mido.Message("note_on", channel=ch, note=note, velocity=s["vel"])))
        events.append((int(hold * sec), mido.Message("note_off", channel=ch, note=note, velocity=0)))
    events.sort(key=lambda e: e[0])
    last = 0
    for tick, msg in events:
        tr.append(msg.copy(time=tick - last))
        last = tick
    tr.append(mido.MetaMessage("end_of_track", time=int(s["tail"] * sec)))
    mid, wav = work / "fx.mid", work / "fx.wav"
    mf.save(str(mid))
    renderer.render_midi(fs, sf2, mid, wav, gain=0.6)
    x = renderer.load(wav)
    if s["sus"] and dur:                                  # aanhoudend: na de gekozen lengte zacht laten uitklinken
        n = _n(dur)
        tail = _n(min(1.5, s["tail"]))
        x = x[: n + tail].copy()
        k = min(tail, len(x) - min(n, len(x)))
        if k > 0:
            x[n:n + k] *= np.linspace(1, 0, k, dtype=np.float32)[:, None] ** 2
    return _trim(x)


def _cache_key(eid: str, dur: Optional[float], root_pc: int, spb: float) -> str:
    raw = json.dumps([CACHE_VERSION, eid, None if dur is None else round(dur, 3), root_pc, round(spb, 4)])
    return hashlib.sha1(raw.encode()).hexdigest()[:20]


def render(eid: str, bars: Optional[float] = None, bpm: float = 100.0, root_pc: int = 0) -> np.ndarray:
    """Effect als stereo float32 op 44,1 kHz, op standaardluidheid. Wordt gecachet."""
    s = spec(eid)
    spb = 60.0 / bpm
    dur = _duration(s, bars, spb)
    key_root = root_pc if s.get("tonal") else 0
    if s["src"] == "user":
        p = _user_path(eid)
        st = p.stat()
        key = hashlib.sha1(json.dumps([CACHE_VERSION, eid, st.st_size, st.st_mtime_ns,
                                       None if dur is None else round(dur, 3)]).encode()).hexdigest()[:20]
    else:
        key = _cache_key(eid, dur, key_root, spb if eid in ("aftellen", "klok") else 0)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cp = CACHE_DIR / f"{key}.wav"
    if cp.exists():
        x, _ = sf.read(str(cp), dtype="float32", always_2d=True)
        return x
    seed = int(hashlib.sha1(eid.encode()).hexdigest()[:8], 16)
    rng = np.random.default_rng(seed)
    if s["src"] == "synth":
        d = dur if dur is not None else 1.0
        x = s["fn"](rng, d, _root_hz(key_root), {"spb": spb}, **s["kw"])
        x = _level(x, s["sus"])
    elif s["src"] == "sf":
        with tempfile.TemporaryDirectory(prefix="bt_sfx_") as td:
            x = _level(_sf_render(s, dur, key_root, Path(td)), s["sus"])
    else:
        x = _load_any(_user_path(eid))
        peak = float(np.max(np.abs(x))) or 1.0
        x = x * (0.42 / peak)
        if dur:
            n = _n(dur)
            if len(x) >= n:
                x = _fades(x[:n], 0.0, 0.05)
            else:                                          # korter dan gevraagd: herhalen met korte overvloeiing
                reps = []
                while sum(len(r) for r in reps) < n:
                    reps.append(_fades(x, 0.01, 0.01))
                x = _fades(np.concatenate(reps)[:n], 0.0, 0.05)
    x = x.astype(np.float32)
    tmp = cp.with_suffix(".tmp.wav")
    sf.write(str(tmp), x, SR, subtype="FLOAT")
    tmp.replace(cp)
    _prune_cache()
    return x


def _prune_cache(keep: int = 400) -> None:
    files = sorted(CACHE_DIR.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in files[keep:]:
        p.unlink(missing_ok=True)


def preview_file(eid: str, bpm: float = 100.0, root_pc: int = 0) -> Path:
    """Kort voorbeeld (16-bit WAV) voor de ▶-knop in de app."""
    s = spec(eid)
    bars = None
    if s.get("bars") is not None:
        bars = min(s["bars"], 2)
    x = render(eid, bars, bpm, root_pc)
    x = x[: _n(12.0)]
    peak = float(np.max(np.abs(x))) or 1.0
    x = _fades(x * (0.8 / peak), 0.0, 0.05)
    key = hashlib.sha1(json.dumps([eid, bpm, root_pc, CACHE_VERSION]).encode()).hexdigest()[:16]
    out = CACHE_DIR / f"preview_{key}.wav"
    if not out.exists():
        sf.write(str(out), x, SR, subtype="PCM_16")
    return out


# --------------------------------------------------------------------------- #
# Catalogus voor de app en het effectenspoor van een nummer
# --------------------------------------------------------------------------- #

def options() -> dict:
    effects = []
    for eid, s in CATALOG.items():
        effects.append({"id": eid, "label": s["label"], "cat": s["cat"], "src": s["src"], "anchor": s["anchor"],
                        "sus": s["sus"], "tonal": s["tonal"], "bars": s["bars"], "adjustable": adjustable(s)})
    effects += user_effects()
    return {"categories": [{"id": c, "label": l, "icon": i} for c, l, i in CATEGORIES],
            "effects": effects, "user_dir": str(USER_DIR),
            "counts": {"builtin": len(CATALOG), "user": len(effects) - len(CATALOG)}}


def section_key(s: dict) -> Optional[str]:
    if s.get("solo"):
        return f"s{s['solo']}"
    if s.get("base_index") is not None:
        return f"b{s['base_index']}"
    return None


def build_stem(effects: list, sections: list[dict], bpm: float, n_samples: int,
               root_pc: int) -> tuple[Optional[np.ndarray], list[dict], list[str]]:
    """Alle effecten op hun plek in één stereospoor (start op maat 1), plus een overzicht en waarschuwingen."""
    if not effects:
        return None, [], []
    spb = 60.0 / bpm
    secs = {section_key(s): s for s in sections if section_key(s)}
    warnings: list[str] = []
    jobs = {}
    placed = []
    for i, e in enumerate(effects):
        e = e if isinstance(e, dict) else e.model_dump()
        sec = secs.get(e["section"])
        try:
            s = spec(e["effect"])
        except ValueError as ex:
            warnings.append(f"Effect {i + 1}: {ex}")
            continue
        if sec is None:
            warnings.append(f"Effect {i + 1} ({s['label']}): het gekozen deel bestaat niet meer, overgeslagen.")
            continue
        bar = min(int(e.get("bar", 0)), sec["bars"])
        beat = float(e.get("beat", 0))
        bars = e.get("bars") if adjustable(s) else None
        if bars:
            bars = bars * float(sec.get("bb", 4.0)) / 4.0      # lengte in maten van deze maatsoort
        k = (e["effect"], bars)
        jobs[k] = None
        placed.append((i, e, s, sec, bar, beat, bars, k))
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {k: pool.submit(render, k[0], k[1], bpm, root_pc) for k in jobs}
        for k, f in futs.items():
            try:
                jobs[k] = f.result()
            except Exception as ex:                       # één kapot effect mag de rest niet tegenhouden
                warnings.append(f"{spec(k[0])['label']}: {ex}")
    out = np.zeros((n_samples, 2), np.float32)
    info = []
    for i, e, s, sec, bar, beat, bars, k in placed:
        x = jobs.get(k)
        if x is None:
            continue
        t = ((sec["start_bar"] + bar) * float(sec.get("bb", 4.0)) + beat) * spb
        anchor = e.get("anchor") or s["anchor"]
        hit = len(x) if s["src"] == "synth" else _hit_point(x)       # synth-risers eindigen precies op de tel
        start = t if anchor == "start" else t - hit / SR
        g = 10 ** (float(e.get("gain_db", 0)) / 20)
        p = float(e.get("pan", 0))
        th = (p + 1) * np.pi / 4
        y = x * np.array([math.cos(th) * math.sqrt(2), math.sin(th) * math.sqrt(2)], np.float32) * g
        s0 = int(round(start * SR))
        if s0 < 0:
            y = y[-s0:]
            s0 = 0
        m = min(len(y), n_samples - s0)
        if m > 0:
            out[s0:s0 + m] += y[:m]
        info.append({"n": i + 1, "effect": e["effect"], "label": s["label"], "section": e["section"],
                     "section_label": sec["label"], "bar": bar, "beat": beat, "anchor": anchor,
                     "time": round(max(0.0, start), 2), "length": round(len(x) / SR, 2),
                     "gain_db": e.get("gain_db", 0), "pan": p})
    return out, info, warnings


def _hit_point(x: np.ndarray) -> int:
    """Waar een 'naar de tel toe'-effect zijn hoogtepunt heeft (luidste moment): dat valt op de tel,
    de galm erna mag doorklinken."""
    blk = 441
    a = np.max(np.abs(x), axis=1)
    m = len(a) // blk
    if m < 2:
        return len(x)
    env = a[: m * blk].reshape(m, blk).max(axis=1)
    i = int(np.argmax(env))
    seg = a[i * blk:(i + 1) * blk]
    return i * blk + int(np.argmax(seg))


def cue_sheet(info: list[dict], bpm: float) -> str:
    lines = ["Geluidseffecten (07_Effecten.wav begint op maat 1)", ""]
    for x in sorted(info, key=lambda d: d["time"]):
        mm, ss = divmod(x["time"], 60)
        beat = x["beat"] + 1
        lines.append(f"  {int(mm)}:{ss:05.2f}  {x['section_label']}, maat {x['bar'] + 1}, tel {beat:g}"
                     f"{' (eindigt hier)' if x['anchor'] == 'end' else ''}  ->  {x['label']}"
                     f"  ({x['gain_db']:+g} dB{', pan ' + format(x['pan'], '+.1f') if x['pan'] else ''})")
    return "\n".join(lines) + "\n"
