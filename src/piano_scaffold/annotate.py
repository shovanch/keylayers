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
        groups: list[list[ET.Element]] = []
        for note in measure.findall("note"):
            if note.find("pitch") is None:
                continue
            if note.find("chord") is not None and groups:
                groups[-1].append(note)
            else:
                groups.append([note])
        for group in groups:
            pitched = [n for n in group if not _is_tie_continuation(n)]
            if not pitched:
                continue
            target = group[0]  # chord members after the first carry <chord/>; label the base note
            for i, note in enumerate(sorted(pitched, key=_pitch_key, reverse=True), start=1):
                lyric = ET.Element("lyric", {"number": str(offset + i), "name": NOTE_NAME_TAG, "placement": placement})
                ET.SubElement(lyric, "syllabic").text = "single"
                ET.SubElement(lyric, "text").text = _name(note)
                _insert_lyric(target, lyric)
                count += 1
    return count


# ---------- file-level ----------

def write_note_names(src: Path, dst: Path, placement: str = "above") -> int:
    """Read src (MusicXML or .mxl), add note names, write dst. Returns the number of names added."""
    header, tree = load(src)
    n = add_note_names(tree.getroot(), placement)
    save(dst, header, tree)
    return n
