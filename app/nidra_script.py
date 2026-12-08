"""Yoga Nidra-tekst voor de gesproken begeleiding (Engels: de stem af_nicole van Kokoro is Engelstalig).

Elke fase heeft een aandeel in de totale duur en een energieniveau voor de muziek.
Een regel is (tekst, pauze_na_in_seconden, kant). Lege tekst = alleen stilte.
De pauzes zijn richtwaarden: ze worden per fase opgerekt of ingekort zodat de sessie de gekozen duur krijgt.
Kant (voor 'oor tot oor'): 'R' of 'L' zet de stem aan die kant, None = vanzelf afwisselen.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

Line = tuple[str, float, Optional[str]]


@dataclass
class NidraPhase:
    kind: str
    label: str
    share: float
    energy: float
    lines: list[Line] = field(default_factory=list)


def _l(text: str, pause: float, side: Optional[str] = None) -> Line:
    return (text, pause, side)


_PARTS_SIDE = ["thumb", "second finger", "third finger", "fourth finger", "fifth finger", "palm of the hand",
               "back of the hand", "wrist", "forearm", "elbow", "upper arm", "shoulder", "armpit",
               "side of the waist", "hip", "thigh", "kneecap", "calf", "ankle", "heel", "sole of the foot",
               "top of the foot", "big toe", "second toe", "third toe", "fourth toe", "fifth toe"]


def _side(name: str, tag: str) -> list[Line]:
    lines = [_l(f"Now the {name} side.", 3, tag), _l(f"{name.capitalize()} hand thumb.", 2.5, tag)]
    for part in _PARTS_SIDE[1:]:
        lines.append(_l(f"{name.capitalize()} {part}." if part in ("side of the waist", "hip", "thigh")
                        else f"{part.capitalize()}.", 2.5, tag))
    return lines


_BACK = ["The right shoulder blade.", "The left shoulder blade.", "The spine.", "The whole back.",
         "The right buttock.", "The left buttock.", "The back of the head."]
_FRONT = ["The top of the head.", "The forehead.", "Right eyebrow.", "Left eyebrow.",
          "The space between the eyebrows.", "Right eye.", "Left eye.", "Right ear.", "Left ear.",
          "Right cheek.", "Left cheek.", "The nose.", "The tip of the nose.", "Upper lip.", "Lower lip.",
          "The chin.", "The throat.", "Right side of the chest.", "Left side of the chest.",
          "The middle of the chest.", "The navel.", "The abdomen.", "The pelvis."]
_WHOLE = [("The whole right leg.", "R"), ("The whole left leg.", "L"), ("Both legs together.", None),
          ("The whole right arm.", "R"), ("The whole left arm.", "L"), ("Both arms together.", None),
          ("The whole back.", None), ("The whole front of the body.", None), ("The head.", None)]
_IMAGES = ["A calm lake at dawn.", "Mist rising slowly from the water.", "A lotus flower, slowly opening.",
           "A candle flame, perfectly still.", "A temple bell, ringing in the distance.",
           "A full moon above a silent forest.", "Waves rolling softly onto a quiet beach.",
           "A snow-covered mountain peak.", "A golden field of wheat in the evening sun.",
           "An old tree with deep roots.", "A starry sky on a clear night.",
           "A bird gliding high above the clouds.", "Rain falling softly on green leaves.",
           "A small boat, drifting on a gentle river.", "Your own body, lying here, completely at peace."]


def _sankalpa(own: str, first: bool) -> list[Line]:
    if first:
        lines = [_l("Now is the time for your sankalpa, your resolve.", 4),
                 _l("A short, positive statement, in your own words.", 4),
                 _l("Something you truly wish for yourself.", 6)]
    else:
        lines = [_l("Now it is time to remember your sankalpa.", 3),
                 _l("The same resolve you made at the beginning.", 4)]
    if own:
        lines += [_l(f"Your resolve is: {own}", 4),
                  _l("Repeat it mentally, three times, with full feeling and conviction.", 25)]
    elif first:
        lines += [_l("Let it arise naturally.", 6),
                  _l("And repeat it mentally, three times, with full feeling and conviction.", 25)]
    else:
        lines += [_l("Repeat it mentally, three times, with full feeling and conviction.", 25)]
    lines.append(_l("Your resolve is planted, like a seed in fertile soil." if first
                    else "Your sankalpa will come true.", 8))
    return lines


def build_script(sankalpa: str = "", ending: str = "awake") -> list[NidraPhase]:
    own = " ".join((sankalpa or "").split()).strip()
    if own and own[-1] not in ".!?":
        own += "."

    settle = NidraPhase("settle", "Voorbereiding", 0.10, 0.40, [
        _l("Welcome to this practice of Yoga Nidra.", 4),
        _l("Lie down on your back, and make yourself comfortable.", 5),
        _l("Let your arms rest a little away from your body, palms facing up.", 5),
        _l("Let your feet fall gently apart.", 4),
        _l("And close your eyes.", 5),
        _l("Take a deep breath in... and let it go with a sigh.", 7),
        _l("Once more, breathe in deeply... and let it all go.", 8),
        _l("During this practice, there is nothing to do, and nowhere to go.", 5),
        _l("Simply listen to my voice, and stay aware.", 4),
        _l("If your mind wanders, that is perfectly fine. Gently come back to the voice.", 6),
        _l("Become aware of your body, lying on the floor.", 6),
        _l("Feel the points where your body touches the ground.", 6),
        _l("Feel the weight of your body, resting completely.", 8),
        _l("Now become aware of the sounds around you.", 4),
        _l("Listen to the most distant sounds you can hear.", 10),
        _l("Now bring your attention to the sounds closer by.", 8),
        _l("Now the sounds within this room.", 8),
        _l("And now, become aware of your own breath.", 8),
        _l("Say to yourself: I am aware. I am practicing Yoga Nidra.", 6),
        _l("I will stay awake and aware, throughout this practice.", 8),
    ])

    rotation_lines = [
        _l("Now we begin the rotation of consciousness.", 3),
        _l("Move your awareness through the body, as I name each part.", 3),
        _l("Simply feel each part, without moving.", 4),
    ]
    rotation_lines += _side("right", "R") + _side("left", "L")
    rotation_lines.append(_l("Now the back of the body.", 3))
    rotation_lines += [_l(t, 2.5, "R" if "right" in t else "L" if "left" in t else None) for t in _BACK]
    rotation_lines.append(_l("Now the front of the body.", 3))
    rotation_lines += [_l(t, 2.5, "R" if t.startswith("Right") else "L" if t.startswith("Left") else None)
                       for t in _FRONT]
    rotation_lines += [_l(t, 3, s) for t, s in _WHOLE]
    rotation_lines += [_l("The whole body, together.", 6), _l("The whole body.", 6), _l("The whole body.", 10)]
    rotation = NidraPhase("rotation", "Rotatie van bewustzijn", 0.22, 0.30, rotation_lines)

    breath = NidraPhase("breath", "Adembewustzijn", 0.13, 0.25, [
        _l("Now become aware of your natural breath.", 6),
        _l("Do not change it. Just watch it.", 8),
        _l("Feel the breath flowing in and out, through the nostrils.", 10),
        _l("Feel the cool air as you breathe in... and the warm air as you breathe out.", 10),
        _l("Now feel the breath in the chest, rising and falling.", 10),
        _l("Now in the belly. Rising with each inhalation, falling with each exhalation.", 12),
        _l("Now begin to count your breaths, backwards, from twenty-seven down to one.", 3),
        _l("Twenty-seven, the belly rises. Twenty-seven, the belly falls.", 4),
        _l("Twenty-six, the belly rises. Twenty-six, the belly falls.", 4),
        _l("Continue counting by yourself.", 30),
        _l("If you lose count, simply start again from twenty-seven.", 30),
        _l("Now let go of the counting. Let the breath flow naturally.", 10),
    ])

    opposites = NidraPhase("opposites", "Tegenstellingen", 0.12, 0.20, [
        _l("Now awaken the feeling of heaviness in the body.", 5),
        _l("Your whole body is becoming heavy, sinking into the floor.", 6),
        _l("Your arms are heavy. Your legs are heavy. Your head is heavy.", 8),
        _l("The whole body, heavy as stone.", 12),
        _l("Now the feeling of lightness.", 5),
        _l("Your body becomes light. So light, it could float upwards.", 6),
        _l("Light as a feather, drifting on the air.", 12),
        _l("Now experience the feeling of warmth.", 5),
        _l("Imagine lying in the warm summer sun.", 6),
        _l("Feel the warmth spreading through your whole body.", 12),
        _l("Now the feeling of cold.", 5),
        _l("Imagine standing barefoot in fresh snow, on a winter morning.", 6),
        _l("Feel the coolness on your skin.", 12),
        _l("Now let go of all sensations. Simply rest.", 10),
    ])

    visual = NidraPhase("visual", "Visualisatie", 0.20, 0.15, [
        _l("Now become aware of the space in front of your closed eyes.", 6),
        _l("The dark space, behind the forehead.", 8),
        _l("Watch this space, without effort.", 10),
        _l("I will name a few images. Let them appear, as clearly as you can, and let them go.", 5),
        *[_l(t, 7) for t in _IMAGES],
        _l("Now let go of all images. Rest in the silence.", 30),
        _l("Simply be aware. Aware of the stillness.", 30),
    ])

    sankalpa1 = NidraPhase("sankalpa", "Sankalpa", 0.05, 0.35, _sankalpa(own, True))
    sankalpa2 = NidraPhase("sankalpa", "Sankalpa", 0.05, 0.25, _sankalpa(own, False))

    if ending == "sleep":
        ret = NidraPhase("return", "Wegzakken in slaap", 0.13, 0.15, [
            _l("Now let go of the practice.", 6),
            _l("There is nothing more to do.", 8),
            _l("Your body is heavy, warm and relaxed.", 10),
            _l("Your breath is slow and peaceful.", 10),
            _l("There is no need to come back.", 8),
            _l("Let yourself drift, gently, into a deep and restful sleep.", 20),
            _l("", 30),
        ])
    else:
        ret = NidraPhase("return", "Terugkeren", 0.13, 0.40, [
            _l("Now slowly bring your awareness back to your breath.", 8),
            _l("Become aware of your body, lying on the floor.", 6),
            _l("Feel the points where your body touches the ground.", 6),
            _l("Become aware of the sounds around you.", 6),
            _l("And of the room you are lying in.", 6),
            _l("Slowly begin to move your fingers and toes.", 8),
            _l("Stretch your body, in any way that feels good.", 10),
            _l("When you are ready, roll over onto your right side.", 8),
            _l("Take your time.", 8),
            _l("And then, slowly, come up to a sitting position.", 8),
            _l("Yoga Nidra is now complete.", 4),
            _l("Carry this stillness with you, into the rest of your day.", 14),
        ])

    return [settle, sankalpa1, rotation, breath, opposites, visual, sankalpa2, ret]


def all_texts(sankalpa: str = "") -> list[str]:
    """Alle uitgesproken zinnen (beide eindes), om de stem vooraf in de cache te zetten."""
    seen: list[str] = []
    for ending in ("awake", "sleep"):
        for ph in build_script(sankalpa, ending):
            for text, _, _ in ph.lines:
                if text and text not in seen:
                    seen.append(text)
    return seen
