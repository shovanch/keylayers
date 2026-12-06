"""keylayers: build learning versions of every song in songs/<name>/.

    songs/the-scientist/the-scientist.mxl                         <- your original score (any name)
    songs/the-scientist/the-scientist-note-names.musicxml         <- note names
    songs/the-scientist/the-scientist-note-names-fingered.musicxml <- note names + fingerings
    songs/the-scientist/the-scientist-fingered.musicxml           <- fingerings only

Learn with the most help first, then drop a layer at a time until you read the original.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCORE_EXTS = {".musicxml", ".xml", ".mxl", ".mscz", ".mscx"}
MIDI_EXTS = {".mid", ".midi"}
# variant key -> filename suffix (before .musicxml), in learning order
VARIANTS = {
    "note-names-fingered": "-note-names-fingered",
    "note-names": "-note-names",
    "fingered": "-fingered",
}
VARIANT_LABELS = {
    "original": "original",
    "note-names-fingered": "note names + fingerings",
    "note-names": "note names",
    "fingered": "fingerings",
}
HAND_SIZES = ["XXS", "XS", "S", "M", "L", "XL", "XXL"]
HAND_SIZE_HINTS = {
    "XXS": "~7 cm span  (very small child)",
    "XS": "~10 cm span (child)",
    "S": "~13 cm span (small hand, < octave)",
    "M": "~17 cm span (compact octave, default)",
    "L": "~21 cm span (full adult span / 9th)",
    "XL": "~23 cm span (large hand / 10th)",
    "XXL": "~25 cm span (very large hand)",
}
MUSESCORE_BINS = ["mscore", "musescore", "mscore4portable", "musescore4", "MuseScore4", "mscore3", "musescore3"]


class SongError(Exception):
    pass


def find_root() -> Path:
    """Project root = nearest parent containing songs/ or pyproject.toml (falls back to cwd)."""
    cwd = Path.cwd().resolve()
    for d in [cwd, *cwd.parents]:
        if (d / "songs").is_dir() or (d / "pyproject.toml").is_file():
            return d
    return cwd


def variant_path(song_dir: Path, key: str) -> Path:
    return song_dir / f"{song_dir.name}{VARIANTS[key]}.musicxml"


def is_generated(song_dir: Path, p: Path) -> bool:
    return any(p.name == variant_path(song_dir, k).name for k in VARIANTS)


def find_raw(song_dir: Path) -> Path:
    files = [
        p for p in sorted(song_dir.iterdir())
        if p.is_file() and not p.name.startswith(".") and not is_generated(song_dir, p)
    ]
    scores = [p for p in files if p.suffix.lower() in SCORE_EXTS]
    midis = [p for p in files if p.suffix.lower() in MIDI_EXTS]
    if len(scores) == 1:
        return scores[0]
    if len(scores) > 1:
        names = ", ".join(p.name for p in scores)
        raise SongError(f"more than one score found ({names}); keep only one original score in the folder")
    if midis:
        raise SongError(
            f"{midis[0].name} is MIDI. pianoplayer can only write fingered MusicXML from a MusicXML input. "
            "Open the MIDI in MuseScore, export it as MusicXML (.mxl or .musicxml), and drop that file here instead."
        )
    raise SongError("no score found; put a .mxl / .musicxml / .xml / .mscz file in this folder")


def find_musescore() -> str | None:
    env = os.environ.get("MUSESCORE")
    if env:
        return env
    for name in MUSESCORE_BINS:
        found = shutil.which(name)
        if found:
            return found
    return None


def convert_musescore(raw: Path, tmpdir: Path) -> Path:
    exe = find_musescore()
    if not exe:
        raise SongError(
            f"{raw.name} is a MuseScore file and no MuseScore executable was found. "
            "Either export it as MusicXML from MuseScore (File > Export > MusicXML) "
            "or set MUSESCORE=/path/to/mscore."
        )
    out = tmpdir / (raw.stem + ".musicxml")
    res = subprocess.run([exe, "-o", str(out), str(raw)], capture_output=True, text=True)
    if res.returncode != 0 or not out.exists():
        raise SongError(f"MuseScore conversion failed:\n{res.stdout}{res.stderr}")
    return out


def pianoplayer_exe() -> str:
    bindir = Path(sys.executable).parent
    for name in ("pianoplayer", "pianoplayer.exe"):
        if (bindir / name).exists():
            return str(bindir / name)
    found = shutil.which("pianoplayer")
    if not found:
        raise SongError("pianoplayer executable not found; run 'uv sync'")
    return found


def launch_gui(songs_dir: Path) -> int:
    """Open pianoplayer's own Tk GUI, starting in the songs folder (blocks until it closes)."""
    try:
        return subprocess.run([pianoplayer_exe(), "--gui"], cwd=songs_dir).returncode
    except KeyboardInterrupt:
        return 130


def newer(out: Path, src: Path) -> bool:
    return out.exists() and out.stat().st_mtime >= src.stat().st_mtime


def is_partial_meta(meta: dict | None) -> bool:
    if not meta:
        return False
    return bool(meta.get("measures")) or meta.get("hands", "both") != "both"


def variant_meta(song_dir: Path, key: str) -> dict | None:
    from .annotate import read_build_meta

    return read_build_meta(variant_path(song_dir, key))


def variant_state(song_dir: Path) -> dict[str, str]:
    """For each variant: 'ok', 'partial', 'stale' (older than what it is built from) or 'missing'."""
    from .annotate import read_build_meta

    raw = find_raw(song_dir)
    fingered = variant_path(song_dir, "fingered")
    built_from = {"note-names": raw, "fingered": raw, "note-names-fingered": fingered}
    state = {}
    for key in VARIANTS:
        p = variant_path(song_dir, key)
        if not p.exists():
            state[key] = "missing"
        elif key == "note-names-fingered" and not newer(fingered, raw):
            state[key] = "stale"
        elif not newer(p, built_from[key]):
            state[key] = "stale"
        elif key in ("fingered", "note-names-fingered") and is_partial_meta(read_build_meta(p)):
            state[key] = "partial"
        else:
            state[key] = "ok"
    return state


def run_pianoplayer(
    src: Path,
    out: Path,
    args: argparse.Namespace,
    extra: list[str],
    tmpdir: Path,
) -> tuple[int, int, list[str]]:
    """Run pianoplayer on normalized src, map fingerings back onto src, validate, and write out.
    Returns (fingerings, fingerings carried forward, validation warning lines)."""
    from .annotate import finish_output, format_validation_summary, prepare_input

    sparse_fing = bool(getattr(args, "sparse_fingerings", False) or getattr(args, "sparse", False))
    tmp_solved = tmpdir / ("solved-" + out.name)
    tmp_final = tmpdir / out.name
    prepared = tmpdir / "in" / (src.stem + ".musicxml")
    prepared.parent.mkdir(exist_ok=True)
    carried = prepare_input(src, prepared)
    cmd = [pianoplayer_exe(), str(prepared), "-o", str(tmp_solved)]
    if args.hand_size:
        cmd += ["--hand-size", args.hand_size]
    if args.right_only:
        cmd.append("-r")
    if args.left_only:
        cmd.append("-l")
    if args.measures:
        cmd += ["-n", str(args.measures)]
    cmd += extra
    print(f"  $ pianoplayer {src.name} -o {out.name} {' '.join(cmd[4:])}".rstrip(), flush=True)
    res = subprocess.run(cmd, cwd=tmpdir)
    if res.returncode != 0:
        raise SongError(f"pianoplayer exited with code {res.returncode}")
    if not tmp_solved.exists():
        raise SongError("pianoplayer finished but wrote no output")

    hands = "right" if args.right_only else ("left" if args.left_only else "both")
    meta = {
        "hand_size": args.hand_size or "M",
        "hands": hands,
        "measures": args.measures,
        "sparse_fingerings": sparse_fing,
        "extra": extra,
    }
    n, issues = finish_output(
        src,
        tmp_solved,
        tmp_final,
        hand_size=args.hand_size or "M",
        sparse=sparse_fing,
        right_only=args.right_only,
        left_only=args.left_only,
        max_measures=args.measures,
        meta=meta,
    )
    if n == 0:
        raise SongError("output contains no fingerings (check the score has piano staves)")
    shutil.move(str(tmp_final), out)
    return n, len(carried), format_validation_summary(issues)


def build_song(song_dir: Path, args: argparse.Namespace, extra: list[str]) -> list[str]:
    """Bring every variant of one song up to date. Returns one message per file written (plus any warnings)."""
    from .annotate import read_build_meta, write_note_names

    raw = find_raw(song_dir)
    names_out = variant_path(song_dir, "note-names")
    fing_out = variant_path(song_dir, "fingered")
    both_out = variant_path(song_dir, "note-names-fingered")
    sparse_names = bool(getattr(args, "sparse_names", False) or getattr(args, "sparse", False))
    sparse_fing = bool(getattr(args, "sparse_fingerings", False) or getattr(args, "sparse", False))
    msgs = []

    with tempfile.TemporaryDirectory() as td:
        tmpdir = Path(td)
        src = convert_musescore(raw, tmpdir) if raw.suffix.lower() in {".mscz", ".mscx"} else raw

        names_meta = read_build_meta(names_out)
        names_mode_changed = names_meta is not None and bool(names_meta.get("sparse_names", False)) != sparse_names
        if args.force or not newer(names_out, raw) or names_mode_changed or (sparse_names and names_meta is None):
            n = write_note_names(
                src,
                names_out,
                sparse=sparse_names,
                strip_fingerings=True,
                meta={"sparse_names": sparse_names},
            )
            tag = ", sparse" if sparse_names else ""
            msgs.append(f"wrote {names_out.name} ({n} note names{tag})")

        # Changing fingering options or replacing a previous partial preview rebuilds fingered.
        fing_meta = read_build_meta(fing_out)
        fing_mode_changed = fing_meta is not None and bool(fing_meta.get("sparse_fingerings", False)) != sparse_fing
        fing_was_partial = is_partial_meta(fing_meta) and not (args.right_only or args.left_only or args.measures)
        fingering_opts = bool(
            args.hand_size or args.right_only or args.left_only or args.measures or sparse_fing or extra
        )
        if not args.names_only and (
            args.force
            or fingering_opts
            or fing_mode_changed
            or fing_was_partial
            or not newer(fing_out, raw)
        ):
            n, carried, warnings = run_pianoplayer(src, fing_out, args, extra, tmpdir)
            parts_note = [f"{n} fingerings"]
            if sparse_fing:
                parts_note.append("sparse")
            if carried:
                parts_note.append(f"{carried} carried forward from written fingerings")
            msgs.append(f"wrote {fing_out.name} ({', '.join(parts_note)})")
            msgs.extend(warnings)

        both_meta = read_build_meta(both_out)
        both_mode_changed = both_meta is not None and bool(both_meta.get("sparse_names", False)) != sparse_names
        if newer(fing_out, raw) and (
            args.force or not newer(both_out, fing_out) or both_mode_changed or (sparse_names and both_meta is None)
        ):
            cur_fing_meta = read_build_meta(fing_out) or {}
            combined_meta = {**cur_fing_meta, "sparse_names": sparse_names}
            write_note_names(fing_out, both_out, sparse=sparse_names, strip_fingerings=False, meta=combined_meta)
            msgs.append(f"wrote {both_out.name}")
    return msgs or ["up to date (use -f to rebuild)"]


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    extra: list[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]

    p = argparse.ArgumentParser(
        prog="keylayers",
        description="Build learning versions of the scores in songs/<name>/: "
        "<name>-note-names, <name>-note-names-fingered and <name>-fingered (.musicxml). "
        "With no arguments in a terminal, opens an interactive menu.",
        epilog="Anything after '--' is passed straight to pianoplayer, e.g. keylayers the-scientist -- -d 7 -b",
    )
    p.add_argument("songs", nargs="*", help="song folder names (default: interactive menu in a terminal, else all songs)")
    p.add_argument("-a", "--all", action="store_true", help="process every song without the interactive menu")
    p.add_argument("-f", "--force", action="store_true", help="rebuild even if outputs are newer than the score")
    p.add_argument("--names-only", action="store_true", help="only write the note-names version (skips pianoplayer, fast)")
    p.add_argument("--sparse", action="store_true", help="editorial mode for both note names (landmarks) and fingerings (shifts/chords)")
    p.add_argument("--sparse-names", action="store_true", help="only label landmark notes (phrase starts, ledger lines, accidentals, leaps, new chords)")
    p.add_argument("--sparse-fingerings", action="store_true", help="hide redundant consecutive stepwise fingerings (keep shifts, crossings, chords, anchors)")
    p.add_argument("--hand-size", choices=HAND_SIZES, type=str.upper, help="hand size preset (pianoplayer default: M)")
    p.add_argument("-r", "--right-only", action="store_true", help="right hand fingering only")
    p.add_argument("-l", "--left-only", action="store_true", help="left hand fingering only")
    p.add_argument("-n", "--measures", type=int, help="finger only the first N measures (quick preview)")
    p.add_argument("--gui", action="store_true", help="open pianoplayer's own GUI instead")
    p.add_argument("--songs-dir", type=Path, help="songs directory (default: <project>/songs)")
    args = p.parse_args(argv)

    songs_dir = (args.songs_dir or find_root() / "songs").resolve()

    if args.gui:
        songs_dir.mkdir(parents=True, exist_ok=True)
        return launch_gui(songs_dir)

    if not args.songs and not args.all and not extra and sys.stdin.isatty() and sys.stdout.isatty():
        from .interactive import run

        try:
            return run(songs_dir)
        except KeyboardInterrupt:
            return 130

    if not songs_dir.is_dir():
        songs_dir.mkdir(parents=True)
        print(f"Created {songs_dir}. Make a folder per song inside it, drop a score in, and re-run.")
        return 0

    if args.songs:
        names = [Path(s.rstrip("/\\")).name for s in args.songs]
        missing = [n for n in names if not (songs_dir / n).is_dir()]
        if missing:
            p.error(f"no such song folder(s) in {songs_dir}: {', '.join(missing)}")
        dirs = [songs_dir / n for n in names]
    else:
        dirs = sorted(d for d in songs_dir.iterdir() if d.is_dir() and not d.name.startswith("."))
        if not dirs:
            print(f"No song folders in {songs_dir}. Create e.g. songs/the-scientist/ and drop a score in it.")
            return 0

    failed = 0
    for d in dirs:
        print(f"* {d.name}", flush=True)
        try:
            for msg in build_song(d, args, extra):
                print(f"  {msg}")
        except SongError as e:
            failed += 1
            print(f"  ERROR: {e}", file=sys.stderr)
    if len(dirs) > 1:
        print(f"\n{len(dirs) - failed}/{len(dirs)} songs ok")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
