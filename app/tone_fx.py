"""Toonketens voor bas en Hammond-orgel (zoals guitar_fx dat voor de gitaar doet).

Bas:   EQ (snaren/toonknop, versterker) -> parallelle vervorming (laag blijft clean) -> compressie.
Orgel: voorversterker-overdrive -> Leslie (hoorn en trommel draaien apart, met amplitude- én
       dopplermodulatie, en versnellen/vertragen met hun eigen traagheid) of C3-scannervibrato -> ruimte.
Uitzetten kan met BACKINGTRACK_TONE_FX=0 (dan klinkt de kale General-MIDI-klank).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

import numpy as np

from .config import SAMPLE_RATE as SR
from .guitar_fx import (BLOCK, Amp, _conv, _freqs, _hp, _level, _lp, _min_phase_fir, _peak, _place, _room_ir,
                        _saturate, _compress)

ENABLED = os.environ.get("BACKINGTRACK_TONE_FX", "1") != "0"


# =========================================================================== #
# BAS
# =========================================================================== #
@dataclass(frozen=True)
class BassTone:
    lp: float            # bovengrens (snaren/toonknop/speaker)
    low_db: float        # body rond 80 Hz
    lowmid_db: float     # rond 250 Hz (warmte / 'boom')
    mid_hz: float
    mid_db: float        # grom / scoop
    high_db: float       # 'clank' rond 2,5 kHz
    drive: float         # vervorming (1 = clean)
    blend: float         # aandeel vervormd signaal (laag blijft clean)
    comp: float
    room: float = 0.0
    out_db: float = 0.0


BASS_TONES: dict[str, BassTone] = {
    "vintage":     BassTone(2300, 3.0, 1.5, 700, 1.0, -3.0, 2.2, 0.25, 3.0),
    "thump":       BassTone(1500, 4.0, 2.5, 600, 0.0, -6.0, 1.6, 0.2, 4.0),
    "round":       BassTone(3800, 2.0, 0.5, 800, 0.0, -1.0, 1.0, 0.0, 2.5),
    "modern":      BassTone(9000, 2.5, -1.5, 500, -3.0, 3.0, 1.0, 0.0, 4.0, 0.0, 0.5),
    "pick":        BassTone(7000, 1.5, -1.0, 1000, 3.0, 3.5, 1.8, 0.2, 4.0),
    "grit":        BassTone(4500, 2.0, 0.0, 750, 3.5, 1.0, 7.0, 0.45, 3.0),
    "fuzz":        BassTone(5200, 1.0, -1.0, 900, 2.0, 2.0, 28.0, 0.55, 2.0, 0.0, 0.5),
    "upright":     BassTone(4200, 1.0, 2.5, 700, -1.0, 0.0, 1.0, 0.0, 2.0, 0.14),
    "fretless":    BassTone(5000, 2.0, 1.0, 1000, 2.0, 0.0, 1.0, 0.0, 3.0, 0.06),
    "slap":        BassTone(10000, 3.0, -2.0, 500, -4.0, 4.0, 1.0, 0.0, 4.5),
    "synth":       BassTone(4000, 2.0, 0.0, 800, 0.0, 0.0, 1.4, 0.15, 2.5),
    "synth_drive": BassTone(5000, 1.5, 0.0, 900, 2.0, 1.0, 6.0, 0.4, 3.0),
}


@lru_cache(maxsize=32)
def _bass_eq(t: BassTone, n: int = 4096) -> np.ndarray:
    f = _freqs(n)
    mag = (_hp(f, 32, 2) * _peak(f, 80, t.low_db, 1.0) * _peak(f, 250, t.lowmid_db, 1.0)
           * _peak(f, t.mid_hz, t.mid_db, 0.8) * _peak(f, 2500, t.high_db, 0.9) * _lp(f, t.lp, 2))
    return _min_phase_fir(mag, n)


@lru_cache(maxsize=4)
def _band(lo: float, hi: float, n: int = 2048) -> np.ndarray:
    f = _freqs(n)
    return _min_phase_fir(_hp(f, lo, 2) * _lp(f, hi, 2), n)


def _match(x: np.ndarray, ref: np.ndarray, gain_db: float = 0.0) -> np.ndarray:
    rms_in = float(np.sqrt(np.mean(ref.astype(np.float64) ** 2)))
    rms_out = float(np.sqrt(np.mean(x.astype(np.float64) ** 2))) + 1e-12
    return (x * (rms_in / rms_out) * 10 ** (gain_db / 20)).astype(np.float32)


def process_bass(take: np.ndarray, tone: str, pan: float = 0.0) -> np.ndarray:
    t = BASS_TONES[tone]
    mono = take.mean(axis=1).astype(np.float32)
    lvl = _level(mono)
    if lvl < 1e-6:
        return take
    x = (mono / lvl * 0.25).astype(np.float32)
    clean = _conv(x, _bass_eq(t))
    y = clean
    if t.drive > 1.05 and t.blend > 0:
        a = Amp(t.drive, 0.1, 800, 0.0, 40, 5000, 4, 0.0, 0.0, 1.0, 0.0)
        dirty = _saturate(_conv(x, _band(180, 6000)), a)
        dirty = _conv(dirty, _band(120, t.lp))
        dirty = _match(dirty, clean)
        y = clean * (1 - t.blend) + dirty * t.blend
    y = _compress(y, t.comp, thresh_db=-20.0)
    out = _place(y, pan)
    if t.room > 0:
        ir = _room_ir()
        out = out + np.stack([_conv(y, ir[:, 0]), _conv(y, ir[:, 1])], axis=1) * t.room
    return _match(out, take, t.out_db)


# =========================================================================== #
# HAMMOND + LESLIE
# =========================================================================== #
# Leslie 122: hoorn (licht, snel op toeren) en basrotor/trommel (zwaar, traag); "up"/"down" = seconden
_HORN = {"slow": 0.8, "fast": 6.75, "up": 0.9, "down": 1.6, "am": 0.62, "dop": 0.0005,
         # kastreflecties: (vertraging s, extra hoek, niveau) – daardoor 'zwiept' het geluid door de ruimte
         "taps": ((0.0, 0.0, 1.0), (0.0011, 2.3, 0.5), (0.0023, 4.2, 0.32), (0.0037, 1.1, 0.2))}
_DRUM = {"slow": 0.67, "fast": 5.8, "up": 4.5, "down": 5.5, "am": 0.38, "dop": 0.0003,
         "taps": ((0.0, 0.0, 1.0), (0.0016, 2.8, 0.35))}
_HOP = 32


@lru_cache(maxsize=2)
def _crossover(n: int = 511, fc: float = 800.0) -> np.ndarray:
    """Lineaire-fase laagdoorlaat: laag + (x - laag) telt precies weer op tot het origineel."""
    k = np.arange(n) - (n - 1) / 2
    h = 2 * fc / SR * np.sinc(2 * fc / SR * k) * np.blackman(n)
    return (h / h.sum()).astype(np.float32)


def _lin_conv(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    """Convolutie met vertragingscompensatie voor een symmetrisch (lineaire-fase) filter."""
    d = (len(h) - 1) // 2
    y = _conv(np.concatenate([x, np.zeros(d, np.float32)]), h)
    return y[d:d + len(x)]


def _speed_curve(n: int, schedule: list[tuple[float, bool]], rot: dict) -> np.ndarray:
    """Draaisnelheid (Hz) per sample: de rotor versnelt en vertraagt met zijn eigen traagheid."""
    m = n // _HOP + 2
    t = np.arange(m) * _HOP / SR
    times = np.array([s for s, _ in schedule] or [0.0])
    fast = np.array([1.0 if f else 0.0 for _, f in schedule] or [0.0])
    idx = np.clip(np.searchsorted(times, t, side="right") - 1, 0, len(times) - 1)
    target = np.where(fast[idx] > 0.5, rot["fast"], rot["slow"])
    f = np.empty(m)
    cur = target[0]
    a_up = 1 - np.exp(-_HOP / SR / (rot["up"] / 3))
    a_dn = 1 - np.exp(-_HOP / SR / (rot["down"] / 3))
    for i in range(m):          # ~1400 stappen per seconde, eenvoudige eerste-orde traagheid
        tg = target[i]
        cur += (tg - cur) * (a_up if tg > cur else a_dn)
        f[i] = cur
    return np.interp(np.arange(n), np.arange(m) * _HOP, f)


def _frac_delay(x: np.ndarray, idx: np.ndarray) -> np.ndarray:
    i0 = np.floor(idx).astype(np.int64)
    fr = (idx - i0).astype(np.float32)
    i0 = np.clip(i0, 0, len(x) - 2)
    return x[i0] * (1 - fr) + x[i0 + 1] * fr


def _rotor(x: np.ndarray, dull: Optional[np.ndarray], speed: np.ndarray, rot: dict, mic_offsets) -> np.ndarray:
    """Eén draaiende luidspreker, opgenomen met twee microfoons (L/R): AM + doppler (+ klankkleur bij de hoorn)."""
    n = len(x)
    phase = 2 * np.pi * np.cumsum(speed) / SR
    dd = rot["dop"] * SR
    taps = rot.get("taps", ((0.0, 0.0, 1.0),))
    norm = 1.0 / np.sqrt(sum(g * g for _, _, g in taps))
    out = np.zeros((n, 2), np.float32)
    for c, off in enumerate(mic_offsets):
        for a in range(0, n, BLOCK):
            b = min(n, a + BLOCK)
            acc = np.zeros(b - a, np.float32)
            for delay, extra, gain in taps:
                ang = phase[a:b] + off + extra
                facing = 0.5 + 0.5 * np.cos(ang)                   # 1 = naar de microfoon gericht
                idx = np.arange(a, b, dtype=np.float64) - (dd + 2 + delay * SR) - dd * np.sin(ang)
                g = (1 - rot["am"] * (1 - facing)).astype(np.float32)
                y = _frac_delay(x, idx)
                if dull is not None:                               # weggedraaid = doffer
                    yd = _frac_delay(dull, idx)
                    fac = facing.astype(np.float32)
                    y = y * fac + yd * (1 - fac)
                acc += y * g * gain
            out[a:b, c] = acc * norm
    return out


def _leslie(x: np.ndarray, schedule: list[tuple[float, bool]]) -> np.ndarray:
    low = _lin_conv(x, _crossover())
    high = x - low
    dull = _conv(high, _min_phase_fir(_lp(_freqs(1024), 2200, 2), 1024))
    horn = _rotor(high, dull, _speed_curve(len(x), schedule, _HORN), _HORN, (0.0, 1.9))
    drum = _rotor(low, None, _speed_curve(len(x), schedule, _DRUM), _DRUM, (0.6, 2.5))
    return horn + drum * 0.95


def _scanner(x: np.ndarray) -> np.ndarray:
    """C3 chorus-vibrato: snelle, kleine toonhoogtemodulatie gemengd met het droge signaal, licht stereo."""
    n = len(x)
    t = np.arange(n) / SR
    dd = 0.00028 * SR
    out = np.zeros((n, 2), np.float32)
    for c, off in enumerate((0.0, 1.3)):
        idx = np.arange(n) - (dd + 2) - dd * np.sin(2 * np.pi * 6.9 * t + off)
        out[:, c] = 0.55 * x + 0.45 * _frac_delay(x, idx)
    return out


@lru_cache(maxsize=4)
def _organ_eq(kind: str, drive_band: int, n: int = 4096) -> np.ndarray:
    f = _freqs(n)
    if kind == "pre":     # voorversterker: laag strak, iets middenkarakter (meer bij meer drive)
        mag = _hp(f, 45, 2) * _peak(f, 700, 1.0 + drive_band, 0.7) * _lp(f, 9000, 1)
    else:                 # Leslie-kast / 122-versterker
        mag = _hp(f, 50, 2) * _peak(f, 120, 1.5, 1.0) * _peak(f, 3000, -1.5, 0.8) * _lp(f, 7500 - 600 * drive_band, 2)
    return _min_phase_fir(mag, n)


def process_organ(takes: list[np.ndarray], fx: dict, pan: float = 0.0,
                  source: Optional[np.ndarray] = None) -> np.ndarray:
    """Orgel -> voorversterker/122 -> Leslie -> stereo. `source` = eigen tonewheel-synthese (hammond.py);
    de General-MIDI-opname(s) in `takes` dienen dan alleen als niveaureferentie in de mix."""
    n = min(len(t) for t in takes)
    mono = sum(t[:n].mean(axis=1) * g for t, g in zip(takes, fx.get("gains", [1.0] * len(takes)))).astype(np.float32)
    if source is not None:
        src = np.zeros(n, np.float32)
        src[:min(n, len(source))] = source[:n]
        mono = _match(src, mono) if _level(mono) > 1e-6 else src
    lvl = _level(mono)
    if lvl < 1e-6:
        return takes[0][:n]
    drive = max(1.3, float(fx.get("drive", 1.0)))     # de buizen van de Leslie-versterker kleuren altijd een beetje
    band = 0 if drive < 2 else 1 if drive < 6 else 2 if drive < 15 else 3
    x = (mono / lvl * 0.25).astype(np.float32)
    x = _conv(x, _organ_eq("pre", band))
    if drive > 1.05:
        x = _saturate(x, Amp(drive, 0.08, 800, 0.0, 45, 7000, 2, 0.0, 0.0, 1.0, 0.0))
        x = _match(x, mono)
    mode = fx.get("leslie", "slow")
    if mode == "chorus":                               # C3-chorus en daarna de Leslie op langzaam
        sc = _scanner(x)
        st = _leslie(sc.mean(axis=1).astype(np.float32), fx.get("schedule") or [(0.0, False)]) * 0.7 + sc * 0.3
    else:
        st = _leslie(x, fx.get("schedule") or [(0.0, mode.startswith("fast"))])
    st = _conv(st, _organ_eq("cab", band))
    # milde compressie: het volumepedaal (swells) moet hoorbaar blijven
    st = _compress(st, 1.0 + min(1.2, drive / 15), thresh_db=-16.0)
    # balans in plaats van panning: de Leslie blijft stereo
    if pan:
        st[:, 0] *= np.sqrt(1 - max(0.0, pan) * 0.6)
        st[:, 1] *= np.sqrt(1 + min(0.0, pan) * 0.6)
    room = float(fx.get("room", 0.2))
    if room > 0:
        ir = _room_ir()
        m = st.mean(axis=1)
        st = st + np.stack([_conv(m, ir[:, 0]), _conv(m, ir[:, 1])], axis=1) * room
    ref = np.stack([mono, mono], axis=1)
    # -1.5 dB t.o.v. de GM-referentie: hoorbaar in de mix, maar ondersteunend
    return _match(st, ref, -1.5 + 20 * np.log10(max(0.1, float(fx.get("level", 1.0))))).astype(np.float32)
