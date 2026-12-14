"""Bepaalt instellingen, maatenaantal en songstructuur (Intro, Couplet, Refrein, Bridge, Outro).

Variatie per seed (alleen zonder referentienummer met eigen akkoorden):
  akkoordenschema, speelstijl (feel), maatsoort, pre-chorus, stop-time, breakdown, modulatie,
  soort intro en slot. Met 'Verras me' kiest de seed ook sfeer, toonsoort en tempo.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from typing import Optional

from . import library as lib
from . import meter as meters
from .analyzer import profile_from_mood
from .meter import Meter
from .models import GenerateRequest, MusicProfile
from .theory import (ChordEvent, Chord, Key, parse_key, parse_progression, parse_chord_token,
                     progression_mode_hint)
from .sounds import BASS_SOUNDS, ORGAN_SOUNDS, pick_bass, pick_organ
from .variation import apply_feel, auto_progressions, pick_feel, pick_form, pick_meter, surprise

VARIETY_VERSION = 2   # oudere sessies (variety < 2) worden zonder de nieuwe variatie opnieuw opgebouwd


@dataclass
class TimedChord:
    start: float      # absolute positie in beats (kwartnoten)
    beats: float
    chord: Chord


@dataclass
class Section:
    kind: str                # intro / verse / prechorus / chorus / bridge / solo / interlude / breakdown / outro
    label: str
    start_bar: int
    bars: int
    energy_start: float
    energy_end: float
    chords: list[TimedChord] = field(default_factory=list)
    final_hit: bool = False   # strak slotakkoord in de laatste maat
    fade: bool = False
    base_index: Optional[int] = None   # positie in de basisstructuur; None = ingevoegde gitaarsolo
    solo_no: Optional[int] = None
    solo_spec: Optional[object] = None
    bb: float = 4.0                    # maatlengte in kwarten
    stop_bars: int = 0                 # stop-time: de eerste n maten alleen een slag op de 1
    only: Optional[tuple] = None       # intro: alleen deze instrumenten in de eerste `only_bars` maten
    only_bars: int = 0

    @property
    def start_beat(self) -> float:
        return self.start_bar * self.bb

    @property
    def end_beat(self) -> float:
        return (self.start_bar + self.bars) * self.bb

    def energy_at(self, beat: float) -> float:
        if self.bars <= 0:
            return self.energy_start
        t = (beat - self.start_beat) / (self.bars * self.bb)
        t = max(0.0, min(1.0, t))
        return self.energy_start + (self.energy_end - self.energy_start) * t


@dataclass
class Plan:
    profile: MusicProfile
    key: Key
    bpm: int                  # gevoeld tempo (bij 6/8: gepunte kwart)
    verse: list[ChordEvent]
    chorus: list[ChordEvent]
    bridge: list[ChordEvent]
    progression_texts: dict
    warnings: list[str]
    seed: int
    title: str
    reference: Optional[str]
    song_name: str = ""
    feel: str = ""            # gekozen speelstijl binnen het genre (bv. 'Slow blues (12/8)')
    meter: Meter = meters.FOUR
    form: dict = field(default_factory=dict)
    pre: Optional[list[ChordEvent]] = None     # pre-chorus van 4 maten
    pre2: Optional[list[ChordEvent]] = None    # pre-chorus van 2 maten
    roman: bool = False       # schema in trapnummers -> modulatie mogelijk
    sounds: dict = field(default_factory=dict)   # gekozen klanken: {"bass": ..., "organ": ...}

    @property
    def bar_beats(self) -> float:
        return self.meter.bar_beats


@dataclass
class Arrangement:
    plan: Plan
    sections: list[Section]
    total_bars: int
    fade_start_bar: Optional[int]
    fade_bars: int

    @property
    def bar_beats(self) -> float:
        return self.plan.meter.bar_beats

    @property
    def bpm(self) -> float:
        """Kwartnoot-tempo (voor MIDI en timing)."""
        return self.plan.bpm * self.plan.meter.tempo_factor

    @property
    def seconds_per_beat(self) -> float:
        return 60.0 / self.bpm

    @property
    def total_beats(self) -> float:
        return self.total_bars * self.bar_beats

    def section_at(self, beat: float) -> Section:
        for s in self.sections:
            if s.start_beat <= beat < s.end_beat:
                return s
        return self.sections[-1]


# --------------------------------------------------------------------------- #
# Instellingen samenvoegen
# --------------------------------------------------------------------------- #
def _relative_key(key: Key) -> Key:
    if key.minor:
        pc = (key.root + 3) % 12
        return Key(pc, False, key.note_name(pc))
    pc = (key.root - 3) % 12
    return Key(pc, True, key.note_name(pc))


def _bars_of(events: list[ChordEvent], bb: float = 4.0) -> float:
    return sum(e.beats for e in events) / bb


def apply_genre(profile: MusicProfile, genre: str) -> MusicProfile:
    if genre not in lib.GENRES or genre == profile.genre:
        return profile
    g = lib.GENRES[genre]
    data = profile.model_dump()
    data.update(
        genre=genre, drum_style=g["drum_style"], bass_style=g["bass_style"], keys_style=g["keys_style"],
        guitar_style=g["guitar_style"], pad_style=g["pad_style"], perc_style=g.get("perc_style", "none"),
        swing=g["swing"], color=g["color"],
        programs=dict(g["programs"]), velocity=int(round((profile.velocity + g["velocity"]) / 2)),
    )
    return MusicProfile(**data)


def _apply_surprise(req: GenerateRequest, seed: int) -> GenerateRequest:
    """'Verras me': sfeer, toonsoort, tempo en maatsoort voor dit nummer kiezen (alleen zonder referentie)."""
    rng = random.Random(f"{seed}-surprise")
    genre = req.genre if req.genre in lib.GENRES else rng.choice(list(lib.GENRES))
    mood, key, meter, bpm = surprise(genre, rng)
    return req.model_copy(update={"genre": genre, "mood": mood, "key": key, "bpm": bpm,
                                  "meter": req.meter if req.meter != "auto" else meter})


def resolve_plan(req: GenerateRequest, preview: bool = False) -> Plan:
    warnings: list[str] = []
    seed = req.seed if req.seed is not None else random.randint(1, 999_999)
    variety = req.variety >= VARIETY_VERSION      # maatsoort, vorm, 'Verras me'
    variety1 = req.variety >= 1                   # wisselende schema's en speelstijl
    if req.surprise and not req.profile and variety:
        req = _apply_surprise(req, seed)

    profile = req.profile.model_copy(deep=True) if req.profile else profile_from_mood(req.mood)
    if req.genre and req.genre != "auto":
        profile = apply_genre(profile, req.genre)
    if req.perc_style and req.perc_style != "auto":
        if req.perc_style not in lib.PERC_STYLES and req.perc_style != "none":
            raise ValueError(f"Onbekende percussiestijl: {req.perc_style}")
        profile.perc_style = req.perc_style

    try:
        key = parse_key(req.key if req.key and req.key != "auto" else profile.key)
    except ValueError as e:
        raise ValueError(str(e))

    own_style = profile.source in ("mood", "heuristic") and variety   # geen referentie met eigen karakter
    own_style1 = profile.source in ("mood", "heuristic") and variety1

    # Maatsoort: gekozen, of per nummer wisselend (meestal 4/4)
    if req.meter != "auto":
        meter = meters.get(req.meter)
    elif own_style:
        meter = meters.get(pick_meter(profile.genre, req.bpm, random.Random(f"{seed}-meter")))
    else:
        meter = meters.FOUR
    bb = meter.bar_beats

    verse_txt, chorus_txt, bridge_txt = profile.verse, profile.chorus, profile.bridge
    roman = False
    if req.progression_mode == "auto" and own_style1:
        # Elke seed een ander schema dat bij genre en toonsoort past
        picked = auto_progressions(profile.genre, profile.mood, key.minor, req.bpm, random.Random(f"{seed}-prog"))
        if picked:
            verse_txt, chorus_txt, bridge_txt = picked
            roman = True
    feel_label = ""
    if own_style1:
        # Ook de speelstijl wisselt per seed: shuffle, slow blues in 12/8, funky, jump ... (per genre)
        feel = pick_feel(profile.genre, req.bpm, random.Random(f"{seed}-feel"), meter.name)
        if feel:
            apply_feel(profile, feel)
            if req.perc_style and req.perc_style != "auto":
                profile.perc_style = req.perc_style      # expliciete keuze van de gebruiker gaat voor
            feel_label = feel["label"]
    if meter.compound:
        profile.swing = 0.0                              # 6/8 heeft van zichzelf al drie achtsten per tel

    if req.progression_mode in ("preset", "custom"):
        text, wants_minor, preset_bridge = None, None, None
        if req.progression_mode == "preset":
            preset = lib.PROGRESSION_PRESETS.get(req.progression_preset or "")
            if not preset:
                raise ValueError("Kies een akkoordenschema uit de lijst.")
            text, wants_minor, preset_bridge = preset["text"], preset["minor"], preset.get("bridge")
        else:
            text = (req.progression_custom or "").strip()
            if not text:
                raise ValueError("Vul een eigen akkoordenschema in (bv. Am - F - C - G of i - VI - III - VII).")
            if re.search(r"12\s*-?\s*(bar|maten|maats)", text, re.IGNORECASE):
                minor = key.minor or "mineur" in text.lower() or "minor" in text.lower()
                p = lib.PROGRESSION_PRESETS["minor_blues12" if minor else "blues12"]
                text, wants_minor, preset_bridge = p["text"], p["minor"], p.get("bridge")
            else:
                wants_minor = progression_mode_hint(text)
        if wants_minor is not None and wants_minor != key.minor:
            new_key = _relative_key(key)
            warnings.append(
                f"Het schema is {'mineur' if wants_minor else 'majeur'}: gespeeld in {new_key.name} "
                f"(relatieve {'mineur' if wants_minor else 'majeur'} van {key.name})."
            )
            key = new_key
        verse_txt = chorus_txt = text
        bridge_txt = preset_bridge or (lib.DEFAULT_BRIDGE_MINOR if key.minor else lib.DEFAULT_BRIDGE_MAJOR)
        if req.progression_mode == "custom" and progression_mode_hint(text) is None and preset_bridge is None:
            # Akkoordnamen: bridge relatief t.o.v. de gekozen/afgeleide toonsoort
            bridge_txt = lib.DEFAULT_BRIDGE_MINOR if key.minor else lib.DEFAULT_BRIDGE_MAJOR

    try:
        verse = parse_progression(verse_txt, key, bb)
        chorus = parse_progression(chorus_txt, key, bb)
        bridge = parse_progression(bridge_txt, key, bb)
    except (ValueError, KeyError) as e:
        raise ValueError(f"Akkoordenschema niet te lezen: {e}")

    form: dict = {}
    pre = pre2 = None
    texts = {"verse": verse_txt, "chorus": chorus_txt, "bridge": bridge_txt}
    if own_style:
        form = pick_form(profile.genre, key.minor, random.Random(f"{seed}-form"))
        if form.get("pre"):
            pre = parse_progression(form["pre"], key, bb)
            pre2 = parse_progression(form["pre2"], key, bb)
            texts["prechorus"], texts["prechorus2"] = form["pre"], form["pre2"]

    # Klanken: bas (per nummer een ander instrument/versterker) en Hammond-registratie
    sounds: dict = {}
    if req.bass_sound and req.bass_sound != "auto":
        if req.bass_sound not in BASS_SOUNDS:
            raise ValueError(f"Onbekende basklank: {req.bass_sound}")
        sounds["bass"] = req.bass_sound
    elif req.variety >= 3:
        b = pick_bass(profile.genre, profile.bass_style, profile.programs.get("bass", 33),
                      profile.source in ("mood", "heuristic"), random.Random(f"{seed}-basssound"),
                      profile.guitar_style)
        if b:
            sounds["bass"] = b
    if req.organ_sound and req.organ_sound != "auto":
        if req.organ_sound not in ORGAN_SOUNDS:
            raise ValueError(f"Onbekende orgelregistratie: {req.organ_sound}")
        sounds["organ"] = req.organ_sound
    else:
        sounds["organ"] = pick_organ(profile.genre, random.Random(f"{seed}-organ"), profile.guitar_style,
                                     profile.bass_style)

    profile.key = key.name
    song_name = (req.song_name or "").strip()
    title = song_name or profile.title or (req.reference or "").strip() or lib.MOODS.get(profile.mood, {}).get("label", "")
    return Plan(profile=profile, key=key, bpm=req.bpm, verse=verse, chorus=chorus, bridge=bridge,
                progression_texts=texts, warnings=warnings, seed=seed, title=title, reference=req.reference,
                song_name=song_name, feel=feel_label, meter=meter, form=form, pre=pre, pre2=pre2, roman=roman,
                sounds=sounds)


# --------------------------------------------------------------------------- #
# Structuur
# --------------------------------------------------------------------------- #
def total_bars_for(duration_seconds: float, bpm: float, bb: float = 4.0) -> int:
    raw = duration_seconds * bpm / 60.0 / bb
    bars = int(round(raw / 4.0)) * 4
    return max(16, bars)


def _unit(events: list[ChordEvent], bb: float = 4.0) -> int:
    b = _bars_of(events, bb)
    if abs(b - 12) < 1e-6:
        return 12
    if abs(b - 16) < 1e-6:
        return 16
    return 8


def _fill(events: list[ChordEvent], start_beat: float, beats: float) -> list[TimedChord]:
    out, pos, i = [], 0.0, 0
    while pos < beats - 1e-6:
        ev = events[i % len(events)]
        dur = min(ev.beats, beats - pos)
        out.append(TimedChord(start_beat + pos, dur, ev.chord))
        pos += dur
        i += 1
    return out


def _tail(events: list[ChordEvent], beats: float) -> list[ChordEvent]:
    """De laatste `beats` tellen van een schema (bv. de turnaround van een blues)."""
    out, acc = [], 0.0
    for ev in reversed(events):
        if acc >= beats - 1e-6:
            break
        take = min(ev.beats, beats - acc)
        out.insert(0, ChordEvent(ev.chord, take))
        acc += take
    return out


def _transposed(plan: Plan, semis: int) -> Optional[tuple[Key, dict]]:
    """Alle schema's opnieuw lezen in een toonsoort `semis` halve tonen hoger (modulatie)."""
    k = plan.key
    pc = (k.root + semis) % 12
    new_key = Key(pc, k.minor, k.note_name(pc))
    try:
        progs = {name: parse_progression(txt, new_key, plan.bar_beats) for name, txt in plan.progression_texts.items()}
    except (ValueError, KeyError):
        return None
    return new_key, progs


def build_arrangement(plan: Plan, duration_seconds: int, bridge: bool, fade: bool, fade_bars: int,
                      intro_on: bool = True, solos: Optional[list] = None) -> Arrangement:
    bb = plan.bar_beats
    qbpm = plan.bpm * plan.meter.tempo_factor
    form = plan.form or {}
    total = total_bars_for(duration_seconds, qbpm, bb)
    u = _unit(plan.verse, bb)
    intro = (4 if total < 40 else 8) if intro_on else 0   # zonder intro: direct het couplet
    outro = (8 if fade_bars > 4 else 4) if fade else 4
    if total < 32:
        outro = 4
    middle = total - intro - outro

    bridge_bars = 0
    if bridge:
        pb = _bars_of(plan.bridge, bb)
        bbars = 8 if pb <= 8 else int(round(pb / 4)) * 4
        if middle - bbars >= 2 * min(u, 8):
            bridge_bars = bbars
        else:
            plan.warnings.append("Nummer is te kort voor een bridge; bridge overgeslagen.")
    body = middle - bridge_bars
    if body < 2 * u and u == 8:
        u = 4
    if u == 8 and body // u > 8:
        u = 16   # lange nummers: langere secties i.p.v. eindeloos wisselen
    n = max(1, body // u)
    remainder = body - n * u

    kinds: list[str] = []
    for i in range(n):
        kinds.append("verse" if i % 2 == 0 else "chorus")
    if len(kinds) >= 2 and kinds[-1] == "verse":
        kinds[-1] = "chorus"
    if len(kinds) >= 6 and kinds[4] == "verse":
        kinds[4] = "solo"
    # Breakdown: een later couplet wordt een uitgeklede passage (drums licht, gitaar zwijgt)
    if form.get("breakdown"):
        later = [i for i, k in enumerate(kinds) if k == "verse" and i >= 2]
        if later:
            kinds[later[0]] = "breakdown"
    blocks: list[tuple[str, int]] = [(k, u) for k in kinds]
    if remainder > 0:
        pos = 2 if len(blocks) >= 2 else len(blocks)
        blocks.insert(pos, ("interlude", remainder))
    if bridge_bars:
        last_chorus = max((i for i, b in enumerate(blocks) if b[0] == "chorus"), default=len(blocks))
        blocks.insert(last_chorus, ("bridge", bridge_bars))
    # Pre-chorus: de laatste maten van een couplet vlak voor een refrein bouwen op naar het refrein
    if plan.pre:
        out_blocks: list[tuple[str, int]] = []
        for i, (k, bars) in enumerate(blocks):
            nxt = blocks[i + 1][0] if i + 1 < len(blocks) else None
            if k == "verse" and nxt == "chorus" and bars >= 8:
                pb = 4 if bars >= 12 else 2
                out_blocks += [(k, bars - pb), ("prechorus", pb)]
            else:
                out_blocks.append((k, bars))
        blocks = out_blocks

    sections: list[Section] = []
    bar = 0
    if intro:
        sections.append(Section("intro", "Intro", bar, intro, 0.3, 0.42))
        bar += intro
    counts = {"verse": 0, "chorus": 0, "solo": 0, "prechorus": 0}
    n_chorus = sum(1 for b in blocks if b[0] == "chorus")
    for kind, bars in blocks:
        if kind == "verse":
            counts["verse"] += 1
            e = 0.45 if counts["verse"] == 1 else 0.58
            sections.append(Section(kind, f"Couplet {counts['verse']}", bar, bars, e, e + 0.05))
        elif kind == "prechorus":
            counts["prechorus"] += 1
            sections.append(Section(kind, f"Pre-chorus {counts['prechorus']}", bar, bars, 0.6, 0.82))
        elif kind == "chorus":
            counts["chorus"] += 1
            last = counts["chorus"] == n_chorus
            e = 1.0 if last and n_chorus > 1 else 0.75 + 0.1 * min(counts["chorus"] - 1, 1)
            sections.append(Section(kind, f"Refrein {counts['chorus']}", bar, bars, e, e))
        elif kind == "solo":
            sections.append(Section(kind, "Instrumentaal", bar, bars, 0.78, 0.85))
        elif kind == "breakdown":
            sections.append(Section(kind, "Breakdown", bar, bars, 0.32, 0.4))
        elif kind == "interlude":
            sections.append(Section(kind, "Tussenspel", bar, bars, 0.5, 0.55))
        elif kind == "bridge":
            sections.append(Section(kind, "Bridge", bar, bars, 0.5, 0.98))
        bar += bars
    sections.append(Section("outro", "Outro", bar, outro, 0.72 if fade else 0.6, 0.72 if fade else 0.45,
                            final_hit=not fade, fade=fade))
    bar += outro
    for i, s in enumerate(sections):
        s.base_index = i

    # Stop-time: in één couplet/refrein in het midden speelt de band alleen een slag op de 1
    if form.get("stop"):
        cands = [s for s in sections if s.kind in ("verse", "chorus") and s.bars >= 8][1:]
        if cands:
            s = cands[0]
            s.stop_bars = 4 if s.bars >= 12 else 2
            s.label += " (stop-time)"
    # Soort intro
    intro_type = form.get("intro", "band")
    if intro and sections[0].kind == "intro":
        s0 = sections[0]
        half = max(2, s0.bars // 2)
        if intro_type == "guitar":
            s0.only, s0.only_bars, s0.label = ("guitar", "pad"), half, "Intro (gitaar)"
        elif intro_type == "drums":
            s0.only, s0.only_bars, s0.label = ("drums", "percussion"), half, "Intro (drums)"
        elif intro_type == "keys":
            s0.only, s0.only_bars, s0.label = ("keys", "organ", "pad"), half, "Intro (keys)"
        elif intro_type == "turnaround":
            s0.label = "Intro (turnaround)"

    # Gitaarsolo's als nieuwe delen invoegen (na het gekozen deel; nooit na de outro)
    if solos:
        last_allowed = len(sections) - 2
        for spec in solos:
            if spec.after > last_allowed:
                raise ValueError("Een solo kan niet na de outro komen; kies ‘voor de Outro’.")
        out: list[Section] = []
        n = 0
        for s in sections:
            out.append(s)
            for spec in [x for x in solos if x.after == s.base_index]:
                n += 1
                solo = Section("solo", f"Gitaarsolo {n}", 0, spec.bars, 0.8, 0.92)
                solo.solo_no, solo.solo_spec = n, spec
                out.append(solo)
        sections = out
        bar = 0
        for s in sections:
            s.start_bar = bar
            bar += s.bars
        total = bar
    for s in sections:
        s.bb = bb

    # Modulatie: het laatste refrein (en wat volgt) een halve of hele toon hoger
    progs = {"verse": plan.verse, "chorus": plan.chorus, "bridge": plan.bridge,
             "prechorus": plan.pre, "prechorus2": plan.pre2}
    mod_from, mod_progs, mod_key = None, None, None
    if form.get("modulate") and plan.roman:
        choruses = [i for i, s in enumerate(sections) if s.kind == "chorus"]
        if len(choruses) >= 2:
            t = _transposed(plan, form["modulate"])
            if t:
                mod_key, mod_progs = t
                mod_from = choruses[-1]
                sections[mod_from].label += f" (+{form['modulate']})"

    for i, s in enumerate(sections):
        modulated = mod_from is not None and i >= mod_from
        P = {**progs, **mod_progs} if modulated else progs
        key_here = mod_key if modulated else plan.key
        if s.solo_spec is not None:
            prog = {"chorus": P["chorus"], "bridge": P["bridge"]}.get(s.solo_spec.chords, P["verse"])
        elif s.kind == "chorus":
            prog = P["chorus"]
        elif s.kind == "bridge":
            prog = P["bridge"]
        elif s.kind == "prechorus":
            prog = P["prechorus"] if s.bars >= 4 else P["prechorus2"]
        elif s.kind == "outro" and fade:
            prog = P["chorus"]
        elif s.kind == "intro" and intro_type == "turnaround":
            prog = _tail(P["verse"], min(4, s.bars) * bb)
        else:
            prog = P["verse"]
        if s.final_hit:
            body_beats = (s.bars - 1) * bb
            s.chords = _fill(prog, s.start_beat, body_beats) if body_beats > 0 else []
            ending = form.get("ending", "hold")
            if ending == "blues" and body_beats > 0:
                # Klassiek blues-slot: chromatisch via bVI7 naar V7, dan de tonica
                last_bar = s.start_beat + body_beats - bb
                s.chords = [tc for tc in s.chords if tc.start < last_bar - 1e-6]
                for tc in s.chords:
                    if tc.start + tc.beats > last_bar:
                        tc.beats = last_bar - tc.start
                bvi = parse_chord_token("VI7" if key_here.minor else "bVI7", key_here)
                v7 = parse_chord_token("V7", key_here)
                s.chords += [TimedChord(last_bar, bb / 2, bvi), TimedChord(last_bar + bb / 2, bb / 2, v7)]
            tonic_tok = ("i" if key_here.minor else "I") + ("9" if ending == "blues" else "")
            s.chords.append(TimedChord(s.start_beat + body_beats, bb, parse_chord_token(tonic_tok, key_here)))
        else:
            s.chords = _fill(prog, s.start_beat, s.bars * bb)

    fade_start = (total - min(fade_bars, outro)) if fade else None
    return Arrangement(plan=plan, sections=sections, total_bars=total, fade_start_bar=fade_start,
                       fade_bars=min(fade_bars, outro) if fade else 0)


def build_preview_arrangement(plan: Plan) -> Arrangement:
    bb = plan.bar_beats
    u = _unit(plan.chorus, bb)
    bars = 12 if u == 12 else 8
    s = Section("chorus", "Refrein (preview)", 0, bars, 0.85, 0.85, bb=bb)
    s.chords = _fill(plan.chorus, 0.0, bars * bb)
    return Arrangement(plan=plan, sections=[s], total_bars=bars, fade_start_bar=None, fade_bars=0)


def chord_chart(arr: Arrangement) -> str:
    """Tekstueel akkoordenoverzicht per sectie (voor Akkoorden.txt)."""
    bb = arr.bar_beats
    p = arr.plan
    lines = [
        f"{p.title or 'Backing track'}",
        f"Toonsoort: {p.key.name} ({p.key.dutch})  |  Tempo: {p.bpm} BPM  |  Maatsoort: {p.meter.name}  |  "
        f"Maten: {arr.total_bars}  |  Genre: {lib.GENRES[p.profile.genre]['label']}"
        + (f"  |  Stijl: {p.feel}" if p.feel else ""),
        "",
    ]
    for s in arr.sections:
        bars_txt = []
        for bar in range(s.bars):
            b0 = (s.start_bar + bar) * bb
            names = [tc.chord.symbol for tc in s.chords if b0 <= tc.start < b0 + bb - 1e-6]
            if not names:
                names = ["%"]
            bars_txt.append(" ".join(names))
        lines.append(f"[{s.label}] maat {s.start_bar + 1}-{s.start_bar + s.bars}")
        for i in range(0, len(bars_txt), 4):
            lines.append("  | " + " | ".join(f"{c:<9}" for c in bars_txt[i:i + 4]) + " |")
        lines.append("")
    return "\n".join(lines)
