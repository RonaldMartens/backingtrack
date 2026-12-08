"""Meditatiemodus: zen-meditatie en Yoga Nidra, optioneel met gesproken begeleiding (Kokoro, stem af_nicole).

Geen liedvorm maar fases (aankomen, verdiepen, stilte, terugkeren; of de 8 Yoga Nidra-fases).
Tijd loopt in seconden: intern 60 BPM, dus 1 tel = 1 seconde en 1 maat = 4 seconden.

Lagen
  Drone        – grondtoon + kwint, één lange noot met 'ademende' zwellingen (SoundFont, MIDI)
  Pad          – langzaam wisselende open klanken uit de toonladder (SoundFont, MIDI)
  Shakuhachi   – af en toe een korte, vrije frase (SoundFont, MIDI)
  Klankschalen – zelf gesynthetiseerd: niet-harmonische boventonen met lange uitklank (+ MIDI als buisklokken)
  Natuur       – zee, regen of wind uit gefilterde ruis
  Stem         – Yoga Nidra-tekst, per zin geplaatst; de muziek gaat zachter als de stem spreekt

Alles wordt in blokken van ~24 s gemixt, zodat ook een sessie van 60 minuten weinig geheugen kost.
"""
from __future__ import annotations

import bisect
import math
import random
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional

import numpy as np
import soundfile as sf
from pydantic import BaseModel, Field

from . import renderer, storage
from . import voice as voice_mod
from .arranger import Arrangement, Plan, Section
from .config import SAMPLE_RATE as SR, TICKS_PER_BEAT as T, find_afconvert, find_fluidsynth, find_soundfont
from .generators import Note, TrackData
from .midi_writer import write_full, write_stem
from .models import FileInfo, MusicProfile, SessionResult
from .nature import NatureSource
from .nidra_script import NidraPhase, build_script
from .theory import parse_key

# --------------------------------------------------------------------------- #
# Opties
# --------------------------------------------------------------------------- #
ROOTS = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
SCALES: dict[str, tuple[str, list[int]]] = {
    "yo": ("Yo – Japans, open en licht", [0, 2, 5, 7, 9]),
    "in": ("In – Japans, ingetogen", [0, 1, 5, 7, 8]),
    "major_penta": ("Pentatonisch majeur – helder", [0, 2, 4, 7, 9]),
    "minor_penta": ("Pentatonisch mineur – warm", [0, 3, 5, 7, 10]),
    "dorian": ("Dorisch – zwevend", [0, 2, 3, 5, 7, 9, 10]),
}
NATURE = {"none": "Geen", "ocean": "Zee", "rain": "Regen", "wind": "Wind"}
DENSITY = {"sparse": 0.6, "medium": 1.0, "rich": 1.5}
STYLES = {"zen": "Zen-meditatie", "yoga_nidra": "Yoga Nidra"}

# Stem-bestanden: (nummer, bestandsnaam)
STEMS = {"drone": (1, "Drone"), "pad": (2, "Pad"), "bowls": (3, "Bowls"), "flute": (4, "Shakuhachi"),
         "nature": (5, "Nature"), "voice": (6, "Voice")}
PROGRAMS = {"drone": 89, "pad": 94, "flute": 77, "bowls": 14}      # warm pad, halo pad, shakuhachi, buisklokken
CHANNELS = {"drone": 0, "pad": 1, "bowls": 2, "flute": 3}
TARGET_RMS = {"drone": 0.035, "pad": 0.028, "flute": 0.04}         # luidheid als de laag klinkt
NATURE_RMS = {"ocean": 0.0105, "rain": 0.0125, "wind": 0.0138}   # bewust zacht: achtergrond, geen hoofdrol
VOICE_GAIN = 1.0           # stemzinnen zijn al op ±-20 dBFS gezet (voice.load)
DUCK_DEPTH = 0.5           # muziek onder de stem: -6 dB
LEAD_IN = 14.0             # opening: drie klankschaalslagen voordat er iets anders gebeurt
CHUNK = 1 << 20            # ~23,8 s per mixblok


def options() -> dict:
    return {
        "styles": [{"value": k, "label": v} for k, v in STYLES.items()],
        "roots": ROOTS,
        "scales": [{"value": k, "label": v[0]} for k, v in SCALES.items()],
        "nature": [{"value": k, "label": v} for k, v in NATURE.items()],
        "limits": {"minutes": [5, 60], "nidra_minutes": 15},
    }


class MeditationRequest(BaseModel):
    song_name: Optional[str] = Field(None, max_length=80)
    style: Literal["zen", "yoga_nidra"] = "zen"
    duration_minutes: int = Field(20, ge=5, le=60)
    root: str = "D"
    scale: str = "yo"
    tuning: Literal[440, 432] = 440
    density: Literal["sparse", "medium", "rich"] = "medium"
    drone: bool = True
    pad: bool = True
    bowls: bool = True
    flute: bool = True
    nature: str = "ocean"
    transition_bells: bool = True
    voice: bool = True                                   # alleen bij Yoga Nidra
    voice_mode: Literal["stereo", "e2e"] = "stereo"      # e2e = 'oor tot oor' (koptelefoon)
    sankalpa: str = Field("", max_length=160)            # eigen intentie (Engels, de stem is Engelstalig)
    ending: Literal["awake", "sleep"] = "awake"
    stems: bool = True                                   # losse WAV-sporen voor Logic
    seed: Optional[int] = None


# --------------------------------------------------------------------------- #
# Tijdlijn
# --------------------------------------------------------------------------- #
@dataclass
class Phase:
    kind: str
    label: str
    start: float
    end: float
    energy: float


@dataclass
class Clip:
    start: float
    text: str
    side: Optional[str]
    audio: np.ndarray = field(repr=False, default_factory=lambda: np.zeros(0, np.float32))

    @property
    def end(self) -> float:
        return self.start + len(self.audio) / SR


ZEN_PHASES = [("arrive", "Aankomen", 0.15, 0.35), ("deepen", "Verdiepen", 0.35, 0.55),
              ("stillness", "Stilte", 0.30, 0.18), ("return", "Terugkeren", 0.20, 0.40)]


def _phases_by_share(spec: list[tuple[str, str, float, float]], total: float) -> list[Phase]:
    out, t = [], 0.0
    for kind, label, share, energy in spec:
        out.append(Phase(kind, label, t, t + share * total, energy))
        t += share * total
    out[-1].end = total
    return out


def _nidra_timeline(script: list[NidraPhase], total: float, with_voice: bool, bells: bool,
                    warnings: list[str]) -> tuple[list[Phase], list[Clip], float]:
    if not with_voice:
        spec = [(p.kind, p.label, p.share, p.energy) for p in script]
        return _phases_by_share(spec, total), [], total
    audio = {}
    for ph in script:
        for text, _, _ in ph.lines:
            if text and text not in audio:
                audio[text] = voice_mod.load(text)
    phases: list[Phase] = []
    clips: list[Clip] = []
    t = 0.0
    for i, ph in enumerate(script):
        start = t
        target = ph.share * total
        t += LEAD_IN if i == 0 else (5.0 if bells else 2.0)        # ruimte voor de klankschaal
        speech = sum(len(audio[x[0]]) / SR for x in ph.lines if x[0])
        pauses = sum(x[1] for x in ph.lines) or 1.0
        factor = min(4.0, max(0.6, (target - (t - start) - speech) / pauses))
        for text, pause, side in ph.lines:
            if text:
                clip = Clip(t, text, side, audio[text])
                clips.append(clip)
                t = clip.end
            t += pause * factor
        end = max(t, start + target)
        phases.append(Phase(ph.kind, ph.label, start, end, ph.energy))
        t = end
    tail = 30.0                                                     # uitklinken na het laatste woord
    real = max(t, clips[-1].end + tail if clips else t)
    phases[-1].end = real
    if real > total + 30:
        warnings.append(f"Met gesproken begeleiding duurt deze Yoga Nidra {real / 60:.0f} minuten: de tekst past "
                        f"niet in {total / 60:.0f} minuten. Kies minstens {math.ceil(real / 60)} minuten voor meer stilte.")
    return phases, clips, real


def _energy_fn(phases: list[Phase]):
    starts = [p.start for p in phases]

    def e(t: float) -> float:
        i = max(0, bisect.bisect_right(starts, t) - 1)
        p = phases[i]
        # zachte overgang (20 s) naar de volgende fase
        if i + 1 < len(phases) and t > p.end - 20:
            w = (t - (p.end - 20)) / 20
            return p.energy * (1 - w) + phases[i + 1].energy * w
        return p.energy
    return e


def _free(t: float, length: float, clips: list[Clip], starts: list[float]) -> bool:
    if not clips:
        return True
    i = bisect.bisect_left(starts, t + length + 1.5)
    for c in clips[max(0, i - 3):i]:
        if c.end + 1.5 > t and c.start - 1.5 < t + length:
            return False
    return True


# --------------------------------------------------------------------------- #
# Muziek (MIDI)
# --------------------------------------------------------------------------- #
class Music:
    def __init__(self, req: MeditationRequest, phases: list[Phase], clips: list[Clip], total: float, seed: int):
        self.req, self.phases, self.clips, self.total = req, phases, clips, total
        self.rng = random.Random(seed)
        self.root = ROOTS.index(req.root)
        self.iv = SCALES[req.scale][1]
        self.dens = DENSITY[req.density]
        self.energy = _energy_fn(phases)
        self.clip_starts = [c.start for c in clips]
        cents = 1200 * math.log2(req.tuning / 440.0)
        self.bend0 = int(round(cents / 200.0 * 8192))   # pitch-bend-bereik ±2 halve tonen

    def pitch(self, degree: int, octave: int) -> int:
        n = len(self.iv)
        return 12 * (octave + 1) + self.root + 12 * (degree // n) + self.iv[degree % n]

    @staticmethod
    def note(notes: list[Note], t: float, dur: float, pitch: int, vel: float) -> None:
        notes.append(Note(int(round(t * T)), max(20, int(dur * T)), pitch, int(max(1, min(127, vel)))))

    def _track(self, tid: str, name: str, notes: list[Note], expression=None, bends=None) -> TrackData:
        b = list(bends or [])
        if self.bend0 and not bends:
            b = [(0, self.bend0)]
        return TrackData(tid, name, CHANNELS[tid], PROGRAMS[tid], 100, 64, 70, 30, notes, expression or [], b)

    def drone(self) -> TrackData:
        r = self.pitch(0, 2)
        r = r + 12 if r < 38 else r
        pitches = [r, r + 7] + ([r + 12] if self.req.density == "rich" else [])
        notes: list[Note] = []
        for p in pitches:
            self.note(notes, 0.0, self.total, p, 78)
        # ademende zwellingen: ±10 s per adem (6 ademhalingen per minuut)
        expr, t, up = [(0.0, 40)], 0.0, True
        while t < self.total:
            t += self.rng.uniform(4.5, 6.0)
            e = self.energy(t)
            expr.append((t, int(min(127, (92 if up else 66) + 28 * e))))
            up = not up
        return self._track("drone", "Drone", notes, expr)

    def pad(self) -> TrackData:
        notes: list[Note] = []
        n = len(self.iv)
        t, d = LEAD_IN + 8.0, 0
        while t < self.total - 20:
            e = self.energy(t)
            length = self.rng.uniform(24, 40) * (1.35 - 0.6 * e) / math.sqrt(self.dens)
            if e >= 0.2 or self.req.density == "rich":
                degs = [d, d + 2, d + 4] + ([d + 6] if self.req.density == "rich" and e > 0.4 else [])
                base = 4 if self.pitch(d, 4) < 64 else 3
                for k in degs:
                    self.note(notes, t, length + 5.0, self.pitch(k, base), 42 + 40 * e + self.rng.uniform(-4, 4))
            d = self.rng.choice([0, 0, (d + 1) % n, (d - 1) % n, (d + 2) % n, n - 2 if n > 2 else 0])
            t += length
        return self._track("pad", "Pad", notes)

    def flute(self) -> TrackData:
        notes: list[Note] = []
        expr: list[tuple[float, int]] = [(0.0, 60)]
        bends: list[tuple[int, int]] = [(0, self.bend0)]
        n = len(self.iv)
        t = LEAD_IN + self.rng.uniform(15, 30)
        while t < self.total - 25:
            e = self.energy(t)
            wait = self.rng.uniform(25, 55) / self.dens * (1.5 - e)
            if e < 0.18:
                t += wait
                continue
            count = self.rng.randint(2, 4 if self.dens < 1 else 6)
            durs = [self.rng.uniform(1.2, 3.5) for _ in range(count - 1)] + [self.rng.uniform(4, 7)]
            length = sum(durs) + 0.3 * count
            if not _free(t, length, self.clips, self.clip_starts):
                t += self.rng.uniform(6, 14)
                continue
            deg = self.rng.randint(0, n - 1) + n
            pos = t
            for i, dur in enumerate(durs):
                p = self.pitch(deg, 3)
                self.note(notes, pos, dur, p, 52 + 26 * e + self.rng.uniform(-5, 5))
                expr += [(pos, 55), (pos + dur * 0.35, int(min(127, 92 + 20 * e))), (pos + dur * 0.95, 48)]
                if i == 0:   # 'meri': van onderaf de toon in glijden
                    tick = int(pos * T)
                    bends += [(tick, self.bend0 - 1300), (tick + int(0.18 * T), self.bend0 - 500),
                              (tick + int(0.4 * T), self.bend0)]
                pos += dur + self.rng.uniform(0.1, 0.45)
                deg = max(n, min(2 * n + 2, deg + self.rng.choice([-1, -1, 1, 1, -2, 2, 0])))
            t = pos + wait
        return self._track("flute", "Shakuhachi", notes, expr, bends)

    def bowl_events(self, transitions: bool) -> list[tuple[float, int, float]]:
        """(tijd, midi-toonhoogte, sterkte)"""
        ev: list[tuple[float, int, float]] = []
        low = self.pitch(0, 3)
        low = low - 12 if low > 55 else low
        ev += [(0.5, low, 0.55), (5.0, low, 0.65), (9.5, low, 0.8)]           # opening
        if transitions:
            ev += [(p.start + 0.5, low, 0.7) for p in self.phases[1:]]
        n = len(self.iv)
        t = LEAD_IN + 20
        while t < self.total - 40:
            e = self.energy(t)
            t += self.rng.uniform(30, 80) / self.dens * (1.4 - e)
            if t >= self.total - 40 or not _free(t, 4.0, self.clips, self.clip_starts):
                continue
            deg = self.rng.choice([0, 0, 2, 4 % n, n])
            ev.append((t, self.pitch(deg, 3) if deg < n else self.pitch(deg - n, 4), self.rng.uniform(0.3, 0.55)))
        if self.req.style != "yoga_nidra" or self.req.ending != "sleep":
            end = self.total
            ev += [(end - 32, low, 0.75), (end - 26.5, low, 0.65), (end - 21, low, 0.55)]   # afsluiting
        ev.sort()
        return ev

    def bowls_midi(self, events) -> TrackData:
        notes: list[Note] = []
        for t, p, v in events:
            self.note(notes, t, 8.0, p, 50 + 70 * v)
        return self._track("bowls", "Klankschalen", notes)


# --------------------------------------------------------------------------- #
# Synthese: klankschalen, natuur, stem
# --------------------------------------------------------------------------- #
BOWL_RATIOS = [1.0, 2.71, 5.15, 8.3, 12.1]
BOWL_AMPS = [1.0, 0.5, 0.28, 0.14, 0.07]
BOWL_TAUS = [11.0, 6.5, 3.8, 2.4, 1.5]


class BowlSource:
    """Elke toonhoogte wordt één keer gesynthetiseerd (2 varianten) en daarna hergebruikt: snel, ook bij 60 min."""

    def __init__(self, events, tuning: int, seed: int):
        rng = np.random.default_rng(seed)
        cache: dict[tuple[int, int], np.ndarray] = {}
        self.items = []
        for i, (t, pitch, vel) in enumerate(events):
            key = (pitch, i % 2)
            if key not in cache:
                cache[key] = self._synth(tuning * 2 ** ((pitch - 69) / 12), rng)
            self.items.append((int(t * SR), cache[key], np.float32(0.2 * vel)))
        self.items.sort(key=lambda x: x[0])
        self.pos = 0

    @staticmethod
    def _synth(f0: float, rng) -> np.ndarray:
        scale = (220.0 / f0) ** 0.3
        n = int(min(45.0, 6.5 * BOWL_TAUS[0] * scale) * SR)
        out = np.zeros((n, 2), np.float32)
        for r, a, tau in zip(BOWL_RATIOS, BOWL_AMPS, BOWL_TAUS):
            f, tau = f0 * r, tau * scale
            if f > 16000:
                continue
            m = min(n, int(7 * tau * SR))                    # elke boventoon alleen zolang hij klinkt
            tt = np.arange(m, dtype=np.float32) / SR
            env = (a * np.exp(-tt / tau)).astype(np.float32)
            beat = rng.uniform(0.4, 1.6)                     # zweving: twee bijna gelijke tonen
            s1 = np.sin((2 * np.pi * f) * tt + np.float32(rng.uniform(0, 6.28)))
            s2 = np.sin((2 * np.pi * (f + beat)) * tt + np.float32(rng.uniform(0, 6.28)))
            out[:m, 0] += env * (0.6 * s1 + 0.4 * s2)
            out[:m, 1] += env * (0.4 * s1 + 0.6 * s2)
        k = int(0.004 * SR)
        out[:k] *= np.linspace(0, 1, k, dtype=np.float32)[:, None]
        out[-k * 50:] *= np.linspace(1, 0, k * 50, dtype=np.float32)[:, None]
        return out

    def read(self, n: int) -> np.ndarray:
        out = np.zeros((n, 2), np.float32)
        a, b = self.pos, self.pos + n
        for start, audio, amp in self.items:
            if start >= b or start + len(audio) <= a:
                continue
            i0, i1 = max(a, start), min(b, start + len(audio))
            out[i0 - a:i1 - a] += amp * audio[i0 - start:i1 - start]
        self.pos = b
        return out


class FluidSource:
    def __init__(self, path: Path, gain: float):
        self.f = sf.SoundFile(str(path))
        self.gain = gain

    def read(self, n: int) -> np.ndarray:
        x = self.f.read(n, dtype="float32", always_2d=True)
        if x.shape[1] == 1:
            x = np.repeat(x, 2, axis=1)
        if len(x) < n:
            x = np.vstack([x, np.zeros((n - len(x), 2), np.float32)])
        return x * self.gain

    def close(self) -> None:
        self.f.close()


def _measure_active_rms(path: Path) -> float:
    total, count = 0.0, 0
    with sf.SoundFile(str(path)) as f:
        for blk in f.blocks(blocksize=SR, dtype="float32", always_2d=True):
            r = float(np.mean(blk ** 2))
            if r > 1e-8:
                total += r
                count += 1
    return math.sqrt(total / count) if count else 0.0


def _reverb_irs(seed: int) -> list[np.ndarray]:
    rng = np.random.default_rng(seed)
    n = int(1.1 * SR)
    t = np.arange(n) / SR
    irs = []
    for _ in range(2):
        ir = rng.standard_normal(n) * np.exp(-t / 0.22)
        ir[: int(0.012 * SR)] = 0                       # kleine voorvertraging
        irs.append(ir / np.sqrt(np.sum(ir ** 2)))
    return irs


def _fft_conv(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    n = len(x) + len(h) - 1
    size = 1 << (n - 1).bit_length()
    return np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(h, size), size)[:n]


class VoiceSource:
    def __init__(self, clips: list[Clip], mode: str, seed: int):
        irs = _reverb_irs(seed)
        self.items: list[tuple[int, np.ndarray]] = []
        alt = 1.0
        for c in clips:
            dry = c.audio.astype(np.float64)
            wet_l, wet_r = _fft_conv(dry, irs[0]), _fft_conv(dry, irs[1])
            n = len(wet_l)
            dry = np.concatenate([dry, np.zeros(n - len(dry))])
            if mode == "e2e":
                p0 = 0.8 if c.side == "R" else -0.8 if c.side == "L" else 0.75 * alt
                p1 = p0 if c.side else -0.35 * p0                     # vrije zinnen dwalen naar de overkant
                if not c.side:
                    alt = -alt
                pan = np.linspace(p0, p1, n)
                ang = (pan + 1) * np.pi / 4
                gl, gr = np.cos(ang), np.sin(ang)
                itd = int(abs((p0 + p1) / 2) * 0.0006 * SR)            # tijdsverschil tussen de oren
                left, right = dry * gl, dry * gr
                if itd:
                    if (p0 + p1) > 0:   # stem rechts: links iets later
                        left = np.concatenate([np.zeros(itd), left[:-itd]])
                    else:
                        right = np.concatenate([np.zeros(itd), right[:-itd]])
            else:
                left = right = dry * 0.80
            st = np.stack([left + 0.16 * wet_l, right + 0.16 * wet_r], axis=1) * VOICE_GAIN
            pk = float(np.max(np.abs(st)))
            if pk > 0.7:                                   # pieken (plofklanken) temmen, niveau blijft gelijk
                st = np.sign(st) * np.where(np.abs(st) > 0.5, 0.5 + 0.2 * np.tanh((np.abs(st) - 0.5) / 0.2), np.abs(st))
            self.items.append((int(c.start * SR), st.astype(np.float32)))
        self.pos = 0

    def read(self, n: int) -> np.ndarray:
        out = np.zeros((n, 2), np.float32)
        a, b = self.pos, self.pos + n
        for start, audio in self.items:
            if start >= b or start + len(audio) <= a:
                continue
            i0, i1 = max(a, start), min(b, start + len(audio))
            out[i0 - a:i1 - a] += audio[i0 - start:i1 - start]
        self.pos = b
        return out


def _duck_curve(clips: list[Clip], total: float) -> np.ndarray:
    """Versterking van de muziek per 20 ms: zachter als de stem spreekt, met rustige in- en uitzwaai."""
    step = 0.02
    n = int(total / step) + 2
    target = np.ones(n)
    for c in clips:
        a, b = int(max(0, c.start - 0.5) / step), int((c.end + 1.0) / step)
        target[a:b] = 1.0 - DUCK_DEPTH
    out = np.empty(n)
    g = 1.0
    for i in range(n):           # sneller omlaag dan omhoog
        k = 0.06 if target[i] < g else 0.015
        g += (target[i] - g) * k
        out[i] = g
    return out


# --------------------------------------------------------------------------- #
# Renderen
# --------------------------------------------------------------------------- #
def _render_fluid(midi: Path, wav: Path) -> None:
    fs, sf2 = find_fluidsynth(), find_soundfont()
    cmd = [fs, "-ni", "-g", "0.5", "-r", str(SR), "-o", "synth.reverb.active=1", "-o", "synth.chorus.active=1",
           "-o", "audio.file.format=s24", "-F", str(wav), str(sf2), str(midi)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if proc.returncode != 0 or not wav.exists():
        raise renderer.RenderError(f"FluidSynth-fout: {(proc.stderr or proc.stdout).strip()[-300:]}")


def _fmt(sec: float) -> str:
    return f"{int(sec // 60)}:{int(sec % 60):02d}"


def _text_sheet(req: MeditationRequest, phases: list[Phase], clips: list[Clip], total: float) -> str:
    lines = [f"{STYLES[req.style]}  ·  {req.root} {SCALES[req.scale][0]}  ·  A = {req.tuning} Hz  ·  {_fmt(total)}", ""]
    for p in phases:
        lines.append(f"[{_fmt(p.start)}]  {p.label}")
        for c in clips:
            if p.start <= c.start < p.end:
                lines.append(f"    {_fmt(c.start)}  {c.text}")
        lines.append("")
    if clips:
        lines.append("Stem: Kokoro-82M (Apache 2.0), stem af_nicole – dezelfde als de Guided Relaxation in FreqHeal.")
    return "\n".join(lines) + "\n"


def voice_status() -> dict:
    from .nidra_script import all_texts
    texts = all_texts()
    return {"available": voice_mod.available(), "missing": len(voice_mod.missing(texts)), "total": len(texts)}


def generate_meditation(req: MeditationRequest) -> SessionResult:
    if req.root not in ROOTS:
        raise ValueError(f"Onbekende grondtoon: {req.root}")
    if req.scale not in SCALES:
        raise ValueError(f"Onbekende toonladder: {req.scale}")
    if req.nature not in NATURE:
        raise ValueError(f"Onbekend natuurgeluid: {req.nature}")
    nidra = req.style == "yoga_nidra"
    with_voice = nidra and req.voice
    if not any([req.drone, req.pad, req.bowls, req.flute, req.nature != "none", with_voice]):
        raise ValueError("Kies minstens één laag (drone, pad, klankschalen, shakuhachi, natuur of stem).")
    fs, sf2 = find_fluidsynth(), find_soundfont()
    if not fs or not sf2:
        raise ValueError("FluidSynth of de SoundFont ontbreekt – draai ./install.sh.")

    warnings: list[str] = []
    seed = req.seed if req.seed is not None else random.randint(1, 999_999)
    total = req.duration_minutes * 60.0

    clips: list[Clip] = []
    if nidra:
        script = build_script(req.sankalpa if with_voice else "", req.ending)
        if with_voice:
            texts = [x[0] for ph in script for x in ph.lines if x[0]]
            voice_mod.synthesize(texts)   # alleen wat nog niet in de cache staat
        phases, clips, total = _nidra_timeline(script, total, with_voice, req.transition_bells and req.bowls, warnings)
    else:
        phases = _phases_by_share(ZEN_PHASES, total)
    total = math.ceil(total / 4.0) * 4.0
    phases[-1].end = total

    music = Music(req, phases, clips, total, seed)
    tracks: list[TrackData] = []
    if req.drone:
        tracks.append(music.drone())
    if req.pad:
        tracks.append(music.pad())
    if req.flute:
        tracks.append(music.flute())
    bowl_events = music.bowl_events(req.transition_bells) if req.bowls else []
    midi_tracks = list(tracks) + ([music.bowls_midi(bowl_events)] if bowl_events else [])

    # Arrangement (voor MIDI: tempo, markers per fase)
    key = parse_key(req.root)
    profile = MusicProfile(title=req.song_name or STYLES[req.style], source="mood", genre="meditation", mood="calm",
                           bpm=60, key=key.name, verse="", chorus="", bridge="", drum_style="none",
                           bass_style="none", keys_style="none", guitar_style="none", pad_style="none",
                           description=f"{STYLES[req.style]} in {req.root} ({SCALES[req.scale][0]})")
    plan = Plan(profile=profile, key=key, bpm=60, verse=[], chorus=[], bridge=[], progression_texts={},
                warnings=warnings, seed=seed, title=profile.title, reference=None, song_name=req.song_name or "")
    sections, last_bar = [], 0
    for i, p in enumerate(phases):
        end_bar = int(round(p.end / 4.0)) if i < len(phases) - 1 else int(total / 4)
        bars = max(1, end_bar - last_bar)
        sections.append(Section(p.kind, p.label, last_bar, bars, p.energy, p.energy))
        last_bar += bars
    arr = Arrangement(plan=plan, sections=sections, total_bars=last_bar, fade_start_bar=None, fade_bars=0)
    total = arr.total_beats      # 1 tel = 1 s

    # Map
    tag = req.root.replace("#", "is")
    name = req.song_name or ("YogaNidra" if nidra else "ZenMeditatie")
    folder = storage.create_session_dir(f"{storage.camel(name, 40) or 'Meditatie'}_{tag}_{round(total / 60)}m")

    for t in midi_tracks:
        num, fname = STEMS[t.id]
        write_stem(t, arr, folder / f"{num:02d}_{fname}.mid", with_fade=False)
    if midi_tracks:
        write_full(midi_tracks, arr, folder / "00_Arrangement.mid", with_fade=False)
    (folder / "Fases en tekst.txt").write_text(_text_sheet(req, phases, clips, total), encoding="utf-8")

    # SoundFont-lagen renderen
    work = folder / ".render"
    work.mkdir(exist_ok=True)
    sources: list[tuple[str, object, bool]] = []      # (id, bron, onder de stem zachter)
    try:
        def render(t: TrackData) -> tuple[str, Path]:
            mid, wav = work / f"{t.id}.mid", work / f"{t.id}.wav"
            write_stem(t, arr, mid, with_fade=False, tail_beats=8)
            _render_fluid(mid, wav)
            return t.id, wav
        with ThreadPoolExecutor(max_workers=3) as pool:
            rendered = list(pool.map(render, tracks)) if tracks else []
        for tid, wav in rendered:
            rms = _measure_active_rms(wav)
            gain = TARGET_RMS[tid] / rms if rms > 1e-6 else 1.0
            sources.append((tid, FluidSource(wav, gain), True))
        if bowl_events:
            sources.append(("bowls", BowlSource(bowl_events, req.tuning, seed), True))
        if req.nature != "none":
            sources.append(("nature", NatureSource(req.nature, seed, music.energy, NATURE_RMS[req.nature]), False))
        if clips:
            sources.append(("voice", VoiceSource(clips, req.voice_mode, seed), False))

        n_total = int(total * SR)
        fade_in, fade_out = 6.0, (45.0 if nidra and req.ending == "sleep" else 15.0)
        duck = _duck_curve(clips, total) if clips else None
        writers = {}
        if req.stems:
            for sid, _, _ in sources:
                num, fname = STEMS[sid]
                writers[sid] = sf.SoundFile(str(folder / f"{num:02d}_{fname}.wav"), "w", SR, 2, "PCM_24", format="WAV")
        tmp_mix = work / "mix.wav"
        peak = 0.0
        with sf.SoundFile(str(tmp_mix), "w", SR, 2, "FLOAT", format="WAV") as mixf:
            for a in range(0, n_total, CHUNK):
                n = min(CHUNK, n_total - a)
                t = (a + np.arange(n)) / SR
                fade = np.minimum(1.0, np.minimum(t / fade_in, np.maximum(0.0, (total - t) / fade_out)))
                fade = np.sin(fade * np.pi / 2).astype(np.float32)[:, None]
                dk = None
                if duck is not None:
                    dk = np.interp(t, np.arange(len(duck)) * 0.02, duck).astype(np.float32)[:, None]
                acc = np.zeros((n, 2), np.float32)
                for sid, src, ducked in sources:
                    x = src.read(n)
                    if sid != "voice":
                        x = x * fade
                    if sid in writers:
                        writers[sid].write(np.clip(x, -1, 1))
                    acc += x * dk if (ducked and dk is not None) else x
                peak = max(peak, float(np.max(np.abs(acc))) if n else 0.0)
                mixf.write(acc)
        for w in writers.values():
            w.close()
        for _, src, _ in sources:
            if isinstance(src, FluidSource):
                src.close()

        mix_wav = folder / "00_Mix.wav"
        g = 0.89 / peak if peak > 1e-6 else 1.0
        with sf.SoundFile(str(tmp_mix)) as src, sf.SoundFile(str(mix_wav), "w", SR, 2, "PCM_16", format="WAV") as dst:
            for blk in src.blocks(blocksize=CHUNK, dtype="float32", always_2d=True):
                dst.write(blk * g)
        sid_url = storage._url_id(folder.name)
        ext = "m4a" if renderer.to_m4a(find_afconvert(), mix_wav, folder / "00_Mix.m4a") else "wav"
        mix_url = f"/api/sessions/{sid_url}/files/00_Mix.{ext}"
    finally:
        shutil.rmtree(work, ignore_errors=True)

    info = [{"name": s.kind, "label": s.label, "start_bar": s.start_bar, "bars": s.bars,
             "energy": s.energy_start, "chords": []} for s in sections]
    result = SessionResult(
        id=folder.name, folder=folder.name, path=str(folder), created=datetime.now().isoformat(timespec="seconds"),
        title=profile.title, genre="meditation", mood="calm", key=f"{req.root} · {SCALES[req.scale][0].split(' –')[0]}",
        bpm=60, bars=arr.total_bars, duration_seconds=round(total, 1), requested_seconds=req.duration_minutes * 60,
        seed=seed, fade_outro=True, bridge=False, sections=info, files=[], mix_url=mix_url,
        zip_url=f"/api/sessions/{sid_url}/zip", audio_rendered=True, warnings=warnings, profile=profile,
        mode="meditation",
        meditation={"style": req.style, "style_label": STYLES[req.style], "voice": bool(clips),
                    "voice_mode": req.voice_mode, "phrases": len(clips), "tuning": req.tuning,
                    "scale_label": SCALES[req.scale][0], "nature": NATURE[req.nature]},
    )
    data = result.model_dump()
    data["request"] = req.model_dump()
    result.files = [FileInfo(**f) for f in storage.list_files(folder)]
    data["files"] = [f.model_dump() for f in result.files]
    storage.save_session_json(folder, data)
    return result
