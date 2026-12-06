"""Note-name annotation for MusicXML.

Note names are written as lyrics tagged name="note-name", so they never clash with
real lyrics in the score.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

NOTE_NAME_TAG = "note-name"
ALTER_MAP = {"-2": "♭♭", "-1": "♭", "1": "♯", "2": "♯♯"}
STEP_ORDER = {s: i for i, s in enumerate("CDEFGAB")}
# Children of <note> that must come after <lyric> per the MusicXML schema.
AFTER_LYRIC = {"play", "listen"}


# ---------- reading / writing ----------

def _read_mxl(path: Path) -> bytes:
    with zipfile.ZipFile(path) as z:
        try:
            container = ET.fromstring(z.read("META-INF/container.xml"))
            rootfile = container.find(".//{*}rootfile")
            if rootfile is None:
                rootfile = container.find(".//rootfile")
            return z.read(rootfile.get("full-path"))
        except (KeyError, AttributeError):
            name = next(n for n in z.namelist() if n.lower().endswith((".xml", ".musicxml")) and not n.startswith("META-INF"))
            return z.read(name)


def read_xml_bytes(path: Path) -> bytes:
    return _read_mxl(path) if path.suffix.lower() == ".mxl" else path.read_bytes()


def load(path: Path) -> tuple[bytes, ET.ElementTree]:
    """Parse a MusicXML (or .mxl) file, keeping its <?xml?>/<!DOCTYPE> header."""
    data = read_xml_bytes(path)
    m = re.search(rb"<score-(partwise|timewise)", data)
    header = data[: m.start()] if m else b""
    if b"<?xml" not in header:
        header = b'<?xml version="1.0" encoding="UTF-8"?>\n' + header
    return header, ET.ElementTree(ET.fromstring(data))


def save(path: Path, header: bytes, tree: ET.ElementTree) -> None:
    body = ET.tostring(tree.getroot(), encoding="utf-8", xml_declaration=False)
    path.write_bytes(header.rstrip() + b"\n" + body + b"\n")



# ---------- note names ----------

def _pitch_key(note: ET.Element) -> tuple[int, int, int]:
    p = note.find("pitch")
    step = p.findtext("step", "C")
    return (int(p.findtext("octave", "4")), STEP_ORDER.get(step, 0), int(float(p.findtext("alter", "0") or 0)))


def _name(note: ET.Element) -> str:
    p = note.find("pitch")
    return p.findtext("step", "") + ALTER_MAP.get((p.findtext("alter") or "").split(".")[0], "")


def _is_tie_continuation(note: ET.Element) -> bool:
    types = {t.get("type") for t in note.findall("tie")}
    return "stop" in types and "start" not in types


def _insert_lyric(note: ET.Element, lyric: ET.Element) -> None:
    for i, child in enumerate(list(note)):
        if child.tag in AFTER_LYRIC:
            note.insert(i, lyric)
            return
    note.append(lyric)


def remove_note_names(root: ET.Element) -> int:
    n = 0
    for note in root.iter("note"):
        for lyric in note.findall("lyric"):
            if lyric.get("name") == NOTE_NAME_TAG:
                note.remove(lyric)
                n += 1
    return n


def add_note_names(root: ET.Element, placement: str = "above") -> int:
    """Name every pitched note. Chords get one stacked label per note, highest on top."""
    remove_note_names(root)  # idempotent
    # Number our verses after the score's real lyric verses so they never share a line.
    real = [int(l.get("number")) for l in root.iter("lyric") if (l.get("number") or "").isdigit()]
    offset = max(real, default=0)
    count = 0
    for measure in root.iter("measure"):
        for group in onset_groups(measure):
            pitched = [n for n in group if not _is_tie_continuation(n)]
            if not pitched:
                continue
            # One stack per staff per moment, attached to the lowest-numbered voice.
            target = min(group, key=lambda n: int(n.findtext("voice", "1") or 1))
            for i, note in enumerate(sorted(pitched, key=_pitch_key, reverse=True), start=1):
                lyric = ET.Element("lyric", {"number": str(offset + i), "name": NOTE_NAME_TAG, "placement": placement})
                ET.SubElement(lyric, "syllabic").text = "single"
                ET.SubElement(lyric, "text").text = _name(note)
                _insert_lyric(target, lyric)
                count += 1
    return count


def onset_groups(measure: ET.Element) -> list[list[ET.Element]]:
    """Group the pitched notes of a measure by (staff, start time), across voices.
    Grace notes each get their own group."""
    groups: dict[tuple, list[ET.Element]] = {}
    time = last_onset = 0
    for el in measure:
        if el.tag == "backup":
            time -= int(el.findtext("duration", "0") or 0)
        elif el.tag == "forward":
            time += int(el.findtext("duration", "0") or 0)
        elif el.tag == "note":
            is_grace = el.find("grace") is not None
            if el.find("chord") is not None:
                onset = last_onset
            else:
                onset = time
                if not is_grace:
                    time += int(el.findtext("duration", "0") or 0)
            last_onset = onset
            if el.find("pitch") is None:
                continue
            key = (el.findtext("staff", "1"), onset, ("grace", id(el)) if is_grace and el.find("chord") is None else None)
            if is_grace and el.find("chord") is not None:
                # chord member of a grace chord: join the previous grace group
                key = next((k for k in reversed(groups) if k[2] and k[1] == onset), key)
            groups.setdefault(key, []).append(el)
    return list(groups.values())


# ---------- fingering repair ----------

def _fingering(note: ET.Element) -> str | None:
    f = note.find("./notations/technical/fingering")
    return f.text if f is not None else None


def _set_fingering(note: ET.Element, text: str) -> None:
    notations = note.find("notations")
    if notations is None:
        notations = ET.Element("notations")
        for i, child in enumerate(list(note)):
            if child.tag in {"lyric", "play", "listen"}:
                note.insert(i, notations)
                break
        else:
            note.append(notations)
    technical = notations.find("technical")
    if technical is None:
        technical = ET.SubElement(notations, "technical")
    ET.SubElement(technical, "fingering").text = text


_UNCIRCLE = {c: str(i) for i, c in enumerate("①②③④⑤", start=1)}


def _chords(part: ET.Element):
    """Yield ((staff, voice), [notes]) for every non-grace pitched chord (or single note) of a part, in order."""
    for measure in part.iter("measure"):
        chords: list[list[ET.Element]] = []
        for n in measure.findall("note"):
            if n.find("pitch") is None or n.find("grace") is not None:
                continue
            if n.find("chord") is not None and chords:
                chords[-1].append(n)
            else:
                chords.append([n])
        for chord in chords:
            yield (chord[0].findtext("staff", "1"), chord[0].findtext("voice", "1")), chord


TAIL_GUARD = 12


def propagate_written(root: ET.Element) -> list[int]:
    """Carry fingerings written in the score forward onto exact repeats of the same chord
    (same staff and voice), until a different chord comes along. This is the usual engraving
    convention: a fingering written once holds until the hand position changes.
    Tied continuation notes are skipped. Returns the document-order indices of filled notes.

    The last TAIL_GUARD notes of each staff are left alone: pianoplayer (3.0.2) re-uses a stale
    look-ahead window near the end of a hand, and an anchor there makes it leave notes blank."""
    index = {id(n): i for i, n in enumerate(root.iter("note"))}
    filled: list[int] = []
    for part in root.iter("part"):
        per_staff: dict[str, list[ET.Element]] = {}
        for n in part.iter("note"):
            if n.find("pitch") is not None and n.find("grace") is None:
                per_staff.setdefault(n.findtext("staff", "1"), []).append(n)
        tail = {id(n) for notes in per_staff.values() for n in (notes[-TAIL_GUARD:] if TAIL_GUARD > 0 else [])}
        shapes: dict[tuple, tuple[frozenset, dict]] = {}
        for k, chord in _chords(part):
            pitches = {_pitch_key(n): n for n in chord}
            written = {pk: _fingering(n) for pk, n in pitches.items() if _fingering(n)}
            if written:
                shapes[k] = (frozenset(pitches), written)
                continue
            shape = shapes.get(k)
            if shape and shape[0] == frozenset(pitches):
                for pk, finger in shape[1].items():
                    n = pitches[pk]
                    if not _is_tie_continuation(n) and id(n) not in tail:
                        _set_fingering(n, _UNCIRCLE.get(finger, finger))
                        filled.append(index[id(n)])
            else:
                shapes.pop(k, None)
    return filled


def uncircle(root: ET.Element, indices: list[int]) -> None:
    """pianoplayer draws every pre-existing fingering circled. Turn the ones we carried
    forward back into plain numbers, so circled means written in the original."""
    wanted = set(indices)
    for i, n in enumerate(root.iter("note")):
        if i in wanted:
            for f in n.findall("./notations/technical/fingering"):
                f.text = _UNCIRCLE.get(f.text, f.text)


def fill_repeated_chords(root: ET.Element) -> int:
    """pianoplayer often leaves one note of a repeated identical chord unfingered.
    Copy the fingering from the previous chord (same staff and voice) when it has exactly
    the same pitches and is fully fingered. Tied continuation notes are left blank."""
    filled = 0
    for part in root.iter("part"):
        prev: dict[tuple, dict | None] = {}
        for k, chord in _chords(part):
            pitches = {_pitch_key(n): n for n in chord}
            last = prev.get(k)
            same = bool(last) and set(last) == set(pitches)
            if same:
                for pk, n in pitches.items():
                    if _fingering(n) is None and not _is_tie_continuation(n):
                        _set_fingering(n, _UNCIRCLE.get(last[pk], last[pk]))
                        filled += 1
            if all(_fingering(n) for n in chord):
                prev[k] = {pk: _fingering(n) for pk, n in pitches.items()}
            elif not same:
                prev[k] = None  # a different, incomplete chord breaks the chain
    return filled


def prepare_input(src: Path, dst: Path) -> list[int]:
    """Write pianoplayer's input: the score with written fingerings carried forward."""
    header, tree = load(src)
    filled = propagate_written(tree.getroot())
    save(dst, header, tree)
    return filled


def finish_output(path: Path, carried: list[int], expected_notes: int) -> int:
    """Post-process pianoplayer's output in place. Returns how many blanks were filled."""
    header, tree = load(path)
    root = tree.getroot()
    if sum(1 for _ in root.iter("note")) == expected_notes:
        uncircle(root, carried)
    n = fill_repeated_chords(root)
    save(path, header, tree)
    return n


# ---------- file-level ----------

def write_note_names(src: Path, dst: Path, placement: str = "above") -> int:
    """Read src (MusicXML or .mxl), add note names, write dst. Returns the number of names added."""
    header, tree = load(src)
    n = add_note_names(tree.getroot(), placement)
    save(dst, header, tree)
    return n
