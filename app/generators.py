"""Genereert nootdata per instrument (drums, percussie, bas, keys, gitaar, pad) op basis van het arrangement."""
from __future__ import annotations

import bisect
import random
from dataclasses import dataclass, field
from typing import Callable, Optional

from .arranger import Arrangement, Section, TimedChord
from .config import TICKS_PER_BEAT as T
from . import guitar_fx, tone_fx
from .sounds import BASS_SOUNDS, ORGAN_SOUNDS
from .guitar import TUNING, voicings as grip_voicings
from .theory import Chord, bass_pitch, guitar_voicing, pad_voicing, voice_lead


@dataclass
class Note:
    tick: int
    dur: int
    pitch: int
    vel: int


@dataclass
class TrackData:
    id: str
    name: str
    channel: int
    program: int
    volume: int
    pan: int
    reverb: int
    chorus: int
    notes: list[Note] = field(default_factory=list)
    expression: list[tuple[float, int]] = field(default_factory=list)   # (beat, CC11-waarde)
    bends: list[tuple[int, int]] = field(default_factory=list)          # (tick, pitch bend -8192..8191)
    amp: Optional[str] = None            # gitaar: versterkersimulatie (guitar_fx.AMPS); None = GM-klank zoals hij is
    double: bool = False                 # gitaar: twee keer 'ingespeeld', links en rechts
    delay_beats: Optional[float] = None  # gitaar: audio-delay (in tellen)
    bank: int = 0                        # GS-variatiebank (CC0) in de SoundFont
    fx: Optional[dict] = None            # bas/orgel: eigen toonketen (tone_fx), bv. Leslie


# GM drumnoten
KICK, SNARE, STICK, CHH, PHH, OHH, CRASH, RIDE, BELL = 36, 38, 37, 42, 44, 46, 49, 51, 53
TOM_HI, TOM_MID, TOM_LO, FLOOR = 50, 47, 45, 41


class Ctx:
    def __init__(self, arr: Arrangement, humanize: bool):
        self.arr = arr
        p = arr.plan.profile
        self.profile = p
        self.rng = random.Random(arr.plan.seed)
        self.seed = arr.plan.seed
        self.spb = arr.seconds_per_beat
        self.bb = arr.bar_beats
        self.meter = arr.plan.meter
        self.inst = ""                      # welk instrument dit spoor is (voor intro's met één instrument)
        self.selected: set = set()
        self._picks: dict[tuple, int] = {}
        self.humanize = humanize
        self.swing = float(p.swing)
        self.grid16 = p.drum_style in ("lofi", "funk") or p.genre in ("lofi", "funk")
        self.base_vel = float(p.velocity)
        self.color = int(p.color)
        self.timeline: list[tuple[TimedChord, Section]] = [(tc, s) for s in arr.sections for tc in s.chords]
        self.starts = [tc.start for tc, _ in self.timeline]

    # -- tijd & dynamiek ---------------------------------------------------- #
    def swung(self, beat: float) -> float:
        frac = beat % 1.0
        if self.swing <= 0:
            return beat
        if self.grid16:
            if abs(frac - 0.25) < 1e-6 or abs(frac - 0.75) < 1e-6:
                return beat + self.swing * 0.0833
        else:
            if abs(frac - 0.5) < 1e-6:
                return beat + self.swing * 0.1667
            if abs(frac - 0.75) < 1e-6:
                return beat + self.swing * 0.0833
        return beat

    def vel(self, energy: float, factor: float = 1.0) -> float:
        return self.base_vel * (0.58 + 0.52 * energy) * factor

    def add(self, notes: list[Note], beat: float, dur: float, pitch: int, vel: float,
            swing: bool = True, jitter: float = 1.0) -> None:
        b = self.swung(beat) if swing else beat
        tick = int(round(b * T))
        v = vel
        if self.humanize:
            tick += int(self.rng.gauss(0, 5 * jitter))
            v += self.rng.gauss(0, 4)
        tick = max(0, tick)
        notes.append(Note(tick, max(20, int(dur * T)), max(1, min(127, pitch)), int(max(1, min(127, v)))))

    # -- vorm ---------------------------------------------------------------- #
    def final_hits(self) -> list[tuple[float, float]]:
        """(positie, duur) van het slotakkoord: aangehouden, of drie korte stoten met de laatste aangehouden."""
        bb = self.bb
        if (self.arr.plan.form or {}).get("ending") == "stabs" and bb >= 3:
            return [(0.0, 0.3), (0.5, 0.3), (1.0, bb - 1.0)]
        return [(0.0, bb)]

    def muted(self, s: Section, bar: int) -> bool:
        """Intro met één instrument: de anderen wachten de eerste maten (als dat instrument meedoet)."""
        if not s.only or bar - s.start_bar >= s.only_bars or self.inst in s.only:
            return False
        return bool(self.selected & set(s.only))

    # -- variatie ------------------------------------------------------------ #
    def pick(self, name: str, options: list, s: Optional[Section] = None):
        """Kies een variant per seed en per soort deel: alle coupletten delen een groove, het refrein
        en de bridge krijgen hun eigen keuze. Andere seed = andere keuzes."""
        group = _GROUP.get(s.kind, s.kind) if s is not None else ""
        key = (name, group)
        if key not in self._picks:
            self._picks[key] = random.Random(f"{self.seed}-{name}-{group}").randrange(len(options))
        return options[self._picks[key] % len(options)]

    # -- akkoorden ---------------------------------------------------------- #
    def chord_at(self, beat: float) -> Optional[tuple[TimedChord, Section, int]]:
        i = bisect.bisect_right(self.starts, beat + 1e-6) - 1
        if i < 0:
            return None
        tc, s = self.timeline[i]
        if beat >= tc.start + tc.beats - 1e-6:
            return None
        return tc, s, i

    def next_chord(self, index: int) -> Optional[Chord]:
        return self.timeline[index + 1][0].chord if index + 1 < len(self.timeline) else None

    def colored(self, chord: Chord, extra: int = 0) -> Chord:
        return chord.with_color(min(2, self.color + extra))


_GROUP = {"intro": "verse", "interlude": "verse", "outro": "chorus", "solo": "chorus"}


def _bars(arr: Arrangement, ctx: Optional["Ctx"] = None):
    for s in arr.sections:
        for b in range(s.bars):
            bar = s.start_bar + b
            if ctx is not None and ctx.muted(s, bar):
                continue
            yield s, bar, bar * s.bb, b == s.bars - 1


def _stop_bar(s: Section, bar: int) -> bool:
    """Stop-time: alleen een slag op de 1."""
    return s.stop_bars > 0 and bar - s.start_bar < s.stop_bars


def _is_final_bar(s: Section, bar_idx_last: bool) -> bool:
    return s.final_hit and bar_idx_last


def _intro_silent(s: Section, bar: int) -> bool:
    """In een intro van 8+ maten komen drums en bas pas halverwege binnen."""
    return s.kind == "intro" and not s.only and s.bars >= 8 and (bar - s.start_bar) < s.bars // 2


def _pattern_events(ctx: Ctx, bar_beat: float, pattern: list[tuple[float, float]], fn: Callable) -> None:
    for pos, dur in pattern:
        beat = bar_beat + pos
        hit = ctx.chord_at(beat)
        if not hit:
            continue
        tc, s, idx = hit
        dur = min(dur, tc.start + tc.beats - beat)
        if dur <= 0.05:
            continue
        fn(beat, dur, tc, s, idx)


def _held_pattern(ctx: Ctx, bar_beat: float) -> list[tuple[float, float]]:
    """Posities waar in deze maat een akkoord begint (plus tel 1), met duur tot het maateinde."""
    pos = {0.0}
    for tc, _ in ctx.timeline:
        if bar_beat < tc.start < bar_beat + ctx.bb - 1e-6:
            pos.add(round(tc.start - bar_beat, 4))
    return [(p_, ctx.bb - p_) for p_ in sorted(pos)]


# =========================================================================== #
# DRUMS
# =========================================================================== #
def _eighths(v=0.8, off=0.55):
    return [(i * 2, v if i % 2 == 0 else off) for i in range(8)]


def _sixteenths(v=0.75):
    return [(i, v if i % 4 == 0 else (0.6 if i % 2 == 0 else 0.42)) for i in range(16)]


DRUM_PATTERNS: dict[str, dict[str, dict[int, list]]] = {
    "ballad": {
        "intro": {KICK: [(0, 0.8)], RIDE: [(0, 0.5), (4, 0.4), (8, 0.5), (12, 0.4)]},
        "low": {KICK: [(0, 1), (10, 0.7)], STICK: [(4, 0.85), (12, 0.85)], CHH: _eighths(0.7, 0.45)},
        "high": {KICK: [(0, 1), (7, 0.55), (10, 0.85)], SNARE: [(4, 1), (12, 1)],
                 CHH: _eighths(0.75, 0.5), OHH: [(14, 0.55)]},
    },
    "pop": {
        "intro": {KICK: [(0, 0.8), (8, 0.7)], CHH: _eighths(0.5, 0.35)},
        "low": {KICK: [(0, 1), (8, 0.9)], SNARE: [(4, 0.9), (12, 0.9)], CHH: _eighths(0.7, 0.45)},
        "high": {KICK: [(0, 1), (6, 0.7), (8, 0.95)], SNARE: [(4, 1), (12, 1)], CHH: _sixteenths(0.7),
                 OHH: [(14, 0.6)]},
    },
    "rock": {
        "intro": {KICK: [(0, 0.9)], CHH: _eighths(0.55, 0.4)},
        "low": {KICK: [(0, 1), (8, 1), (10, 0.8)], SNARE: [(4, 1), (12, 1)], CHH: _eighths(0.75, 0.55)},
        "high": {KICK: [(0, 1), (6, 0.7), (8, 1), (10, 0.85)], SNARE: [(4, 1), (12, 1)],
                 RIDE: _eighths(0.8, 0.6)},
    },
    "funk": {
        "intro": {KICK: [(0, 0.8)], CHH: _sixteenths(0.5)},
        "low": {KICK: [(0, 1), (3, 0.55), (10, 0.85)], SNARE: [(4, 1), (12, 1), (7, 0.25), (9, 0.25), (15, 0.25)],
                CHH: _sixteenths(0.65)},
        "high": {KICK: [(0, 1), (3, 0.6), (8, 0.7), (10, 0.9)],
                 SNARE: [(4, 1), (12, 1), (7, 0.28), (9, 0.28), (14, 0.25), (15, 0.3)],
                 CHH: [(i, 0.75 if i % 4 == 0 else 0.5) for i in range(16) if i != 14], OHH: [(14, 0.7)]},
    },
    "shuffle": {
        "intro": {KICK: [(0, 0.8)], CHH: [(0, 0.5), (4, 0.5), (8, 0.5), (12, 0.5)]},
        "low": {KICK: [(0, 1), (8, 0.9)], SNARE: [(4, 1), (12, 1)], CHH: _eighths(0.75, 0.5)},
        "high": {KICK: [(0, 1), (6, 0.5), (8, 1)], SNARE: [(4, 1), (12, 1)], RIDE: _eighths(0.85, 0.6)},
    },
    "jazz_swing": {
        "intro": {RIDE: [(0, 0.6), (4, 0.5), (8, 0.6), (12, 0.5)], PHH: [(4, 0.5), (12, 0.5)]},
        "low": {RIDE: [(0, 0.75), (4, 0.7), (6, 0.5), (8, 0.75), (12, 0.7), (14, 0.5)],
                PHH: [(4, 0.65), (12, 0.65)], KICK: [(0, 0.3), (8, 0.25)]},
        "high": {RIDE: [(0, 0.85), (4, 0.8), (6, 0.6), (8, 0.85), (12, 0.8), (14, 0.6)],
                 PHH: [(4, 0.7), (12, 0.7)], KICK: [(0, 0.35), (8, 0.3)]},
    },
    "lofi": {
        "intro": {KICK: [(0, 0.7)], CHH: _eighths(0.4, 0.3)},
        "low": {KICK: [(0, 0.95), (7, 0.6), (10, 0.8)], SNARE: [(4, 0.75), (12, 0.75)], CHH: _eighths(0.5, 0.35)},
        "high": {KICK: [(0, 1), (7, 0.65), (10, 0.85)], SNARE: [(4, 0.85), (12, 0.85)],
                 CHH: [(i, 0.55 if i % 2 == 0 else 0.3) for i in range(16)]},
    },
    "epic": {
        "intro": {FLOOR: [(0, 0.6), (8, 0.5)], RIDE: [(0, 0.35), (8, 0.3)]},
        "low": {KICK: [(0, 1)], TOM_LO: [(6, 0.6), (8, 0.8)], FLOOR: [(0, 0.7), (14, 0.6)], CHH: _eighths(0.45, 0.3)},
        "high": {KICK: [(0, 1), (3, 0.6), (10, 0.8)], SNARE: [(8, 1)], FLOOR: [(0, 0.8), (6, 0.7), (14, 0.75)],
                 TOM_LO: [(12, 0.7)], OHH: _eighths(0.6, 0.45)},
    },
}


def _trip(v=0.7, off=0.45):
    """Twaalf triool-achtsten per maat (12/8-gevoel)."""
    return [(i * 4 / 3, v if i % 3 == 0 else off) for i in range(12)]


DRUM_PATTERNS["slow_blues"] = {
    "intro": {KICK: [(0, 0.8)], RIDE: _trip(0.45, 0.3)},
    "low": {KICK: [(0, 1), (8, 0.8)], STICK: [(4, 0.8), (12, 0.8)], CHH: _trip(0.65, 0.4)},
    "high": {KICK: [(0, 1), (8, 0.9), (32 / 3, 0.5)], SNARE: [(4, 1), (12, 1)], RIDE: _trip(0.75, 0.5)},
}
_FILL_TRIP = [[(8, SNARE, 0.7), (28 / 3, SNARE, 0.6), (32 / 3, SNARE, 0.75), (12, TOM_HI, 0.85), (40 / 3, TOM_MID, 0.85),
               (44 / 3, FLOOR, 0.9)],
              [(12, SNARE, 0.7), (40 / 3, SNARE, 0.75), (44 / 3, SNARE, 0.9)],
              [(32 / 3, TOM_HI, 0.7), (12, TOM_MID, 0.8), (40 / 3, TOM_LO, 0.85), (44 / 3, FLOOR, 0.9)]]

# Varianten bovenop de basispatronen (16-dentelling per maat). Per seed en per soort deel wordt er één gekozen.
KICK_VARIANTS: dict[str, list[list]] = {
    "pop": [[(0, 1), (8, 0.9)], [(0, 1), (6, 0.7), (8, 0.95)], [(0, 1), (10, 0.85)],
            [(0, 1), (7, 0.6), (8, 0.9), (10, 0.6)], [(0, 1), (3, 0.5), (8, 0.9)]],
    "rock": [[(0, 1), (8, 1), (10, 0.8)], [(0, 1), (6, 0.7), (8, 1), (10, 0.85)], [(0, 1), (2, 0.8), (8, 1)],
             [(0, 1), (8, 1)], [(0, 1), (3, 0.7), (6, 0.8), (8, 1), (11, 0.6)]],
    "ballad": [[(0, 1), (10, 0.7)], [(0, 1), (7, 0.55), (10, 0.85)], [(0, 1), (8, 0.7)], [(0, 1), (6, 0.6), (10, 0.75)]],
    "funk": [[(0, 1), (3, 0.55), (10, 0.85)], [(0, 1), (3, 0.6), (8, 0.7), (10, 0.9)],
             [(0, 1), (6, 0.7), (10, 0.85), (13, 0.5)], [(0, 1), (2, 0.6), (7, 0.6), (10, 0.9)]],
    "shuffle": [[(0, 1), (8, 0.9)], [(0, 1), (6, 0.5), (8, 1)], [(0, 1), (4, 0.5), (8, 0.95), (12, 0.5)],
                [(0, 1), (10, 0.7)], [(0, 1), (8, 0.9), (14, 0.5)]],
    "lofi": [[(0, 0.95), (7, 0.6), (10, 0.8)], [(0, 1), (6, 0.6), (9, 0.7)], [(0, 1), (10, 0.8), (11, 0.5)],
             [(0, 1), (3, 0.5), (8, 0.8)]],
    "epic": [[(0, 1)], [(0, 1), (3, 0.6), (10, 0.8)], [(0, 1), (8, 0.8)], [(0, 1), (6, 0.7), (10, 0.8)]],
}

_H8 = {CHH: _eighths(0.75, 0.5)}
_H16 = {CHH: _sixteenths(0.7)}
_HQ = {CHH: [(0, 0.75), (4, 0.6), (8, 0.75), (12, 0.6)]}
_RIDE8 = {RIDE: _eighths(0.8, 0.6)}
_HOPEN = {CHH: [x for x in _eighths(0.75, 0.5) if x[0] not in (6, 14)], OHH: [(6, 0.5), (14, 0.6)]}
_RIDEBELL = {RIDE: _eighths(0.75, 0.5), BELL: [(0, 0.6), (8, 0.55)]}
_H16_OPEN = {CHH: [(i, 0.75 if i % 4 == 0 else 0.5) for i in range(16) if i != 14], OHH: [(14, 0.7)]}

HAT_OPTIONS: dict[str, dict[str, list]] = {
    "pop": {"low": [_H8, _HQ, _H16], "high": [_H16, _RIDE8, _HOPEN, _H8]},
    "rock": {"low": [_H8, _HQ, _HOPEN], "high": [_RIDE8, _H8, _HOPEN, _RIDEBELL]},
    "ballad": {"low": [_H8, _HQ], "high": [_H8, _RIDE8, _HOPEN]},
    "shuffle": {"low": [_H8, _RIDE8, _HQ], "high": [_RIDE8, _H8, _RIDEBELL]},
    "funk": {"low": [_H16, _H16_OPEN], "high": [_H16_OPEN, _H16, _HOPEN]},
    "lofi": {"low": [_H8, {CHH: [(i, 0.5 if i % 2 == 0 else 0.3) for i in range(16)]}],
             "high": [{CHH: [(i, 0.55 if i % 2 == 0 else 0.3) for i in range(16)]}, _H8, _HOPEN]},
}

# Ghost notes op de snare (zachte tussenslagen). None = geen.
GHOSTS: dict[str, list] = {
    "pop": [None, None, [7, 15], [10]],
    "rock": [None, None, [7, 15], [15]],
    "ballad": [None, None, [7], [15]],
    "shuffle": [None, [2, 6, 10, 14], [6, 14], [10, 15]],     # [2,6,10,14] = Texas-shuffle op de triolen
    "funk": [[7, 9, 15], [6, 9, 14, 15], [3, 7, 9, 15], [7, 10, 15]],
    "lofi": [None, [7, 15], [10]],
}
HALF_TIME_OK = {"ballad", "rock", "shuffle", "pop"}

_FILLS_LOUD = [
    [(8, SNARE, 0.85), (10, TOM_HI, 0.85), (11, TOM_HI, 0.8), (12, TOM_MID, 0.85), (13, TOM_MID, 0.8),
     (14, TOM_LO, 0.9), (15, FLOOR, 0.95)],
    [(12, SNARE, 0.7), (13, SNARE, 0.75), (14, SNARE, 0.85), (15, SNARE, 0.95)],
    [(8, SNARE, 0.8), (10, SNARE, 0.8), (12, TOM_HI, 0.85), (13, TOM_MID, 0.85), (14, FLOOR, 0.9), (15, FLOOR, 0.95)],
    [(8, TOM_HI, 0.85), (10, TOM_MID, 0.85), (12, TOM_LO, 0.9), (14, FLOOR, 0.95)],
    [(12, SNARE, 0.85), (12, KICK, 0.8), (14, SNARE, 0.9), (14, KICK, 0.85), (15, SNARE, 0.7)],
    [(10, SNARE, 0.6), (11, SNARE, 0.65), (12, TOM_HI, 0.8), (14, TOM_LO, 0.85), (15, KICK, 0.8)],
    [(8, SNARE, 0.75), (9, SNARE, 0.5), (10, SNARE, 0.8), (11, SNARE, 0.55), (12, TOM_MID, 0.85), (14, FLOOR, 0.9)],
]
_FILLS_SOFT = [
    [(12, TOM_MID, 0.7), (14, TOM_LO, 0.75), (15, FLOOR, 0.8)],
    [(14, SNARE, 0.6), (15, SNARE, 0.7)],
    [(12, SNARE, 0.55), (14, TOM_LO, 0.7)],
    [(13, TOM_HI, 0.6), (14, TOM_MID, 0.65), (15, TOM_LO, 0.7)],
]
_FILLS_JAZZ = [
    [(10, SNARE, 0.5), (14, SNARE, 0.6), (15, KICK, 0.6)],
    [(11, SNARE, 0.45), (14, SNARE, 0.55), (14, KICK, 0.5)],
    [(8, SNARE, 0.4), (10, SNARE, 0.5), (12, TOM_MID, 0.55), (14, FLOOR, 0.6)],
]


def _drum_fill(ctx: Ctx, style: str, energy: float, building: bool) -> list[tuple[int, int, float]]:
    """(stap, noot, sterkte) voor stappen 8-15 van de laatste maat; elke fill een andere uit de bibliotheek."""
    if style == "jazz_swing":
        return ctx.rng.choice(_FILLS_JAZZ)
    if style == "slow_blues":
        return ctx.rng.choice(_FILL_TRIP if energy >= 0.6 else _FILL_TRIP[1:])
    if building:
        if ctx.rng.random() < 0.5:
            return [(s, SNARE, 0.45 + 0.04 * (s - 8)) for s in range(8, 16)]
        return [(s, SNARE, 0.5 + 0.05 * (s - 8)) for s in (8, 10, 12, 13, 14, 15)]
    return ctx.rng.choice(_FILLS_SOFT if energy < 0.6 else _FILLS_LOUD)


def _varied_pattern(ctx: Ctx, style: str, tier: str, base: dict, s: Section) -> dict:
    pattern = {k: list(v) for k, v in base.items()}
    if tier == "intro":
        return pattern
    if style in KICK_VARIANTS:
        pattern[KICK] = ctx.pick(f"kick-{tier}", KICK_VARIANTS[style], s)
    if style in HAT_OPTIONS:
        for k in (CHH, RIDE, OHH, BELL):
            pattern.pop(k, None)
        pattern.update({k: list(v) for k, v in ctx.pick(f"hats-{tier}", HAT_OPTIONS[style][tier], s).items()})
    back = STICK if STICK in pattern else SNARE
    if style in HALF_TIME_OK and tier == "low" and ctx.pick("halftime", [False, False, True], s):
        pattern[back] = [(8, 1.0)]
    ghosts = ctx.pick(f"ghost-{tier}", GHOSTS[style], s) if style in GHOSTS else None
    if ghosts:
        taken = {st for st, _ in pattern.get(SNARE, [])}
        pattern[SNARE] = pattern.get(SNARE, []) + [(g, 0.24) for g in ghosts if g not in taken]
    return pattern


def _final_drums(ctx: Ctx, notes: list, b0: float) -> None:
    hits = ctx.final_hits()
    for i, (pos, d) in enumerate(hits):
        lastone = i == len(hits) - 1
        ctx.add(notes, b0 + pos, 1.0, KICK, ctx.vel(1.0, 1.05), swing=False, jitter=0)
        if lastone:
            ctx.add(notes, b0 + pos, d, CRASH, ctx.vel(1.0, 1.05), swing=False, jitter=0)
            ctx.add(notes, b0 + pos, d, 57, ctx.vel(0.9, 0.8), swing=False, jitter=0)   # crash 2
        else:
            ctx.add(notes, b0 + pos, 0.25, SNARE, ctx.vel(1.0, 0.95), swing=False, jitter=0)


def _stop_drums(ctx: Ctx, notes: list, s: Section, bar: int, b0: float) -> None:
    e = max(0.7, s.energy_at(b0))
    ctx.add(notes, b0, 2.0, CRASH, ctx.vel(e, 0.9), swing=False, jitter=0)
    ctx.add(notes, b0, 0.5, KICK, ctx.vel(e, 1.0), swing=False, jitter=0)
    ctx.add(notes, b0, 0.25, SNARE, ctx.vel(e, 0.8), swing=False, jitter=0)
    for t in range(1, int(ctx.bb)):                    # de tijd blijft lopen op de hi-hat (voet)
        ctx.add(notes, b0 + t, 0.2, PHH, ctx.vel(e, 0.45), swing=False)
    if bar - s.start_bar == s.stop_bars - 1:           # oppikker terug naar de groove
        for k, off in enumerate((0.75, 0.5, 0.25)):
            ctx.add(notes, b0 + ctx.bb - off, 0.25, SNARE, ctx.vel(e, 0.6 + 0.12 * k), swing=False)


def gen_drums(ctx: Ctx) -> TrackData:
    if ctx.meter.name != "4/4":
        return _gen_drums_meter(ctx)
    arr, p = ctx.arr, ctx.profile
    style = p.drum_style if p.drum_style in DRUM_PATTERNS else "pop"
    pats = DRUM_PATTERNS[style]
    notes: list[Note] = []
    sections = arr.sections

    for s, bar, b0, last in _bars(arr, ctx):
        if _intro_silent(s, bar):
            if bar == s.start_bar + s.bars // 2 - 1:   # cymbal-swell richting de inzet
                ctx.add(notes, b0 + 2.0, 2.0, RIDE, ctx.vel(0.3, 0.5), swing=False)
            continue
        e = s.energy_at(b0)
        if _is_final_bar(s, last):
            _final_drums(ctx, notes, b0)
            continue
        if _stop_bar(s, bar):
            _stop_drums(ctx, notes, s, bar, b0)
            continue
        tier = "intro" if s.kind == "intro" or e < 0.4 else ("low" if e < 0.7 else "high")
        pattern = _varied_pattern(ctx, style, tier, pats[tier], s)

        idx = sections.index(s)
        has_next = idx + 1 < len(sections)
        nxt = sections[idx + 1] if has_next else None
        do_fill = last and has_next and e >= 0.42 and not (nxt and nxt.final_hit and nxt.bars == 1)
        building = s.kind == "bridge" and (bar - s.start_bar) >= s.bars - 2
        fill = _drum_fill(ctx, style, e, building) if (do_fill or building) else []
        # Kleine fill aan het eind van een frase van 4 maten (niet elke keer)
        in_sec = bar - s.start_bar
        if not fill and tier != "intro" and in_sec % 4 == 3 and not last and ctx.rng.random() < 0.45:
            fill = ctx.rng.choice(_FILLS_SOFT) if style not in ("jazz_swing", "slow_blues") else []
            if style in ("rock", "pop", "funk") and ctx.rng.random() < 0.5:
                fill = [(14, OHH, 0.6)] if style != "funk" else [(14, OHH, 0.65), (15, KICK, 0.6)]
        fill_steps = {st for st, _, _ in fill}
        if building and not last:
            fill = [(st, SNARE, 0.4 + 0.03 * st) for st in range(0, 16, 2)] + fill
            fill_steps = set(range(8, 16))

        # Crash bij de start van een energieke sectie
        first_bar = bar == s.start_bar
        if first_bar and s.kind not in ("intro", "verse", "interlude") or (first_bar and s.kind == "verse" and e > 0.55):
            ctx.add(notes, b0, 3.0, CRASH, ctx.vel(e, 0.95), swing=False, jitter=0.5)
        if first_bar and s.kind == "intro" and not _intro_silent(s, bar) and s.bars >= 8:
            ctx.add(notes, b0, 3.0, CRASH, ctx.vel(e, 0.7), swing=False)

        for inst, hits in pattern.items():
            for step, strength in hits:
                if step in fill_steps and inst in (SNARE, STICK, KICK, OHH):
                    continue
                if step in fill_steps and inst in (CHH, RIDE) and step >= 12:
                    continue
                if first_bar and inst in (CHH, RIDE, OHH) and step == 0 and s.kind not in ("intro", "verse"):
                    continue
                dur = 0.9 if inst == OHH else 0.25
                ctx.add(notes, b0 + step / 4.0, dur, inst, ctx.vel(e, strength),
                        jitter=0.4 if inst == KICK else 1.0)
        # Jazz: af en toe een snare-comp
        if style == "jazz_swing" and tier != "intro" and ctx.rng.random() < 0.5:
            st = ctx.rng.choice([6, 10, 14, 11])
            ctx.add(notes, b0 + st / 4.0, 0.25, SNARE, ctx.vel(e, 0.35))
        for st, inst, strength in fill:
            ctx.add(notes, b0 + st / 4.0, 0.9 if inst == OHH else 0.25, inst,
                    ctx.vel(max(e, 0.6), strength), swing=style not in ("epic", "slow_blues"))

    return TrackData("drums", "Drums", 9, 0, 105, 64, 35, 0, notes)


# =========================================================================== #
# PERCUSSIE (apart spoor naast de drums, ook op het GM-drumkanaal)
# =========================================================================== #
CLAP, TAMB, COWBELL = 39, 54, 56
BONGO_HI, BONGO_LO, CONGA_MUTE, CONGA_OPEN, CONGA_LO = 60, 61, 62, 63, 64
TIMB_HI, TIMB_LO, GUIRO_S, GUIRO_L, CLAVES = 65, 66, 73, 74, 75
TRI_OPEN, SHAKER, BELLTREE, SURDO_MUTE, SURDO_OPEN = 81, 82, 84, 86, 87

PERC_DUR = {TRI_OPEN: 2.0, BELLTREE: 3.0, GUIRO_L: 0.45, SURDO_OPEN: 1.0, TAMB: 0.3}


def _shaker16(v: float) -> list:
    """Shaker in 16-den met accent op de achtste-offbeats (tussen de hi-hat-slagen door)."""
    return [(i, v * (0.95 if i % 4 == 2 else 0.7 if i % 4 == 0 else 0.5)) for i in range(16)]


def _twice(hits: list) -> list:
    return hits + [(s + 16, v) for s, v in hits]


_TUMBAO = [(0, 0.55), (2, 0.3), (4, 0.85), (8, 0.55), (10, 0.3)]          # conga (gedempt/slap)
_TUMBAO_OPEN = [(6, 0.6), (12, 0.9)]
_SON_CLAVE_32 = [(0, 0.9), (6, 0.85), (12, 0.9), (20, 0.85), (24, 0.9)]   # 3-2 son-clave over 2 maten
_GUIRO_L = [(0, 0.6), (8, 0.55)]
_GUIRO_S = [(4, 0.45), (6, 0.4), (12, 0.45), (14, 0.4)]

# bars: patroonlengte in maten (stappen 0..16*bars-1); tiers zoals bij de drums.
# accent: (noot, sterkte) op tel 1 van een energiek deel; final: noten op het slotakkoord.
PERC_PATTERNS: dict[str, dict] = {
    "pop_shaker": {
        "label": "Pop: shaker & tamboerijn", "bars": 1, "pan": 44, "reverb": 40, "swing": True,
        "intro": {SHAKER: [(s, 0.5 if s % 4 == 0 else 0.4) for s in range(0, 16, 2)]},
        "low": {SHAKER: _shaker16(0.7)},
        "high": {SHAKER: _shaker16(0.8), TAMB: [(4, 0.85), (10, 0.35), (12, 0.85)]},
        "accent": (TAMB, 0.95), "final": [TAMB],
    },
    "funk_congas": {
        "label": "Funk: congas & cowbell", "bars": 1, "pan": 84, "reverb": 30, "swing": True,
        "intro": {CONGA_MUTE: [(0, 0.4), (8, 0.4)], CONGA_OPEN: [(12, 0.6)], CONGA_LO: [(14, 0.55)]},
        "low": {CONGA_MUTE: _TUMBAO, CONGA_OPEN: _TUMBAO_OPEN, CONGA_LO: [(14, 0.85)]},
        "high": {CONGA_MUTE: _TUMBAO, CONGA_OPEN: _TUMBAO_OPEN, CONGA_LO: [(7, 0.5), (14, 0.9)],
                 COWBELL: [(0, 0.75), (4, 0.6), (8, 0.75), (10, 0.4), (12, 0.6)],
                 BONGO_HI: [(3, 0.45), (11, 0.45)]},
        "accent": (CONGA_OPEN, 0.95), "final": [CONGA_LO, COWBELL],
    },
    "latin_clave": {
        "label": "Latin: clave, congas & güiro", "bars": 2, "pan": 80, "reverb": 40, "swing": True,
        "intro": {CLAVES: _SON_CLAVE_32},
        "low": {CLAVES: _SON_CLAVE_32, CONGA_MUTE: _twice(_TUMBAO), CONGA_OPEN: _twice(_TUMBAO_OPEN),
                CONGA_LO: _twice([(14, 0.85)]), GUIRO_L: _twice(_GUIRO_L), GUIRO_S: _twice(_GUIRO_S)},
        "high": {CLAVES: _SON_CLAVE_32, CONGA_MUTE: _twice(_TUMBAO), CONGA_OPEN: _twice(_TUMBAO_OPEN),
                 CONGA_LO: _twice([(14, 0.9)]), GUIRO_L: _twice(_GUIRO_L), GUIRO_S: _twice(_GUIRO_S),
                 COWBELL: _twice([(0, 0.85), (4, 0.6), (6, 0.5), (8, 0.8), (12, 0.6), (14, 0.5)])},
        "accent": (TIMB_HI, 0.95), "final": [TIMB_HI, TIMB_LO],
    },
    "cinematic": {
        "label": "Cinematic: grote trommels & triangel", "bars": 2, "pan": 64, "reverb": 75, "swing": False,
        "intro": {TRI_OPEN: [(0, 0.4)]},
        "low": {SURDO_OPEN: [(0, 0.9), (16, 0.8)], SURDO_MUTE: [(10, 0.55), (26, 0.55), (28, 0.5)],
                TRI_OPEN: [(0, 0.45)]},
        "high": {SURDO_OPEN: [(0, 1.0), (6, 0.8), (12, 0.85), (16, 1.0), (22, 0.8), (28, 0.85)],
                 SURDO_MUTE: [(3, 0.5), (9, 0.5), (19, 0.5), (25, 0.5)], TIMB_LO: [(30, 0.7), (31, 0.75)],
                 SHAKER: _twice([(i, 0.4 if i % 2 else 0.5) for i in range(16)]),
                 TRI_OPEN: [(0, 0.5), (16, 0.4)]},
        "accent": (BELLTREE, 0.85), "final": [SURDO_OPEN, BELLTREE],
    },
}


def gen_percussion(ctx: Ctx) -> Optional[TrackData]:
    arr, p = ctx.arr, ctx.profile
    style = PERC_PATTERNS.get(p.perc_style)
    if style is None:            # "none": dit genre/nummer heeft geen aparte percussie
        return None
    nbars, swing = style["bars"], style["swing"]
    notes: list[Note] = []

    def hit(beat: float, inst: int, vel: float) -> None:
        ctx.add(notes, beat, PERC_DUR.get(inst, 0.15), inst, vel, swing=swing,
                jitter=0.6 if inst in (SURDO_OPEN, CLAVES) else 1.0)

    four = ctx.bb == 4.0
    for s, bar, b0, last in _bars(arr, ctx):
        if _intro_silent(s, bar) or _stop_bar(s, bar) or s.kind == "breakdown":
            continue
        e = s.energy_at(b0)
        if _is_final_bar(s, last):
            for inst in style["final"]:
                ctx.add(notes, b0, PERC_DUR.get(inst, 0.5), inst, ctx.vel(1.0, 0.95), swing=False, jitter=0)
            continue
        tier = "intro" if s.kind == "intro" or e < 0.4 else ("low" if e < 0.7 else "high")
        offset = ((bar - s.start_bar) % nbars) * 16 if four else 0
        limit = int(round(ctx.bb * 4))                 # andere maatsoort: alleen wat in de maat past

        if bar == s.start_bar and s.kind in ("chorus", "bridge", "solo") and e > 0.55:
            inst, strength = style["accent"]
            ctx.add(notes, b0, PERC_DUR.get(inst, 0.3), inst, ctx.vel(e, strength), swing=False, jitter=0.5)

        for inst, hits in style[tier].items():
            for step, strength in hits:
                if offset <= step < offset + 16 and step - offset < limit:
                    hit(b0 + (step - offset) / 4.0, inst, ctx.vel(e, strength * 0.95))

    return TrackData("percussion", "Percussion", 9, 0, 95, style["pan"], style["reverb"], 0, notes)


# =========================================================================== #
# BAS
# =========================================================================== #
def _e8(roles: str, dur: float = 0.45) -> list:
    return [(i * 0.5, dur, r) for i, r in enumerate(roles.split())]


# Per stijl: (energiegrens voor 'high', varianten 'low', varianten 'high').
# Rollen: r = grondtoon, 5 = kwint, 8 = octaaf, 3 = terts, a = naderingsnoot naar het volgende akkoord.
BASS_GROOVES: dict[str, tuple[float, list, list]] = {
    "root_long": (0.7,
                  [[(0, 4, "r")], [(0, 3, "r"), (3, 1, "5")], [(0, 2, "r"), (2, 2, "5")], [(0, 2.5, "r"), (2.5, 1.5, "r")]],
                  [[(0, 2.4, "r"), (2.5, 0.5, "8"), (3, 1, "a")], [(0, 1.5, "r"), (1.5, 0.5, "r"), (2, 2, "5")],
                   [(0, 2, "r"), (2, 1, "5"), (3, 1, "a")], [(0, 0.75, "r"), (0.75, 1.25, "r"), (2, 1.5, "5"), (3.5, 0.5, "a")]]),
    "root_fifth": (0.6,
                   [[(0, 2, "r"), (2, 2, "5")], [(0, 3, "r"), (3, 1, "a")], [(0, 1.5, "r"), (1.5, 0.5, "r"), (2, 2, "5")]],
                   [[(0, 1.45, "r"), (1.5, 0.5, "r"), (2, 1, "5"), (3, 1, "a")],
                    [(0, 0.95, "r"), (1, 0.45, "r"), (1.5, 0.45, "8"), (2, 0.95, "5"), (3, 0.95, "a")],
                    _e8("r r r 8 5 5 3 a"), [(0, 1.5, "r"), (1.5, 1, "r"), (2.5, 0.5, "5"), (3, 1, "a")]]),
    "eighth_drive": (0.8,
                     [_e8("r r r r r r r r"), _e8("r r r r r r r a"), [(i, 0.9, "r") for i in range(4)]],
                     [_e8("r r r 8 r r r 8"), _e8("r r r r r r 5 a"), _e8("r r r r r r r r"), _e8("r r 8 r r r 5 a")]),
    "slow_blues": (0.6,
                   [[(0, 2, "r"), (2, 2, "5")], [(0, 3, "r"), (3, 1, "a")], [(0, 1, "r"), (1, 1, "5"), (2, 2, "8")]],
                   [[(0, 1, "r"), (1, 1, "3"), (2, 1, "5"), (3, 2 / 3, "8"), (3 + 2 / 3, 1 / 3, "a")],
                    [(0, 5 / 3, "r"), (5 / 3, 1 / 3, "r"), (2, 1, "5"), (3, 1, "a")],
                    [(0, 2 / 3, "r"), (2 / 3, 1 / 3, "r"), (1, 1, "5"), (2, 2 / 3, "8"), (8 / 3, 1 / 3, "8"), (3, 1, "a")]]),
    "lofi": (0.45,
             [[(0, 2, "r"), (2, 2, "5")], [(0, 3, "r"), (3, 1, "5")]],
             [[(0, 1.4, "r"), (1.5, 0.9, "r"), (3, 0.5, "5"), (3.5, 0.5, "a")],
              [(0, 0.7, "r"), (0.75, 1.2, "r"), (2.5, 0.5, "5"), (3, 1, "a")],
              [(0, 1.4, "r"), (2, 1, "5"), (3.25, 0.6, "a")]]),
}

# Blues-shuffle: intervallen per achtste (-1 = vorige noot doorhouden)
SHUFFLE_BASS = {
    False: {"low": [[0, 0, 7, 7, 9, 9, 7, 7], [0, -1, -1, -1, 7, -1, -1, -1], [0, -1, 7, -1, 9, -1, 7, -1]],
            "high": [[0, 4, 7, 9, 10, 9, 7, 4], [0, 4, 7, 9, 12, 9, 7, 4], [0, -1, 4, -1, 7, -1, 9, -1],
                     [0, 0, 7, 7, 9, 9, 10, 9], [0, -1, 7, -1, 10, -1, 9, -1]]},
    True: {"low": [[0, 0, 7, 7, 10, 10, 7, 7], [0, -1, -1, -1, 7, -1, -1, -1], [0, -1, 7, -1, 10, -1, 7, -1]],
           "high": [[0, 0, 7, 7, 10, 10, 7, 7], [0, 3, 5, 7, 10, 7, 5, 3], [0, -1, 7, -1, 10, -1, 12, -1],
                    [0, -1, 3, -1, 5, -1, 7, -1]]},
}

FUNK_BASS = [
    [(0, 0, 0.45, 1.0), (3, 12, 0.2, 0.75), (6, 0, 0.2, 0.8), (7, 10, 0.2, 0.6),
     (10, 0, 0.4, 0.95), (12, 7, 0.2, 0.7), (14, 12, 0.2, 0.85), (15, 10, 0.15, 0.6)],
    [(0, 0, 0.45, 1.0), (2, 12, 0.2, 0.7), (3, 0, 0.2, 0.8), (6, 10, 0.2, 0.7),
     (8, 0, 0.3, 0.9), (10, 7, 0.2, 0.8), (11, 0, 0.2, 0.7), (14, 12, 0.2, 0.85)],
    [(0, 0, 0.3, 1.0), (1, 0, 0.15, 0.6), (4, 12, 0.2, 0.8), (6, 0, 0.2, 0.8), (7, 0, 0.2, 0.65),
     (10, 7, 0.3, 0.9), (12, 10, 0.2, 0.75), (14, 12, 0.2, 0.8)],
    [(0, 0, 0.7, 1.0), (3, 7, 0.2, 0.7), (5, 10, 0.2, 0.75), (8, 12, 0.2, 0.85), (10, 0, 0.45, 0.95),
     (13, 3, 0.15, 0.6), (14, 5, 0.2, 0.8)],
]


def _final_bass(ctx: Ctx, notes: list, b0: float) -> None:
    hit = ctx.chord_at(b0)
    if hit:
        for pos, d in ctx.final_hits():
            ctx.add(notes, b0 + pos, d, bass_pitch(hit[0].chord.bass_pc), ctx.vel(0.9), swing=False, jitter=0)


def _stop_bass(ctx: Ctx, notes: list, s: Section, b0: float) -> None:
    hit = ctx.chord_at(b0)
    if hit:
        ctx.add(notes, b0, 0.5, bass_pitch(hit[0].chord.bass_pc), ctx.vel(max(0.7, s.energy_at(b0))), swing=False, jitter=0)


def gen_bass(ctx: Ctx) -> TrackData:
    arr, p = ctx.arr, ctx.profile
    style = p.bass_style
    notes: list[Note] = []
    if ctx.meter.name != "4/4":
        return _gen_bass_meter(ctx)

    def root_of(ch: Chord) -> int:
        return bass_pitch(ch.bass_pc)

    def approach(nxt: Optional[Chord], cur: int) -> int:
        if nxt is None:
            return cur
        target = root_of(nxt)
        return target - 1 if ctx.rng.random() < 0.6 else target + 2 if target + 2 <= 45 else target - 2

    def role_pitch(role: str, tc: TimedChord, idx: int, b0: float) -> int:
        ch = tc.chord
        r = root_of(ch)
        if role == "5":
            return r + ch.fifth
        if role == "8":
            return r + 12 if r + 12 <= 52 else r + ch.fifth
        if role == "3":
            return r + (ch.third if ch.third is not None else ch.fifth)
        if role == "a":
            nxt = ctx.next_chord(idx)
            ends_here = tc.start + tc.beats <= b0 + ctx.bb + 1e-6
            if ends_here and nxt and nxt.root != ch.root:
                return approach(nxt, r)
            return r + ch.fifth
        return r

    for s, bar, b0, last in _bars(arr, ctx):
        if _intro_silent(s, bar):
            continue
        e = s.energy_at(b0)
        if _is_final_bar(s, last):
            _final_bass(ctx, notes, b0)
            continue
        if _stop_bar(s, bar):
            _stop_bass(ctx, notes, s, b0)
            continue

        if style in BASS_GROOVES:
            limit, lows, highs = BASS_GROOVES[style]
            high = e >= limit and s.kind != "intro"
            groove = ctx.pick(f"bass-{'high' if high else 'low'}", highs if high else lows, s)
            drive = style == "eighth_drive"

            for pos, d, role in groove:
                def fn(beat, dur, tc, sec, idx, role=role, pos=pos):
                    on = pos % 1 == 0
                    acc = (1.0 if on else 0.78) if drive else (0.95 if on else 0.8)
                    ctx.add(notes, beat, dur * 0.95, role_pitch(role, tc, idx, b0), ctx.vel(e, acc))
                _pattern_events(ctx, b0, [(pos, d)], fn)

        elif style == "walking":
            def fn(beat, dur, tc, sec, idx):
                ch = tc.chord
                r = root_of(ch)
                n_in_chord = int(round(beat - tc.start))
                ends = abs((tc.start + tc.beats) - (beat + 1.0)) < 1e-6
                third = ch.third if ch.third is not None else 2
                if ends:
                    pitch = approach(ctx.next_chord(idx), r)
                elif n_in_chord % 4 == 0:
                    pitch = r
                elif n_in_chord % 4 == 1:
                    pitch = r + third if ctx.rng.random() < 0.6 else r + 12
                elif n_in_chord % 4 == 2:
                    pitch = r + ch.fifth
                else:
                    pitch = r + ctx.rng.choice([9, 10, 12, third])
                ctx.add(notes, beat, 0.95, pitch, ctx.vel(e, 0.9 if n_in_chord % 2 == 0 else 0.8))
            _pattern_events(ctx, b0, [(i, 1.0) for i in range(4)], fn)

        elif style == "funk_16":
            hits = ctx.pick("funk-bass", FUNK_BASS, s)
            if e < 0.6:
                hits = [h for h in hits if h[0] == 0 or h[3] >= 0.85]

            def make(step, iv, d, acc):
                def fn(beat, dur, tc, sec, idx):
                    r = root_of(tc.chord)
                    if iv == 10 and not (10 in tc.chord.intervals or tc.chord.is_minor):
                        pitch = r + 7
                    elif iv == 3 and not tc.chord.is_minor:
                        pitch = r + 4
                    else:
                        pitch = r + iv
                    ctx.add(notes, beat, min(d, dur), pitch, ctx.vel(e, acc))
                return fn
            for step, iv, d, acc in hits:
                _pattern_events(ctx, b0, [(step / 4.0, d)], make(step, iv, d, acc))

        else:  # blues_shuffle
            def fn(beat, dur, tc, sec, idx):
                ch = tc.chord
                r = root_of(ch)
                tier = "low" if e < 0.5 else "high"
                seq = ctx.pick(f"shuffle-bass-{tier}-{ch.is_minor}", SHUFFLE_BASS[ch.is_minor][tier], s)
                pos = int(round((beat - b0) * 2)) % 8
                iv = seq[pos]
                if iv < 0:
                    return
                n_hold = 1
                while pos + n_hold < 8 and seq[pos + n_hold] < 0:
                    n_hold += 1
                length = min(n_hold * 0.5, tc.start + tc.beats - beat)
                pitch = r + iv
                # Laatste achtste van het akkoord: soms een chromatische nadering naar het volgende
                if pos == 7 and tc.start + tc.beats <= b0 + ctx.bb + 1e-6 and ctx.rng.random() < 0.5:
                    nxt = ctx.next_chord(idx)
                    if nxt and nxt.root != ch.root:
                        pitch = approach(nxt, r)
                ctx.add(notes, beat, length * 0.9, pitch, ctx.vel(e, 0.95 if pos % 2 == 0 else 0.75))
            _pattern_events(ctx, b0, [(i * 0.5, 0.5) for i in range(8)], fn)

    prog = p.programs.get("bass", 33)
    return TrackData("bass", "Bass", 0, prog, 110, 64, 12, 0, notes)


# =========================================================================== #
# KEYS
# =========================================================================== #
BLUES_COMP = [
    ([(1.0, 0.4), (3.0, 0.4)], [(2.5, 0.3), (3.5, 0.3)]),
    ([(0.0, 0.35), (1.5, 0.4), (3.0, 0.35)], [(3.5, 0.3)]),
    ([(0.5, 0.3), (1.5, 0.3), (2.5, 0.3), (3.5, 0.3)], []),
    ([(0.0, 3.4)], [(3.5, 0.4)]),
]
COMP_OFFBEAT = {
    "high": [[(i * 0.5, 0.4) for i in range(8)], [(0.5, 0.4), (1.5, 0.4), (2.5, 0.4), (3.5, 0.4)],
             [(0.0, 0.9), (1.0, 0.4), (1.5, 0.9), (2.5, 0.4), (3.0, 0.9)], [(0.0, 1.4), (1.5, 1.0), (2.5, 1.4)]],
    "mid": [[(0.0, 0.9), (1.0, 0.9), (2.0, 0.9), (3.0, 0.9)], [(0.0, 1.4), (1.5, 1.0), (2.5, 1.4)],
            [(0.0, 1.9), (2.0, 0.9), (3.5, 0.4)]],
    "low": [[(0.0, 1.9), (2.0, 1.9)], [(0.0, 3.9)], [(0.0, 1.4), (1.5, 2.4)]],
}
ARP_ORDERS = [[0, 1, 2, 3, 2, 1, 2, 3], [0, 2, 1, 3, 2, 3, 1, 2], [0, 1, 2, 3, 4, 3, 2, 1], [0, 2, 3, 1, 2, 3, 4, 2]]
FUNK_STABS = {"high": [[2, 6, 7, 10, 14], [0, 3, 6, 10, 13], [2, 5, 10, 11, 14], [3, 6, 9, 12, 14]],
              "low": [[2, 10], [6, 14], [3, 10]]}


def gen_keys(ctx: Ctx) -> TrackData:
    arr, p = ctx.arr, ctx.profile
    style = p.keys_style
    notes: list[Note] = []
    prev: list[int] = []
    extra = 1 if style in ("rhodes_lofi", "jazz_comp") else 0

    def voicing(ch: Chord, low=55, high=79) -> list[int]:
        nonlocal prev
        c = ctx.colored(ch, extra)
        pcs = c.pcs()
        if style == "jazz_comp" and len(pcs) >= 4:
            pcs = [pc for pc in pcs if pc != c.root % 12] or pcs   # rootless voicing
        v = voice_lead(pcs, low, high, prev or None, center=(low + high) // 2)
        prev = v
        return v

    def play(beat, dur, chord, energy, factor=1.0, left_hand=True, swing=True):
        for n in voicing(chord):
            ctx.add(notes, beat, dur, n, ctx.vel(energy, factor * 0.85), swing=swing)
        if left_hand:
            r = 36 + ((chord.bass_pc - 36) % 12)
            ctx.add(notes, beat, dur, r + 12 if r < 41 else r, ctx.vel(energy, factor * 0.7), swing=swing)

    if ctx.meter.name != "4/4":
        return _gen_keys_meter(ctx, notes, voicing, play)
    for s, bar, b0, last in _bars(arr, ctx):
        e = s.energy_at(b0)
        if _is_final_bar(s, last):
            hit = ctx.chord_at(b0)
            if hit:
                for pos, d in ctx.final_hits():
                    play(b0 + pos, d, hit[0].chord, 0.85, 1.0, True, False)
            continue
        if _stop_bar(s, bar):
            hit = ctx.chord_at(b0)
            if hit:
                play(b0, 0.5, hit[0].chord, max(0.7, e), 0.95, True, False)
            continue

        if style == "pad_sustain" or (s.kind == "intro" and style not in ("ballad_arp",)) and e < 0.4:
            restrike = e >= 0.75
            pat = _held_pattern(ctx, b0)
            if restrike and len(pat) == 1:
                pat = ctx.pick("pad-restrike", [[(0.0, 2.0), (2.0, 2.0)], [(0.0, 1.5), (1.5, 2.5)],
                                                [(0.0, 3.5), (3.5, 0.5)]], s)

            def fn(beat, dur, tc, sec, idx):
                play(beat, dur * 0.98, tc.chord, e, 0.85)
            _pattern_events(ctx, b0, pat, fn)

        elif style == "ballad_arp":
            if e < 0.4:
                pat = _held_pattern(ctx, b0)

                def fn(beat, dur, tc, sec, idx):
                    play(beat, dur * 0.98, tc.chord, e, 0.8)
                _pattern_events(ctx, b0, pat, fn)
            else:
                step = 0.5
                order = ctx.pick("keys-arp", ARP_ORDERS, s)

                def fn(beat, dur, tc, sec, idx):
                    v = voicing(tc.chord, 57, 81)
                    i = int(round((beat - b0) / step)) % len(order)
                    if abs(beat - tc.start) < 1e-6 or abs(beat - b0) < 1e-6:
                        r = 36 + ((tc.chord.bass_pc - 36) % 12)
                        ctx.add(notes, beat, min(tc.start + tc.beats - beat, 4.0) * 0.98, r + 12 if r < 41 else r,
                                ctx.vel(e, 0.7))
                        if e >= 0.8:
                            for n in v:
                                ctx.add(notes, beat, 1.0, n, ctx.vel(e, 0.6))
                    pitch = v[order[i] % len(v)]
                    if order[i] >= len(v):
                        pitch += 12
                    ctx.add(notes, beat, 1.2, pitch, ctx.vel(e, 0.72 + (0.1 if i % 2 == 0 else 0)))
                _pattern_events(ctx, b0, [(i * step, step) for i in range(8)], fn)

        elif style == "comp_offbeat":
            tier = "high" if e >= 0.75 else "mid" if e >= 0.45 else "low"
            pat = ctx.pick(f"comp-{tier}", COMP_OFFBEAT[tier], s)

            def fn(beat, dur, tc, sec, idx):
                on = (beat - b0) % 1 == 0
                play(beat, dur, tc.chord, e, 0.95 if on else 0.75, left_hand=on and (beat - b0) % 2 == 0)
            _pattern_events(ctx, b0, pat, fn)

        elif style == "jazz_comp":
            options = [[(0.0, 0.7), (1.5, 0.45)], [(0.5, 0.4), (2.0, 0.8)], [(1.0, 0.45), (2.5, 0.8)],
                       [(0.0, 1.2), (3.5, 0.4)], [(1.5, 0.45), (3.0, 0.6)]]
            pat = ctx.rng.choice(options)

            def fn(beat, dur, tc, sec, idx):
                play(beat, dur, tc.chord, e, 0.8, left_hand=False)
            _pattern_events(ctx, b0, pat, fn)

        elif style == "rhodes_lofi":
            def fn(beat, dur, tc, sec, idx):
                ant = 0.25 if beat > 0.5 and abs(beat - tc.start) < 1e-6 and ctx.rng.random() < 0.5 else 0.0
                play(beat - ant, dur * 0.95 + ant, tc.chord, e, 0.75, swing=False)
            _pattern_events(ctx, b0, _held_pattern(ctx, b0), fn)
            if e >= 0.6 and ctx.rng.random() < 0.4:
                hit = ctx.chord_at(b0 + 2.5)
                if hit:
                    play(b0 + 2.5, 0.4, hit[0].chord, e, 0.55, left_hand=False)

        elif style == "funk_stabs":
            steps = ctx.pick(f"stabs-{e >= 0.6}", FUNK_STABS["high" if e >= 0.6 else "low"], s)

            def fn(beat, dur, tc, sec, idx):
                play(beat, 0.18, tc.chord, e, 0.85, left_hand=False)
            _pattern_events(ctx, b0, [(st / 4.0, 0.25) for st in steps], fn)

        elif style == "triplet_comp":
            if e < 0.45:
                pat = _held_pattern(ctx, b0)
            else:
                pat = ctx.pick("trip-comp", [[(i / 3, 0.3) for i in range(12)],
                                             [(i / 3, 0.3) for i in range(12) if i % 3 != 0],
                                             [(0.0, 0.9), (4 / 3, 0.3), (5 / 3, 0.3), (2.0, 0.9), (10 / 3, 0.3), (11 / 3, 0.3)]], s)

            def fn(beat, dur, tc, sec, idx):
                on = abs((beat - b0) - round(beat - b0)) < 1e-6
                play(beat, dur, tc.chord, e, 0.8 if on else 0.6, left_hand=on and dur > 0.5, swing=False)
            _pattern_events(ctx, b0, pat, fn)

        else:  # blues_comp
            base, extra_hits = ctx.pick("blues-comp", BLUES_COMP, s)
            pat = base + (extra_hits if e >= 0.7 else [])

            def fn(beat, dur, tc, sec, idx):
                play(beat, dur, tc.chord, e, 0.8, left_hand=False)
            _pattern_events(ctx, b0, pat, fn)

    prog = p.programs.get("keys", 4)
    return TrackData("keys", "Keys", 1, prog, 92, 48, 45, 15, notes)


# =========================================================================== #
# GITAAR
# =========================================================================== #
class _Grips:
    """Echte gitaargrepen (uit guitar.py) met zo min mogelijk verschuiven over de hals, zoals een gitarist doet."""

    def __init__(self, home: int = 2, max_pos: int = 10):
        self.prev: Optional[int] = None
        self.home = home
        self.max_pos = max_pos
        self.cache: dict[str, list] = {}

    def get(self, ch: Chord) -> list[int]:
        key = ch.symbol
        if key not in self.cache:
            cands = []
            if ch.bass is None:
                try:
                    for rank, v in enumerate(grip_voicings(ch, 6)):
                        fr = v["frets"]
                        pitches = sorted(TUNING[i] + f for i, f in enumerate(fr) if f >= 0)
                        pos = min([f for f in fr if f > 0], default=0)
                        if len(pitches) >= 4 and pos <= self.max_pos:
                            cands.append((rank, pos, pitches))
                except (ValueError, KeyError, IndexError):
                    cands = []
            if not cands:
                cands = [(0, 0, guitar_voicing(ch))]
            self.cache[key] = cands
        ref = self.prev if self.prev is not None else self.home
        best = min(self.cache[key], key=lambda c: c[0] * 1.2 + abs(c[1] - ref) * 0.7)
        self.prev = best[1]
        return best[2]


STRUMS = {   # (positie, duur, neerslag?)
    "high": [[(0.0, 1.0, True), (1.0, 0.5, True), (1.5, 1.0, False), (2.5, 0.5, False), (3.0, 0.5, True), (3.5, 0.5, False)],
             [(0.0, 1.0, True), (1.0, 0.5, True), (1.5, 0.5, False), (2.5, 0.5, False), (3.0, 0.5, True), (3.5, 0.5, False)],
             [(i * 0.5, 0.5, i % 2 == 0) for i in range(8)],
             [(0.0, 0.75, True), (0.75, 0.75, False), (1.5, 1.0, True), (2.5, 0.5, False), (3.0, 1.0, True)],
             [(0.0, 1.0, True), (1.0, 1.0, True), (2.0, 1.0, True), (3.0, 0.5, True), (3.5, 0.5, False)]],
    "low": [[(0.0, 2.0, True), (2.0, 2.0, True)], [(0.0, 4.0, True)], [(0.0, 1.5, True), (1.5, 2.5, True)],
            [(0.0, 2.0, True), (2.0, 1.5, True), (3.5, 0.5, False)]],
}
ARP_GTR = {1 / 3: [[0, 3, 4, 5, 4, 3], [0, 2, 3, 4, 3, 2], [0, 4, 5, 3, 4, 5], [0, 3, 5, 4, 3, 5]],
           0.5: [[0, 2, 3, 4, 5, 4, 3, 2], [0, 2, 4, 3, 5, 3, 4, 2], [0, 3, 4, 5, 4, 3, 2, 3],
                 [0, 1, 2, 3, 4, 5, 4, 3], [0, 3, 1, 4, 0, 3, 1, 5]],
           1.0: [[0, 3, 4, 5], [0, 4, 5, 3], [0, 2, 4, 5], [0, 3, 5, 4]]}
POWER = ["eighths", "gallop", "push", "sustain"]
BLUES_GTR = ["boogie56", "boogie567", "riff", "ninths", "stabs"]
FUNK_ACCENTS = {"high": [{2, 6, 10, 13, 14}, {0, 3, 6, 10, 14}, {2, 5, 8, 11, 14}, {1, 4, 6, 9, 12, 14}],
                "low": [{2, 6, 10, 13}, {3, 6, 10}, {2, 10, 14}]}
JAZZ_GTR = [[(float(i), 0.55) for i in range(4)], [(0.0, 0.9), (1.5, 0.45)], [(1.0, 0.5), (2.5, 1.2)],
            [(0.0, 0.5), (1.0, 0.5), (2.5, 1.2)]]


def gen_guitar(ctx: Ctx) -> TrackData:
    arr, p = ctx.arr, ctx.profile
    style = p.guitar_style
    prog = p.programs.get("guitar", 27)
    amp = guitar_fx.amp_for(style, prog)
    notes: list[Note] = []
    grips = _Grips(home=6 if style == "funk_chops" else 2)

    def strum(beat, dur, pitches, energy, factor, down=True, ms=None, swing=True):
        """Aanslag zoals met een plectrum: de snaren klinken kort na elkaar (in milliseconden, dus bij elk
        tempo even snel). Opslagen raken vooral de hoge snaren."""
        b = ctx.swung(beat) if swing else beat
        if ctx.humanize:
            b += ctx.rng.gauss(0, 0.005) / ctx.spb
        per_ms = (ms if ms is not None else 13.0 - 5.0 * energy) * ctx.rng.uniform(0.8, 1.25)
        sp = per_ms / 1000.0 / ctx.spb
        order = list(pitches) if down else list(reversed(pitches))[: ctx.rng.choice((3, 4))]
        for i, n in enumerate(order):
            acc = (1 - 0.03 * i) if down else 0.8 * (1 - 0.04 * i)
            ctx.add(notes, b + i * sp, max(0.08, dur - i * sp), n, ctx.vel(energy, factor * acc),
                    swing=False, jitter=0.25)

    def power_chord(ch: Chord, energy: float) -> list[int]:
        r = 40 + ((ch.bass_pc - 40) % 12)
        if r > 47:
            r -= 12
        return [r, r + 7, r + 12] + ([r + 19] if energy >= 0.9 else [])

    if ctx.meter.name != "4/4":
        _gen_guitar_meter(ctx, notes, strum, grips, power_chord, amp)
    for s, bar, b0, last in (_bars(arr, ctx) if ctx.meter.name == "4/4" else []):
        e = s.energy_at(b0)
        if s.kind == "breakdown":
            continue                                   # gitaar zwijgt in de breakdown
        if _is_final_bar(s, last):
            hit = ctx.chord_at(b0)
            if hit:
                for pos, d in ctx.final_hits():
                    strum(b0 + pos, d, grips.get(hit[0].chord), 0.85, 0.95, ms=28 if d > 1 else 10, swing=False)
            continue
        if _stop_bar(s, bar):
            hit = ctx.chord_at(b0)
            if hit:
                strum(b0, 0.45, grips.get(hit[0].chord), max(0.7, e), 0.95, ms=10, swing=False)
            continue

        if style in ("arpeggio", "clean_arp_delay", "triplet_arp"):
            step = (1 / 3 if style == "triplet_arp" else 0.5) if e >= 0.4 else 1.0
            order = ctx.pick(f"arp-{step}", ARP_GTR[step], s)
            delay = style == "clean_arp_delay"
            midi_echo = delay and not amp      # zonder versterkersimulatie: delay als echo-noten in de MIDI

            def fn(beat, dur, tc, sec, idx):
                v = grips.get(tc.chord)
                i = int(round((beat - b0) / step)) % len(order)
                pitch = v[order[i] % len(v)]
                vel = ctx.vel(e, (0.78 if i % 2 == 0 else 0.66) * (0.9 if delay else 1.0))
                ring = min(tc.start + tc.beats - beat + 0.1, 3.0)        # snaren laten doorklinken
                ctx.add(notes, beat, max(ring, step), pitch, vel)
                if midi_echo:
                    echo_beat = beat + 0.75
                    if echo_beat < arr.total_beats:
                        ctx.add(notes, echo_beat, 0.9, pitch, vel * 0.42, swing=False)
            _pattern_events(ctx, b0, [(i * step, step) for i in range(int(round(4 / step)))], fn)

        elif style == "strum_8":
            pat = ctx.pick("strum-" + ("low" if e < 0.45 else "high"), STRUMS["low" if e < 0.45 else "high"], s)
            for pos, d, down in pat:
                def fn(beat, dur, tc, sec, idx, down=down):
                    strum(beat, dur * 0.95, grips.get(tc.chord), e, 0.85 if down else 0.65, down)
                _pattern_events(ctx, b0, [(pos, d)], fn)

        elif style == "power_8":
            kind = ctx.pick("power", POWER, s)
            if kind == "sustain" and e >= 0.8:
                kind = "push"
            if kind == "eighths":
                hits = [(i * 0.5, 0.5, e >= 0.7) for i in range(8)]
            elif kind == "gallop":
                hits = [(b + o, d, o == 0 and e >= 0.7) for b in range(4) for o, d in ((0, 0.5), (0.5, 0.25), (0.75, 0.25))]
            elif kind == "push":
                hits = [(i * 0.5, 0.5, i in (0, 3, 6)) for i in range(8)]
            else:
                hits = [(0.0, 2.0, True), (2.0, 2.0, True)]
            for pos, d, open_ in hits:
                def fn(beat, dur, tc, sec, idx, open_=open_, d=d):
                    length = (min(d * 2.2, dur) if open_ else 0.18) if d < 2 else dur * 0.97
                    on = (beat - b0) % 1 == 0
                    strum(beat, length, power_chord(tc.chord, e), e, (0.85 if on else 0.72) * (1.0 if open_ else 0.82),
                          ms=4)
                _pattern_events(ctx, b0, [(pos, d)], fn)

        elif style == "funk_chops":
            accents = ctx.pick("funk-acc-" + ("high" if e >= 0.6 else "low"),
                               FUNK_ACCENTS["high" if e >= 0.6 else "low"], s)

            def fn(beat, dur, tc, sec, idx):
                st = int(round((beat - b0) * 4))
                c = ctx.colored(tc.chord, 1)
                v = voice_lead(c.pcs()[:4], 60, 79, None, center=69)[-3:]
                if st in accents:
                    strum(beat, 0.12, v, e, 0.85, down=st % 2 == 0, ms=3)
                elif st % 2 == 1 and e >= 0.6:
                    ctx.add(notes, beat, 0.05, v[-1], ctx.vel(e, 0.28))
            _pattern_events(ctx, b0, [(i / 4.0, 0.25) for i in range(16)], fn)

        elif style == "blues_shuffle":
            kind = ctx.pick("blues-gtr", BLUES_GTR, s)
            if kind == "ninths" and e < 0.5:
                kind = "boogie56"

            def fn(beat, dur, tc, sec, idx, kind=kind):
                ch = tc.chord
                r = 40 + ((ch.root - 40) % 12)
                if r > 47:
                    r -= 12
                pos8 = int(round((beat - b0) * 2)) % 8
                strong = pos8 % 2 == 0
                if kind in ("boogie56", "boogie567"):
                    tops = [7, 7, 9, 9, 7, 7, 9, 9] if kind == "boogie56" else [7, 7, 9, 9, 10, 10, 9, 9]
                    top = r + tops[pos8]
                    if kind == "boogie56" and e >= 0.8 and pos8 >= 4 and bar % 2 == 1:
                        top = r + 10
                    strum(beat, 0.42, [r, top], e, 0.8 if strong else 0.62, ms=5)
                elif kind == "riff":
                    line = [0, 4, 7, 9, 10, 9, 7, 4] if not ch.is_minor else [0, 3, 5, 7, 10, 7, 5, 3]
                    ctx.add(notes, beat, 0.42, r + 12 + line[pos8] - (12 if r + 12 + line[pos8] > 64 else 0),
                            ctx.vel(e, 0.82 if strong else 0.66))
                elif kind == "ninths":
                    if pos8 in (2, 6) or (pos8 == 7 and e >= 0.8):
                        rr = 45 + ((ch.root - 45) % 12)
                        third = 3 if ch.is_minor else 4
                        strum(beat, 0.3 if pos8 != 7 else 0.2, [rr, rr + third, rr + 10, rr + 14], e,
                              0.82 if pos8 != 7 else 0.6, ms=6)
                else:  # stabs: korte akkoorden op de 'en'-tellen
                    if pos8 % 2 == 1:
                        v = grips.get(ch)[-4:]
                        strum(beat, 0.2, v, e, 0.7, down=pos8 in (3, 7), ms=5)
            _pattern_events(ctx, b0, [(i * 0.5, 0.5) for i in range(8)], fn)

        elif style == "jazz_quarters":
            pat = ctx.pick("jazz-gtr", JAZZ_GTR, s)

            def fn(beat, dur, tc, sec, idx):
                c = ctx.colored(tc.chord, 1)
                r = 40 + ((c.bass_pc - 40) % 12)
                third = c.third if c.third is not None else 5
                sev = 11 if 11 in c.intervals else 10 if 10 in c.intervals else 9
                shell = [r, r + sev, r + 12 + third]
                on2_4 = int(round(beat - b0)) % 2 == 1
                strum(beat, dur, shell, e, 0.7 if on2_4 else 0.62, ms=6)
            _pattern_events(ctx, b0, pat, fn)

        else:  # lofi_pluck
            n_hits = 2 if e < 0.6 else 3
            positions = sorted(ctx.rng.sample([0.0, 0.5, 1.5, 2.0, 2.5, 3.0, 3.5], n_hits))

            def fn(beat, dur, tc, sec, idx):
                v = grips.get(ctx.colored(tc.chord, 1))
                pitch = ctx.rng.choice(v[-3:])
                ctx.add(notes, beat, 1.2, pitch, ctx.vel(e, 0.6))
            _pattern_events(ctx, b0, [(pos, 1.0) for pos in positions], fn)

    track = TrackData("guitar", "Guitar", 2, prog, 88, 84, 55, 25, notes)
    track.amp = amp
    track.double = bool(amp) and style in ("power_8", "strum_8")
    if amp and style == "clean_arp_delay":
        track.delay_beats = 0.75          # gepunte achtste, zoals de klassieke ballad-delay
    return track


# =========================================================================== #
# PAD
# =========================================================================== #
def gen_pad(ctx: Ctx) -> TrackData:
    arr, p = ctx.arr, ctx.profile
    style = p.pad_style
    notes: list[Note] = []
    expression: list[tuple[float, int]] = [(0.0, 100)]
    prev: Optional[list[int]] = None
    held: dict[int, list] = {}   # pitch -> [start_beat, end_beat, vel]

    factor = {"wide": 0.78, "swell": 0.8, "soft": 0.6}.get(style, 0.75)

    def flush(pitch):
        st, en, v = held.pop(pitch)
        ctx.add(notes, st, en - st, pitch, v, swing=False, jitter=0.3)

    for tc, s in ctx.timeline:
        bar_of = s.start_bar + int((tc.start - s.start_beat) // s.bb)
        if _stop_bar(s, bar_of) or ctx.muted(s, bar_of):
            continue
        e = s.energy_at(tc.start)
        if s.kind == "intro":
            e = max(e, 0.55)   # pad draagt het intro
        v = pad_voicing(tc.chord, prev)
        prev = v
        vel = ctx.vel(e, factor)
        end = tc.start + tc.beats + (2.0 if s.final_hit and tc is s.chords[-1] else 0.02)
        # Gelijke noten doorhouden (legato), andere afsluiten
        for pitch in list(held.keys()):
            if pitch not in v:
                flush(pitch)
        for pitch in v:
            if pitch in held and abs(held[pitch][1] - tc.start) < 0.05:
                held[pitch][1] = end
            else:
                if pitch in held:
                    flush(pitch)
                held[pitch] = [tc.start, end, vel]
        if style == "swell" and tc.beats >= 2:
            expression.append((tc.start, 55))
            expression.append((tc.start + tc.beats * 0.6, 112))
    for pitch in list(held.keys()):
        flush(pitch)

    # Swell aan het begin van elke sectie (ook voor 'wide')
    if style == "wide":
        for s in arr.sections:
            if s.kind in ("chorus", "bridge", "outro"):
                expression.append((s.start_beat, 85))
                expression.append((s.start_beat + ctx.bb, 115))
            else:
                expression.append((s.start_beat, 100))
    expression.sort()
    prog = p.programs.get("pad", 89)
    return TrackData("pad", "Pad", 3, prog, 82, 64, 85, 50, notes, expression)


# =========================================================================== #
# HAMMOND-ORGEL
# =========================================================================== #
_BACKBEATS = {"4/4": [1.0, 3.0], "3/4": [1.0, 2.0], "6/8": [1.5], "5/4": [1.0, 3.0, 4.0]}
ORGAN_HOLD_PUSH = {   # akkoord aanhouden, opnieuw aanslaan op de 'duw'-plekken
    "4/4": [[(0.0, 1.4), (1.5, 1.0), (2.5, 1.4)], [(0.0, 2.4), (2.5, 1.4)], [(0.0, 1.9), (2.0, 1.4), (3.5, 0.4)],
            [(0.0, 3.4), (3.5, 0.4)]],
    "3/4": [[(0.0, 1.9), (2.0, 0.9)], [(0.0, 1.4), (1.5, 1.4)]],
    "6/8": [[(0.0, 1.4), (1.5, 1.4)], [(0.0, 2.4), (2.5, 0.4)]],
    "5/4": [[(0.0, 2.9), (3.0, 1.9)], [(0.0, 1.4), (1.5, 1.4), (3.0, 1.9)]],
}
ORGAN_SHUFFLE = [   # 4/4 met triolen
    [(0.0, 0.9), (1.0, 0.55), (2.0, 0.9), (3.0, 0.55)],                       # pompende kwarten
    [(0.0, 1.9), (8 / 3, 0.3), (3.0, 0.9)],
    [(1.0, 0.3), (5 / 3, 0.3), (3.0, 0.3), (11 / 3, 0.3)],                    # shuffle-tegenslagen
    [(0.0, 2.6), (8 / 3, 0.3), (3.0, 0.3), (11 / 3, 0.3)],
]


# Gebaren van de organist per frase: Leslie-schakelaar (rel. tel, snel?) + volumepedaal (rel. positie 0..1, delta CC11).
# 'P' = fractie van de frase; negatieve getallen = aantal tellen vóór het eind.
_ORGAN_GESTURES = {
    # rustig koraal: langzame rotor, pedaal ademt een beetje mee
    "calm":     {"leslie": [(0.0, False)], "dyn": [(0.0, -10), (0.5, -2), (1.0, -8)]},
    # de klassieker: pedaal dicht, langzaam opzwellen en op de top de Leslie op snel
    "swell_up": {"leslie": [(0.0, False), (-1.25, True)], "dyn": [(0.0, -38), (0.8, 6), (1.0, 12)]},
    # vroeg omzetten en de hele frase laten 'opwinden'
    "wind_up":  {"leslie": [(0.0, False), (0.45, True)], "dyn": [(0.0, -24), (0.45, -6), (1.0, 10)]},
    # vol gas: snel draaien, pedaal open
    "drive":    {"leslie": [(0.0, True)], "dyn": [(0.0, 6), (0.6, 12), (1.0, 8)]},
    # na de top afremmen: het 'uitwaaieren' van de rotor terwijl het pedaal terugkomt
    "wash":     {"leslie": [(0.0, True), (0.3, False)], "dyn": [(0.0, 10), (0.3, 2), (1.0, -16)]},
    # rustig, en pas op de laatste tel de rotor aanzetten: de lift naar de volgende frase
    "lift":     {"leslie": [(0.0, False), (-0.75, True)], "dyn": [(0.0, -16), (0.7, -10), (1.0, 12)]},
    # snel, met halverwege even de rem erop en weer opjagen (organist speelt met de schakelaar)
    "flutter":  {"leslie": [(0.0, True), (0.45, False), (0.62, True)], "dyn": [(0.0, 8), (0.45, -4), (1.0, 12)]},
}
_GESTURE_WEIGHTS = {
    "slow":        {"calm": 5, "swell_up": 3, "wash": 2, "lift": 1, "wind_up": 1},
    "chorus":      {"calm": 5, "swell_up": 3, "wash": 2, "lift": 1, "wind_up": 1},
    "switch_soft": {"calm": 3, "swell_up": 4, "wash": 3, "lift": 2, "wind_up": 2, "drive": 1},
    "switch":      {"calm": 2, "swell_up": 4, "wash": 3, "lift": 2, "wind_up": 2, "drive": 3, "flutter": 1},
    "fast":        {"calm": 1, "swell_up": 2, "wash": 2, "lift": 1, "wind_up": 1, "drive": 5, "flutter": 2},
    "fast_live":   {"calm": 1, "swell_up": 2, "wash": 2, "lift": 1, "wind_up": 2, "drive": 5, "flutter": 3},
}


def _organ_performance(ctx: Ctx, mode: str):
    """Het spel van de organist: per frase (meestal 4 maten) een gebaar met volumepedaal én Leslie-schakelaar,
    afhankelijk van de energie van de muziek. Geeft (Leslie-schema, pedaal-delta's) in tellen."""
    arr = ctx.arr
    rng = random.Random(f"{ctx.seed}-organist")
    weights = _GESTURE_WEIGHTS.get(mode, _GESTURE_WEIGHTS["switch"])
    leslie: list[tuple[float, bool]] = []
    dyn: list[tuple[float, float]] = []
    phrases: list[tuple[float, float, str, Section]] = []
    secs = arr.sections
    prev_g = ""
    is_fast = False
    for si, s in enumerate(secs):
        bb = s.bb
        n = s.bars
        size = 4 if n % 4 == 0 or n > 6 else (n if n <= 6 else 2)
        if n >= 8 and rng.random() < 0.25:
            size = 2                                       # af en toe korte, onrustige frases
        starts = list(range(0, n, size))
        for pi, k in enumerate(starts):
            L = min(size, n - k)
            p0 = (s.start_bar + k) * bb
            P = L * bb
            e = s.energy_at(p0)
            last_song = si == len(secs) - 1 and pi == len(starts) - 1
            next_loud = (pi == len(starts) - 1 and si + 1 < len(secs)
                         and secs[si + 1].energy_start >= s.energy_end + 0.1)
            w = dict(weights)
            if e < 0.4 or s.kind == "breakdown":
                w = {g: v * (2.0 if g in ("calm", "swell_up") else 0.25) for g, v in w.items()}
            elif e >= 0.75:
                w = {g: v * (0.35 if g == "calm" else 1.8 if g in ("drive", "flutter", "wind_up") else 1.0)
                     for g, v in w.items()}
            if next_loud:                                  # aanloop naar een luider deel: opzwellen/opjagen
                w = {g: v * (3.0 if g in ("swell_up", "lift", "wind_up") else 0.4) for g, v in w.items()}
            if prev_g in ("drive", "flutter", "swell_up", "wind_up", "lift"):
                w["wash"] = w.get("wash", 1) * 1.6         # na een top volgt vaak het afremmen
            else:
                w["wash"] = w.get("wash", 1) * 0.3
            if prev_g:
                w[prev_g] = w.get(prev_g, 1) * 0.6         # niet steeds hetzelfde trucje
            if last_song:
                g = "wash" if prev_g in ("drive", "flutter", "wind_up", "swell_up") or rng.random() < 0.5 else "swell_up"
            else:
                names = list(w)
                g = rng.choices(names, [w[x] for x in names])[0]
            prev_g = g
            phrases.append((p0, P, g, s))
            ges = _ORGAN_GESTURES[g]
            events = []
            for pos, f in ges["leslie"]:
                rel = P + pos * 1.0 if pos < 0 else pos * P
                if f and pos > 0:
                    rel -= 0.25                            # een organist schakelt net vóór de tel
                rel += rng.uniform(-0.1, 0.1) if pos != 0 else 0.0
                events.append([max(0.0, min(P - 0.1, rel)), f])
            if events and is_fast and not events[0][1] and P > bb:
                # de rotor was net op snel gezet: de volgende 1 (of 2) maten draait hij door en dán gaat de rem erop
                stop = bb * (2 if P >= 4 * bb and rng.random() < 0.35 else 1) + rng.choice([0.0, 0.0, bb / 2])
                events[0][0] = min(P - 0.5, stop)
                if len(events) > 1 and events[1][0] <= events[0][0]:
                    events = [events[0]]
            for rel, f in events:
                leslie.append((p0 + rel, f))
            if events:
                is_fast = events[-1][1]
            for pos, d in ges["dyn"]:
                rel = pos * P
                if pos == 0.0:
                    rel = min(0.4, P * 0.1)                # vloeiend aansluiten op de vorige frase
                elif pos == 1.0:
                    rel = P - 0.05
                dyn.append((p0 + rel, d + rng.uniform(-3, 3)))
    sched: list[tuple[float, bool]] = []
    for beat, f in sorted(leslie):
        if not sched or sched[-1][1] != f:
            sched.append((beat, f))
    return (sched or [(0.0, False)]), sorted(dyn), phrases


def gen_organ(ctx: Ctx) -> TrackData:
    arr = ctx.arr
    key = (arr.plan.sounds or {}).get("organ") or "swell"
    snd = ORGAN_SOUNDS[key]
    play = snd["play"]
    m = ctx.meter.name
    bb = ctx.bb
    compound = ctx.meter.compound
    four = m == "4/4"
    notes: list[Note] = []
    expression: list[tuple[float, int]] = []
    prev: list[int] = []
    fat = play == "rock"
    ultra = key == "ultra"

    def voicing(ch: Chord) -> list[int]:
        nonlocal prev
        if fat:   # rockorgel: grondtoon, kwint, octaaf + terts erboven – vet en open
            r = 48 + ((ch.root - 48) % 12)
            third = ch.third if ch.third is not None else 5
            v = [r, r + 7, r + 12, r + 12 + third, r + 19]
            if ultra:
                v = v + [r + 24]          # de 16'-laag (octaaf lager) komt uit een extra bron in de toonketen
            prev = v
            return v
        low, high = {"comp_jazz": (53, 74), "stabs": (60, 81), "gospel": (58, 82)}.get(play, (55, 79))
        c = ctx.colored(ch, 1 if play in ("comp_jazz", "swell_long", "pad") else 0)
        pcs = c.pcs()
        if play == "comp_jazz" and len(pcs) >= 4:
            pcs = [pc for pc in pcs if pc != c.root % 12] or pcs
        v = voice_lead(pcs, low, high, prev or None, center=(low + high) // 2)
        prev = v
        return v

    def chord(beat, dur, ch, e, factor=1.0, swing=True):
        for n in voicing(ch):
            ctx.add(notes, beat, dur, n, ctx.vel(e, factor * 0.9), swing=swing and not compound, jitter=0.6)

    def grace(beat, dur, ch, e):
        """Gospelslide: het hele akkoord een halve toon eronder aangetikt en erin geschoven."""
        v = voicing(ch)
        for n in v:
            ctx.add(notes, beat - 1 / 12, 1 / 12, n - 1, ctx.vel(e, 0.7), swing=False, jitter=0.3)
            ctx.add(notes, beat, dur, n, ctx.vel(e, 0.95), swing=False, jitter=0.3)

    def smear(target_beat, ch, e):
        """Palm-glissando naar het eerste akkoord van een luid deel (Hammond-'smear')."""
        top = max(voicing(ch))
        k = arr.plan.key
        scale = {(k.root + i) % 12 for i in k.scale} | set(ch.pcs())
        run, p_ = [], top - 1
        while len(run) < 7 and p_ > top - 16:
            if p_ % 12 in scale:
                run.append(p_)
            p_ -= 1
        run.reverse()
        step = 0.5 / max(1, len(run))
        for i, n in enumerate(run):
            ctx.add(notes, target_beat - 0.5 + i * step, step * 1.3, n, ctx.vel(e, 0.55 + 0.05 * i), swing=False,
                    jitter=0.2)

    def swell_curve(start, dur, e, long_=False):
        lo = int(38 + 22 * e)
        hi = min(127, int(96 + 28 * e))
        rise = min(dur * 0.7, (3.0 if long_ else 1.5))
        expression.extend([(start, lo), (start + rise, hi), (start + max(rise, dur - 0.1), hi - 10)])

    sched, dyn, phrases = _organ_performance(ctx, snd["leslie"])

    smears = play in ("rock", "gospel", "shuffle") and ctx.pick("organ-smear", [True, True, False])
    for s, bar, b0, last in _bars(arr, ctx):
        e = s.energy_at(b0)
        first = bar == s.start_bar
        if _is_final_bar(s, last):
            hit = ctx.chord_at(b0)
            if hit:
                if smears:
                    smear(b0, hit[0].chord, 0.9)
                for pos, d in ctx.final_hits():
                    chord(b0 + pos, d + (1.5 if d > 1 else 0), hit[0].chord, 0.9, 1.0, swing=False)
                if play.startswith("swell"):
                    swell_curve(b0, bb, 0.9)
                else:
                    expression.append((b0, 120))
            continue
        if _stop_bar(s, bar):
            hit = ctx.chord_at(b0)
            if hit:
                chord(b0, 0.5 if play not in ("swell", "swell_long", "pad") else bb * 0.9, hit[0].chord, max(0.7, e),
                      swing=False)
            continue
        if first and smears and s.energy_start >= 0.7 and s.kind in ("chorus", "solo", "outro", "bridge"):
            hit = ctx.chord_at(b0)
            if hit:
                smear(b0, hit[0].chord, e)

        quiet = e < 0.4 or s.kind == "breakdown"
        if not play.startswith("swell"):
            expression.append((b0, int(min(127, 70 + 50 * e))))

        if play in ("pad", "swell", "swell_long") or (quiet and play != "comp_jazz"):
            pat = _held_pattern(ctx, b0)
            long_ = play == "swell_long"
            if long_ and (bar - s.start_bar) % 2 == 1 and len(pat) == 1:
                # lange swell over twee maten: de tweede maat loopt gewoon door
                hit = ctx.chord_at(b0)
                if hit and hit[0].start < b0 - 1e-6:
                    continue

            def fn(beat, dur, tc, sec, idx):
                d = dur
                if long_:
                    d = min(tc.start + tc.beats - beat, bb * 2)
                chord(beat, d * 0.99, tc.chord, e * (0.8 if quiet else 1.0), 0.85, swing=False)
                if play.startswith("swell"):
                    swell_curve(beat, d, e * (0.7 if quiet else 1.0), long_)
            _pattern_events(ctx, b0, pat, fn)
            if quiet and not play.startswith("swell"):
                expression.append((b0, int(55 + 30 * e)))
            continue

        if play == "hold":
            pat = ctx.pick("organ-push", ORGAN_HOLD_PUSH[m], s) if e >= 0.7 else _held_pattern(ctx, b0)
            _pattern_events(ctx, b0, pat, lambda beat, dur, tc, sec, idx: chord(beat, dur, tc.chord, e, 0.85))
        elif play == "comp_jazz":
            k = 2 if e < 0.7 else 3
            slots = [i * 0.5 for i in range(int(bb * 2))]
            pos = sorted(ctx.rng.sample(slots, min(k, len(slots))))
            _pattern_events(ctx, b0, [(x, ctx.rng.choice([0.35, 0.45, 0.9])) for x in pos],
                            lambda beat, dur, tc, sec, idx: chord(beat, dur, tc.chord, e, 0.8))
        elif play == "stabs":
            if four:
                steps = ctx.pick(f"organ-stabs-{e >= 0.7}", FUNK_STABS["high" if e >= 0.7 else "low"], s)
                pat = [(st / 4.0, 0.2) for st in steps]
            else:
                pat = [(x, 0.25) for x in _BACKBEATS[m]]
            _pattern_events(ctx, b0, pat, lambda beat, dur, tc, sec, idx: chord(beat, dur, tc.chord, e, 0.9))
        elif play == "shuffle":
            if four and not compound:
                pat = ctx.pick("organ-shuffle", ORGAN_SHUFFLE, s)
                _pattern_events(ctx, b0, pat, lambda beat, dur, tc, sec, idx: chord(beat, dur, tc.chord, e, 0.85,
                                                                                       swing=False))
            else:
                pat = [(0.0, 0.9)] + [(x, 0.45) for x in _BACKBEATS[m]]
                _pattern_events(ctx, b0, pat, lambda beat, dur, tc, sec, idx: chord(beat, dur, tc.chord, e, 0.85))
        elif play == "gospel":
            hit = ctx.chord_at(b0)
            pat = [(0.0, 0.9)]
            _pattern_events(ctx, b0, pat, lambda beat, dur, tc, sec, idx: chord(beat, dur, tc.chord, e, 0.85,
                                                                                   swing=False))
            for x in _BACKBEATS[m]:
                _pattern_events(ctx, b0, [(x, 0.5)], lambda beat, dur, tc, sec, idx: grace(beat, dur, tc.chord, e))
            if e >= 0.8 and four:
                _pattern_events(ctx, b0, [(3.5, 0.4)], lambda beat, dur, tc, sec, idx: chord(beat, dur, tc.chord, e, 0.7))
        else:  # rock
            if e >= 0.75:
                # pompende achtsten met accenten op de maatgroepen, linkerhand houdt de grondtoon vast
                for i in range(int(bb * 2)):
                    pos = i * 0.5
                    acc = any(abs(pos - g) < 1e-6 for g in ctx.meter.groups)
                    _pattern_events(ctx, b0, [(pos, 0.45)],
                                    lambda beat, dur, tc, sec, idx, acc=acc: chord(beat, dur * 0.92, tc.chord, e,
                                                                                    0.95 if acc else 0.75))
            else:
                pat = ctx.pick("organ-push", ORGAN_HOLD_PUSH[m], s)
                _pattern_events(ctx, b0, pat, lambda beat, dur, tc, sec, idx: chord(beat, dur, tc.chord, e, 0.85))

    sched, full = _organ_vocabulary(ctx, notes, phrases, sched, snd, play)
    if not expression:
        expression = [(0.0, 100)]
    expression = _apply_organ_dynamics(expression, dyn, play.startswith("swell") or play == "pad",
                                       arr.sections[-1].end_beat)
    fx = None
    if tone_fx.ENABLED:
        fx = {"kind": "organ", "drive": snd["drive"], "leslie": snd["leslie"], "room": snd["room"],
              "level": snd["level"], "drawbars": snd["drawbars"], "perc": snd["perc"],
              "perc_fast": snd.get("perc_fast", True), "schedule_beats": sched,
              "full": snd.get("full", ""), "full_beats": full}
    track = TrackData("organ", "Organ", 4, snd["program"], 74, 76, 35, 0, notes, expression,
                      bank=snd["bank"], fx=fx)
    return track


# --------------------------------------------------------------------------- #
# Hammond-idioom: wat een echte organist erbij doet (soul-jazz, blues, gospel)
# --------------------------------------------------------------------------- #
_IDIOM = {   # kansen: fill aan het eind van een frase, shake op een aangehouden akkoord, aanloopakkoord, 'scream'
    "blues":  {"fill": 0.55, "shake": 0.45, "approach": 0.2, "scream": 0.6,
               "licks": {"run_down": 3, "crush": 4, "riff": 3, "run_up": 2}},
    "soul":   {"fill": 0.45, "shake": 0.3, "approach": 0.3, "scream": 0.45,
               "licks": {"run_down": 3, "crush": 3, "riff": 2, "run_up": 2, "thirds": 2}},
    "gospel": {"fill": 0.55, "shake": 0.45, "approach": 0.45, "scream": 0.6,
               "licks": {"run_down": 2, "crush": 2, "run_up": 3, "thirds": 4, "riff": 1}},
    "jazz":   {"fill": 0.55, "shake": 0.2, "approach": 0.35, "scream": 0.3,
               "licks": {"run_down": 4, "run_up": 3, "riff": 2, "crush": 1}},
    "soft":   {"fill": 0.2, "shake": 0.08, "approach": 0.1, "scream": 0.0,
               "licks": {"run_down": 2, "run_up": 3, "thirds": 2}},
}


def _lick_scale(idiom: str, ch: Chord) -> tuple:
    minor = ch.is_minor
    dom = 10 in ch.intervals
    if idiom == "blues":
        return (0, 3, 5, 6, 7, 10)
    if idiom in ("soul", "gospel"):
        return (0, 2, 3, 5, 7, 10) if minor else (0, 2, 3, 4, 7, 9)
    if idiom == "jazz":
        return (0, 2, 3, 5, 7, 10) if minor else (0, 2, 4, 7, 9, 10) if dom else (0, 2, 4, 7, 9, 11)
    return (0, 3, 5, 7, 10) if minor else (0, 2, 4, 7, 9)


def _organ_vocabulary(ctx: Ctx, notes: list, phrases, sched, snd: dict, play: str):
    """Fills en licks tussen de frases (vraag-en-antwoord met de band), shakes (triller op de bovenste noot
    van een aangehouden akkoord), chromatische aanloopakkoorden, een gillende hoge noot met glissando op de top
    van het nummer, en drawbars uittrekken in de luide delen. Werkt op de al gegenereerde noten."""
    arr = ctx.arr
    idiom = snd.get("idiom", "soul")
    cfg = _IDIOM.get(idiom, _IDIOM["soul"])
    rng = random.Random(f"{ctx.seed}-hammond-idiom")
    compound = ctx.meter.compound
    bpm = arr.plan.bpm
    tb = float(T)
    end_song = arr.sections[-1].end_beat
    stop_starts = {s.start_beat for s in arr.sections if s.stop_bars}

    def chord_at(beat):
        hit = ctx.chord_at(beat)
        return hit[0].chord if hit else None

    def pool(beat, lo=63, hi=88):
        ch = chord_at(beat)
        if ch is None:
            return [], set(), None
        sc = _lick_scale(idiom, ch)
        ps = [p for p in range(lo, hi + 1) if (p - ch.root) % 12 in sc]
        return ps, set(ch.pcs()), ch

    def clear(ws, we, keep_below=60):
        """Rechterhand vrijmaken: hoge noten in het venster weg, doorklinkende hoge noten afkappen."""
        a, b = int(ws * tb), int(we * tb)
        out = []
        for nt in notes:
            if a <= nt.tick < b and nt.pitch >= keep_below:
                continue
            if nt.tick < a < nt.tick + nt.dur and nt.pitch >= keep_below + 2:
                nt.dur = max(20, a - nt.tick)
            out.append(nt)
        notes[:] = out

    def put(beat, dur, pitch, e, f=1.0, swing=True):
        ctx.add(notes, beat, dur, pitch, ctx.vel(e, f), swing=swing and not compound, jitter=0.5)

    def nearest(ps, target):
        return min(ps, key=lambda p: abs(p - target)) if ps else target

    # ---- fills aan het eind van een frase ------------------------------- #
    def lick(ws, W, e):
        step = (1 / 3 if (play == "shuffle" or (not compound and rng.random() < 0.3 and bpm < 120)) else 0.5)
        if bpm >= 150:
            step = max(step, 0.5)
        n = max(2, int(round(W / step)))
        kinds = cfg["licks"]
        kind = rng.choices(list(kinds), list(kinds.values()))[0]
        ps, ct, ch = pool(ws)
        if not ps:
            return
        swing = step == 0.5
        if kind == "run_down":
            i = ps.index(nearest(ps, rng.choice([79, 81, 84])))
            for j in range(n):
                b = ws + j * step
                ps_b, ct_b, _ = pool(b)
                p = ps[max(0, i - j)]
                if j == n - 1:
                    p = nearest([q for q in ps_b if q % 12 in ct_b] or ps_b, p)
                put(b, step * (1.6 if j == n - 1 else 0.9), p, e, 0.95 if j % 2 == 0 else 0.8, swing)
        elif kind == "run_up":
            i = ps.index(nearest(ps, rng.choice([67, 70, 72])))
            for j in range(n):
                b = ws + j * step
                p = ps[min(len(ps) - 1, i + j)]
                last = j == n - 1
                if last:
                    nb = ws + W
                    ps_n, ct_n, _ = pool(nb)
                    p = nearest([q for q in ps_n if q % 12 in ct_n] or ps_n, p + 1)
                    put(nb, 0.9, p, e, 1.0, False)        # landt op de 1 van de nieuwe frase
                else:
                    put(b, step * 0.9, p, e, 0.85, swing)
        elif kind == "crush":
            # 'crushed' kleine terts naar grote terts (het blues-gebaar van elke Hammond-speler), dan kwint en grondtoon
            third = ch.root + (4 if not ch.is_minor else 3)
            base = 72 + ((third - 72) % 12)
            if base > 82:
                base -= 12
            seq = [base, base + (3 if not ch.is_minor else 4), base + (8 if not ch.is_minor else 9)]
            b = ws
            for j, p in enumerate(seq * 2):
                if b >= ws + W - 1e-6:
                    break
                if j % 3 == 0 and not ch.is_minor:
                    put(b - 0.06, 0.08, p - 1, e, 0.8, False)   # het 'gekraakte' noot ervoor
                put(b, step * (1.8 if j == 2 else 0.9), p, e, 1.0 if j % 3 == 0 else 0.85, swing)
                b += step * (2 if j == 2 else 1)
        elif kind == "riff":
            # herhaalde twee-nootsfiguur hoog op het klavier, steeds harder (spanning opbouwen)
            top = nearest([q for q in ps if q % 12 == ch.root % 12] or ps, 84)
            other = nearest([q for q in ps if q < top] or ps, top - 3)
            for j in range(n):
                put(ws + j * step, step * 0.8, top if j % 2 == 0 else other, e, 0.8 + 0.2 * j / n, swing)
        else:  # thirds: gospel-tertsen/sexten die parallel naar beneden lopen
            i = ps.index(nearest(ps, 84))
            for j in range(min(n, 4)):
                b = ws + j * step * 1.0
                hi_ = ps[max(2, i - j)]
                lo_ = ps[max(0, i - j - 2)]
                d = step * (2.2 if j == min(n, 4) - 1 else 0.9)
                put(b, d, hi_, e, 0.9, swing)
                put(b, d, lo_, e, 0.85, swing)

    for k, (p0, P, g, s) in enumerate(phrases):
        pe = p0 + P
        if pe >= end_song - 1e-6 or P < ctx.bb * 2 - 1e-6 or pe in stop_starts:
            continue
        if play in ("stabs",) and rng.random() < 0.5:
            continue
        e = s.energy_at(pe - 0.1)
        prob = min(0.8, cfg["fill"] * (0.6 + 0.6 * e))
        if s.kind == "breakdown" or rng.random() >= prob:
            continue
        W = {"4/4": rng.choice([2.0, 2.0, 1.5, 3.0]), "3/4": 1.5, "6/8": 1.5, "5/4": 2.0}.get(ctx.meter.name, 2.0)
        ws = pe - W
        clear(ws, pe)
        lick(ws, W, max(0.55, e))

    # ---- shakes op aangehouden akkoorden -------------------------------- #
    by_start: dict[int, list] = {}
    for nt in notes:
        by_start.setdefault(nt.tick // 40, []).append(nt)
    rate = 0.25 if bpm <= 110 else 1 / 3
    for p0, P, g, s in phrases:
        if g not in ("drive", "wind_up", "flutter", "swell_up") or s.energy_at(p0) < 0.55:
            continue
        if rng.random() >= cfg["shake"]:
            continue
        a, b = int(p0 * tb), int((p0 + P) * tb)
        cands = [grp for kk, grp in by_start.items() if a <= kk * 40 < b and len(grp) >= 3
                 and max(x.dur for x in grp) >= 1.5 * tb]
        if not cands:
            continue
        grp = cands[-1] if g in ("swell_up", "wind_up") else rng.choice(cands)
        top = max(grp, key=lambda x: x.pitch)
        if top not in notes:
            continue
        beat0 = top.tick / tb
        ps, _, _ = pool(beat0, 55, 96)
        up = [q for q in ps if 1 <= q - top.pitch <= 3] or [top.pitch + 2]
        alt = up[0]
        dur_b = top.dur / tb
        notes.remove(top)
        t = 0.0
        j = 0
        while t < dur_b - rate * 0.5:
            notes.append(Note(int(top.tick + t * tb), max(20, int(rate * 0.92 * tb)),
                              top.pitch if j % 2 == 0 else alt, top.vel))
            t += rate
            j += 1

    # ---- chromatische aanloopakkoorden ---------------------------------- #
    starts = sorted({tc.start for tc, _ in ctx.timeline if tc.start > 0})
    tick_index: dict[int, list] = {}
    for nt in notes:
        tick_index.setdefault(nt.tick, []).append(nt)
    for c in starts:
        if rng.random() >= cfg["approach"]:
            continue
        ct = int(c * tb)
        grp = [nt for nt in notes if abs(nt.tick - ct) <= 0.1 * tb]
        if len(grp) < 3:
            continue
        lead = 0.25 if bpm < 130 else 0.5
        a = int((c - lead) * tb)
        if any(a - 0.35 * tb <= nt.tick < ct - 0.08 * tb for nt in notes):
            continue
        d = rng.choice([1, 1, -1]) if idiom in ("gospel", "jazz") else rng.choice([-1, 1])
        for nt in notes:
            if nt.tick < a < nt.tick + nt.dur and nt.pitch >= 55:
                nt.dur = max(20, a - nt.tick)
        for nt in list(grp):
            notes.append(Note(a, int(lead * 0.9 * tb), nt.pitch + d, max(1, nt.vel - 6)))

    # ---- 'scream': hoge noot met glissando op de top van het nummer ------ #
    peak = [s for s in arr.sections if s.kind in ("chorus", "solo", "outro") and s.energy_start >= 0.75
            and not s.stop_bars]
    screams: list[float] = []
    if peak and rng.random() < cfg["scream"]:
        s = max(peak, key=lambda x: (x.energy_start, x.start_bar))
        b = s.start_beat
        ps, ct, ch = pool(b, 60, 96)
        if ps:
            top = nearest([q for q in ps if q % 12 in ct and q >= 84] or ps, 86)
            below = nearest([q for q in ps if q < top - 2] or ps, top - 4)
            run = [q for q in ps if top - 12 <= q < top][-5:]
            for j, q in enumerate(run):
                put(b - 0.5 + j * 0.5 / max(1, len(run)), 0.12, q, 0.9, 0.7 + 0.05 * j, False)
            hold = ctx.bb * (2 if rng.random() < 0.5 and s.bars >= 4 else 1) - 0.1
            for q in (top, below):
                put(b, hold, q, 0.95, 1.0, False)
            screams.append(b)

    # ---- Leslie op snel tijdens de scream ------------------------------- #
    def state(beat):
        st = False
        for bt, f in sched:
            if bt <= beat + 1e-9:
                st = f
        return st

    for b in screams:
        a, z = b - 0.75, b + ctx.bb * 2
        after = state(z)
        sched = [ev for ev in sched if not (a <= ev[0] <= z)] + [(a, True), (z, after)]
        sched.sort()
        sched = [ev for i, ev in enumerate(sched) if i == 0 or ev[1] != sched[i - 1][1]]

    # ---- drawbars uittrekken in de luide delen -------------------------- #
    full: list[tuple[float, float]] = []
    if snd.get("full"):
        for s in arr.sections:
            loud = s.energy_start >= 0.78 or (s.kind in ("chorus", "solo", "outro") and s.energy_start >= 0.62)
            if loud:
                a, z = max(0.0, s.start_beat - 0.25), s.end_beat - 0.25
                if full and abs(full[-1][1] - a) < 0.6:
                    full[-1] = (full[-1][0], z)
                else:
                    full.append((a, z))
        for b in screams:
            full.append((b - 0.5, b + ctx.bb * 2))
    notes.sort(key=lambda x: x.tick)
    return sched, sorted(full)


def _apply_organ_dynamics(expression, dyn, chord_swells: bool, end_beat: float):
    """Het volumepedaal van de organist over het basisniveau leggen. Bij swell-registraties houden de akkoorden
    hun eigen opzwelling en schuift de frase-dynamiek die op en neer; anders een doorlopende pedaalcurve."""
    if not dyn:
        return sorted(expression)
    xs = [b for b, _ in dyn]
    ys = [d for _, d in dyn]

    def delta(b):
        if b <= xs[0]:
            return ys[0]
        i = bisect.bisect_right(xs, b) - 1
        if i >= len(xs) - 1:
            return ys[-1]
        t = (b - xs[i]) / max(1e-6, xs[i + 1] - xs[i])
        return ys[i] + (ys[i + 1] - ys[i]) * t

    def clamp(v):
        return int(max(42, min(127, round(v))))

    if chord_swells:
        return sorted((b, clamp(v + delta(b) * 0.7)) for b, v in expression)
    base: dict[float, int] = {}
    for b, v in expression:                     # laatst toegevoegde waarde per tel wint (stille maten, slotakkoord)
        base[round(b, 4)] = v
    bx = sorted(base)

    def base_at(b):
        i = max(0, bisect.bisect_right(bx, b) - 1)
        return base[bx[i]]

    grid = set(round(i * 0.5, 4) for i in range(int(end_beat * 2) + 1)) | set(round(b, 4) for b in xs) | set(bx)
    return [(b, clamp(base_at(b) + delta(b))) for b in sorted(grid)]


def _apply_bass_sound(ctx: Ctx, track: TrackData) -> None:
    """Klank van de bas per nummer: ander instrument (vinger, plectrum, contrabas, slap, synth ...),
    andere toonketen en andere articulatie (legato tot kort afgedempt)."""
    key = (ctx.arr.plan.sounds or {}).get("bass")
    if not key or key not in BASS_SOUNDS:
        return
    snd = BASS_SOUNDS[key]
    track.program, track.bank = snd["program"], snd["bank"]
    art = snd["art"]
    if art < 0.99:
        for n in track.notes:
            if n.dur > T * 0.3:
                n.dur = max(int(T * 0.25), int(n.dur * art))
    if snd["tone"] == "slap":
        for n in track.notes:     # slap: grondtonen duimslag, octaven 'pop' – meer verschil in aanslag
            n.vel = max(1, min(127, int(n.vel * (1.12 if n.pitch >= 48 else 0.95))))
    if tone_fx.ENABLED:
        track.fx = {"kind": "bass", "tone": snd["tone"]}


GENERATORS = {
    "drums": gen_drums,
    "bass": gen_bass,
    "keys": gen_keys,
    "guitar": gen_guitar,
    "organ": gen_organ,
    "pad": gen_pad,
    "percussion": gen_percussion,
}


def generate_tracks(arr: Arrangement, instruments: list[str], humanize: bool = True) -> list[TrackData]:
    tracks = []
    for inst in ["drums", "bass", "keys", "guitar", "pad", "percussion", "organ"]:
        if inst in instruments:
            ctx = Ctx(arr, humanize)   # eigen RNG per spoor -> reproduceerbaar per seed
            ctx.rng.seed(f"{arr.plan.seed}-{inst}")
            ctx.inst, ctx.selected = inst, set(instruments)
            track = GENERATORS[inst](ctx)
            if track is not None:      # percussiestijl "none" levert geen spoor op
                if inst == "bass":
                    _apply_bass_sound(ctx, track)
                tracks.append(track)
    return tracks


# =========================================================================== #
# ANDERE MAATSOORTEN (3/4, 6/8, 5/4)
# Posities hier in kwarten binnen de maat (niet in zestienden).
# =========================================================================== #
def _e8m(n: int, accents=(0,), v=0.72, off=0.45) -> list:
    return [(i * 0.5, v if i * 0.5 in accents else off) for i in range(n)]


def _qm(n: int, v=0.65) -> list:
    return [(float(i), v if i == 0 else v * 0.85) for i in range(n)]


METER_DRUMS: dict[str, dict[str, dict]] = {
    "3/4": {
        "straight": {
            "intro": {RIDE: [(0, 0.5), (1, 0.35), (2, 0.35)], KICK: [(0, 0.6)]},
            "low": [{KICK: [(0, 1)], STICK: [(1, 0.7), (2, 0.6)], CHH: _e8m(6)},
                    {KICK: [(0, 1), (2, 0.45)], SNARE: [(1, 0.75)], CHH: _qm(3)},
                    {KICK: [(0, 1)], STICK: [(2, 0.75)], CHH: _e8m(6), PHH: [(1, 0.5)]}],
            "high": [{KICK: [(0, 1)], SNARE: [(1, 0.9), (2, 0.75)], CHH: _e8m(6)},
                     {KICK: [(0, 1), (1.5, 0.6)], SNARE: [(1, 1)], RIDE: _e8m(6)},
                     {KICK: [(0, 1), (2.5, 0.5)], SNARE: [(2, 1)], CHH: _e8m(6), OHH: [(1.5, 0.5)]}],
        },
        "jazz": {
            "intro": {RIDE: [(0, 0.5), (1, 0.4), (2, 0.4)]},
            "low": [{RIDE: [(0, 0.75), (1, 0.7), (1.5, 0.45), (2, 0.7)], PHH: [(1, 0.55), (2, 0.5)], KICK: [(0, 0.3)]},
                    {RIDE: [(0, 0.75), (1, 0.65), (2, 0.7), (2.5, 0.45)], PHH: [(2, 0.55)], KICK: [(0, 0.3)]}],
            "high": [{RIDE: [(0, 0.85), (1, 0.8), (1.5, 0.55), (2, 0.8)], PHH: [(1, 0.6), (2, 0.6)], KICK: [(0, 0.4)],
                      SNARE: [(2.5, 0.3)]},
                     {RIDE: [(0, 0.85), (1, 0.75), (2, 0.8), (2.5, 0.55)], PHH: [(1, 0.6)], KICK: [(0, 0.4), (1.5, 0.25)]}],
        },
    },
    "6/8": {
        "straight": {
            "intro": {RIDE: [(0, 0.5), (1.5, 0.4)], KICK: [(0, 0.6)]},
            "low": [{KICK: [(0, 1)], STICK: [(1.5, 0.8)], CHH: _e8m(6, (0, 1.5))},
                    {KICK: [(0, 1), (1, 0.5)], SNARE: [(1.5, 0.75)], CHH: [(0, 0.6), (1.5, 0.55)]},
                    {KICK: [(0, 1), (2.5, 0.45)], STICK: [(1.5, 0.75)], RIDE: _e8m(6, (0, 1.5))}],
            "high": [{KICK: [(0, 1), (2.5, 0.5)], SNARE: [(1.5, 1)], CHH: _e8m(6, (0, 1.5))},
                     {KICK: [(0, 1), (1, 0.7)], SNARE: [(1.5, 1)], RIDE: _e8m(6, (0, 1.5)), OHH: [(2.5, 0.5)]},
                     {KICK: [(0, 1), (0.5, 0.5), (2, 0.6)], SNARE: [(1.5, 1)], CHH: _e8m(6, (0, 1.5))}],
        },
    },
    "5/4": {
        "straight": {
            "intro": {RIDE: [(0, 0.5), (3, 0.4)], KICK: [(0, 0.6)]},
            "low": [{KICK: [(0, 1), (3, 0.8)], STICK: [(2, 0.7), (4, 0.7)], CHH: _e8m(10, (0, 3))},
                    {KICK: [(0, 1), (1.5, 0.6), (3, 0.8)], SNARE: [(2, 0.8), (4, 0.8)], CHH: _qm(5)}],
            "high": [{KICK: [(0, 1), (1.5, 0.6), (3, 0.9)], SNARE: [(2, 1), (4, 1)], CHH: _e8m(10, (0, 3))},
                     {KICK: [(0, 1), (3, 1), (3.5, 0.6)], SNARE: [(1, 0.9), (4, 1)], RIDE: _e8m(10, (0, 3))},
                     {KICK: [(0, 1), (2.5, 0.6), (3, 0.9)], SNARE: [(2, 1), (4, 1)], RIDE: _e8m(10, (0, 3)),
                      OHH: [(4.5, 0.5)]}],
        },
        "jazz": {
            "intro": {RIDE: [(0, 0.5), (3, 0.4)]},
            "low": [{RIDE: [(0, 0.75), (1, 0.7), (1.5, 0.5), (2, 0.7), (3, 0.75), (4, 0.7), (4.5, 0.5)],
                     PHH: [(1, 0.5), (3, 0.5)], KICK: [(0, 0.35), (3, 0.3)]}],
            "high": [{RIDE: [(0, 0.85), (1, 0.8), (1.5, 0.55), (2, 0.8), (3, 0.85), (4, 0.8), (4.5, 0.55)],
                      PHH: [(1, 0.6), (3, 0.6)], KICK: [(0, 0.4), (3, 0.35)], SNARE: [(2.5, 0.3)]}],
        },
    },
}


def _gen_drums_meter(ctx: Ctx) -> TrackData:
    arr, p = ctx.arr, ctx.profile
    bb, m = ctx.bb, ctx.meter.name
    tables = METER_DRUMS[m]
    table = tables["jazz"] if p.drum_style == "jazz_swing" and "jazz" in tables else tables["straight"]
    swing = not ctx.meter.compound
    notes: list[Note] = []
    sections = arr.sections
    for s, bar, b0, last in _bars(arr, ctx):
        if _intro_silent(s, bar):
            continue
        e = s.energy_at(b0)
        if _is_final_bar(s, last):
            _final_drums(ctx, notes, b0)
            continue
        if _stop_bar(s, bar):
            _stop_drums(ctx, notes, s, bar, b0)
            continue
        tier = "intro" if s.kind == "intro" or e < 0.4 else ("low" if e < 0.7 else "high")
        pattern = table["intro"] if tier == "intro" else ctx.pick(f"m-drums-{tier}", table[tier], s)

        idx = sections.index(s)
        nxt = sections[idx + 1] if idx + 1 < len(sections) else None
        do_fill = last and nxt is not None and e >= 0.42 and not (nxt.final_hit and nxt.bars == 1)
        building = s.kind == "bridge" and (bar - s.start_bar) >= s.bars - 2
        fill = []
        if do_fill or building:
            # fills uit de bibliotheek (zestienden 8-15 = laatste twee tellen) naar het eind van deze maat
            fill = [(bb - (16 - st) / 4.0, inst, v) for st, inst, v in _drum_fill(ctx, p.drum_style, e, building)
                    if bb - (16 - st) / 4.0 >= 0]
        fill_from = min((pos for pos, _, _ in fill), default=bb + 1)

        first_bar = bar == s.start_bar
        if first_bar and s.kind not in ("intro", "verse", "interlude", "breakdown"):
            ctx.add(notes, b0, 3.0, CRASH, ctx.vel(e, 0.95), swing=False, jitter=0.5)
        for inst, hits in pattern.items():
            for pos, strength in hits:
                if pos >= fill_from - 1e-6 and inst in (SNARE, STICK, KICK, OHH, CHH, RIDE):
                    continue
                if first_bar and inst in (CHH, RIDE, OHH) and pos == 0 and s.kind not in ("intro", "verse"):
                    continue
                ctx.add(notes, b0 + pos, 0.9 if inst == OHH else 0.25, inst, ctx.vel(e, strength),
                        swing=swing, jitter=0.4 if inst == KICK else 1.0)
        for pos, inst, strength in fill:
            ctx.add(notes, b0 + pos, 0.25, inst, ctx.vel(max(e, 0.6), strength), swing=False)
    return TrackData("drums", "Drums", 9, 0, 105, 64, 35, 0, notes)


METER_BASS: dict[str, tuple[float, list, list]] = {
    "3/4": (0.6,
            [[(0, 3, "r")], [(0, 2, "r"), (2, 1, "5")], [(0, 1, "r"), (1, 2, "5")]],
            [[(0, 1, "r"), (1, 1, "5"), (2, 1, "8")], [(0, 1, "r"), (1, 1, "3"), (2, 1, "a")],
             [(0, 1.5, "r"), (1.5, 0.5, "r"), (2, 1, "5")], [(0, 2, "r"), (2, 1, "a")]]),
    "6/8": (0.6,
            [[(0, 3, "r")], [(0, 1.5, "r"), (1.5, 1.5, "5")]],
            [[(0, 1, "r"), (1, 0.5, "r"), (1.5, 1, "5"), (2.5, 0.5, "a")],
             [(0, 0.5, "r"), (0.5, 0.5, "3"), (1, 0.5, "5"), (1.5, 0.5, "8"), (2, 0.5, "5"), (2.5, 0.5, "a")],
             [(0, 1.5, "r"), (1.5, 1, "5"), (2.5, 0.5, "a")]]),
    "5/4": (0.6,
            [[(0, 3, "r"), (3, 2, "5")], [(0, 5, "r")], [(0, 2, "r"), (2, 1, "5"), (3, 2, "r")]],
            [[(0, 1.5, "r"), (1.5, 0.5, "r"), (2, 1, "5"), (3, 1, "8"), (4, 1, "a")],
             [(0, 1, "r"), (1, 0.5, "r"), (1.5, 1.5, "5"), (3, 1, "r"), (4, 1, "a")],
             [(0, 0.5, "r"), (0.5, 0.5, "r"), (1, 1, "5"), (2, 1, "3"), (3, 1.5, "r"), (4.5, 0.5, "a")]]),
}


def _gen_bass_meter(ctx: Ctx) -> TrackData:
    arr, p = ctx.arr, ctx.profile
    bb, m = ctx.bb, ctx.meter.name
    notes: list[Note] = []
    limit, lows, highs = METER_BASS[m]
    walking = p.bass_style == "walking" and not ctx.meter.compound

    def approach(nxt: Optional[Chord], cur: int) -> int:
        if nxt is None:
            return cur
        target = bass_pitch(nxt.bass_pc)
        return target - 1 if ctx.rng.random() < 0.6 else target + 2 if target + 2 <= 45 else target - 2

    def role_pitch(role, tc, idx, b0):
        ch = tc.chord
        r = bass_pitch(ch.bass_pc)
        if role == "5":
            return r + ch.fifth
        if role == "8":
            return r + 12 if r + 12 <= 52 else r + ch.fifth
        if role == "3":
            return r + (ch.third if ch.third is not None else ch.fifth)
        if role == "a":
            nxt = ctx.next_chord(idx)
            if tc.start + tc.beats <= b0 + bb + 1e-6 and nxt and nxt.root != ch.root:
                return approach(nxt, r)
            return r + ch.fifth
        return r

    for s, bar, b0, last in _bars(arr, ctx):
        if _intro_silent(s, bar):
            continue
        e = s.energy_at(b0)
        if _is_final_bar(s, last):
            _final_bass(ctx, notes, b0)
            continue
        if _stop_bar(s, bar):
            _stop_bass(ctx, notes, s, b0)
            continue
        if walking and e >= 0.45:
            def fn(beat, dur, tc, sec, idx):
                ch = tc.chord
                r = bass_pitch(ch.bass_pc)
                k = int(round(beat - tc.start))
                ends = abs((tc.start + tc.beats) - (beat + 1.0)) < 1e-6
                if ends:
                    pitch = approach(ctx.next_chord(idx), r)
                else:
                    pitch = [r, r + (ch.third or 4), r + ch.fifth, r + 12, r + 9][k % 5]
                ctx.add(notes, beat, 0.95, pitch, ctx.vel(e, 0.9 if k == 0 else 0.8))
            _pattern_events(ctx, b0, [(float(i), 1.0) for i in range(int(bb))], fn)
            continue
        high = e >= limit and s.kind != "intro"
        groove = ctx.pick(f"m-bass-{'high' if high else 'low'}", highs if high else lows, s)
        for pos, d, role in groove:
            def fn(beat, dur, tc, sec, idx, role=role, pos=pos):
                acc = 0.95 if any(abs(pos - g) < 1e-6 for g in ctx.meter.groups) else 0.8
                ctx.add(notes, beat, dur * 0.95, role_pitch(role, tc, idx, b0), ctx.vel(e, acc),
                        swing=not ctx.meter.compound)
            _pattern_events(ctx, b0, [(pos, d)], fn)
    return TrackData("bass", "Bass", 0, p.programs.get("bass", 33), 110, 64, 12, 0, notes)


KEYS_M = {
    "3/4": [("oompah", None), ("chords", [(0, 0.9), (1.5, 0.4), (2, 0.9)]), ("arp", [0, 1, 2, 3, 2, 1]),
            ("chords", [(0, 2.9)])],
    "6/8": [("arp", [0, 1, 2, 3, 2, 1]), ("chords", [(0, 1.4), (1.5, 1.4)]), ("arp", [0, 2, 1, 3, 1, 2]),
            ("chords", [(i * 0.5, 0.4) for i in range(6)])],
    "5/4": [("chords", [(0, 2.9), (3, 1.9)]), ("chords", [(0, 1.4), (1.5, 1.4), (3, 0.9), (4, 0.9)]),
            ("arp", [0, 1, 2, 3, 2, 1, 2, 3, 2, 1])],
}


def _gen_keys_meter(ctx: Ctx, notes: list, voicing, play) -> TrackData:
    arr, p = ctx.arr, ctx.profile
    bb, m = ctx.bb, ctx.meter.name
    swing = not ctx.meter.compound
    for s, bar, b0, last in _bars(arr, ctx):
        e = s.energy_at(b0)
        if _is_final_bar(s, last):
            hit = ctx.chord_at(b0)
            if hit:
                for pos, d in ctx.final_hits():
                    play(b0 + pos, d, hit[0].chord, 0.85, 1.0, True, False)
            continue
        if _stop_bar(s, bar):
            hit = ctx.chord_at(b0)
            if hit:
                play(b0, 0.5, hit[0].chord, max(0.7, e), 0.95, True, False)
            continue
        if p.keys_style == "pad_sustain" or e < 0.42:
            def fn(beat, dur, tc, sec, idx):
                play(beat, dur * 0.98, tc.chord, e, 0.8)
            _pattern_events(ctx, b0, _held_pattern(ctx, b0), fn)
            continue
        if p.keys_style == "jazz_comp":
            pos = sorted(ctx.rng.sample([i * 0.5 for i in range(int(bb * 2))], 2))
            _pattern_events(ctx, b0, [(x, 0.5) for x in pos],
                            lambda beat, dur, tc, sec, idx: play(beat, dur, tc.chord, e, 0.8, left_hand=False, swing=swing))
            continue
        kind, data = ctx.pick("m-keys", KEYS_M[m], s)
        if kind == "oompah":
            def fn(beat, dur, tc, sec, idx):
                if abs(beat - b0) < 1e-6:
                    r = 36 + ((tc.chord.bass_pc - 36) % 12)
                    ctx.add(notes, beat, 0.9, r + 12 if r < 41 else r, ctx.vel(e, 0.75), swing=swing)
                else:
                    play(beat, 0.8, tc.chord, e, 0.7, left_hand=False, swing=swing)
            _pattern_events(ctx, b0, [(float(i), 1.0) for i in range(int(bb))], fn)
        elif kind == "chords":
            def fn(beat, dur, tc, sec, idx):
                on = any(abs((beat - b0) - g) < 1e-6 for g in ctx.meter.groups)
                play(beat, dur, tc.chord, e, 0.9 if on else 0.7, left_hand=on, swing=swing)
            _pattern_events(ctx, b0, data, fn)
        else:
            order = data

            def fn(beat, dur, tc, sec, idx):
                v = voicing(tc.chord, 57, 81)
                i = int(round((beat - b0) / 0.5)) % len(order)
                if i == 0:
                    r = 36 + ((tc.chord.bass_pc - 36) % 12)
                    ctx.add(notes, beat, min(tc.start + tc.beats - beat, bb) * 0.98, r + 12 if r < 41 else r,
                            ctx.vel(e, 0.7), swing=False)
                pitch = v[order[i] % len(v)] + (12 if order[i] >= len(v) else 0)
                ctx.add(notes, beat, 1.0, pitch, ctx.vel(e, 0.75 if i % 3 == 0 else 0.65), swing=swing)
            _pattern_events(ctx, b0, [(i * 0.5, 0.5) for i in range(int(bb * 2))], fn)
    return TrackData("keys", "Keys", 1, p.programs.get("keys", 4), 92, 48, 45, 15, notes)


STRUM_M = {   # (positie, duur, neerslag?)
    "3/4": [[(0, 1, True), (1, 0.5, True), (1.5, 0.5, False), (2, 0.5, True), (2.5, 0.5, False)],
            [(0, 1, True), (1, 1, True), (2, 1, True)],
            [(0, 1.5, True), (1.5, 0.5, False), (2, 1, True)]],
    "6/8": [[(0, 1, True), (1, 0.5, False), (1.5, 1, True), (2.5, 0.5, False)],
            [(0, 1.5, True), (1.5, 1.5, True)],
            [(0, 0.5, True), (0.5, 0.5, False), (1, 0.5, False), (1.5, 0.5, True), (2, 0.5, False), (2.5, 0.5, False)]],
    "5/4": [[(0, 1, True), (1, 0.5, True), (1.5, 0.5, False), (2, 1, True), (3, 1, True), (4, 0.5, True), (4.5, 0.5, False)],
            [(0, 1.5, True), (1.5, 1.5, True), (3, 1, True), (4, 1, True)]],
}
ARP_M = {"3/4": [[0, 2, 3, 4, 3, 2], [0, 3, 4, 5, 4, 3], [0, 2, 4, 5, 4, 2], [0, 3, 1, 4, 2, 5]],
         "6/8": [[0, 2, 3, 4, 3, 2], [0, 3, 4, 5, 4, 3], [0, 2, 4, 5, 4, 2], [0, 3, 1, 4, 2, 5]],
         "5/4": [[0, 2, 3, 4, 5, 4, 3, 2, 3, 4], [0, 3, 4, 5, 3, 0, 3, 4, 5, 4]]}


def _gen_guitar_meter(ctx: Ctx, notes: list, strum, grips, power_chord, amp) -> None:
    arr, p = ctx.arr, ctx.profile
    bb, m = ctx.bb, ctx.meter.name
    style = p.guitar_style
    swing = not ctx.meter.compound
    kind = ("arp" if style in ("arpeggio", "clean_arp_delay", "triplet_arp", "lofi_pluck") else
            "power" if style in ("power_8", "blues_shuffle") else "strum")
    for s, bar, b0, last in _bars(arr, ctx):
        e = s.energy_at(b0)
        if s.kind == "breakdown":
            continue
        if _is_final_bar(s, last):
            hit = ctx.chord_at(b0)
            if hit:
                for pos, d in ctx.final_hits():
                    strum(b0 + pos, d, grips.get(hit[0].chord), 0.85, 0.95, ms=28 if d > 1 else 10, swing=False)
            continue
        if _stop_bar(s, bar):
            hit = ctx.chord_at(b0)
            if hit:
                strum(b0, 0.45, grips.get(hit[0].chord), max(0.7, e), 0.95, ms=10, swing=False)
            continue
        if kind == "arp":
            order = ctx.pick("m-arp", ARP_M[m], s)
            step = 0.5 if e >= 0.4 else 1.0

            def fn(beat, dur, tc, sec, idx):
                v = grips.get(tc.chord)
                i = int(round((beat - b0) / 0.5)) % len(order)
                ring = min(tc.start + tc.beats - beat + 0.1, 3.0)
                ctx.add(notes, beat, max(ring, step), v[order[i] % len(v)],
                        ctx.vel(e, 0.78 if i % 3 == 0 else 0.64), swing=swing)
            _pattern_events(ctx, b0, [(i * step, step) for i in range(int(round(bb / step)))], fn)
        elif kind == "power":
            boogie = style == "blues_shuffle"
            for i in range(int(bb * 2)):
                pos = i * 0.5
                accent = any(abs(pos - g) < 1e-6 for g in ctx.meter.groups)

                def fn(beat, dur, tc, sec, idx, i=i, accent=accent):
                    if boogie:
                        r = 40 + ((tc.chord.root - 40) % 12)
                        r = r - 12 if r > 47 else r
                        top = r + (7 if (i // 2) % 2 == 0 else 9)
                        strum(beat, 0.42, [r, top], e, 0.8 if accent else 0.64, ms=5, swing=swing)
                    else:
                        open_ = accent and e >= 0.7
                        strum(beat, 0.9 if open_ else 0.18, power_chord(tc.chord, e), e,
                              0.85 if accent else 0.68, ms=4, swing=swing)
                _pattern_events(ctx, b0, [(pos, 0.5)], fn)
        else:
            if e < 0.45:
                g = list(ctx.meter.groups) + [bb]
                pat = [(g[k], g[k + 1] - g[k], True) for k in range(len(g) - 1)]
            else:
                pat = ctx.pick("m-strum", STRUM_M[m], s)
            short = style in ("funk_chops", "jazz_quarters")
            for pos, d, down in pat:
                def fn(beat, dur, tc, sec, idx, down=down):
                    strum(beat, 0.2 if short else dur * 0.95, grips.get(tc.chord), e, 0.85 if down else 0.65, down,
                          swing=swing)
                _pattern_events(ctx, b0, [(pos, d)], fn)
