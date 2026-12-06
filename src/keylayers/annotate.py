"""Note-name annotation, multi-voice normalization, fingering repair/validation,
and editorial sparse filtering for MusicXML.

Note names are written as lyrics tagged name="note-name", so they never clash with
real lyrics in the score.
"""

from __future__ import annotations

import copy
import itertools
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path

NOTE_NAME_TAG = "note-name"
META_PREFIX = "keylayers:"
ALTER_MAP = {"-2": "♭♭", "-1": "♭", "1": "♯", "2": "♯♯"}
STEP_ORDER = {s: i for i, s in enumerate("CDEFGAB")}
PC_MAP = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
# White-key x offsets within an octave (in cm, matching pianoplayer's 2.35 cm key width).
_KEY_X = {0: 0.0, 1: 1.4, 2: 2.35, 3: 3.9, 4: 4.7, 5: 7.05, 6: 8.3, 7: 9.4, 8: 10.8, 9: 11.75, 10: 13.3, 11: 14.1}
_OCTAVE_CM = 16.45
_SIZE_FACTORS = {"XXS": 0.33, "XS": 0.46, "S": 0.64, "M": 0.82, "L": 1.0, "XL": 1.1, "XXL": 1.2}
_FREST = {1: -7.0, 2: -2.8, 3: 0.0, 4: 2.8, 5: 5.6}
# Children of <note> that must come after <lyric> per the MusicXML schema.
AFTER_LYRIC = {"play", "listen"}

_UNCIRCLE = {c: str(i) for i, c in enumerate("①②③④⑤", start=1)}
_CIRCLE = {str(i): c for i, c in enumerate("①②③④⑤", start=1)}

# Fifths -> default alter per step name in major/minor key signatures.
_SHARP_ORDER = "FCGDAEB"
_FLAT_ORDER = "BEADGCF"


# ---------- reading / writing / metadata ----------

def _read_mxl(path: Path) -> bytes:
    with zipfile.ZipFile(path) as z:
        try:
            container = ET.fromstring(z.read("META-INF/container.xml"))
            rootfile = container.find(".//{*}rootfile")
            if rootfile is None:
                rootfile = container.find(".//rootfile")
            return z.read(rootfile.get("full-path"))
        except (KeyError, AttributeError):
            name = next(
                n for n in z.namelist()
                if n.lower().endswith((".xml", ".musicxml")) and not n.startswith("META-INF")
            )
            return z.read(name)


def read_xml_bytes(path: Path) -> bytes:
    return _read_mxl(path) if path.suffix.lower() == ".mxl" else path.read_bytes()


def _strip_meta_comment(header: bytes) -> bytes:
    return re.sub(rb"<!--\s*keylayers:.*?-->\s*\n?", b"", header, flags=re.DOTALL)


def read_build_meta(path: Path) -> dict | None:
    """Read keylayers build metadata comment from a generated MusicXML file, if present."""
    if not path.is_file():
        return None
    try:
        head = path.read_bytes()[:4096]
    except OSError:
        return None
    m = re.search(rb"<!--\s*keylayers:\s*(\{.*?\})\s*-->", head, flags=re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(1).decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (ValueError, UnicodeDecodeError):
        return None


def load(path: Path) -> tuple[bytes, ET.ElementTree]:
    """Parse a MusicXML (or .mxl) file, keeping its <?xml?>/<!DOCTYPE> header."""
    data = read_xml_bytes(path)
    m = re.search(rb"<score-(partwise|timewise)", data)
    header = data[: m.start()] if m else b""
    if b"<?xml" not in header:
        header = b'<?xml version="1.0" encoding="UTF-8"?>\n' + header
    return header, ET.ElementTree(ET.fromstring(data))


def save(path: Path, header: bytes, tree: ET.ElementTree, meta: dict | None = None) -> None:
    clean_header = _strip_meta_comment(header).rstrip()
    meta_line = f"\n<!-- {META_PREFIX} {json.dumps(meta, sort_keys=True)} -->".encode("utf-8") if meta else b""
    body = ET.tostring(tree.getroot(), encoding="utf-8", xml_declaration=False)
    path.write_bytes(clean_header + meta_line + b"\n" + body + b"\n")


# ---------- pitch, tie, hand, voice helpers ----------

def _pitch_key(note: ET.Element) -> tuple[int, int, int]:
    p = note.find("pitch")
    step = p.findtext("step", "C")
    return (int(p.findtext("octave", "4")), STEP_ORDER.get(step, 0), int(float(p.findtext("alter", "0") or 0)))


def _midi(note: ET.Element) -> int:
    p = note.find("pitch")
    step = p.findtext("step", "C")
    octave = int(p.findtext("octave", "4"))
    alter = int(float(p.findtext("alter", "0") or 0))
    return (octave + 1) * 12 + PC_MAP.get(step, 0) + alter


def _diatonic(note: ET.Element) -> int:
    p = note.find("pitch")
    step = p.findtext("step", "C")
    octave = int(p.findtext("octave", "4"))
    return octave * 7 + STEP_ORDER.get(step, 0)


def _key_x(note: ET.Element) -> float:
    m = _midi(note)
    return (m // 12) * _OCTAVE_CM + _KEY_X[m % 12]


def _name(note: ET.Element) -> str:
    p = note.find("pitch")
    return p.findtext("step", "") + ALTER_MAP.get((p.findtext("alter") or "").split(".")[0], "")


def _is_tie_continuation(note: ET.Element) -> bool:
    """True for any note continuing a tie (both the end of a tie and middle notes of a 3+ note tie)."""
    return any(t.get("type") == "stop" for t in note.findall("tie"))


def _voice_sort_key(note: ET.Element) -> tuple[int, int, str]:
    v = (note.findtext("voice", "1") or "1").strip()
    if v.isascii() and v.isdigit():
        return (0, int(v), v)
    return (1, 0, v)


def _target_sort_key(note: ET.Element) -> tuple[int, tuple[int, int, str]]:
    """Prefer primary (non-<chord/>) notes, then lowest voice."""
    return (1 if note.find("chord") is not None else 0, _voice_sort_key(note))


def _parse_finger(text: str | None) -> int | None:
    if not text:
        return None
    s = text.strip()
    if s in _UNCIRCLE:
        return int(_UNCIRCLE[s])
    if s.isascii() and s.isdigit():
        v = int(s)
        if 1 <= v <= 5:
            return v
    return None


def _is_circled(text: str | None) -> bool:
    return bool(text and text.strip() in _UNCIRCLE)


def _part_has_multiple_staves(part: ET.Element) -> bool:
    staves = {n.findtext("staff", "1") for n in part.iter("note") if n.find("pitch") is not None}
    return len(staves) > 1 or "2" in staves


def _is_left_hand(parts: list[ET.Element], part_idx: int, staff: str) -> bool:
    """Infer whether (part_idx, staff) is the left hand in standard 1-part or 2-part piano scores."""
    if _part_has_multiple_staves(parts[part_idx]):
        return staff == "2"
    return len(parts) >= 2 and part_idx == 1


def _key_sig_alters(fifths: int) -> dict[str, int]:
    alters = {s: 0 for s in "CDEFGAB"}
    if fifths > 0:
        for s in _SHARP_ORDER[: min(fifths, 7)]:
            alters[s] = 1
    elif fifths < 0:
        for s in _FLAT_ORDER[: min(-fifths, 7)]:
            alters[s] = -1
    return alters


def _is_ledger_line(note: ET.Element, clef: tuple[str, int]) -> bool:
    """True if note sits outside the 5 staff lines (needs a ledger line)."""
    d = _diatonic(note)
    sign, line = clef
    if sign == "G" and line == 2:
        # Treble staff: bottom line E4 (4*7+2=30), top line F5 (5*7+3=38); D4/G5 touch staff, C4/A5 need ledger lines.
        return d <= 4 * 7 + 0 or d >= 5 * 7 + 5
    if sign == "F" and line == 4:
        # Bass staff: bottom line G2 (2*7+4=18), top line A3 (3*7+5=26); F2/B3 touch staff, E2/C4 need ledger lines.
        return d <= 2 * 7 + 2 or d >= 4 * 7 + 0
    return False


# ---------- note names ----------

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


def remove_fingerings(root: ET.Element) -> int:
    """Remove all <fingering> elements, cleaning up empty <technical>/<notations> containers."""
    removed = 0
    for note in root.iter("note"):
        for notations in list(note.findall("notations")):
            for technical in list(notations.findall("technical")):
                for f in list(technical.findall("fingering")):
                    technical.remove(f)
                    removed += 1
                if len(technical) == 0 and not (technical.text or "").strip():
                    notations.remove(technical)
            if len(notations) == 0 and not (notations.text or "").strip():
                note.remove(notations)
    return removed


def onset_groups_timed(measure: ET.Element) -> list[tuple[str, int, list[ET.Element]]]:
    """Group the pitched notes of a measure by (staff, start time), across voices.
    Returns [(staff, onset, [notes])] in encounter order. Grace notes each get their own group."""
    groups: dict[tuple, list[ET.Element]] = {}
    time = last_onset = 0
    for el in measure:
        if el.tag == "backup":
            time = max(0, time - int(el.findtext("duration", "0") or 0))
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
            staff = el.findtext("staff", "1")
            key = (staff, onset, ("grace", id(el)) if is_grace and el.find("chord") is None else None)
            if is_grace and el.find("chord") is not None:
                key = next((k for k in reversed(groups) if k[0] == staff and k[2] and k[1] == onset), key)
            groups.setdefault(key, []).append(el)
    return [(k[0], k[1], notes) for k, notes in groups.items()]


def onset_groups(measure: ET.Element) -> list[list[ET.Element]]:
    """Group the pitched notes of a measure by (staff, start time), across voices.
    Grace notes each get their own group."""
    return [notes for _, _, notes in onset_groups_timed(measure)]


def _rest_onsets_by_staff(measure: ET.Element) -> dict[str, set[int]]:
    """Collect rest start times per staff in a measure (used by sparse modes to detect phrase breaks)."""
    rests: dict[str, set[int]] = {}
    time = 0
    for el in measure:
        if el.tag == "backup":
            time = max(0, time - int(el.findtext("duration", "0") or 0))
        elif el.tag == "forward":
            time += int(el.findtext("duration", "0") or 0)
        elif el.tag == "note":
            is_grace = el.find("grace") is not None
            if el.find("chord") is None:
                if el.find("rest") is not None:
                    rests.setdefault(el.findtext("staff", "1"), set()).add(time)
                if not is_grace:
                    time += int(el.findtext("duration", "0") or 0)
    return rests


def add_note_names(root: ET.Element, placement: str | None = None, *, sparse: bool = False) -> int:
    """Name pitched notes. Chords get one stacked label per distinct pitch, highest on top.

    When placement is None (default), treble / right-hand staves are placed 'above' and
    bass / left-hand staves are placed 'below' so they never collide with lyrics between staves.
    When sparse=True, only landmark notes are labeled (phrase starts / after rests, ledger lines,
    written accidentals, leaps >= 5th, and new chords) to encourage interval sight-reading.
    """
    remove_note_names(root)  # idempotent
    # Number our verses after the score's real lyric verses so they never share a line.
    real = [
        int(l.get("number"))
        for l in root.iter("lyric")
        if (l.get("number") or "").isascii() and (l.get("number") or "").isdigit()
    ]
    offset = max(real, default=0)
    parts = root.findall("part")
    count = 0

    for pi, part in enumerate(parts):
        clefs: dict[str, tuple[str, int]] = {}
        key_alters = _key_sig_alters(0)
        prev_pitches: dict[str, set[tuple[int, int, int]]] = {}
        prev_diatonics: dict[str, list[int]] = {}
        prev_had_rest: dict[str, bool] = {}

        for measure in part.findall("measure"):
            for attr in measure.findall("attributes"):
                fifths = attr.findtext("./key/fifths")
                if fifths is not None and fifths.strip().lstrip("+-").isdigit():
                    key_alters = _key_sig_alters(int(fifths.strip()))
                for clef_el in attr.findall("clef"):
                    st = clef_el.get("number", "1")
                    sign = (clef_el.findtext("sign") or "G").strip()
                    line = int(clef_el.findtext("line", "2") or 2)
                    clefs[st] = (sign, line)

            rests_by_staff = _rest_onsets_by_staff(measure)
            last_onset_seen: dict[str, int] = {}

            for staff, onset, group in onset_groups_timed(measure):
                pitched = [n for n in group if not _is_tie_continuation(n)]
                if not pitched:
                    continue

                # Deduplicate unison pitches across voices on the same staff.
                unique: dict[tuple[int, int, int], ET.Element] = {}
                for n in sorted(pitched, key=_target_sort_key):
                    unique.setdefault(_pitch_key(n), n)
                deduped = sorted(unique.values(), key=_pitch_key, reverse=True)
                pitch_set = set(unique)
                diatonics = [_diatonic(n) for n in deduped]

                is_lh = _is_left_hand(parts, pi, staff)
                staff_clef = clefs.get(staff, ("F", 4) if is_lh else ("G", 2))

                # Detect if a rest occurred on this staff since the previous onset in this measure.
                staff_rests = rests_by_staff.get(staff, set())
                prev_t = last_onset_seen.get(staff, -1)
                if any(prev_t < rt < onset for rt in staff_rests) or (prev_t == -1 and any(rt < onset for rt in staff_rests)):
                    prev_had_rest[staff] = True
                last_onset_seen[staff] = onset

                should_label = True
                if sparse:
                    first_or_after_rest = staff not in prev_pitches or prev_had_rest.get(staff, False)
                    has_ledger = any(_is_ledger_line(n, staff_clef) for n in deduped)
                    has_accidental = any(
                        n.find("accidental") is not None
                        or int(float(n.findtext("./pitch/alter", "0") or 0)) != key_alters.get(n.findtext("./pitch/step", "C"), 0)
                        for n in deduped
                    )
                    is_new_chord = len(deduped) >= 2 and pitch_set != prev_pitches.get(staff)
                    has_leap = False
                    if staff in prev_diatonics and prev_diatonics[staff]:
                        # Distance between closest melody/outer voices across consecutive onsets
                        prev_top, prev_bot = max(prev_diatonics[staff]), min(prev_diatonics[staff])
                        cur_top, cur_bot = max(diatonics), min(diatonics)
                        has_leap = abs(cur_top - prev_top) >= 4 or abs(cur_bot - prev_bot) >= 4
                    should_label = first_or_after_rest or has_ledger or has_accidental or is_new_chord or has_leap

                prev_pitches[staff] = pitch_set
                prev_diatonics[staff] = diatonics
                prev_had_rest[staff] = False

                if not should_label:
                    continue

                # One stack per staff per moment, attached to the primary note in pitched.
                target = min(pitched, key=_target_sort_key)
                note_place = placement if placement is not None else ("below" if is_lh else "above")
                for i, note in enumerate(deduped, start=1):
                    lyric = ET.Element("lyric", {"number": str(offset + i), "name": NOTE_NAME_TAG, "placement": note_place})
                    ET.SubElement(lyric, "syllabic").text = "single"
                    ET.SubElement(lyric, "text").text = _name(note)
                    _insert_lyric(target, lyric)
                    count += 1

            # If a staff had a rest after its last played note in this measure (or an all-rest measure), mark it.
            for st, rtimes in rests_by_staff.items():
                if any(rt > last_onset_seen.get(st, -1) for rt in rtimes):
                    prev_had_rest[st] = True
    return count


# ---------- fingering helpers ----------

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
    existing = technical.find("fingering")
    if existing is not None:
        existing.text = text
    else:
        ET.SubElement(technical, "fingering").text = text


def _clear_fingering(note: ET.Element) -> bool:
    removed = False
    for notations in list(note.findall("notations")):
        for technical in list(notations.findall("technical")):
            for f in list(technical.findall("fingering")):
                technical.remove(f)
                removed = True
            if len(technical) == 0 and not (technical.text or "").strip():
                notations.remove(technical)
        if len(notations) == 0 and not (notations.text or "").strip():
            note.remove(notations)
    return removed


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

    The last TAIL_GUARD notes of each staff are left alone (whole chords at the boundary are
    skipped together so a chord is never split in half): pianoplayer (3.0.2) re-uses a stale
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
                # Guard the whole chord together so we never carry half a chord into the tail.
                if any(id(n) in tail for n in chord):
                    continue
                for pk, finger in shape[1].items():
                    n = pitches[pk]
                    if not _is_tie_continuation(n):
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


# ---------- multi-voice normalization & mapping back ----------

def _measure_duration(measure: ET.Element) -> int:
    """Compute the timeline length of a measure in divisions."""
    time = max_time = 0
    for el in measure:
        if el.tag == "backup":
            time = max(0, time - int(el.findtext("duration", "0") or 0))
        elif el.tag == "forward":
            time += int(el.findtext("duration", "0") or 0)
        elif el.tag == "note" and el.find("grace") is None and el.find("chord") is None:
            time += int(el.findtext("duration", "0") or 0)
        max_time = max(max_time, time)
    return max_time


def _part_staves(part: ET.Element) -> list[str]:
    staves = {n.findtext("staff", "1") for n in part.iter("note") if n.find("pitch") is not None}
    return sorted(staves, key=lambda s: (0, int(s)) if s.isascii() and s.isdigit() else (1, s)) or ["1"]


def normalize_for_pianoplayer(root: ET.Element) -> ET.Element:
    """Build a clean MusicXML tree for pianoplayer where each staff is a single voice of
    onset-sorted, ascending-pitch chords (with multi-voice simultaneous notes merged and
    unisons deduplicated). Preserves measure numbers, divisions, and pre-existing anchors."""
    norm = ET.Element(root.tag, dict(root.attrib))
    for child in root:
        if child.tag != "part":
            norm.append(copy.deepcopy(child))
            continue

        new_part = ET.SubElement(norm, "part", dict(child.attrib))
        staves = _part_staves(child)

        for measure in child.findall("measure"):
            new_m = ET.SubElement(new_part, "measure", dict(measure.attrib))
            for attr in measure.findall("attributes"):
                new_m.append(copy.deepcopy(attr))

            m_dur = _measure_duration(measure)
            # Collect non-grace, non-tie-continuation notes grouped by (staff, onset).
            by_staff_onset: dict[tuple[str, int], dict[tuple[int, int, int], tuple[int, str | None, ET.Element]]] = {}
            for staff, onset, group in onset_groups_timed(measure):
                for n in group:
                    if n.find("grace") is not None or _is_tie_continuation(n):
                        continue
                    pk = _pitch_key(n)
                    dur = max(1, int(n.findtext("duration", "1") or 1))
                    fing = _fingering(n)
                    slot = by_staff_onset.setdefault((staff, onset), {})
                    if pk not in slot:
                        slot[pk] = (dur, fing, n)
                    else:
                        old_dur, old_fing, old_n = slot[pk]
                        # Keep longest duration and any written fingering.
                        slot[pk] = (max(old_dur, dur), old_fing or fing, old_n)

            for s_idx, staff in enumerate(staves):
                if s_idx > 0 and m_dur > 0:
                    b = ET.SubElement(new_m, "backup")
                    ET.SubElement(b, "duration").text = str(m_dur)

                onsets = sorted(o for (st, o) in by_staff_onset if st == staff)
                cur = 0
                for onset in onsets:
                    if onset > cur:
                        fwd = ET.SubElement(new_m, "forward")
                        ET.SubElement(fwd, "duration").text = str(onset - cur)
                    elif onset < cur:
                        b = ET.SubElement(new_m, "backup")
                        ET.SubElement(b, "duration").text = str(cur - onset)

                    entries = sorted(by_staff_onset[(staff, onset)].items(), key=lambda kv: kv[0])
                    chord_dur = max(dur for _, (dur, _, _) in entries)
                    for i, (_pk, (_dur, fing, orig_n)) in enumerate(entries):
                        nn = ET.SubElement(new_m, "note")
                        if i > 0:
                            ET.SubElement(nn, "chord")
                        nn.append(copy.deepcopy(orig_n.find("pitch")))
                        ET.SubElement(nn, "duration").text = str(chord_dur)
                        ET.SubElement(nn, "voice").text = staff
                        ET.SubElement(nn, "staff").text = staff
                        if fing:
                            _set_fingering(nn, fing)
                    cur = onset + chord_dur

                if m_dur > cur:
                    fwd = ET.SubElement(new_m, "forward")
                    ET.SubElement(fwd, "duration").text = str(m_dur - cur)
                elif cur > m_dur:
                    b = ET.SubElement(new_m, "backup")
                    ET.SubElement(b, "duration").text = str(cur - m_dur)

    return norm


def apply_fingerings(orig_root: ET.Element, solved_root: ET.Element) -> int:
    """Copy fingerings solved on a normalized tree back onto the untouched original MusicXML tree.

    Original written fingerings that pianoplayer processed are shown circled (①–⑤);
    all newly generated or carried-forward fingerings are plain digits (1–5).
    Returns the number of notes that now carry a fingering.
    """
    solved_map: dict[tuple[int, int, str, int, tuple[int, int, int]], str] = {}
    for pi, part in enumerate(solved_root.findall("part")):
        for mi, measure in enumerate(part.findall("measure")):
            for staff, onset, group in onset_groups_timed(measure):
                for n in group:
                    if n.find("grace") is not None or _is_tie_continuation(n):
                        continue
                    f = _fingering(n)
                    if f:
                        solved_map[(pi, mi, staff, onset, _pitch_key(n))] = f

    written_count = 0
    for pi, part in enumerate(orig_root.findall("part")):
        for mi, measure in enumerate(part.findall("measure")):
            for staff, onset, group in onset_groups_timed(measure):
                active = [n for n in group if n.find("grace") is None and not _is_tie_continuation(n)]
                by_pitch: dict[tuple[int, int, int], list[ET.Element]] = {}
                for n in active:
                    by_pitch.setdefault(_pitch_key(n), []).append(n)
                for pk, pitch_notes in by_pitch.items():
                    solved = solved_map.get((pi, mi, staff, onset, pk))
                    if not solved:
                        continue
                    plain = _UNCIRCLE.get(solved.strip(), solved.strip())
                    orig_anchors = [n for n in pitch_notes if _fingering(n)]
                    if orig_anchors:
                        # Circle original written fingerings (matching pianoplayer's convention).
                        for n in orig_anchors:
                            orig_val = _UNCIRCLE.get(_fingering(n).strip(), _fingering(n).strip())
                            _set_fingering(n, _CIRCLE.get(orig_val, orig_val))
                            written_count += 1
                    else:
                        # Put the fingering on one primary note so unisons don't double-print.
                        target = min(pitch_notes, key=_target_sort_key)
                        _set_fingering(target, plain)
                        written_count += 1
    return written_count


# ---------- fingering repair ----------

def _staff_onset_chords(part: ET.Element):
    """Yield (staff, onset, {pitch_key: primary_note}) for every non-grace, non-tie-stop onset."""
    for measure in part.findall("measure"):
        for staff, onset, group in onset_groups_timed(measure):
            active = [n for n in group if n.find("grace") is None and not _is_tie_continuation(n)]
            if not active:
                continue
            by_pitch: dict[tuple[int, int, int], list[ET.Element]] = {}
            for n in active:
                by_pitch.setdefault(_pitch_key(n), []).append(n)
            primary: dict[tuple[int, int, int], ET.Element] = {}
            for pk, ns in by_pitch.items():
                anchors = [n for n in ns if _fingering(n)]
                primary[pk] = anchors[0] if anchors else min(ns, key=_target_sort_key)
            yield staff, onset, primary


def fill_repeated_chords(root: ET.Element) -> int:
    """Copy fingerings into blank notes of an identical repeated chord (both forward and
    backward across adjacent repeats on the same staff). Tied continuation notes stay blank."""
    filled = 0
    for part in root.findall("part"):
        per_staff: dict[str, list[dict[tuple[int, int, int], ET.Element]]] = {}
        for staff, _onset, primary in _staff_onset_chords(part):
            per_staff.setdefault(staff, []).append(primary)

        for seq in per_staff.values():
            # Forward pass, then backward pass so a complete chord later in a repeat block
            # also repairs an incomplete first chord.
            for ordered in (seq, list(reversed(seq))):
                prev: dict[tuple[int, int, int], str] | None = None
                for pitches in ordered:
                    same = bool(prev) and set(prev) == set(pitches)
                    if same:
                        for pk, n in pitches.items():
                            if _fingering(n) is None and not _is_tie_continuation(n):
                                val = prev[pk]
                                _set_fingering(n, _UNCIRCLE.get(val, val))
                                filled += 1
                    if all(_fingering(n) for n in pitches.values()):
                        prev = {pk: _fingering(n) for pk, n in pitches.items()}
                    elif not same:
                        prev = None
    return filled


def complete_partial_chords(root: ET.Element, hand_size: str = "M") -> int:
    """Fill blank notes inside partially-fingered chords (e.g. when pianoplayer dropped the
    bottom note of a chord due to a tight start_finger constraint), using relaxed hand geometry
    and strict finger ordering. Leaves unplayable spans or inconsistent anchors untouched."""
    hf = _SIZE_FACTORS.get(hand_size, _SIZE_FACTORS["M"])
    parts = root.findall("part")
    filled = 0

    for pi, part in enumerate(parts):
        for staff, _onset, pitches in _staff_onset_chords(part):
            if len(pitches) < 2 or len(pitches) > 5:
                continue
            ordered = [pitches[pk] for pk in sorted(pitches)]
            fixed = [_parse_finger(_fingering(n)) for n in ordered]
            if all(f is not None for f in fixed) or all(f is None for f in fixed):
                continue
            if _midi(ordered[-1]) - _midi(ordered[0]) > 14:
                continue  # exceeds comfortable single-hand span; don't guess

            is_lh = _is_left_hand(parts, pi, staff)
            # Check that already-assigned fingers are strictly monotonic for this hand.
            assigned = [(i, f) for i, f in enumerate(fixed) if f is not None]
            monotonic = all(
                (b_f < a_f if is_lh else b_f > a_f)
                for (_, a_f), (_, b_f) in zip(assigned, assigned[1:])
            )
            if not monotonic:
                continue

            xs = [_key_x(n) for n in ordered]
            n_notes = len(ordered)
            # Candidate ascending finger tuples (for LH, descending fingers on ascending pitches).
            best_combo: tuple[int, ...] | None = None
            best_err = float("inf")
            for combo in itertools.combinations((1, 2, 3, 4, 5), n_notes):
                cand = tuple(reversed(combo)) if is_lh else combo
                if any(f is not None and cand[i] != f for i, f in enumerate(fixed)):
                    continue
                # Score how closely inter-finger distances match relaxed hand geometry.
                err = 0.0
                for a, b in zip(range(n_notes), range(1, n_notes)):
                    actual_dx = abs(xs[b] - xs[a])
                    rest_dx = abs(_FREST[cand[b]] - _FREST[cand[a]]) * hf
                    err += abs(actual_dx - rest_dx)
                if err < best_err:
                    best_err = err
                    best_combo = cand

            if best_combo is not None:
                for n, f, cur in zip(ordered, best_combo, fixed):
                    if cur is None:
                        _set_fingering(n, str(f))
                        filled += 1
    return filled


# ---------- post-fingering validation ----------

@dataclass
class ValidationIssue:
    measure: str
    hand: str
    kind: str
    detail: str


def validate_fingerings(
    root: ET.Element,
    *,
    right_only: bool = False,
    left_only: bool = False,
    max_measures: int | None = None,
) -> list[ValidationIssue]:
    """Audit fingerings for physically impossible simultaneous assignments, unplayable
    single-hand spans, or remaining blank played notes."""
    issues: list[ValidationIssue] = []
    parts = root.findall("part")

    for pi, part in enumerate(parts):
        for m_idx, measure in enumerate(part.findall("measure"), start=1):
            mnum = measure.get("number") or str(m_idx)
            if max_measures is not None:
                num_val = int(mnum) if mnum.isascii() and mnum.isdigit() else m_idx
                if num_val > max_measures:
                    break
            for staff, _onset, group in onset_groups_timed(measure):
                active = [n for n in group if n.find("grace") is None and not _is_tie_continuation(n)]
                if not active:
                    continue
                is_lh = _is_left_hand(parts, pi, staff)
                if right_only and is_lh:
                    continue
                if left_only and not is_lh:
                    continue
                hand = "LH" if is_lh else "RH"

                # Deduplicate by pitch, preferring annotated notes.
                by_pitch: dict[tuple[int, int, int], list[ET.Element]] = {}
                for n in active:
                    by_pitch.setdefault(_pitch_key(n), []).append(n)
                ordered_pks = sorted(by_pitch)
                primary = []
                for pk in ordered_pks:
                    ns = by_pitch[pk]
                    annotated = [n for n in ns if _fingering(n)]
                    primary.append(annotated[0] if annotated else ns[0])

                span = _midi(primary[-1]) - _midi(primary[0]) if len(primary) >= 2 else 0
                if span > 15:
                    issues.append(
                        ValidationIssue(
                            mnum,
                            hand,
                            "span",
                            f"simultaneous span {_name(primary[0])}–{_name(primary[-1])} ({span} semitones) exceeds one hand",
                        )
                    )

                fingered = [(n, _parse_finger(_fingering(n))) for n in primary]
                blanks = [n for n, f in fingered if f is None]
                if blanks:
                    names = ", ".join(_name(n) for n in blanks)
                    issues.append(ValidationIssue(mnum, hand, "missing", f"unfingered note(s): {names}"))

                present = [(n, f) for n, f in fingered if f is not None]
                for (na, fa), (nb, fb) in zip(present, present[1:]):
                    if fa == fb:
                        issues.append(
                            ValidationIssue(
                                mnum,
                                hand,
                                "duplicate",
                                f"same finger {fa} on simultaneous {_name(na)} and {_name(nb)}",
                            )
                        )
                    elif (not is_lh and fb < fa) or (is_lh and fb > fa):
                        issues.append(
                            ValidationIssue(
                                mnum,
                                hand,
                                "inverted",
                                f"inverted fingers {_name(na)}({fa}) and {_name(nb)}({fb})",
                            )
                        )
    return issues


def format_validation_summary(issues: list[ValidationIssue]) -> list[str]:
    """Condense validation issues into a few readable warning lines."""
    if not issues:
        return []
    by_kind: dict[str, list[ValidationIssue]] = {}
    for iss in issues:
        by_kind.setdefault(iss.kind, []).append(iss)

    labels = {
        "duplicate": "same finger on two simultaneous notes",
        "inverted": "inverted finger order in a chord",
        "span": "simultaneous span > 15 semitones (likely vocal cue or split across hands)",
        "missing": "unfingered note(s)",
    }
    lines: list[str] = []
    for kind in ("duplicate", "inverted", "span", "missing"):
        xs = by_kind.get(kind)
        if not xs:
            continue
        bars = sorted({f"m.{x.measure} ({x.hand})" for x in xs}, key=lambda s: (int(re.search(r"\d+", s).group()) if re.search(r"\d+", s) else 0, s))
        preview = ", ".join(bars[:8]) + (f", +{len(bars) - 8} more" if len(bars) > 8 else "")
        lines.append(f"WARNING: {len(xs)}x {labels[kind]} — {preview}")
    return lines


# ---------- editorial / sparse fingerings ----------

def sparsify_fingerings(root: ET.Element) -> int:
    """Hide redundant consecutive stepwise/5-finger-position fingerings, keeping fingerings
    where a piano edition writes them: phrase starts (first note / after rest), chords,
    user anchors (circled), repeated-note finger changes, thumb crossings, leaps, and
    periodic check-ins. Returns the number of redundant fingerings hidden."""
    parts = root.findall("part")
    hidden = 0

    for pi, part in enumerate(parts):
        prev_info: dict[str, tuple[int, int] | None] = {}  # staff -> (diatonic, finger)
        had_rest: dict[str, bool] = {}
        run_hidden: dict[str, int] = {}

        for measure in part.findall("measure"):
            rests_by_staff = _rest_onsets_by_staff(measure)
            last_onset_seen: dict[str, int] = {}

            for staff, onset, group in onset_groups_timed(measure):
                active = [n for n in group if n.find("grace") is None and not _is_tie_continuation(n)]
                if not active:
                    continue

                staff_rests = rests_by_staff.get(staff, set())
                prev_t = last_onset_seen.get(staff, -1)
                if any(prev_t < rt < onset for rt in staff_rests) or (prev_t == -1 and any(rt < onset for rt in staff_rests)):
                    had_rest[staff] = True
                last_onset_seen[staff] = onset

                by_pitch: dict[tuple[int, int, int], list[ET.Element]] = {}
                for n in active:
                    by_pitch.setdefault(_pitch_key(n), []).append(n)

                # Chords (2+ distinct pitches): always keep chord fingerings, reset melodic position state.
                if len(by_pitch) >= 2:
                    prev_info[staff] = None
                    had_rest[staff] = False
                    run_hidden[staff] = 0
                    continue

                ns = next(iter(by_pitch.values()))
                annotated = [n for n in ns if _fingering(n)]
                if not annotated:
                    prev_info[staff] = None
                    continue
                note = annotated[0]
                raw_f = _fingering(note)
                finger = _parse_finger(raw_f)
                if finger is None:
                    prev_info[staff] = None
                    continue

                cur_d = _diatonic(note)
                is_lh = _is_left_hand(parts, pi, staff)
                is_anchor = _is_circled(raw_f)
                is_black_thumb = finger == 1 and (_midi(note) % 12) in {1, 3, 6, 8, 10}
                prev = prev_info.get(staff)

                keep = True
                if not is_anchor and not had_rest.get(staff, False) and prev is not None and run_hidden.get(staff, 0) < 8:
                    prev_d, prev_f = prev
                    dd = cur_d - prev_d
                    df = (prev_f - finger) if is_lh else (finger - prev_f)
                    if dd == 0 and df == 0:
                        # Repeated pitch on the exact same finger: keep the first, hide repeats.
                        keep = False
                    elif dd == df and abs(dd) <= 2 and not is_black_thumb:
                        # Natural 5-finger position (stepwise or natural third): redundant.
                        keep = False

                prev_info[staff] = (cur_d, finger)
                had_rest[staff] = False
                if keep:
                    run_hidden[staff] = 0
                else:
                    if _clear_fingering(note):
                        hidden += 1
                        run_hidden[staff] = run_hidden.get(staff, 0) + 1

            for st, rtimes in rests_by_staff.items():
                if any(rt > last_onset_seen.get(st, -1) for rt in rtimes):
                    had_rest[st] = True
    return hidden


# ---------- pipeline helpers ----------

def prepare_input(src: Path, dst: Path) -> list[int]:
    """Write pianoplayer's input: written fingerings carried forward, with multi-voice
    staves normalized into onset-sorted ascending chords."""
    header, tree = load(src)
    work = copy.deepcopy(tree.getroot())
    filled = propagate_written(work)
    norm = normalize_for_pianoplayer(work)
    save(dst, header, ET.ElementTree(norm))
    return filled


def finish_output(
    orig_src: Path,
    solved_path: Path,
    out_path: Path,
    *,
    hand_size: str = "M",
    sparse: bool = False,
    right_only: bool = False,
    left_only: bool = False,
    max_measures: int | None = None,
    meta: dict | None = None,
) -> tuple[int, list[ValidationIssue]]:
    """Map pianoplayer's solved fingerings back onto orig_src, repair chord blanks,
    optionally apply editorial sparse filtering, validate, and save to out_path."""
    header, orig_tree = load(orig_src)
    orig_root = orig_tree.getroot()
    _, solved_tree = load(solved_path)

    apply_fingerings(orig_root, solved_tree.getroot())
    fill_repeated_chords(orig_root)
    complete_partial_chords(orig_root, hand_size=hand_size)
    fill_repeated_chords(orig_root)

    issues = validate_fingerings(
        orig_root,
        right_only=right_only,
        left_only=left_only,
        max_measures=max_measures,
    )

    if sparse:
        sparsify_fingerings(orig_root)

    total = sum(1 for _ in orig_root.iter("fingering"))
    save(out_path, header, orig_tree, meta=meta)
    return total, issues


# ---------- file-level ----------

def write_note_names(
    src: Path,
    dst: Path,
    placement: str | None = None,
    *,
    sparse: bool = False,
    strip_fingerings: bool = False,
    meta: dict | None = None,
) -> int:
    """Read src (MusicXML or .mxl), add note names, write dst. Returns the number of names added."""
    header, tree = load(src)
    root = tree.getroot()
    if strip_fingerings:
        remove_fingerings(root)
    n = add_note_names(root, placement, sparse=sparse)
    save(dst, header, tree, meta=meta)
    return n
