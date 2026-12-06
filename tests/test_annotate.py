import xml.etree.ElementTree as ET

import pytest

from keylayers import annotate
from keylayers.annotate import (
    NOTE_NAME_TAG,
    add_note_names,
    apply_fingerings,
    complete_partial_chords,
    fill_repeated_chords,
    load,
    normalize_for_pianoplayer,
    propagate_written,
    read_build_meta,
    remove_fingerings,
    save,
    sparsify_fingerings,
    uncircle,
    validate_fingerings,
)
from conftest import backup, chord, note


def notes(root):
    return list(root.iter("note"))


def names_on(n):
    return [
        l.findtext("text")
        for l in sorted(
            (l for l in n.findall("lyric") if l.get("name") == NOTE_NAME_TAG),
            key=lambda l: int(l.get("number")),
        )
    ]


def finger(n):
    f = n.find("./notations/technical/fingering")
    return f.text if f is not None else None


def wrap_score(measures_xml: str, fifths: int = 0) -> ET.Element:
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
<part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
<part id="P1">{measures_xml}</part>
</score-partwise>"""
    return ET.fromstring(xml)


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


def test_tied_continuation_and_middle_tie_not_named():
    m1 = f'<measure number="1"><attributes><divisions>1</divisions><staves>1</staves></attributes>{note("C", 5, 4, "whole", tie=["start"])}</measure>'
    m2 = f'<measure number="2">{note("C", 5, 4, "whole", tie=["stop", "start"])}</measure>'
    m3 = f'<measure number="3">{note("C", 5, 4, "whole", tie=["stop"])}</measure>'
    r = wrap_score(m1 + m2 + m3)
    assert add_note_names(r) == 1
    ns = notes(r)
    assert names_on(ns[0]) == ["C"]
    assert names_on(ns[1]) == []  # middle of 3-note tie must stay blank
    assert names_on(ns[2]) == []  # end of tie must stay blank


def test_unison_across_voices_deduplicated():
    m1 = (
        '<measure number="1"><attributes><divisions>1</divisions><staves>2</staves></attributes>'
        + note("F", 4, 2, "half", voice=1)
        + note("A", 4, 2, "half", voice=1, chord=True)
        + backup(2)
        + note("C", 4, 2, "half", voice=2)
        + note("F", 4, 2, "half", voice=2, chord=True)
        + "</measure>"
    )
    r = wrap_score(m1)
    assert add_note_names(r) == 3  # A, F, C — not A, F, F, C
    assert names_on(notes(r)[0]) == ["A", "F", "C"]


def test_target_skips_tied_voice_and_handles_non_numeric_voice():
    m1 = (
        '<measure number="1"><attributes><divisions>1</divisions><staves>1</staves></attributes>'
        + note("F", 4, 2, "half", voice="1a", tie=["stop"])
        + backup(2)
        + note("D", 4, 2, "half", voice="2b")
        + "</measure>"
    )
    r = wrap_score(m1)
    assert add_note_names(r) == 1
    assert names_on(notes(r)[0]) == []
    assert names_on(notes(r)[1]) == ["D"]


def test_real_lyrics_untouched_and_bass_placed_below(root):
    add_note_names(root)
    first = notes(root)[0]
    real = [l for l in first.findall("lyric") if l.get("name") != NOTE_NAME_TAG]
    assert [(l.get("number"), l.findtext("text")) for l in real] == [("1", "la")]
    numbers = {int(l.get("number")) for l in root.iter("lyric") if l.get("name") == NOTE_NAME_TAG}
    assert min(numbers) == 2

    rh_places = {
        l.get("placement")
        for n in notes(root)
        if n.findtext("staff", "1") == "1"
        for l in n.findall("lyric")
        if l.get("name") == NOTE_NAME_TAG
    }
    lh_places = {
        l.get("placement")
        for n in notes(root)
        if n.findtext("staff", "1") == "2"
        for l in n.findall("lyric")
        if l.get("name") == NOTE_NAME_TAG
    }
    assert rh_places == {"above"}
    assert lh_places == {"below"}


def test_note_names_idempotent(root):
    first = add_note_names(root)
    second = add_note_names(root)
    assert first == second
    assert sum(1 for l in root.iter("lyric") if l.get("name") == NOTE_NAME_TAG) == first


def test_sparse_note_names_labels_landmarks_only():
    # C major: E4(first) -> F4(step, hide) -> G4(step, hide) -> C4(ledger, keep) -> F#4(accidental, keep) -> D5(leap >= 5th, keep)
    m1 = (
        '<measure number="1"><attributes><divisions>1</divisions><key><fifths>0</fifths></key>'
        '<staves>1</staves><clef number="1"><sign>G</sign><line>2</line></clef></attributes>'
        + note("E", 4, 1, "quarter")
        + note("F", 4, 1, "quarter")
        + note("G", 4, 1, "quarter")
        + note("C", 4, 1, "quarter")
        + note("F", 4, 1, "quarter", alter=1)
        + note("D", 5, 1, "quarter")
        + "</measure>"
    )
    r = wrap_score(m1)
    add_note_names(r, sparse=True)
    got = [names_on(n) for n in notes(r)]
    assert got == [["E"], [], [], ["C"], ["F♯"], ["D"]]


def test_remove_fingerings_cleans_containers(root):
    assert remove_fingerings(root) == 3
    assert list(root.iter("fingering")) == []
    assert list(root.iter("technical")) == []


def test_header_doctype_and_meta_preserved(score_path, tmp_path):
    header, tree = load(score_path)
    out = tmp_path / "out.musicxml"
    save(out, header, tree, meta={"hand_size": "L", "measures": 8})
    text = out.read_text(encoding="utf-8")
    assert text.startswith("<?xml") and "<!DOCTYPE score-partwise" in text
    assert read_build_meta(out) == {"hand_size": "L", "measures": 8}


# ---------- carrying written fingerings forward ----------

def test_written_fingering_carries_to_exact_repeats(root, monkeypatch):
    monkeypatch.setattr(annotate, "TAIL_GUARD", 0)
    filled = propagate_written(root)
    n = notes(root)
    assert [finger(x) for x in n[3:9]] == ["1", "2", "4", "1", "2", "4"]
    assert finger(n[9]) is None and finger(n[10]) is None  # C4+C5 is a different chord
    assert filled == [3, 4, 5, 6, 7, 8]


def test_carry_tail_guard_never_splits_a_chord(root, monkeypatch):
    # Staff 1 has 17 pitched notes; notes[3:6] is beat 2's B♭ triad (indices 3, 4, 5).
    # With TAIL_GUARD=12, note index 5 is in the tail, so the ENTIRE chord [3, 4, 5] must be skipped.
    monkeypatch.setattr(annotate, "TAIL_GUARD", 12)
    assert propagate_written(root) == []
    assert [finger(x) for x in notes(root)[3:6]] == [None, None, None]


def test_uncircle_only_touches_given_notes(root):
    n = notes(root)
    n[0].find("./notations/technical/fingering").text = "①"
    for x in n[3:6]:
        annotate._set_fingering(x, "②")
    uncircle(root, [3, 4, 5])
    assert finger(n[0]) == "①"
    assert [finger(x) for x in n[3:6]] == ["2", "2", "2"]


# ---------- multi-voice normalization & mapping back ----------

def test_normalize_merges_multivoice_into_ascending_chords_and_maps_back():
    m1 = (
        '<measure number="1"><attributes><divisions>1</divisions><staves>2</staves></attributes>'
        + note("A", 4, 2, "half", voice=1)
        + note("G", 4, 2, "half", voice=1)
        + backup(4)
        + note("C", 4, 2, "half", voice=2, finger="1")
        + note("F", 4, 2, "half", voice=2, chord=True)
        + note("E", 4, 2, "half", voice=2)
        + backup(4)
        + note("F", 2, 4, "whole", staff=2, voice=5)
        + "</measure>"
    )
    orig = wrap_score(m1)
    norm = normalize_for_pianoplayer(orig)
    # Staff 1 should now have beat 0 chord [C4, F4, A4] sorted low->high, then beat 2 chord [E4, G4].
    s1_notes = [n for n in norm.iter("note") if n.findtext("staff") == "1"]
    pitches = [(n.findtext("./pitch/step"), n.find("chord") is not None) for n in s1_notes]
    assert pitches == [("C", False), ("F", True), ("A", True), ("E", False), ("G", True)]

    # Simulate pianoplayer annotating the normalized tree.
    for n, f in zip(s1_notes, ["①", "3", "5", "2", "4"]):
        annotate._set_fingering(n, f)
    s2_note = next(n for n in norm.iter("note") if n.findtext("staff") == "2")
    annotate._set_fingering(s2_note, "5")

    apply_fingerings(orig, norm)
    orig_notes = notes(orig)
    # Original order: A4(v1), G4(v1), C4(v2, orig anchor), F4(v2), E4(v2), F2(s2)
    assert [finger(n) for n in orig_notes] == ["5", "4", "①", "3", "2", "5"]


# ---------- filling blanks & completing partial chords ----------

def test_fill_repeated_chord_blank_forward_and_backward(root):
    n = notes(root)
    # Beat 2 (n[3:6]) missing bottom D4; beat 3 (n[6:9]) fully fingered 1-2-4 -> backward fill repairs beat 2!
    annotate._set_fingering(n[4], "2")
    annotate._set_fingering(n[5], "4")
    for x, f in zip(n[6:9], ["1", "2", "4"]):
        annotate._set_fingering(x, f)
    assert fill_repeated_chords(root) >= 1
    assert finger(n[3]) == "1"


def test_complete_partial_chord_infers_missing_thumb_and_octave():
    # RH C4-F4(4)-G4(5) -> infers C4=1; LH F2(5)-F3(?) -> infers F3=1.
    m1 = (
        '<measure number="1"><attributes><divisions>1</divisions><staves>2</staves></attributes>'
        + chord([("C", 4, None), ("F", 4, None), ("G", 4, None)], 2, "half", fingers=[None, "4", "5"])
        + backup(2)
        + chord([("F", 2, None), ("F", 3, None)], 2, "half", fingers=["5", None], staff=2, voice=5)
        + "</measure>"
    )
    r = wrap_score(m1)
    assert complete_partial_chords(r, hand_size="M") == 2
    assert [finger(n) for n in notes(r)] == ["1", "4", "5", "5", "1"]


def test_fill_skips_tied_and_middle_tied_notes():
    m1 = f'<measure number="1"><attributes><divisions>1</divisions><staves>1</staves></attributes>{note("C", 5, 4, "whole", tie=["start"], finger="5")}</measure>'
    m2 = f'<measure number="2">{note("C", 5, 4, "whole", tie=["stop", "start"])}</measure>'
    m3 = f'<measure number="3">{note("C", 5, 4, "whole", tie=["stop"])}</measure>'
    r = wrap_score(m1 + m2 + m3)
    assert fill_repeated_chords(r) == 0
    assert [finger(n) for n in notes(r)] == ["5", None, None]


# ---------- validation & sparse fingerings ----------

def test_validator_flags_duplicate_inverted_span_and_missing():
    m1 = (
        '<measure number="1"><attributes><divisions>1</divisions><staves>2</staves></attributes>'
        + chord([("D", 4, None), ("F", 4, None)], 1, "quarter", fingers=["2", "2"])  # duplicate
        + chord([("C", 4, None), ("F", 4, None)], 1, "quarter", fingers=["3", "1"])  # inverted
        + chord([("A", 3, None), ("A", 5, None)], 1, "quarter", fingers=["1", "5"])  # span > 15
        + note("G", 4, 1, "quarter")  # missing
        + backup(4)
        + note("F", 2, 4, "whole", staff=2, voice=5, finger="5")
        + "</measure>"
    )
    r = wrap_score(m1)
    kinds = {iss.kind for iss in validate_fingerings(r)}
    assert kinds == {"duplicate", "inverted", "span", "missing"}


def test_sparsify_fingerings_hides_stepwise_keeps_shifts_and_anchors():
    # RH: D4(2) E4(1, crossing -> keep) F4(2, hide) G4(3, hide) A4(4, hide) Bb4(5, hide) | C4(1, leap -> keep) C4(1, same repeat -> hide) C4(2, sub -> keep)
    m1 = (
        '<measure number="1"><attributes><divisions>1</divisions><staves>1</staves></attributes>'
        + note("D", 4, 1, "quarter", finger="2")
        + note("E", 4, 1, "quarter", finger="1")
        + note("F", 4, 1, "quarter", finger="2")
        + note("G", 4, 1, "quarter", finger="3")
        + note("A", 4, 1, "quarter", finger="4")
        + note("B", 4, 1, "quarter", alter=-1, finger="5")
        + note("C", 4, 1, "quarter", finger="1")
        + note("C", 4, 1, "quarter", finger="1")
        + note("C", 4, 1, "quarter", finger="2")
        + "</measure>"
    )
    r = wrap_score(m1)
    hidden = sparsify_fingerings(r)
    assert hidden == 5
    assert [finger(n) for n in notes(r)] == ["2", "1", None, None, None, None, "1", None, "2"]
