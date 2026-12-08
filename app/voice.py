"""Gesproken begeleiding met Kokoro-82M (stem "af_nicole", dezelfde als de Guided Relaxation in FreqHeal).

Kokoro draait lokaal via Node (voice/kokoro.mjs, kokoro-js). Elke zin wordt één keer gegenereerd en in een cache
bewaard (44,1 kHz), zodat een volgende sessie met dezelfde tekst meteen klaar is.
Vooraf alles klaarzetten:  ~/.venvs/backingtrack/bin/python -m app.voice
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import soundfile as sf

from .config import PROJECT_DIR, SAMPLE_RATE, find_afconvert

VOICE = "af_nicole"
SPEED = 0.85                     # rustig tempo; FreqHeal sprak ook langzaam en zacht
VOICE_DIR = PROJECT_DIR / "voice"
CACHE_DIR = Path(os.environ.get("BACKINGTRACK_VOICE_CACHE",
                                str(Path.home() / "Library" / "Caches" / "BackingTrack" / "voice"))).expanduser()


def find_node() -> Optional[str]:
    found = shutil.which("node")
    if found:
        return found
    for c in ("/opt/homebrew/bin/node", "/usr/local/bin/node"):
        if Path(c).exists():
            return c
    return None


def available() -> bool:
    return bool(find_node()) and (VOICE_DIR / "node_modules" / "kokoro-js").is_dir()


def _key(text: str) -> str:
    return hashlib.sha1(f"{VOICE}|{SPEED}|{text}".encode()).hexdigest()[:20]


def cache_path(text: str) -> Path:
    return CACHE_DIR / f"{_key(text)}.wav"


def missing(texts: list[str]) -> list[str]:
    return [t for t in dict.fromkeys(texts) if t and not cache_path(t).exists()]


def _to_44k(src: Path, dst: Path) -> None:
    af = find_afconvert()
    if af:
        tmp = dst.with_suffix(".conv.wav")
        proc = subprocess.run([af, "-f", "WAVE", "-d", f"LEF32@{SAMPLE_RATE}", "-r", "127", str(src), str(tmp)],
                              capture_output=True, text=True, timeout=120)
        if proc.returncode == 0 and tmp.exists():
            tmp.replace(dst)
            return
    data, sr = sf.read(str(src), dtype="float32")          # noodoplossing: lineair herbemonsteren
    if data.ndim > 1:
        data = data.mean(axis=1)
    n = int(round(len(data) * SAMPLE_RATE / sr))
    out = np.interp(np.linspace(0, len(data) - 1, n), np.arange(len(data)), data).astype(np.float32)
    sf.write(str(dst), out, SAMPLE_RATE, subtype="FLOAT")


def synthesize(texts: list[str], progress: Optional[Callable[[int, int], None]] = None) -> None:
    """Zet alle nog ontbrekende zinnen in de cache. Kan de eerste keer enkele minuten duren."""
    todo = missing(texts)
    if not todo:
        return
    node = find_node()
    if not available() or not node:
        raise RuntimeError("De stem is niet geïnstalleerd: installeer Node.js en draai ./install.sh opnieuw.")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bt_voice_") as tmpd:
        tmp = Path(tmpd)
        jobs = [{"text": t, "out": str(tmp / f"{i:04d}.wav")} for i, t in enumerate(todo)]
        spec = tmp / "jobs.json"
        spec.write_text(json.dumps({"voice": VOICE, "speed": SPEED, "jobs": jobs}), encoding="utf-8")
        proc = subprocess.Popen([node, str(VOICE_DIR / "kokoro.mjs"), str(spec)], cwd=str(VOICE_DIR),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        done = 0
        assert proc.stdout is not None
        for line in proc.stdout:
            if line.startswith("PROGRESS"):
                done += 1
                job = jobs[done - 1]
                _to_44k(Path(job["out"]), cache_path(job["text"]))   # meteen bewaren: afbreken kost niets
                if progress:
                    progress(done, len(jobs))
        err = proc.stderr.read() if proc.stderr else ""
        if proc.wait() != 0 or done < len(jobs):
            raise RuntimeError(f"Kokoro-stem mislukt ({done}/{len(jobs)} zinnen): {err.strip()[-300:]}")


def load(text: str) -> np.ndarray:
    """Mono float32 op 44,1 kHz, stilte aan begin/eind weggeknipt, genormaliseerd op een vaste luidheid."""
    data, sr = sf.read(str(cache_path(text)), dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    thr = 0.01 * (float(np.max(np.abs(data))) or 1.0)
    idx = np.nonzero(np.abs(data) > thr)[0]
    if len(idx):
        a = max(0, idx[0] - int(0.03 * sr))
        b = min(len(data), idx[-1] + int(0.12 * sr))
        data = data[a:b]
    rms = float(np.sqrt(np.mean(data ** 2))) if len(data) else 0.0
    if rms > 1e-6:
        data = data * (0.1 / rms)                      # ±-20 dBFS spraakniveau
    k = min(len(data), int(0.01 * sr))
    if k:
        data[:k] *= np.linspace(0, 1, k, dtype=np.float32)
        data[-k:] *= np.linspace(1, 0, k, dtype=np.float32)
    return data.astype(np.float32)


if __name__ == "__main__":
    from .nidra_script import all_texts
    texts = all_texts()
    print(f"{len(missing(texts))} van {len(texts)} zinnen nog te genereren (stem {VOICE})…", flush=True)
    synthesize(texts, lambda i, n: print(f"  {i}/{n}", flush=True))
    print("Klaar: alle Yoga Nidra-zinnen staan in de cache.", flush=True)
