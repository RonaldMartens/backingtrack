"""Tonewheel-orgel (B3/C3-stijl), zelf gesynthetiseerd in plaats van een General-MIDI-sample.

Zoals het echte instrument:
- 91 toonwielen die altijd draaien: elke toets schakelt via de drawbars wielen in, dus noten die
  hetzelfde wiel delen tellen fase-coherent op (dat geeft de typische 'dichte' Hammond-akkoorden).
- 9 drawbars (16', 5⅓', 8', 4', 2⅔', 2', 1⅗', 1⅓', 1'), elke stap ≈ 3 dB; foldback onder en boven.
- Wielen zijn net niet zuiver gestemd en niet helemaal sinusvormig; een beetje overspraak (leakage).
- Key-click: de contacten sluiten abrupt (met wat contactruis).
- Percussie (2e of 3e harmonische, snel of langzaam uitstervend), 'single trigger': alleen bij een nieuwe
  aanslag als er geen andere toetsen meer ingedrukt zijn – precies zoals op een B3.
- Het volumepedaal (CC11-curve uit de generator).
Daarna gaat het signaal door de voorversterker en de Leslie in tone_fx.py.
"""
from __future__ import annotations

import numpy as np

from .config import SAMPLE_RATE as SR
from .config import TICKS_PER_BEAT as T

FOOTAGE = [-12, 7, 0, 12, 19, 24, 28, 31, 36]     # halve tonen t.o.v. de toets, per drawbar
_HOP = 32
_BLOCK = 1 << 15


def drawbar_levels(reg: str) -> list[float]:
    """'888000000' -> lineaire niveaus (8 = 1.0, elke stap lager ≈ -3 dB, 0 = uit)."""
    digits = [int(c) for c in reg.replace(" ", "")][:9]
    return [0.0 if d <= 0 else 10 ** (-3.0 * (8 - d) / 20) for d in digits]


def _wheel(m: int) -> int:
    while m > 114:        # boven het hoogste wiel vouwt het een octaaf terug
        m -= 12
    while m < 24:         # 16' in het laagste octaaf: foldback
        m += 12
    return m


_DETUNE = np.random.default_rng(1955).uniform(-0.8, 0.8, 128)   # centen: tandwielverhoudingen zijn niet exact


def _freq(m: int) -> float:
    return 440.0 * 2 ** ((m - 69 + _DETUNE[m] / 100) / 12)


def render(notes, spb: float, n: int, expression: list, drawbars: str, perc: str = "", perc_fast: bool = True,
           click: float = 1.0) -> np.ndarray:
    """Noten (ticks) -> mono orgelsignaal van n samples."""
    sec = spb / T
    levels = drawbar_levels(drawbars)
    if perc:
        levels = [lv * 0.7 for lv in levels]          # 'normal'-percussie zet de drawbars iets terug
    k = n // _HOP + 2
    env: dict[int, np.ndarray] = {}

    def add(wheel: int, s: int, e: int, a: float) -> None:
        d = env.get(wheel)
        if d is None:
            d = env[wheel] = np.zeros(k + 1, np.float32)
        d[s] += a
        d[e] -= a

    spans = []
    for nt in notes:
        t0 = nt.tick * sec
        t1 = (nt.tick + nt.dur) * sec
        s = min(k - 1, int(t0 * SR / _HOP))
        e = min(k, max(s + 1, int(t1 * SR / _HOP)))
        spans.append((t0, t1, nt.pitch, s, e))
        for off, lv in zip(FOOTAGE, levels):
            if lv > 0:
                w = _wheel(nt.pitch + off)
                add(w, s, e, lv)
    # contacten: abrupt aan (≈1,5 ms), iets zachter los (≈4 ms)
    att = np.ones(2, np.float32) / 2
    leak: dict[int, np.ndarray] = {}
    for w, d in env.items():
        a = np.cumsum(d)[:k]
        a = np.maximum(np.convolve(a, att)[:k], np.convolve(a, np.ones(6, np.float32) / 6)[:k])
        env[w] = a
        v = _wheel(w + 19)                                  # overspraak tussen wielen (heel zacht)
        if v in env:
            leak[v] = leak.get(v, 0) + a * 0.006
    for v, a in leak.items():
        env[v] = env[v] + a

    out = np.zeros(n, np.float32)
    frames = np.arange(k) * _HOP
    phase0 = {w: np.random.default_rng(w).uniform(0, 2 * np.pi) for w in env}
    kk = np.arange(_BLOCK, dtype=np.float64)
    hb = _BLOCK // _HOP
    for w, e in env.items():
        f = _freq(w)
        om = 2 * np.pi * f / SR
        h3 = 0.05 if w < 45 else 0.015 if w < 70 else 0.0          # lage wielen zijn niet helemaal sinus
        if not h3:
            sb = np.sin(om * kk).astype(np.float32)
            cb = np.cos(om * kk).astype(np.float32)
        else:
            cb3 = np.cos(3 * om * kk).astype(np.float32)
            cb1 = np.cos(om * kk).astype(np.float32)
            s1 = np.sin(om * kk).astype(np.float32)
            s3 = np.sin(3 * om * kk).astype(np.float32)
        for a in range(0, n, _BLOCK):
            fa = a // _HOP
            seg = e[fa:fa + hb]
            nz = np.nonzero(seg > 1e-5)[0]
            if not len(nz):
                continue
            lo, hi = nz[0] * _HOP, min(n - a, (nz[-1] + 1) * _HOP)
            if hi <= lo:
                continue
            g = np.repeat(seg[nz[0]:nz[-1] + 1], _HOP)[:hi - lo]
            th = (om * a + phase0[w]) % (2 * np.pi)
            if h3:   # sin(x+θ) + h3·sin(3x+3θ)
                y = (s1[lo:hi] * np.cos(th) + cb1[lo:hi] * np.sin(th)
                     + h3 * (s3[lo:hi] * np.cos(3 * th) + cb3[lo:hi] * np.sin(3 * th)))
            else:
                y = sb[lo:hi] * np.cos(th) + cb[lo:hi] * np.sin(th)
            out[a + lo:a + hi] += g * y

    rng = np.random.default_rng(len(spans))
    # percussie: single trigger
    if perc:
        tau = 0.2 if perc_fast else 0.55
        harm = 12 if perc == "2nd" else 19
        spans.sort()
        held_until = -1.0
        last_trigger = -1.0
        for t0, t1, pitch, s, e in spans:
            if t0 >= held_until - 1e-4 or t0 - last_trigger < 0.03:
                if t0 >= held_until - 1e-4:
                    last_trigger = t0
                w = _wheel(pitch + harm)
                i0 = int(t0 * SR)
                L = min(n - i0, int(min(t1 - t0, tau * 6) * SR))
                if L > 0:
                    tt = (np.arange(L) + i0) / SR
                    dec = np.exp(-(tt - t0) / tau)
                    dec[-min(L, 64):] *= np.linspace(1, 0, min(L, 64))
                    out[i0:i0 + L] += (0.9 * dec * np.sin(2 * np.pi * _freq(w) * tt + phase0.get(w, 0.0))).astype(np.float32)
            held_until = max(held_until, t1)
    # key-click: korte contactruis bij aanslaan (en zachter bij loslaten)
    if click > 0:
        L = int(0.004 * SR)
        shape = np.exp(-np.arange(L) / (0.0009 * SR)).astype(np.float32)
        for t0, t1, pitch, s, e in spans:
            for tt, g in ((t0, 0.12), (t1, 0.04)):
                i0 = int(tt * SR)
                if 0 <= i0 < n - L:
                    burst = np.diff(rng.standard_normal(L + 1)).astype(np.float32) * shape
                    out[i0:i0 + L] += burst * g * click
    # volumepedaal
    if expression:
        pts = sorted(expression)
        xb = np.array([p[0] * spb for p in pts])
        yv = np.array([p[1] for p in pts], np.float64)
        tf = frames / SR
        gain = (np.clip(np.interp(tf, xb, yv), 0, 127) / 127.0) ** 1.6
        for a in range(0, n, _BLOCK):
            b = min(n, a + _BLOCK)
            out[a:b] *= np.interp(np.arange(a, b), frames, gain).astype(np.float32)
    return out
