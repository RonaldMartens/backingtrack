"""Maatsoorten. Intern rekenen we altijd in kwartnoten ('beats'); een maat is `bar_beats` kwarten lang.

Bij samengestelde maatsoorten (6/8) is de gevoelde tel een gepunte kwart: het ingestelde BPM geldt voor
die tel, de MIDI-tempo (kwart) is dan 1,5 keer zo hoog.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Meter:
    name: str
    num: int
    den: int
    bar_beats: float        # maatlengte in kwartnoten
    tempo_factor: float     # kwart-BPM = gevoeld BPM x tempo_factor
    compound: bool          # samengesteld (6/8): rechte achtsten, geen swing
    label: str
    groups: tuple           # begin van elke groep binnen de maat (in kwarten), voor accenten


METERS: dict[str, Meter] = {
    "4/4": Meter("4/4", 4, 4, 4.0, 1.0, False, "4/4", (0.0, 2.0)),
    "3/4": Meter("3/4", 3, 4, 3.0, 1.0, False, "3/4 (wals)", (0.0,)),
    "6/8": Meter("6/8", 6, 8, 3.0, 1.5, True, "6/8", (0.0, 1.5)),
    "5/4": Meter("5/4", 5, 4, 5.0, 1.0, False, "5/4 (3+2)", (0.0, 3.0)),
}
FOUR = METERS["4/4"]


def get(name: str | None) -> Meter:
    return METERS.get(name or "4/4", FOUR)
