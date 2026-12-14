"""Variatie in de akkoordenschema's: bij 'Automatisch' kiest elke seed een ander schema uit een genre-pool.

Alle schema's staan in trapnummers (werken in elke toonsoort). Couplet en refrein zijn in één genre even
lang, zodat de songstructuur klopt (blues: 12 of 8 maten, de rest 4 maten die herhaald worden).
"""
from __future__ import annotations

import random
from typing import Optional

# --------------------------------------------------------------------------- #
# Blues
# --------------------------------------------------------------------------- #
_BLUES12_MAJOR = [
    "I7 - I7 - I7 - I7 - IV7 - IV7 - I7 - I7 - V7 - IV7 - I7 - V7",                     # klassiek, slow change
    "I7 - IV7 - I7 - I7 - IV7 - IV7 - I7 - I7 - V7 - IV7 - I7 - V7",                    # quick change
    "I7 - I7 - I7 - I7 - IV7 - IV7 - I7 - I7 - V7 - V7 - I7 - I7:0.5 - V7:0.5",         # V-V, korte turnaround
    "I9 - IV9 - I9 - I9 - IV9 - IV9 - I9 - I9 - V9 - IV9 - I9 - V7#9",                  # T-Bone-achtige negens
    "I7 - IV7 - I7 - I7 - IV7 - #ivo7 - I7 - VI7 - ii7 - V7 - I7:0.5 - IV7:0.5 - I7:0.5 - V7:0.5",   # jazzy
    "I7 - I7 - I7 - I7 - IV7 - IV7 - I7 - I7 - V7 - IV7 - I7:0.5 - IV7:0.5 - I7:0.5 - V7:0.5",
    "I7 - IV7 - I7 - I7 - IV9 - IV9 - I7 - VI7 - ii7 - V7 - I7 - V7",
]
_BLUES8_MAJOR = [
    "I7 - V7 - IV7 - IV7 - I7 - V7 - I7 - V7",
    "I7 - IV7 - I7 - VI7 - ii7 - V7 - I7 - V7",
    "I7 - I7 - IV7 - IV7 - I7 - V7 - I7:0.5 - IV7:0.5 - I7:0.5 - V7:0.5",
]
_BLUES16_MAJOR = [
    "I7 - I7 - I7 - I7 - IV7 - IV7 - I7 - I7 - V7 - IV7 - I7 - I7 - V7 - IV7 - I7 - V7",          # 12 + 4 maten antwoord
    "I7 - I7 - I7 - I7 - I7 - I7 - I7 - I7 - IV7 - IV7 - I7 - I7 - V7 - IV7 - I7 - V7",          # lang op de I
    "I7 - IV7 - I7 - I7 - IV7 - IV7 - I7 - VI7 - ii7 - V7 - I7 - VI7 - ii7 - V7 - I7 - V7",
]
_BLUES16_MINOR = [
    "i7 - i7 - i7 - i7 - iv7 - iv7 - i7 - i7 - VI7 - V7 - i7 - i7 - VI7 - V7 - i7 - V7",
    "i7 - i7 - i7 - i7 - i7 - i7 - i7 - i7 - iv7 - iv7 - i7 - i7 - VI7 - V7 - i7 - V7",
]
_BLUES_BRIDGE_MAJOR = [
    "IV7:2 - I7:2 - V7:2 - IV7 - V7",
    "IV9:2 - I9:2 - IV9:2 - V7:2",
    "IV7 - IV7 - I7 - VI7 - II7 - II7 - V7 - V7",
    "vi7 - II7 - ii7 - V7 - IV7:2 - V7:2",
]
_BLUES12_MINOR = [
    "i7 - i7 - i7 - i7 - iv7 - iv7 - i7 - i7 - VI7 - V7 - i7 - V7",
    "i7 - iv7 - i7 - i7 - iv7 - iv7 - i7 - i7 - VI7 - V7 - i7 - V7",
    "i9 - iv9 - i9 - i9 - iv9 - iv9 - i9 - i9 - VI7 - V7#9 - i9:0.5 - iv9:0.5 - i9:0.5 - V7#9:0.5",
    "i7 - i7 - i7 - i7 - iv7 - iv7 - i7 - i7 - iiø - V7 - i7:0.5 - iv7:0.5 - i7:0.5 - V7:0.5",
    "i7 - iv7 - i7 - i7 - iv7 - iv7 - i7 - VI7 - iiø - V7 - i7 - V7",
]
_BLUES8_MINOR = [
    "i7 - iv7 - i7 - i7 - VI7 - V7 - i7 - V7",
    "i7 - i7 - iv7 - iv7 - i7 - V7 - i7:0.5 - iv7:0.5 - i7:0.5 - V7:0.5",
]
_BLUES_BRIDGE_MINOR = [
    "iv7:2 - i7:2 - VI7:2 - V7:2",
    "VI7:2 - V7:2 - iv7:2 - V7:2",
    "iv7 - iv7 - VII7 - III7 - VI7 - iiø - V7 - V7",
]

# --------------------------------------------------------------------------- #
# Overige genres: (couplet/refrein-pool, bridge-pool) voor majeur en mineur
# --------------------------------------------------------------------------- #
_POOLS: dict[str, dict[bool, tuple[list[str], list[str]]]] = {
    "pop": {
        False: (["I - V - vi - IV", "I - vi - IV - V", "vi - IV - I - V", "I - IV - vi - V", "I - iii - IV - V",
                 "IV - I - V - vi", "I - V - IV - IV", "ii - IV - I - V", "I - IV - I - V", "IV - V - I - vi"],
                ["vi - IV - I - V", "IV - V - iii - vi", "ii - V - iii - vi", "vi - V - IV - V", "IV - IV - V - V"]),
        True: (["i - VI - III - VII", "i - VII - VI - VII", "VI - VII - i - i", "i - iv - VI - V",
                "i - III - VII - VI", "i - VI - iv - V", "VI - III - VII - i", "i - iv - VII - III"],
               ["iv - VI - III - V", "VI - VII - III - III", "iv - i - VI - V", "VI - iv - VII - V"]),
    },
    "rock": {
        False: (["I - bVII - IV - I", "I - IV - V - IV", "I - V - IV - IV", "I - bIII - IV - I",
                 "IV - I - V - V", "I - IV - bVII - IV", "I - I - IV - V", "vi - IV - I - V"],
                ["IV - V - vi - V", "bVI - bVII - I - I", "vi - IV - V - V", "IV - IV - V - V"]),
        True: (["i - VII - VI - VII", "i - VI - VII - i", "i - i - VI - VII", "i - iv - VI - VII",
                "VI - VII - i - i", "i - VII - iv - i", "i - III - VII - VI", "i - v - VI - VII"],
               ["iv - VI - VII - VII", "VI - III - VII - V", "iv - v - VI - VII", "VI - VII - V - V"]),
    },
    "blues_rock_ballad": {
        False: (["I - V - vi - IV", "I(add9) - IVmaj7 - vi7 - V", "IVmaj7 - I - V - vi", "I - iii - vi - IV",
                 "vi - IV - I - Vsus4:0.5 - V:0.5", "I - IV - ii7 - Vsus4"],
                ["IV - V - iii - vi", "vi - V - IV - V", "ii7 - IV - Vsus4 - V"]),
        True: (["i(add9) - VI - III - VII", "i - VI - VII - i", "i(add9) - iv - VII - III", "VI - VII - i(add9) - i",
                "i - III - VI - VII", "i(add9) - VImaj7 - III(add9) - VIIsus4:0.5 - VII:0.5", "i - iv - VI - V",
                "iv - i - VII - VI"],
               ["iv - VII - III - VI", "VI - VII - III - V", "iv(add9) - VI - VII - V"]),
    },
    "funk": {
        False: (["I9 - I9 - IV9 - IV9", "I7 - IV7 - I7 - IV7", "ii7 - V7 - ii7 - V7", "I9 - bVII9 - I9 - bVII9",
                 "I7:2 - IV9:2"],
                ["IV9:2 - V9:2", "vi7 - ii7 - iii7 - IV9", "bVII9 - IV9 - bVII9 - V7#9"]),
        True: (["i7 - i7 - iv7 - iv7", "i7 - iv7 - i7 - iv7", "i9 - i9 - i9 - IV9", "i7 - VII7 - i7 - VII7",
                "i7:2 - IV7:2", "i9 - iv9 - VII9 - i9"],
               ["VI7 - V7#9 - VI7 - V7#9", "iv7:2 - VII7:2", "IIImaj7 - VImaj7 - iiø - V7#9"]),
    },
    "jazz": {
        False: (["ii7 - V7 - Imaj7 - Imaj7", "Imaj7 - vi7 - ii7 - V7", "iii7 - VI7 - ii7 - V7",
                 "Imaj7 - IV7 - iii7 - VI7", "ii7 - V7 - iii7 - VI7", "Imaj7 - I7 - IVmaj7 - #ivo7"],
                ["iii7 - VI7 - ii7 - V7", "IVmaj7 - iv7 - iii7 - VI7", "II7:2 - V7:2"]),
        True: (["i7 - iv7 - iiø - V7", "iiø - V7 - i7 - i7", "i7 - VI7 - iiø - V7", "i7 - i7 - iv7 - VII7",
                "IIImaj7 - VImaj7 - iiø - V7"],
               ["iv7 - VII7 - IIImaj7 - VImaj7", "VImaj7 - iiø - V7 - i7"]),
    },
    "lofi": {
        False: (["IVmaj7 - iii7 - ii7 - Imaj7", "Imaj7 - vi7 - ii7 - V7", "ii7 - V7 - Imaj7 - vi7",
                 "Imaj9 - IVmaj7 - iii7 - vi9", "IVmaj7 - V7 - iii7 - vi7", "Imaj7 - iii7 - IVmaj7 - iv7"],
                ["IVmaj7 - V - iii7 - vi7", "ii7 - iii7 - IVmaj7 - V7sus4", "vi9 - ii7 - V7 - Imaj7"]),
        True: (["i7 - iv7 - VII7 - IIImaj7", "i9 - VImaj7 - iv7 - V7", "iv7 - VII7 - IIImaj7 - VImaj7",
                "i7 - VImaj7 - IIImaj7 - VII"],
               ["VImaj7 - VII7 - IIImaj7 - V7", "iv9 - i7 - VImaj7 - V7"]),
    },
    "cinematic": {
        False: (["I - V - vi - IV", "I - IV - vi - V", "vi - IV - I - V", "IV - I - V - vi", "I - iii - IV - iv"],
                ["IV - V - vi - vi", "bVI - bVII - I - I", "ii - IV - Vsus4 - V"]),
        True: (["i - VI - III - VII", "VI - III - VII - i", "i - VI - iv - V", "i - VII - VI - V",
                "i - iv - VI - VII", "i - III - iv - VI", "i - VI - i - VII"],
               ["iv - VI - VIIsus4 - VII", "VI - VII - V - V", "iv - VI - V - V"]),
    },
}

# 'Donker': Frygische kleuren, ongeacht het genre
_DARK = (["i - i - bII - i", "i - bII - VII - i", "i - VI - bII - V", "i - iv - bII - i"],
         ["iv - bII - V - V", "VI - bII - V - V"])

# Genres die op 4-maats schema's ook wel met 2 maten per akkoord gespeeld worden (rustiger harmonisch ritme)
_STRETCH_OK = {"pop", "rock", "blues_rock_ballad", "cinematic"}


def _stretch(text: str) -> str:
    """Elk akkoord twee keer zo lang ('i - VI' -> 'i:2 - VI:2')."""
    out = []
    for tok in [t.strip() for t in text.split(" - ")]:
        if ":" in tok:
            name, dur = tok.split(":", 1)
            out.append(f"{name}:{float(dur) * 2:g}")
        else:
            out.append(f"{tok}:2")
    return " - ".join(out)


def _first(text: str) -> str:
    return text.split(" - ")[0].split(":")[0]


def auto_progressions(genre: str, mood: str, minor: bool, bpm: int,
                      rng: random.Random) -> Optional[tuple[str, str, str]]:
    """(couplet, refrein, bridge) voor dit genre/deze toonsoort, gekozen met de seed. None = geen pool."""
    if genre == "blues":
        x = rng.random()
        if x < 0.6:
            pool = _BLUES12_MINOR if minor else _BLUES12_MAJOR
        elif x < 0.8:
            pool = _BLUES16_MINOR if minor else _BLUES16_MAJOR
        else:
            pool = _BLUES8_MINOR if minor else _BLUES8_MAJOR
        verse = rng.choice(pool)
        chorus = rng.choice([p for p in pool if p != verse] or pool)
        bridge = rng.choice(_BLUES_BRIDGE_MINOR if minor else _BLUES_BRIDGE_MAJOR)
        return verse, chorus, bridge

    if mood == "dark" and minor:
        main, bridges = _DARK
    elif genre in _POOLS:
        main, bridges = _POOLS[genre][minor]
    else:
        return None
    verse = rng.choice(main)
    # Refrein: ander schema, liefst ook met een ander beginakkoord
    others = [p for p in main if p != verse and _first(p) != _first(verse)] or [p for p in main if p != verse] or main
    chorus = rng.choice(others)
    bridge = rng.choice(bridges)
    if genre in _STRETCH_OK and bpm >= 108 and rng.random() < 0.35:
        verse, chorus, bridge = _stretch(verse), _stretch(chorus), _stretch(bridge)
    return verse, chorus, bridge


# --------------------------------------------------------------------------- #
# Feel: per seed een andere speelstijl binnen het genre (drums, bas, keys, gitaar, swing)
# --------------------------------------------------------------------------- #
# Elke feel: label, optioneel bpm-bereik, en de profielvelden die hij overschrijft. De eerste is de klassieke.
FEELS: dict[str, list[dict]] = {
    "blues": [
        {"label": "Shuffle"},
        {"label": "Slow blues (12/8)", "bpm": (50, 104), "only44": True, "drum_style": "slow_blues", "bass_style": "slow_blues",
         "guitar_style": "triplet_arp", "keys_style": "triplet_comp", "swing": 0.0},
        {"label": "Rock-'n-roll-blues (recht)", "only44": True, "drum_style": "rock", "bass_style": "blues_shuffle",
         "guitar_style": "blues_shuffle", "keys_style": "comp_offbeat", "swing": 0.0},
        {"label": "Funky blues", "only44": True, "drum_style": "funk", "bass_style": "funk_16", "guitar_style": "funk_chops",
         "keys_style": "funk_stabs", "swing": 0.12},
        {"label": "Jump blues (swing)", "bpm": (96, 180), "drum_style": "jazz_swing", "bass_style": "walking",
         "guitar_style": "jazz_quarters", "keys_style": "jazz_comp", "swing": 1.0},
        {"label": "Blues-rock (zwaar)", "drum_style": "rock", "bass_style": "root_fifth", "guitar_style": "power_8",
         "keys_style": "pad_sustain", "swing": 0.0, "programs": {"keys": 16}},
    ],
    "rock": [
        {"label": "Rock (rechte achtsten)"},
        {"label": "Rock-shuffle", "drum_style": "shuffle", "bass_style": "eighth_drive", "swing": 0.6},
        {"label": "Half-time rock", "drum_style": "ballad", "bass_style": "root_long", "guitar_style": "strum_8",
         "programs": {"guitar": 29}},
        {"label": "Arpeggio-rock", "guitar_style": "arpeggio", "bass_style": "root_fifth", "keys_style": "ballad_arp"},
    ],
    "pop": [
        {"label": "Pop (slaggitaar)"},
        {"label": "Pop-funk", "only44": True, "drum_style": "funk", "bass_style": "funk_16", "guitar_style": "funk_chops",
         "programs": {"guitar": 27}, "swing": 0.1},
        {"label": "Pianopop", "keys_style": "ballad_arp", "guitar_style": "arpeggio", "bass_style": "root_long",
         "programs": {"keys": 0, "guitar": 27}},
        {"label": "Synthpop", "keys_style": "pad_sustain", "guitar_style": "arpeggio", "bass_style": "eighth_drive",
         "programs": {"keys": 81, "guitar": 27}},
    ],
    "blues_rock_ballad": [
        {"label": "Ballad met arpeggio's"},
        {"label": "Ballad met slaggitaar", "guitar_style": "strum_8", "keys_style": "pad_sustain",
         "programs": {"guitar": 25}},
        {"label": "Slow blues-ballad (12/8)", "only44": True, "drum_style": "slow_blues", "bass_style": "root_long",
         "guitar_style": "triplet_arp", "keys_style": "triplet_comp"},
    ],
    "funk": [
        {"label": "Funk"},
        {"label": "Funk, geswingd", "swing": 0.45},
        {"label": "Lo-fi funk", "drum_style": "lofi", "keys_style": "rhodes_lofi"},
    ],
    "jazz": [
        {"label": "Jazz swing"},
        {"label": "Jazz 2-feel", "bass_style": "root_fifth", "guitar_style": "jazz_quarters"},
        {"label": "Latin jazz", "drum_style": "pop", "perc_style": "latin_clave", "swing": 0.0,
         "bass_style": "root_fifth", "guitar_style": "arpeggio", "keys_style": "comp_offbeat"},
    ],
    "lofi": [
        {"label": "Lo-fi"},
        {"label": "Lo-fi met arpeggio's", "guitar_style": "arpeggio", "keys_style": "pad_sustain"},
        {"label": "Jazzy lo-fi", "keys_style": "jazz_comp", "bass_style": "walking", "swing": 0.7},
    ],
    "cinematic": [
        {"label": "Cinematic"},
        {"label": "Cinematic drive", "bass_style": "eighth_drive", "guitar_style": "arpeggio", "keys_style": "ballad_arp"},
        {"label": "Ambient", "drum_style": "ballad", "guitar_style": "clean_arp_delay", "keys_style": "pad_sustain"},
    ],
}

_FEEL_FIELDS = ("drum_style", "bass_style", "keys_style", "guitar_style", "perc_style", "swing")


def pick_feel(genre: str, bpm: int, rng: random.Random, meter: str = "4/4") -> Optional[dict]:
    options = [f for f in FEELS.get(genre, []) if f.get("bpm", (0, 999))[0] <= bpm <= f.get("bpm", (0, 999))[1]
               and not (meter != "4/4" and f.get("only44"))]
    return rng.choice(options) if options else None


def apply_feel(profile, feel: dict) -> None:
    """Schrijft de feel in het (gekopieerde) muziekprofiel."""
    for k in _FEEL_FIELDS:
        if k in feel:
            setattr(profile, k, feel[k])
    if "programs" in feel:
        profile.programs = {**profile.programs, **feel["programs"]}


# --------------------------------------------------------------------------- #
# Maatsoort, vorm en 'Verras me' (albummodus)
# --------------------------------------------------------------------------- #
# Kansen per genre. 6/8 alleen bij een rustig gevoeld tempo (anders wordt het een sprint).
METER_WEIGHTS: dict[str, dict[str, float]] = {
    "blues": {"4/4": 0.72, "3/4": 0.14, "6/8": 0.14},
    "blues_rock_ballad": {"4/4": 0.55, "6/8": 0.3, "3/4": 0.15},
    "pop": {"4/4": 0.8, "3/4": 0.1, "6/8": 0.1},
    "rock": {"4/4": 0.78, "6/8": 0.1, "3/4": 0.07, "5/4": 0.05},
    "funk": {"4/4": 0.9, "5/4": 0.1},
    "jazz": {"4/4": 0.65, "3/4": 0.25, "5/4": 0.1},
    "lofi": {"4/4": 0.82, "3/4": 0.12, "6/8": 0.06},
    "cinematic": {"4/4": 0.5, "3/4": 0.15, "6/8": 0.2, "5/4": 0.15},
}
SIX_EIGHT_MAX_BPM = 92


def pick_meter(genre: str, bpm: int, rng: random.Random) -> str:
    w = dict(METER_WEIGHTS.get(genre, {"4/4": 1.0}))
    if bpm > SIX_EIGHT_MAX_BPM:
        w.pop("6/8", None)
    names = list(w)
    return rng.choices(names, [w[n] for n in names])[0]


_PRE = {False: (["ii - IV - V - V", "IV - V - IV - V", "vi - IV - ii - Vsus4", "IV - IV - V - V", "iii - vi - IV - V"],
                ["IV - V", "ii - V", "IV - Vsus4"]),
        True: (["iv - VI - VII - VII", "VI - VII - VI - VII", "iv - iv - V - V", "VI - iv - VII - V"],
               ["VI - VII", "iv - V", "VI - V"])}

# Hoe vaak een vormelement voorkomt, per genre
_FORM = {
    #               pre-chorus  stop-time  breakdown  modulatie
    "blues":             (0.0,  0.45, 0.35, 0.05),
    "rock":              (0.4,  0.3,  0.3,  0.15),
    "pop":               (0.6,  0.1,  0.35, 0.35),
    "blues_rock_ballad": (0.35, 0.1,  0.35, 0.25),
    "funk":              (0.15, 0.5,  0.45, 0.0),
    "jazz":              (0.0,  0.35, 0.2,  0.1),
    "lofi":              (0.0,  0.1,  0.4,  0.0),
    "cinematic":         (0.4,  0.15, 0.45, 0.3),
}
INTRO_TYPES = {
    "blues": ["band", "turnaround", "turnaround", "guitar", "drums", "keys"],
    "jazz": ["band", "turnaround", "keys", "drums"],
    "funk": ["band", "drums", "guitar", "keys"],
    "rock": ["band", "guitar", "drums", "band"],
    "pop": ["band", "keys", "guitar", "drums"],
}
ENDINGS = {"blues": ["blues", "blues", "stabs", "hold"], "jazz": ["blues", "stabs", "hold"],
           "funk": ["stabs", "hold"], "rock": ["stabs", "hold", "hold"]}


def pick_form(genre: str, minor: bool, rng: random.Random) -> dict:
    pre_p, stop_p, brk_p, mod_p = _FORM.get(genre, (0.3, 0.15, 0.3, 0.15))
    form = {
        "pre": None, "pre2": None,
        "stop": rng.random() < stop_p,
        "breakdown": rng.random() < brk_p,
        "modulate": rng.choice([1, 2]) if rng.random() < mod_p else 0,
        "intro": rng.choice(INTRO_TYPES.get(genre, ["band", "band", "keys", "guitar"])),
        "ending": rng.choice(ENDINGS.get(genre, ["hold", "hold", "stabs"])),
    }
    if rng.random() < pre_p:
        four, two = _PRE[minor]
        form["pre"], form["pre2"] = rng.choice(four), rng.choice(two)
    return form


# 'Verras me': per nummer zelf sfeer, toonsoort en tempo kiezen, passend bij het genre
SURPRISE: dict[str, dict] = {
    "blues": {"moods": ["sad", "sad", "happy", "energetic", "dark", "calm"],
              "major": ["E", "A", "G", "C", "D", "Bb", "F", "B"], "minor": ["Am", "Em", "Dm", "Gm", "Cm", "Bm", "F#m"],
              "tempi": [(56, 72), (74, 92), (94, 116), (120, 150)]},
    "blues_rock_ballad": {"moods": ["sad", "sad", "epic", "calm", "dark"],
                          "major": ["G", "D", "C", "A", "E", "F"], "minor": ["Am", "Em", "Dm", "Bm", "Gm", "C#m"],
                          "tempi": [(56, 68), (66, 80), (78, 92)]},
    "rock": {"moods": ["energetic", "energetic", "dark", "epic", "happy", "sad"],
             "major": ["E", "A", "D", "G", "C"], "minor": ["Em", "Am", "Dm", "F#m", "Bm", "C#m"],
             "tempi": [(84, 104), (106, 128), (130, 160)]},
    "pop": {"moods": ["happy", "happy", "sad", "calm", "energetic", "epic"],
            "major": ["C", "G", "D", "A", "E", "F", "Bb", "Eb"], "minor": ["Am", "Em", "Dm", "Bm", "F#m", "Cm"],
            "tempi": [(72, 92), (96, 116), (118, 132)]},
    "funk": {"moods": ["happy", "energetic", "dark", "calm"],
             "major": ["E", "G", "A", "C", "D", "F"], "minor": ["Em", "Am", "Dm", "Gm", "Cm", "F#m"],
             "tempi": [(88, 100), (100, 112), (112, 124)]},
    "jazz": {"moods": ["calm", "happy", "sad", "dark"],
             "major": ["F", "Bb", "Eb", "C", "G", "Ab", "D"], "minor": ["Cm", "Dm", "Gm", "Fm", "Am"],
             "tempi": [(60, 84), (100, 140), (150, 180)]},
    "lofi": {"moods": ["calm", "calm", "sad", "happy"],
             "major": ["F", "C", "Eb", "Ab", "D", "G"], "minor": ["Am", "Dm", "Cm", "Fm", "Em"],
             "tempi": [(66, 78), (78, 90)]},
    "cinematic": {"moods": ["epic", "dark", "sad", "calm"],
                  "major": ["C", "D", "Eb", "F", "Ab"], "minor": ["Dm", "Cm", "Em", "Am", "Fm", "Bbm"],
                  "tempi": [(56, 70), (70, 90), (92, 120)]},
}
_MINOR_MOODS = {"sad", "dark", "epic", "energetic"}


def surprise(genre: str, rng: random.Random) -> tuple[str, str, str, int]:
    """(sfeer, toonsoort, maatsoort, tempo) voor één nummer."""
    cfg = SURPRISE.get(genre, SURPRISE["pop"])
    mood = rng.choice(cfg["moods"])
    minor = mood in _MINOR_MOODS if rng.random() < 0.85 else mood not in _MINOR_MOODS
    key = rng.choice(cfg["minor"] if minor else cfg["major"])
    lo, hi = rng.choice(cfg["tempi"])
    meter = pick_meter(genre, (lo + hi) // 2, rng)
    if meter == "6/8":
        lo, hi = 48, 76                    # gepunte kwart
    bpm = rng.randint(lo, hi)
    return mood, key, meter, bpm
