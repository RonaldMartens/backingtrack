"""Pydantic-modellen voor de REST API (ook bruikbaar als contract voor een iOS-client)."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class MusicProfile(BaseModel):
    title: str = ""
    source: Literal["library", "claude", "heuristic", "mood"] = "mood"
    genre: str
    mood: str
    bpm: int = Field(ge=50, le=180)
    key: str
    verse: str
    chorus: str
    bridge: str
    drum_style: str
    bass_style: str
    keys_style: str
    guitar_style: str
    pad_style: str
    perc_style: str = "none"          # aparte percussie; "none" = geen (ook voor oudere nummers)
    velocity: int = Field(85, ge=30, le=127)
    swing: float = Field(0.0, ge=0.0, le=1.0)
    color: int = Field(0, ge=0, le=2)
    programs: dict[str, int] = Field(default_factory=dict)
    description: str = ""


class AnalyzeRequest(BaseModel):
    reference: str = Field(min_length=1, max_length=200)
    api_key: Optional[str] = None
    use_claude: bool = True


class AnalyzeResponse(BaseModel):
    profile: MusicProfile
    source: str
    matched: Optional[str] = None
    confidence: float = 0.0
    message: str = ""


class Instruments(BaseModel):
    drums: bool = True
    bass: bool = True
    keys: bool = True
    guitar: bool = True
    pad: bool = True
    percussion: bool = True
    organ: bool = False               # Hammond (nieuw; oudere sessies hebben geen orgel)


class SoloSpec(BaseModel):
    """Eén gitaarsolo als nieuw deel, ingevoegd ná een deel van de basisstructuur."""
    after: int = Field(ge=0)                       # index in de basisstructuur (zonder ingevoegde solo's)
    bars: int = Field(8, ge=2, le=32)
    style: Literal["auto", "melodisch", "bluesy", "virtuoos"] = "auto"
    tone: Literal["auto", "overdrive", "distortion", "clean", "jazz"] = "auto"
    chords: Literal["verse", "chorus", "bridge"] = "verse"   # over welke akkoorden de solo gaat


class SoloRequest(BaseModel):
    solos: list[SoloSpec] = Field(default_factory=list, max_length=8)
    seed: Optional[int] = None                     # leeg = elke keer een nieuwe variant


class EffectSpec(BaseModel):
    """Eén geluidseffect op een plek in het nummer: deel (b<n> = basisdeel, s<n> = solo), maat en tel daarin."""
    effect: str = Field(max_length=400)
    section: str = Field(pattern=r"^[bs]\d{1,3}$")
    bar: int = Field(0, ge=0, le=64)                   # maat binnen het deel (0 = eerste maat)
    beat: float = Field(0, ge=0, le=5.75)              # tel binnen de maat (0 = tel 1; 5/4 heeft er 5)
    anchor: Optional[Literal["start", "end"]] = None   # None = standaard van het effect
    gain_db: float = Field(0, ge=-30, le=12)
    pan: float = Field(0, ge=-1, le=1)
    bars: Optional[float] = Field(None, ge=0.25, le=64)   # lengte in maten (doorlopende effecten, risers)


class EffectsRequest(BaseModel):
    effects: list[EffectSpec] = Field(default_factory=list, max_length=64)


class GenerateRequest(BaseModel):
    reference: Optional[str] = None
    profile: Optional[MusicProfile] = None
    mood: str = "sad"
    genre: str = "auto"
    key: str = "auto"
    progression_mode: Literal["auto", "preset", "custom"] = "auto"
    progression_preset: Optional[str] = None
    progression_custom: Optional[str] = None
    bpm: int = Field(90, ge=40, le=180)
    meter: Literal["auto", "4/4", "3/4", "6/8", "5/4"] = "auto"   # auto = wisselend per nummer (meestal 4/4)
    surprise: bool = False            # 'Verras me': sfeer, toonsoort, tempo en maatsoort per nummer zelf kiezen
    variety: int = 3                  # versie van de variatie-engine (oude sessies: 0 = zoals ze gemaakt zijn)
    duration_seconds: int = Field(240, ge=60, le=600)
    song_name: Optional[str] = Field(None, max_length=80)   # eigen naam van het nummer (optioneel)
    intro: bool = True
    bridge: bool = True
    fade_outro: bool = True
    fade_bars: int = Field(8, ge=4, le=8)
    instruments: Instruments = Field(default_factory=Instruments)
    perc_style: str = "auto"          # "auto" = uit profiel/genre, anders een PERC_STYLES-waarde of "none"
    bass_sound: str = "auto"          # basklank (sounds.BASS_SOUNDS) of "auto" = per nummer wisselend
    organ_sound: str = "auto"         # Hammond-registratie (sounds.ORGAN_SOUNDS) of "auto"
    formats: list[Literal["wav", "aiff"]] = Field(default_factory=lambda: ["wav"])
    seed: Optional[int] = None
    humanize: bool = True
    solos: list[SoloSpec] = Field(default_factory=list, max_length=8)   # ingevoegde gitaarsolo's
    solo_seed: Optional[int] = None
    effects: list[EffectSpec] = Field(default_factory=list, max_length=64)   # geluidseffecten


class SectionInfo(BaseModel):
    name: str
    label: str
    start_bar: int
    bars: int
    energy: float
    chords: list[str]
    base_index: Optional[int] = None    # positie in de basisstructuur (None = ingevoegde solo)
    solo: Optional[int] = None          # solonummer bij een ingevoegde gitaarsolo
    bb: float = 4.0                     # maatlengte in kwarten (3/4 en 6/8: 3, 5/4: 5)


class FileInfo(BaseModel):
    name: str
    kind: str
    instrument: Optional[str] = None
    size: int
    url: str


class SessionResult(BaseModel):
    id: str
    folder: str
    path: str
    created: str
    title: str
    genre: str
    mood: str
    key: str
    bpm: int
    bars: int
    duration_seconds: float
    requested_seconds: int
    seed: int
    fade_outro: bool
    bridge: bool
    sections: list[SectionInfo]
    files: list[FileInfo]
    mix_url: Optional[str] = None
    zip_url: str
    audio_rendered: bool
    warnings: list[str] = Field(default_factory=list)
    style_note: str = ""        # gekozen speelstijl + akkoordenschema (voor de statusregel)
    meter: str = "4/4"
    profile: MusicProfile
    solos: list[dict] = Field(default_factory=list)
    mix_solo_url: Optional[str] = None
    effects: list[dict] = Field(default_factory=list)   # geplaatste geluidseffecten
    mix_fx_url: Optional[str] = None
    mode: str = "backing"                               # "backing" of "meditation"
    meditation: dict = Field(default_factory=dict)      # samenvatting van een meditatiesessie


class PreviewResult(BaseModel):
    url: Optional[str]
    bars: int
    seconds: float
    audio_rendered: bool
    warnings: list[str] = Field(default_factory=list)
    style_note: str = ""        # gekozen speelstijl + akkoordenschema (voor de statusregel)
    meter: str = "4/4"
