"""Shared fixtures: a tiny hand-written piano score covering the tricky cases."""

from pathlib import Path

import pytest


def note(step, octave, dur, typ, *, alter=None, staff=1, voice=1, chord=False, finger=None, tie=None, lyric=None):
    parts = ["<note>"]
    if chord:
        parts.append("<chord/>")
    parts.append(f"<pitch><step>{step}</step>" + (f"<alter>{alter}</alter>" if alter else "") + f"<octave>{octave}</octave></pitch>")
    parts.append(f"<duration>{dur}</duration>")
    if tie:
        parts += [f'<tie type="{t}"/>' for t in tie]
    parts.append(f"<voice>{voice}</voice><type>{typ}</type><staff>{staff}</staff>")
    nots = []
    if tie:
        nots += [f'<tied type="{t}"/>' for t in tie]
    if finger:
        nots.append(f"<technical><fingering>{finger}</fingering></technical>")
    if nots:
        parts.append("<notations>" + "".join(nots) + "</notations>")
    if lyric:
        parts.append(f'<lyric number="1"><syllabic>single</syllabic><text>{lyric}</text></lyric>')
    parts.append("</note>")
    return "".join(parts)


def backup(d):
    return f"<backup><duration>{d}</duration></backup>"


def chord(pitches, dur, typ, fingers=None, **kw):
    """pitches: [(step, octave, alter)], low to high."""
    fingers = fingers or [None] * len(pitches)
    return "".join(
        note(s, o, dur, typ, alter=a, chord=i > 0, finger=f, **kw)
        for i, ((s, o, a), f) in enumerate(zip(pitches, fingers))
    )


BB_TRIAD = [("D", 4, None), ("F", 4, None), ("B", 4, -1)]

# Measure 1: written 1-2-4 on a B♭ triad, two exact repeats, then a different chord (C4+C5).
#            Real lyric "la" on the first chord. LH: B♭2 whole note.
# Measure 2: melody F4 (voice 1, tied into m3) over a held D4 (voice 2) at the same moment,
#            then G4 and F♯4. LH: B♭2 whole.
# Measure 3: tied continuation of F4 (should get no name). LH: F2 whole.
SCORE = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" "http://www.musicxml.org/dtds/partwise.dtd">
<score-partwise version="4.0">
<part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
<part id="P1">
<measure number="1">
<attributes><divisions>1</divisions><key><fifths>-1</fifths></key><time><beats>4</beats><beat-type>4</beat-type></time>
<staves>2</staves><clef number="1"><sign>G</sign><line>2</line></clef><clef number="2"><sign>F</sign><line>4</line></clef></attributes>
{note("D", 4, 1, "quarter", finger="1", lyric="la")}{note("F", 4, 1, "quarter", chord=True, finger="2")}{note("B", 4, 1, "quarter", alter=-1, chord=True, finger="4")}
{chord(BB_TRIAD, 1, "quarter")}
{chord(BB_TRIAD, 1, "quarter")}
{chord([("C", 4, None), ("C", 5, None)], 1, "quarter")}
{backup(4)}
{note("B", 2, 4, "whole", alter=-1, staff=2, voice=5)}
</measure>
<measure number="2">
{note("F", 4, 2, "half", tie=["start"])}{note("G", 4, 1, "quarter")}{note("F", 4, 1, "quarter", alter=1)}
{backup(4)}
{note("D", 4, 2, "half", voice=2)}{note("C", 4, 2, "half", voice=2)}
{backup(4)}
{note("B", 2, 4, "whole", alter=-1, staff=2, voice=5)}
</measure>
<measure number="3">
{note("F", 4, 4, "whole", tie=["stop"])}
{backup(4)}
{note("F", 2, 4, "whole", staff=2, voice=5)}
</measure>
</part>
</score-partwise>
"""


@pytest.fixture
def score_path(tmp_path: Path) -> Path:
    p = tmp_path / "tiny.musicxml"
    p.write_text(SCORE, encoding="utf-8")
    return p
