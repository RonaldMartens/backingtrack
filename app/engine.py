"""Orkestratie: instellingen -> arrangement -> MIDI -> audio -> sessiemap."""
from __future__ import annotations

import dataclasses
import random
import shutil
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np

from . import library as lib
from . import guitar_fx, hammond, meter as meters, renderer, sfx, storage, tone_fx
from .sounds import BASS_SOUNDS, ORGAN_SOUNDS
from .arranger import Arrangement, build_arrangement, build_preview_arrangement, chord_chart, resolve_plan
from .config import PREVIEW_DIR, find_afconvert, find_fluidsynth, find_soundfont
from .generators import Note, TrackData, generate_tracks
from .midi_writer import write_full, write_stem
from .models import EffectsRequest, FileInfo, GenerateRequest, PreviewResult, SessionResult, SoloRequest
from .solo import TONES, auto_style, auto_tone, solo_track
from .theory import parse_key

INSTRUMENT_META = {i["id"]: i for i in lib.INSTRUMENTS}
TAIL_SECONDS = 3.5   # galmstaart na een strak slotakkoord


def _selected(req: GenerateRequest) -> list[str]:
    sel = [k for k, v in req.instruments.model_dump().items() if v]
    if not sel:
        raise ValueError("Kies minimaal één instrument.")
    return sel


def _require_tracks(tracks: list) -> None:
    if not tracks:
        raise ValueError("Er valt niets te spelen: alleen percussie gekozen, maar de percussiestijl staat op 'Geen'.")


def _timing(arr: Arrangement, fade: bool) -> tuple[float, Optional[float], Optional[float]]:
    """(totale lengte in s, fade-start in s, fade-einde in s)."""
    spb = arr.seconds_per_beat
    end = arr.total_beats * spb
    if fade and arr.fade_start_bar is not None:
        return end, arr.fade_start_bar * arr.bar_beats * spb, end
    return end + TAIL_SECONDS, None, None


def _render_tracks(tracks: list[TrackData], arr: Arrangement, work: Path, fade: bool,
                   warnings: list[str]) -> dict[str, np.ndarray]:
    fs, sf2 = find_fluidsynth(), find_soundfont()
    if not fs:
        warnings.append("FluidSynth niet gevonden – alleen MIDI geëxporteerd (brew install fluid-synth).")
        return {}
    if not sf2:
        warnings.append("Geen SoundFont (.sf2) gevonden – alleen MIDI geëxporteerd. Zie README.")
        return {}
    work.mkdir(parents=True, exist_ok=True)
    length_s, f_start, f_end = _timing(arr, fade)
    n_samples = int(length_s * renderer.SAMPLE_RATE)
    tail_beats = TAIL_SECONDS / arr.seconds_per_beat + 1

    def render(track: TrackData, name: str) -> np.ndarray:
        mid = work / f"{name}.mid"
        wav = work / f"{name}.wav"
        # Render-MIDI zonder CC11-fade: de fade wordt sample-nauwkeurig op de audio gezet.
        write_stem(track, arr, mid, with_fade=False, tail_beats=tail_beats)
        renderer.render_midi(fs, sf2, mid, wav)
        return renderer.fit_length(renderer.load(wav), n_samples)

    def one(track: TrackData) -> tuple[str, Optional[np.ndarray], Optional[str]]:
        try:
            if track.amp:
                audio = _render_guitar(track, render, arr.seconds_per_beat)
            elif track.fx:
                audio = _render_tone(track, render, arr.seconds_per_beat)
            else:
                audio = render(track, track.id)
            audio = renderer.apply_fade(audio, f_start, f_end)
            return track.id, renderer.protect_clip(audio), None
        except renderer.RenderError as e:
            return track.id, None, str(e)

    out: dict[str, np.ndarray] = {}
    with ThreadPoolExecutor(max_workers=min(4, len(tracks))) as pool:
        for tid, audio, err in pool.map(one, tracks):
            if err:
                warnings.append(f"{tid}: {err}")
            elif audio is not None:
                out[tid] = audio
    shutil.rmtree(work, ignore_errors=True)
    return out


def _second_take(track: TrackData) -> list[Note]:
    """Tweede 'opname' van dezelfde partij: net iets anders getimed en aangeslagen, zoals een echte dubbeltake."""
    rng = random.Random(f"{track.id}-take2-{len(track.notes)}")
    out = []
    for n in track.notes:
        tick = max(0, n.tick + int(rng.gauss(0, 7)))
        out.append(Note(tick, n.dur, n.pitch, int(max(1, min(127, n.vel + rng.gauss(0, 6))))))
    return out


def _render_guitar(track: TrackData, render, spb: float) -> np.ndarray:
    """Gitaar clean en droog renderen en door de versterker-/speakerkastsimulatie sturen."""
    clean = dataclasses.replace(track, program=guitar_fx.render_program(track.amp, track.program),
                                reverb=0, chorus=0, pan=64)
    takes = [render(clean, track.id)]
    if track.double:
        takes.append(render(dataclasses.replace(clean, notes=_second_take(track)), f"{track.id}_b"))
    delay_s = track.delay_beats * spb if track.delay_beats else None
    return guitar_fx.process(takes, track.amp, pan=(track.pan - 64) / 63.0, delay_s=delay_s)


def _render_tone(track: TrackData, render, spb: float) -> np.ndarray:
    """Bas en orgel droog renderen en door hun eigen toonketen sturen (versterker, Leslie ...)."""
    fx = track.fx or {}
    dry = dataclasses.replace(track, reverb=0, chorus=0, pan=64, fx=None)
    pan = (track.pan - 64) / 63.0
    if fx.get("kind") == "bass":
        return tone_fx.process_bass(render(dry, track.id), fx["tone"], pan=pan)
    ref = render(dry, track.id)            # General-MIDI-orgel: alleen nog als niveaureferentie
    sched = [(b * spb, f) for b, f in fx.get("schedule_beats") or []]
    source = None
    if fx.get("drawbars"):
        source = hammond.render(track.notes, spb, len(ref), track.expression, fx["drawbars"],
                                fx.get("perc", ""), fx.get("perc_fast", True))
        if fx.get("full") and fx.get("full_beats"):
            # de organist trekt in de luide delen drawbars uit: tweede registratie, met een korte 'trek'-overgang
            full = hammond.render(track.notes, spb, len(ref), track.expression, fx["full"],
                                  fx.get("perc", ""), fx.get("perc_fast", True))
            from .config import SAMPLE_RATE as SR
            mask = np.zeros(len(source), np.float32)
            for a, z in fx["full_beats"]:
                mask[max(0, int(a * spb * SR)):max(0, int(z * spb * SR))] = 1.0
            ramp = int(0.35 * SR)
            k = np.ones(ramp, np.float32) / ramp
            mask = np.convolve(mask, k, mode="same")[:len(source)]
            source = source * (1 - mask) + full[:len(source)] * mask
    return tone_fx.process_organ([ref], {**fx, "schedule": sched}, pan=pan, source=source)


def _style_note(plan, preview: bool = False, arr: Optional[Arrangement] = None,
                instruments: Optional[list] = None) -> str:
    """Korte uitleg voor de statusregel: welke speelstijl en welke akkoorden er deze keer gekozen zijn."""
    parts = []
    if plan.feel:
        parts.append(f"Stijl: {plan.feel}")
    parts.append(f"{plan.meter.name} · {plan.key.name} · {plan.bpm} BPM")
    labels = " ".join(s.label for s in arr.sections) if arr else ""
    extras = [name for name, word in (("stop-time", "stop-time"), ("breakdown", "Breakdown"), ("pre-chorus", "Pre-chorus"),
                                      ("modulatie", "(+"), ("turnaround-intro", "turnaround"),
                                      ("gitaar-intro", "Intro (gitaar)"), ("drum-intro", "Intro (drums)"),
                                      ("keys-intro", "Intro (keys)")) if word in labels]
    if extras and not preview:
        parts.append("Vorm: " + ", ".join(extras))
    prog = plan.chorus if preview else plan.verse
    names = []
    for ev in prog:
        if not names or names[-1] != ev.chord.symbol:
            names.append(ev.chord.symbol)
    parts.append(("Refrein: " if preview else "Couplet: ") + " – ".join(names[:12]))
    sounds = getattr(plan, "sounds", None) or {}
    inst = set(instruments or [])
    if "bass" in inst and sounds.get("bass") in BASS_SOUNDS:
        parts.append("Bas: " + BASS_SOUNDS[sounds["bass"]]["label"])
    if "organ" in inst and sounds.get("organ") in ORGAN_SOUNDS:
        parts.append("Orgel: " + ORGAN_SOUNDS[sounds["organ"]]["label"])
    return "  ·  ".join(parts)


def _mix(stems: dict[str, np.ndarray]) -> np.ndarray:
    mix = None
    for audio in stems.values():
        mix = audio.copy() if mix is None else mix + audio
    return renderer.normalize(mix)


SOLO_PREFIX = "06_Solo_"
SOLO_MIX = "00_Mix_met_solo"
FX_STEM = "07_Effecten"
FX_MIX = "00_Mix_met_effecten"
FX_SHEET = "Effecten.txt"
GENERATED_EXT = {".mid", ".wav", ".aiff", ".aif", ".m4a"}


def _clear_generated(folder: Path) -> None:
    """Oude stems/MIDI/mixen weg vóór het opnieuw opbouwen in dezelfde map (session.json blijft tot de nieuwe er is)."""
    for p in folder.iterdir():
        if p.is_file() and (p.suffix.lower() in GENERATED_EXT or p.name.endswith(".zip")) and p.name[:2].isdigit():
            p.unlink(missing_ok=True)
        elif p.is_file() and p.name.startswith(".") and p.name.endswith(".zip"):
            p.unlink(missing_ok=True)


def _solo_tracks(arr: Arrangement, req: GenerateRequest, solo_seed: int) -> tuple[list[TrackData], list[dict]]:
    tracks, info = [], []
    genre, mood = arr.plan.profile.genre, arr.plan.profile.mood
    base = {s.base_index: s for s in arr.sections if s.base_index is not None}
    for sec in arr.sections:
        spec = sec.solo_spec
        if spec is None:
            continue
        style = auto_style(genre) if spec.style == "auto" else spec.style
        tone = auto_tone(genre, mood) if spec.tone == "auto" else spec.tone
        after = base[spec.after]
        tr = solo_track(arr, sec, sec.solo_no, style, tone, solo_seed, req.humanize)
        tr.id = f"{SOLO_PREFIX}{sec.solo_no}_na{storage.camel(after.label, 18)}"
        tr.name = f"Gitaarsolo {sec.solo_no}"
        tracks.append(tr)
        info.append({"number": sec.solo_no, "label": sec.label, "after": spec.after, "after_label": after.label,
                     "start_bar": sec.start_bar, "bars": sec.bars, "style": style, "tone": tone,
                     "tone_label": TONES[tone][1], "chords": spec.chords, "name": tr.id})
    return tracks, info


def _solo_chart(solos: list[dict]) -> str:
    if not solos:
        return ""
    lines = ["", "Gitaarsolo's (elk audiobestand begint op maat 1):"]
    for s in solos:
        lines.append(f"  Gitaarsolo {s['number']}: na {s['after_label']}, maat {s['start_bar'] + 1}-"
                     f"{s['start_bar'] + s['bars']} ({s['bars']} maten, {s['style']}, {s['tone_label']})"
                     f"  ->  {s['name']}.wav / .mid")
    return "\n".join(lines) + "\n"


def _write_mix(folder: Path, name: str, parts: dict, formats: list) -> Optional[str]:
    if not parts:
        return None
    mix = _mix(parts)
    renderer.write(mix, folder / f"{name}.wav", "WAV", "PCM_16")
    if "aiff" in formats:
        renderer.write(mix, folder / f"{name}.aiff", "AIFF")
    ext = "m4a" if renderer.to_m4a(find_afconvert(), folder / f"{name}.wav", folder / f"{name}.m4a") else "wav"
    return f"/api/sessions/{storage._url_id(folder.name)}/files/{name}.{ext}"


def _remove_outputs(folder: Path, *names: str) -> None:
    for name in names:
        for ext in (".wav", ".aiff", ".m4a", ".txt"):
            (folder / f"{name}{ext}").unlink(missing_ok=True)


def _key_root(key_name: str) -> int:
    try:
        return parse_key(key_name).root
    except (ValueError, TypeError):
        return 0


def _fx_outputs(folder: Path, effects: list, sections: list[dict], bpm: float, key_name: str,
                n_samples: int, formats: list) -> tuple[Optional[np.ndarray], list[dict], list[str]]:
    """Effectenspoor (07_Effecten) + overzicht maken, of weghalen als er geen effecten (meer) zijn."""
    if not effects or n_samples <= 0:
        _remove_outputs(folder, FX_STEM, FX_MIX)
        (folder / FX_SHEET).unlink(missing_ok=True)
        return None, [], []
    audio, info, warns = sfx.build_stem(effects, sections, bpm, n_samples, _key_root(key_name))
    if audio is None or not info:
        _remove_outputs(folder, FX_STEM, FX_MIX)
        (folder / FX_SHEET).unlink(missing_ok=True)
        return None, info, warns
    audio = renderer.protect_clip(audio)
    if "wav" in formats or not formats:
        renderer.write(audio, folder / f"{FX_STEM}.wav", "WAV")
    if "aiff" in formats:
        renderer.write(audio, folder / f"{FX_STEM}.aiff", "AIFF")
    (folder / FX_SHEET).write_text(sfx.cue_sheet(info, bpm), encoding="utf-8")
    return audio, info, warns


def _legacy(req_data: dict, data: dict) -> dict:
    """Oudere sessies opnieuw opbouwen zoals ze gemaakt zijn (zonder latere variatie)."""
    if "variety" not in req_data:
        req_data["variety"] = 1 if "style_note" in data else 0
    if "meter" not in req_data:
        req_data["meter"] = "4/4"
    return req_data


def _section_list(arr: Arrangement) -> list[dict]:
    sections = []
    for s in arr.sections:
        seen = []
        for tc in s.chords:
            if not seen or seen[-1] != tc.chord.symbol:
                seen.append(tc.chord.symbol)
        sections.append({"name": s.kind, "label": s.label, "start_bar": s.start_bar, "bars": s.bars,
                         "energy": round((s.energy_start + s.energy_end) / 2, 2), "chords": seen[:16],
                         "base_index": s.base_index, "solo": s.solo_no, "bb": s.bb})
    return sections


def generate_session(req: GenerateRequest, folder: Optional[Path] = None,
                     keep: Optional[dict] = None) -> SessionResult:
    """Nieuw nummer, of (met `folder`) een bestaand nummer in dezelfde map opnieuw opbouwen, bv. met solo's."""
    plan = resolve_plan(req)
    instruments = _selected(req)
    arr = build_arrangement(plan, req.duration_seconds, req.bridge, req.fade_outro, req.fade_bars, req.intro,
                            req.solos)
    tracks = generate_tracks(arr, instruments, req.humanize)
    _require_tracks(tracks)
    warnings = plan.warnings
    solo_seed = req.solo_seed if req.solo_seed is not None else random.randint(1, 999_999)
    solo_tracks, solo_info = _solo_tracks(arr, req, solo_seed) if req.solos else ([], [])
    if req.solos:
        req = req.model_copy(update={"solo_seed": solo_seed})

    length_s, _, _ = _timing(arr, req.fade_outro)
    if folder is None:
        if plan.song_name:
            base = storage.song_folder_name(plan.song_name, plan.key.folder_tag, plan.bpm, length_s)
        else:
            base = storage.folder_name(plan.profile.genre, plan.key.folder_tag, plan.reference and plan.title or "",
                                       plan.profile.mood, plan.bpm, length_s)
        folder = storage.create_session_dir(base)
    else:
        _clear_generated(folder)

    # MIDI
    for t in tracks:
        meta = INSTRUMENT_META[t.id]
        write_stem(t, arr, folder / f"{meta['number']:02d}_{meta['file']}.mid", with_fade=req.fade_outro)
    for t in solo_tracks:
        write_stem(t, arr, folder / f"{t.id}.mid", with_fade=req.fade_outro)
    write_full(tracks + solo_tracks, arr, folder / "00_Arrangement.mid", with_fade=req.fade_outro)
    (folder / "Akkoorden.txt").write_text(chord_chart(arr) + _solo_chart(solo_info), encoding="utf-8")

    # Audio
    stems = _render_tracks(tracks + solo_tracks, arr, folder / ".render", req.fade_outro, warnings)
    solo_ids = {t.id for t in solo_tracks}
    for tid, audio in stems.items():
        stem_name = tid if tid in solo_ids else f"{INSTRUMENT_META[tid]['number']:02d}_{INSTRUMENT_META[tid]['file']}"
        if "wav" in req.formats or not req.formats:
            renderer.write(audio, folder / f"{stem_name}.wav", "WAV")
        if "aiff" in req.formats:
            renderer.write(audio, folder / f"{stem_name}.aiff", "AIFF")
    sections = _section_list(arr)
    n_samples = len(next(iter(stems.values()))) if stems else 0
    fx_audio, fx_info, fx_warn = _fx_outputs(folder, req.effects, sections, arr.bpm, plan.key.name, n_samples,
                                             req.formats)

    backing = {k: v for k, v in stems.items() if k not in solo_ids}
    fx_part = {"_fx": fx_audio} if fx_audio is not None else {}
    mix_url = _write_mix(folder, "00_Mix", backing, req.formats)
    mix_fx_url = _write_mix(folder, FX_MIX, {**backing, **fx_part}, req.formats) if fx_part else None
    mix_solo_url = None
    if solo_ids & set(stems):
        lead = {k: v * 1.1 for k, v in stems.items() if k in solo_ids}
        mix_solo_url = _write_mix(folder, SOLO_MIX, {**backing, **lead, **fx_part}, req.formats)

    keep = keep or {}
    result = SessionResult(
        id=folder.name, folder=folder.name, path=str(folder),
        created=keep.get("created") or datetime.now().isoformat(timespec="seconds"),
        title=plan.title, genre=plan.profile.genre, mood=plan.profile.mood, key=plan.key.name, bpm=plan.bpm,
        bars=arr.total_bars, duration_seconds=round(length_s, 1), requested_seconds=req.duration_seconds,
        seed=plan.seed, meter=plan.meter.name, fade_outro=req.fade_outro, bridge=any(s.kind == "bridge" for s in arr.sections),
        sections=sections, files=[], mix_url=mix_url, zip_url=f"/api/sessions/{storage._url_id(folder.name)}/zip",
        audio_rendered=bool(stems), warnings=warnings, profile=plan.profile, solos=solo_info,
        mix_solo_url=mix_solo_url, effects=fx_info, mix_fx_url=mix_fx_url, style_note=_style_note(plan, arr=arr, instruments=instruments),
    )
    data = result.model_dump()
    # De effectieve instellingen bewaren (ook wat 'Verras me' koos), zodat opnieuw opbouwen identiek is
    data["request"] = {**req.model_dump(exclude={"profile"}), "bpm": plan.bpm, "meter": plan.meter.name,
                       "key": plan.key.name, "genre": plan.profile.genre, "mood": plan.profile.mood,
                       "surprise": False}
    data["fx_warnings"] = fx_warn
    data["progressions"] = plan.progression_texts
    storage.save_session_json(folder, data)
    result.files = [FileInfo(**f) for f in storage.list_files(folder)]
    data["files"] = [f.model_dump() for f in result.files]
    storage.save_session_json(folder, data)
    return result


def generate_preview(req: GenerateRequest) -> PreviewResult:
    plan = resolve_plan(req, preview=True)
    instruments = _selected(req)
    arr = build_preview_arrangement(plan)
    tracks = generate_tracks(arr, instruments, req.humanize)
    _require_tracks(tracks)
    warnings = plan.warnings
    storage.ensure_dirs()
    storage.cleanup_previews()
    pid = uuid.uuid4().hex[:10]
    stems = _render_tracks(tracks, arr, PREVIEW_DIR / f".work_{pid}", fade=False, warnings=warnings)
    seconds = arr.total_beats * arr.seconds_per_beat
    if not stems:
        return PreviewResult(url=None, bars=arr.total_bars, seconds=round(seconds, 1), audio_rendered=False,
                             style_note=_style_note(plan, True, instruments=instruments),
                             warnings=warnings)
    mix = _mix(stems)
    wav = PREVIEW_DIR / f"preview_{pid}.wav"
    renderer.write(mix, wav, "WAV", "PCM_16")
    m4a = PREVIEW_DIR / f"preview_{pid}.m4a"
    name = m4a.name if renderer.to_m4a(find_afconvert(), wav, m4a) else wav.name
    return PreviewResult(url=f"/api/preview/files/{name}", bars=arr.total_bars, seconds=round(seconds, 1),
                         style_note=_style_note(plan, True, instruments=instruments),
                         audio_rendered=True, warnings=warnings)


# --------------------------------------------------------------------------- #
# Gitaarsolo's: het nummer opnieuw opbouwen (zelfde seed) met ingevoegde solodelen
# --------------------------------------------------------------------------- #
def set_solos(session_id: str, sreq: SoloRequest) -> dict:
    folder = storage.session_path(session_id)
    data = storage.load_session(session_id)
    if not data:
        raise ValueError("Nummer niet gevonden.")
    if data.get("mode") == "meditation":
        raise ValueError("Solo's horen bij backingtracks, niet bij een meditatie.")
    if not data.get("request"):
        raise ValueError("Solo's toevoegen kan alleen bij nummers die met deze app (server) zijn gemaakt, "
                         "niet bij tracks van de online HTML-app.")
    req_data = _legacy(dict(data["request"]), data)
    req_data["seed"] = data.get("seed", req_data.get("seed"))
    if data.get("profile"):
        req_data["profile"] = data["profile"]
    req_data["solos"] = [x.model_dump() for x in sreq.solos]
    req_data["solo_seed"] = sreq.seed
    req = GenerateRequest(**req_data)
    generate_session(req, folder=folder, keep={"created": data.get("created")})
    return storage.load_session(folder.name)


# --------------------------------------------------------------------------- #
# Geluidseffecten: alleen het effectenspoor en de mixen opnieuw (de begeleiding blijft zoals hij is)
# --------------------------------------------------------------------------- #
def set_effects(session_id: str, ereq: EffectsRequest) -> dict:
    folder = storage.session_path(session_id)
    data = storage.load_session(session_id)
    if not data:
        raise ValueError("Nummer niet gevonden.")
    if data.get("mode") == "meditation":
        raise ValueError("Geluidseffecten horen bij backingtracks, niet bij een meditatie.")
    if not data.get("request"):
        raise ValueError("Effecten toevoegen kan alleen bij nummers die met deze app (server) zijn gemaakt.")
    req_data = _legacy(dict(data["request"]), data)
    req_data["effects"] = [e.model_dump() for e in ereq.effects]
    formats = req_data.get("formats") or ["wav"]

    # bestaande stems inlezen; ontbreken ze (bv. alleen AIFF), dan het hele nummer opnieuw opbouwen
    stem_files = sorted(p for p in folder.glob("0[1-6]_*.wav"))
    if not stem_files:
        req_data["seed"] = data.get("seed", req_data.get("seed"))
        if data.get("profile"):
            req_data["profile"] = data["profile"]
        generate_session(GenerateRequest(**req_data), folder=folder, keep={"created": data.get("created")})
        return storage.load_session(folder.name)
    backing, lead = {}, {}
    for p in stem_files:
        audio = renderer.load(p)
        (lead if p.name.startswith(SOLO_PREFIX) else backing)[p.stem] = audio * (1.1 if p.name.startswith(SOLO_PREFIX) else 1.0)
    n = min(len(a) for a in list(backing.values()) + list(lead.values()))
    backing = {k: v[:n] for k, v in backing.items()}
    lead = {k: v[:n] for k, v in lead.items()}

    qbpm = data.get("bpm", 100) * meters.get(data.get("meter")).tempo_factor      # kwart-tempo (6/8: x1,5)
    fx_audio, fx_info, fx_warn = _fx_outputs(folder, ereq.effects, data.get("sections", []), qbpm,
                                             data.get("key", "C"), n, formats)
    fx_part = {"_fx": fx_audio} if fx_audio is not None else {}
    data["mix_fx_url"] = _write_mix(folder, FX_MIX, {**backing, **fx_part}, formats) if fx_part else None
    if lead:
        data["mix_solo_url"] = _write_mix(folder, SOLO_MIX, {**backing, **lead, **fx_part}, formats)
    data["effects"] = fx_info
    data["fx_warnings"] = fx_warn
    data["request"] = {**data["request"], "effects": req_data["effects"]}
    data["files"] = storage.list_files(folder)
    storage.save_session_json(folder, data)
    return storage.load_session(folder.name)
