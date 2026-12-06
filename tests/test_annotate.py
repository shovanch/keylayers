import xml.etree.ElementTree as ET

import pytest

from keylayers import annotate
from keylayers.annotate import (
    NOTE_NAME_TAG,
    add_note_names,
    fill_repeated_chords,
    load,
    propagate_written,
    save,
    uncircle,
)


def notes(root):
    return list(root.iter("note"))


def names_on(n):
    return [l.findtext("text") for l in sorted(
        (l for l in n.findall("lyric") if l.get("name") == NOTE_NAME_TAG), key=lambda l: int(l.get("number")))]


def finger(n):
    f = n.find("./notations/technical/fingering")
    return f.text if f is not None else None


@pytest.fixture
def root(score_path):
    return load(score_path)[1].getroot()


# ---------- note names ----------

def test_chord_stack_highest_on_top(root):
    add_note_names(root)
    assert names_on(notes(root)[0]) == ["B♭", "F", "D"]
    assert names_on(notes(root)[1]) == [] and names_on(notes(root)[2]) == []


def test_melody_and_held_voice_share_one_stack(root):
    add_note_names(root)
    m2 = root.findall(".//measure")[1]
    f4, g4, fs4, d4_v2, c4_v2, lh = m2.findall("note")
    assert names_on(f4) == ["F", "D"]  # voice 1 melody + voice 2 held note at the same moment
    assert names_on(d4_v2) == []
    assert names_on(g4) == ["G", "C"]  # beat 3: voice 1 G4 + voice 2 C4
    assert names_on(c4_v2) == []
    assert names_on(fs4) == ["F♯"]  # beat 4, alone
    assert names_on(lh) == ["B♭"]  # the other staff gets its own stack


def test_tied_continuation_not_named(root):
    add_note_names(root)
    m3_f4 = root.findall(".//measure")[2].findall("note")[0]
    assert names_on(m3_f4) == []


def test_real_lyrics_untouched_and_names_use_later_verses(root):
    add_note_names(root)
    first = notes(root)[0]
    real = [l for l in first.findall("lyric") if l.get("name") != NOTE_NAME_TAG]
    assert [(l.get("number"), l.findtext("text")) for l in real] == [("1", "la")]
    numbers = {int(l.get("number")) for l in root.iter("lyric") if l.get("name") == NOTE_NAME_TAG}
    assert min(numbers) == 2
    assert all(l.get("placement") == "above" for l in root.iter("lyric") if l.get("name") == NOTE_NAME_TAG)


def test_note_names_idempotent(root):
    first = add_note_names(root)
    second = add_note_names(root)
    assert first == second
    assert sum(1 for l in root.iter("lyric") if l.get("name") == NOTE_NAME_TAG) == first


def test_header_and_doctype_preserved(score_path, tmp_path):
    header, tree = load(score_path)
    out = tmp_path / "out.musicxml"
    save(out, header, tree)
    text = out.read_text(encoding="utf-8")
    assert text.startswith("<?xml") and "<!DOCTYPE score-partwise" in text
    ET.fromstring(text.split("?>", 1)[1].split(">", 1)[1])  # body still parses


# ---------- carrying written fingerings forward ----------

def test_written_fingering_carries_to_exact_repeats(root, monkeypatch):
    monkeypatch.setattr(annotate, "TAIL_GUARD", 0)
    filled = propagate_written(root)
    n = notes(root)
    assert [finger(x) for x in n[3:9]] == ["1", "2", "4", "1", "2", "4"]
    assert finger(n[9]) is None and finger(n[10]) is None  # C4+C5 is a different chord
    assert filled == [3, 4, 5, 6, 7, 8]


def test_carry_stops_at_tail_guard(root, monkeypatch):
    # staff 1 has 17 notes; with a guard of 12 only notes 0-4 may be filled
    monkeypatch.setattr(annotate, "TAIL_GUARD", 12)
    assert propagate_written(root) == [3, 4]
    assert finger(notes(root)[5]) is None


def test_uncircle_only_touches_given_notes(root):
    n = notes(root)
    n[0].find("./notations/technical/fingering").text = "①"
    for x in n[3:6]:
        annotate._set_fingering(x, "②")
    uncircle(root, [3, 4, 5])
    assert finger(n[0]) == "①"
    assert [finger(x) for x in n[3:6]] == ["2", "2", "2"]


# ---------- filling pianoplayer's blanks ----------

def test_fill_repeated_chord_blank(root):
    n = notes(root)
    for x, f in zip(n[3:6], ["1", "2", "4"]):
        annotate._set_fingering(x, f)
    annotate._set_fingering(n[7], "2")
    annotate._set_fingering(n[8], "4")  # n[6] (bottom D) left blank, like pianoplayer does
    assert fill_repeated_chords(root) == 1
    assert finger(n[6]) == "1"


def test_fill_skips_tied_and_different_chords(root):
    m = root.findall(".//measure")
    annotate._set_fingering(m[1].findall("note")[0], "3")  # F4 tie start
    before = finger(m[2].findall("note")[0])
    fill_repeated_chords(root)
    assert before is None and finger(m[2].findall("note")[0]) is None  # tied continuation stays blank
    assert finger(notes(root)[9]) is None  # C4+C5 doesn't match the B♭ triad
