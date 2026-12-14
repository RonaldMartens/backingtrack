"""Klankcatalogus: basklanken en Hammond-registraties, en welke er per genre en per seed gekozen worden.

Elke klank = een bronprogramma uit de SoundFont (General MIDI, soms een GS-variatiebank)
plus een eigen toonketen in tone_fx.py (versterker, EQ, compressie, Leslie).
"""
from __future__ import annotations

import random
from typing import Optional

# --------------------------------------------------------------------------- #
# Bas
#   program/bank: bron in de SoundFont
#   tone: toonketen in tone_fx.BASS_TONES
#   art: articulatie (1.0 = legato, lager = korter afgedempt, zoals palm-mute of 'thump')
# --------------------------------------------------------------------------- #
BASS_SOUNDS: dict[str, dict] = {
    "vintage":   {"label": "Vintage P-bas (flatwounds)", "program": 33, "bank": 0, "tone": "vintage", "art": 0.85},
    "motown":    {"label": "Motown-thump (afgedempt)", "program": 33, "bank": 0, "tone": "thump", "art": 0.5},
    "round":     {"label": "Ronde vingerbas", "program": 33, "bank": 0, "tone": "round", "art": 0.95},
    "modern":    {"label": "Moderne Jazz Bass (DI)", "program": 33, "bank": 0, "tone": "modern", "art": 0.9},
    "pick":      {"label": "Plectrumbas met punch", "program": 34, "bank": 0, "tone": "pick", "art": 0.8},
    "grit":      {"label": "Buizenversterker met grit", "program": 34, "bank": 0, "tone": "grit", "art": 0.9},
    "fuzz":      {"label": "Fuzzbas", "program": 34, "bank": 0, "tone": "fuzz", "art": 0.95},
    "upright":   {"label": "Contrabas", "program": 32, "bank": 0, "tone": "upright", "art": 0.75},
    "fretless":  {"label": "Fretless", "program": 35, "bank": 0, "tone": "fretless", "art": 1.0},
    "slap":      {"label": "Slapbas", "program": 36, "bank": 0, "tone": "slap", "art": 0.6},
    "synth":     {"label": "Analoge synthbas", "program": 38, "bank": 0, "tone": "synth", "art": 0.85},
    "synth_fm":  {"label": "FM-synthbas", "program": 39, "bank": 8, "tone": "synth", "art": 0.8},
    "acid":      {"label": "Acid-synthbas", "program": 38, "bank": 8, "tone": "synth_drive", "art": 0.6},
}

BASS_POOLS: dict[str, list[str]] = {
    "blues": ["vintage", "vintage", "round", "grit", "pick", "motown", "upright"],
    "rock": ["pick", "pick", "grit", "grit", "fuzz", "vintage", "modern"],
    "pop": ["modern", "round", "motown", "pick", "synth", "vintage"],
    "funk": ["slap", "slap", "modern", "synth", "synth_fm", "round", "acid"],
    "jazz": ["upright", "upright", "upright", "fretless", "round"],
    "lofi": ["vintage", "motown", "upright", "synth", "round"],
    "cinematic": ["synth", "round", "fretless", "synth_fm", "vintage"],
    "blues_rock_ballad": ["vintage", "round", "fretless", "grit", "motown"],
}
# Bij een referentieprofiel blijft het programma van de referentie; alleen de toon varieert
_BY_PROGRAM = {32: ["upright"], 33: ["round", "vintage", "modern"], 34: ["pick", "grit"], 35: ["fretless"],
               36: ["slap"], 37: ["slap"], 38: ["synth"], 39: ["synth"]}


_HEAVY_BASS = {"pick", "grit", "fuzz", "vintage", "modern"}
_UPRIGHT_OK = {"walking", "blues_shuffle", "slow_blues", "root_long", "root_fifth", "lofi"}


def heavy(guitar_style: str, bass_style: str) -> bool:
    return guitar_style == "power_8" or bass_style == "eighth_drive"


def pick_bass(genre: str, bass_style: str, program: int, own_style: bool, rng: random.Random,
              guitar_style: str = "") -> Optional[str]:
    if not own_style:
        opts = _BY_PROGRAM.get(program)
        return rng.choice(opts) if opts else None
    pool = list(BASS_POOLS.get(genre, ["round", "vintage", "modern", "pick"]))
    if bass_style == "walking":
        pool += ["upright", "upright", "round"]
    if bass_style in ("funk_16",):
        pool += ["slap", "modern"]
    if bass_style not in _UPRIGHT_OK:
        pool = [b for b in pool if b != "upright"] or pool
    if heavy(guitar_style, bass_style):          # zware rock/blues-rock: geen contrabas of fretless
        pool = [b for b in pool if b in _HEAVY_BASS] + ["grit", "pick"]
    return rng.choice(pool)


# --------------------------------------------------------------------------- #
# Hammond
#   layers: extra bronnen bovenop de hoofdklank (program, bank, transpositie, niveau) – 'dikker'
#   drive: voorversterker-overdrive (1 = clean)   leslie: slow | fast | switch | chorus (C3-vibrato)
#   play: speelwijze in gen_organ
# --------------------------------------------------------------------------- #
ORGAN_SOUNDS: dict[str, dict] = {
    # drawbars: 16' 5⅓' 8' | 4' 2⅔' 2' | 1⅗' 1⅓' 1'   perc: "" | "2nd" | "3rd"
    "ambient":  {"label": "Ambient swell (00 5320 000)", "drawbars": "005320000", "perc": "",
                 "drive": 1.3, "leslie": "slow", "play": "swell_long", "room": 0.45, "level": 0.85},
    "chorale":  {"label": "Koraal met C3-chorus (00 8400 000)", "drawbars": "008400000", "perc": "",
                 "drive": 1.4, "leslie": "chorus", "play": "pad", "room": 0.3, "level": 0.85},
    "swell":    {"label": "Gospel-swell (88 8800 000)", "drawbars": "888800000", "perc": "",
                 "drive": 2.0, "leslie": "switch_soft", "play": "swell", "room": 0.28, "level": 0.95},
    "jazz":     {"label": "Jazz-trio, percussie 3e (88 8000 000)", "drawbars": "888000000", "perc": "3rd",
                 "drive": 1.8, "leslie": "switch", "play": "comp_jazz", "room": 0.2, "level": 1.4},
    "soul":     {"label": "Soul-bed (88 6800 000)", "drawbars": "886800000", "perc": "",
                 "drive": 3.0, "leslie": "switch", "play": "hold", "room": 0.22, "level": 1.0},
    "stabs":    {"label": "Soul-stabs, percussie 2e (80 8000 008)", "drawbars": "808000008", "perc": "2nd",
                 "drive": 3.0, "leslie": "switch_soft", "play": "stabs", "room": 0.18, "level": 1.4},
    "growl":    {"label": "Bluesy grom (88 8600 000)", "drawbars": "888600000", "perc": "",
                 "drive": 6.0, "leslie": "switch", "play": "shuffle", "room": 0.2, "level": 1.0},
    "shout":    {"label": "Gospel-shout (88 8800 888)", "drawbars": "888800888", "perc": "",
                 "drive": 7.0, "leslie": "fast", "play": "gospel", "room": 0.22, "level": 0.9},
    "rock":     {"label": "Rock-crunch (88 8800 000)", "drawbars": "888800000", "perc": "",
                 "drive": 14.0, "leslie": "switch", "play": "rock", "room": 0.18, "level": 0.85},
    "ultra":    {"label": "Ultra vet – alle drawbars open (88 8888 888)", "drawbars": "888888888", "perc": "",
                 "drive": 30.0, "leslie": "fast_live", "play": "rock", "room": 0.2, "level": 0.8},
}
# Hoe een organist met deze registratie speelt:
# full = drawbars die hij in de luide delen uittrekt; idiom = woordenschat voor fills/shakes/aanloopakkoorden.
_ORGAN_STYLE = {
    "ambient": ("", "soft"), "chorale": ("008600000", "soft"), "swell": ("888808008", "gospel"),
    "jazz": ("888800008", "jazz"), "soul": ("888800008", "soul"), "stabs": ("888000008", "soul"),
    "growl": ("888888000", "blues"), "shout": ("888888888", "gospel"), "rock": ("888888888", "blues"),
    "ultra": ("", "blues"),
}
for _k, (_full, _idiom) in _ORGAN_STYLE.items():
    ORGAN_SOUNDS[_k].setdefault("full", _full)
    ORGAN_SOUNDS[_k].setdefault("idiom", _idiom)
for _s in ORGAN_SOUNDS.values():        # bron voor de MIDI-export (Logic) en als terugval zonder eigen synthese
    _s.setdefault("program", 17 if _s["perc"] else 18 if _s["drive"] >= 10 else 16)
    _s.setdefault("bank", 0)
    _s.setdefault("layers", [])
ORGAN_ORDER = ["ambient", "chorale", "swell", "jazz", "soul", "stabs", "growl", "shout", "rock", "ultra"]

ORGAN_POOLS: dict[str, list[str]] = {
    "blues": ["swell", "soul", "growl", "growl", "shout", "rock", "jazz", "ultra", "chorale"],
    "rock": ["rock", "rock", "ultra", "ultra", "growl", "soul", "swell"],
    "pop": ["swell", "chorale", "soul", "ambient", "stabs"],
    "funk": ["stabs", "stabs", "jazz", "shout", "growl", "soul"],
    "jazz": ["jazz", "jazz", "chorale", "soul", "swell"],
    "lofi": ["chorale", "ambient", "jazz", "soul"],
    "cinematic": ["ambient", "ambient", "chorale", "swell"],
    "blues_rock_ballad": ["swell", "soul", "ambient", "ultra", "growl", "chorale"],
}


def pick_organ(genre: str, rng: random.Random, guitar_style: str = "", bass_style: str = "") -> str:
    pool = list(ORGAN_POOLS.get(genre, ["swell", "soul", "chorale", "growl", "rock"]))
    if heavy(guitar_style, bass_style):
        pool = [o for o in pool if o in ("rock", "ultra", "growl", "shout", "soul")] + ["rock", "ultra"]
    return rng.choice(pool)


def options() -> dict:
    return {"bass": [{"value": k, "label": v["label"]} for k, v in BASS_SOUNDS.items()],
            "organ": [{"value": k, "label": ORGAN_SOUNDS[k]["label"]} for k in ORGAN_ORDER]}
