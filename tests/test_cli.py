import shutil
import xml.etree.ElementTree as ET
from argparse import Namespace
from pathlib import Path

import pytest

from keylayers.annotate import NOTE_NAME_TAG, _is_tie_continuation, onset_groups, validate_fingerings
from keylayers.cli import SongError, build_song, find_raw, variant_path, variant_state

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "songs" / "example-bach-invention-4"
CIRCLED = set("①②③④⑤")


def opts(**kw):
    base = dict(
        force=False,
        names_only=False,
        sparse=False,
        sparse_names=False,
        sparse_fingerings=False,
        hand_size=None,
        right_only=False,
        left_only=False,
        measures=None,
    )
    base.update(kw)
    return Namespace(**base)


# ---------- finding the original ----------

def test_find_raw_ignores_generated_files(tmp_path):
    d = tmp_path / "song"
    d.mkdir()
    (d / "whatever.mxl").write_bytes(b"")
    for suffix in ("-fingered", "-note-names", "-note-names-fingered"):
        (d / f"song{suffix}.musicxml").write_text("")
    assert find_raw(d).name == "whatever.mxl"


def test_find_raw_rejects_midi_and_duplicates(tmp_path):
    d = tmp_path / "song"
    d.mkdir()
    (d / "a.mid").write_bytes(b"")
    with pytest.raises(SongError, match="MIDI"):
        find_raw(d)
    (d / "a.musicxml").write_text("")
    (d / "b.mxl").write_bytes(b"")
    with pytest.raises(SongError, match="more than one"):
        find_raw(d)


# ---------- end to end with pianoplayer (tiny score, a few seconds) ----------

def test_build_song_end_to_end(tmp_path, score_path):
    d = tmp_path / "songs" / "tiny"
    d.mkdir(parents=True)
    shutil.copy(score_path, d / "tiny.musicxml")
    # -d 5: in a score this short every note is in pianoplayer's tail, where it searches 9 deep (~40 s)
    msgs = build_song(d, opts(), ["-d", "5"])
    assert any("fingered.musicxml" in m for m in msgs)
    for key in ("fingered", "note-names", "note-names-fingered"):
        assert variant_path(d, key).exists()
    assert build_song(d, opts(), []) == ["up to date (use -f to rebuild)"]

    # Note-names-only strips pre-existing fingerings from the original score.
    names_root = ET.parse(variant_path(d, "note-names")).getroot()
    assert list(names_root.iter("fingering")) == []

    # Multi-voice measure 2 (F4 + D4 and G4 + C4) must have zero impossible fingerings.
    # (Note: pianoplayer 3.0.2 with -d 5 drops 4 tail notes; the validator reports those as warnings.)
    fing_root = ET.parse(variant_path(d, "fingered")).getroot()
    assert [i for i in validate_fingerings(fing_root) if i.kind in {"duplicate", "inverted"}] == []

    fing = list(fing_root.iter("note"))
    f = [
        (n.find("./notations/technical/fingering").text if n.find("./notations/technical/fingering") is not None else None)
        for n in fing
    ]
    assert f[0:3] == ["①", "②", "④"]  # written in the original: circled


def test_partial_build_marked_partial_and_rebuilt_on_full(tmp_path, score_path):
    d = tmp_path / "songs" / "tiny"
    d.mkdir(parents=True)
    shutil.copy(score_path, d / "tiny.musicxml")

    build_song(d, opts(measures=1), ["-d", "5"])
    st = variant_state(d)
    assert st["note-names"] == "ok"
    assert st["fingered"] == "partial"
    assert st["note-names-fingered"] == "partial"

    # Full build without -f automatically replaces the partial preview.
    msgs = build_song(d, opts(), ["-d", "5"])
    assert any("fingered.musicxml" in m for m in msgs)
    assert variant_state(d) == {"note-names-fingered": "ok", "note-names": "ok", "fingered": "ok"}


def test_sparse_mode_switches_and_rebuilds(tmp_path, score_path):
    d = tmp_path / "songs" / "tiny"
    d.mkdir(parents=True)
    shutil.copy(score_path, d / "tiny.musicxml")

    build_song(d, opts(), ["-d", "5"])
    full_names = len([l for l in ET.parse(variant_path(d, "note-names")).getroot().iter("lyric") if l.get("name") == NOTE_NAME_TAG])

    msgs = build_song(d, opts(sparse=True), ["-d", "5"])
    assert any("sparse" in m for m in msgs)
    sparse_names = len([l for l in ET.parse(variant_path(d, "note-names")).getroot().iter("lyric") if l.get("name") == NOTE_NAME_TAG])
    assert 0 < sparse_names < full_names


# ---------- the committed example stays consistent ----------

def _fingers(n):
    return [f.text for f in n.findall("./notations/technical/fingering")]


def _names(n):
    return [(l.get("number"), l.findtext("text")) for l in n.findall("lyric") if l.get("name") == NOTE_NAME_TAG]


@pytest.fixture(scope="module")
def example():
    original = find_raw(EXAMPLE)
    load = lambda p: ET.parse(p).getroot()
    return {
        "original": load(original),
        "fingered": load(variant_path(EXAMPLE, "fingered")),
        "names": load(variant_path(EXAMPLE, "note-names")),
        "both": load(variant_path(EXAMPLE, "note-names-fingered")),
    }


def test_example_music_unchanged(example):
    def sig(n):
        p = n.find("pitch")
        return (
            None if p is None else (p.findtext("step"), p.findtext("alter"), p.findtext("octave")),
            n.findtext("duration"),
            n.findtext("staff"),
            n.findtext("voice"),
            n.find("chord") is not None,
        )
    orig = [sig(n) for n in example["original"].iter("note")]
    for key in ("fingered", "names", "both"):
        assert [sig(n) for n in example[key].iter("note")] == orig, key


def test_example_layers_are_independent(example):
    F, N, B = (list(example[k].iter("note")) for k in ("fingered", "names", "both"))
    assert all(_fingers(a) == _fingers(b) for a, b in zip(F, B))
    assert all(_names(a) == _names(b) for a, b in zip(N, B))
    assert not any(_names(n) for n in F)
    assert not any(_fingers(n) for n in N)


def test_example_names_cover_every_played_note_once(example):
    root = example["names"]
    played = sum(1 for n in root.iter("note") if n.find("pitch") is not None and not _is_tie_continuation(n))
    assert sum(len(_names(n)) for n in root.iter("note")) == played
    for m in root.iter("measure"):
        for g in onset_groups(m):
            carriers = [n for n in g if _names(n)]
            assert len(carriers) <= 1, f"two name stacks at one moment in bar {m.get('number')}"


def test_example_fingerings_valid(example):
    assert validate_fingerings(example["fingered"]) == []


def test_example_circled_only_where_original_had_fingering(example):
    for o, f in zip(example["original"].iter("note"), example["fingered"].iter("note")):
        circled = any(x in CIRCLED for x in _fingers(f))
        assert circled == bool(_fingers(o))
