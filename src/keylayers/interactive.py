"""Interactive menu for keylayers (runs when you call `keylayers` with no arguments in a terminal)."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
from pathlib import Path

import questionary
from questionary import Choice
from rich.console import Console
from rich.table import Table

from .cli import (
    HAND_SIZE_HINTS,
    HAND_SIZES,
    MIDI_EXTS,
    SCORE_EXTS,
    VARIANT_LABELS,
    VARIANTS,
    SongError,
    build_song,
    find_raw,
    launch_gui,
    variant_meta,
    variant_path,
    variant_state,
)

console = Console()


def song_dirs(songs_dir: Path) -> list[Path]:
    return sorted(d for d in songs_dir.iterdir() if d.is_dir() and not d.name.startswith("."))


def song_status(d: Path) -> tuple[dict[str, str] | None, str]:
    """Return (variant states or None on problem, original filename or problem text)."""
    try:
        return variant_state(d), find_raw(d).name
    except SongError as e:
        return None, str(e)


def needs_work(state: dict[str, str] | None) -> bool:
    return state is not None and any(v != "ok" for v in state.values())


def format_cell(d: Path, key: str, st: str) -> str:
    if st == "missing":
        return "[dim]·[/]"
    if st == "stale":
        return "[yellow]outdated[/]"
    meta = variant_meta(d, key) or {}
    if st == "partial":
        tags = []
        if meta.get("measures"):
            tags.append(f"{meta['measures']}m")
        if meta.get("hands") == "right":
            tags.append("RH")
        elif meta.get("hands") == "left":
            tags.append("LH")
        suffix = f" ({', '.join(tags)})" if tags else ""
        return f"[yellow]partial{suffix}[/]"
    sparse_tags = []
    if key in ("note-names", "note-names-fingered") and meta.get("sparse_names"):
        sparse_tags.append("names")
    if key in ("fingered", "note-names-fingered") and meta.get("sparse_fingerings"):
        sparse_tags.append("fing")
    if sparse_tags:
        label = "sparse" if key != "note-names-fingered" or len(sparse_tags) == 2 else f"sparse {sparse_tags[0]}"
        return f"[green]✓[/] [dim]{label}[/]"
    return "[green]✓[/]"


def show_songs(songs_dir: Path) -> list[tuple[Path, dict[str, str] | None, str]]:
    rows = [(d, *song_status(d)) for d in song_dirs(songs_dir)]
    if not rows:
        console.print(f"[dim]No songs yet in {songs_dir}. Choose 'Add a song' to get started.[/]")
        return rows
    t = Table(title="Songs", title_justify="left", show_edge=False, header_style="bold")
    t.add_column("Song")
    t.add_column("Original", overflow="fold")
    for key in VARIANTS:
        t.add_column(VARIANT_LABELS[key], justify="center")
    for d, state, detail in rows:
        if state is None:
            t.add_row(d.name, f"[red]{detail}[/]", *[""] * len(VARIANTS))
        else:
            t.add_row(d.name, detail, *[format_cell(d, k, state[k]) for k in VARIANTS])
    console.print(t)
    return rows


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s or "song"


def clean_path(text: str) -> Path:
    """Accept pasted paths: strip quotes, expand ~, translate Windows paths under WSL."""
    text = text.strip().strip("'\"")
    if re.match(r"^[A-Za-z]:[\\/]", text) and shutil.which("wslpath"):
        try:
            text = subprocess.run(["wslpath", "-u", text], capture_output=True, text=True, check=True).stdout.strip()
        except subprocess.CalledProcessError:
            pass
    return Path(text).expanduser()


def validate_score_path(text: str) -> bool | str:
    if not text.strip():
        return "Enter a path"
    p = clean_path(text)
    if not p.is_file():
        return "File not found"
    ext = p.suffix.lower()
    if ext in MIDI_EXTS:
        return "MIDI can't be fingered. Export it as MusicXML from MuseScore first"
    if ext not in SCORE_EXTS:
        return f"Unsupported file type {ext} (use .mxl, .musicxml, .xml, .mscz)"
    return True


def ask_options() -> argparse.Namespace | None:
    what = questionary.select(
        "What to build?",
        choices=[
            Choice("All versions (note names, note names + fingerings, fingerings)", "all"),
            Choice("Note names only (fast, no pianoplayer)", "names"),
        ],
    ).ask()
    if what is None:
        return None
    opts = argparse.Namespace(
        force=True,  # songs were picked explicitly, so always rebuild them
        names_only=what == "names",
        sparse=False,
        sparse_names=False,
        sparse_fingerings=False,
        hand_size=None,
        right_only=False,
        left_only=False,
        measures=None,
    )

    if opts.names_only:
        detail = questionary.select(
            "Note-name density?",
            choices=[
                Choice("Full (every played note)", "full"),
                Choice("Landmarks only (phrase starts, ledger lines, accidentals, leaps, new chords)", "sparse"),
            ],
        ).ask()
        if detail is None:
            return None
        opts.sparse_names = detail == "sparse"
        return opts

    detail = questionary.select(
        "Annotation density?",
        choices=[
            Choice("Full (every note — maximum help for starting out)", "full"),
            Choice("Smart / Editorial (landmarks & hand-position shifts — best for sight-reading)", "sparse"),
            Choice("Custom (choose note names & fingerings density separately)", "custom"),
        ],
    ).ask()
    if detail is None:
        return None
    if detail == "sparse":
        opts.sparse_names = True
        opts.sparse_fingerings = True
    elif detail == "custom":
        n_mode = questionary.select(
            "Note names?",
            choices=[
                Choice("Full (every played note)", False),
                Choice("Landmarks only (ledger lines, accidentals, leaps, phrase starts)", True),
            ],
        ).ask()
        if n_mode is None:
            return None
        f_mode = questionary.select(
            "Fingerings?",
            choices=[
                Choice("Full (every played note)", False),
                Choice("Editorial (shifts, crossings, chords, anchors — hides redundant stepwise runs)", True),
            ],
        ).ask()
        if f_mode is None:
            return None
        opts.sparse_names = n_mode
        opts.sparse_fingerings = f_mode

    hand_size = questionary.select(
        "Hand size?",
        choices=[Choice(f"{s:<3}  {HAND_SIZE_HINTS[s]}", value=s) for s in HAND_SIZES],
        default="M",
    ).ask()
    if hand_size is None:
        return None
    hands = questionary.select(
        "Fingering for which hands?",
        choices=[Choice("Both", "both"), Choice("Right only", "right"), Choice("Left only", "left")],
    ).ask()
    if hands is None:
        return None
    measures = questionary.text(
        "How many measures to finger? (blank = whole piece)",
        validate=lambda s: s.strip() == "" or (s.strip().isdigit() and int(s) > 0) or "Enter a positive number or leave blank",
    ).ask()
    if measures is None:
        return None
    opts.hand_size = None if hand_size == "M" else hand_size
    opts.right_only = hands == "right"
    opts.left_only = hands == "left"
    opts.measures = int(measures) if measures.strip() else None
    return opts


def run_songs(dirs: list[Path], opts: argparse.Namespace) -> None:
    results = []
    for d in dirs:
        console.rule(f"[bold]{d.name}")
        try:
            msgs = build_song(d, opts, [])
            results.append((d.name, True, msgs))
        except SongError as e:
            results.append((d.name, False, [str(e)]))
        except KeyboardInterrupt:
            results.append((d.name, False, ["cancelled"]))
            break
    console.rule()
    for name, ok, msgs in results:
        mark = "[green]✔[/]" if ok else "[red]✘[/]"
        info = [m for m in msgs if not m.startswith("WARNING:")]
        warns = [m for m in msgs if m.startswith("WARNING:")]
        console.print(f"{mark} [bold]{name}[/]: {'; '.join(info)}")
        for w in warns:
            console.print(f"  [yellow]{w}[/]")
    console.print()


def finger_menu(songs_dir: Path) -> None:
    rows = [(d, *song_status(d)) for d in song_dirs(songs_dir)]
    if not rows:
        console.print("[dim]No songs yet.[/]")
        return
    choices = []
    for d, state, detail in rows:
        if state is None:
            choices.append(Choice(d.name, value=d, disabled=detail[:70]))
        else:
            todo = needs_work(state)
            choices.append(Choice(f"{d.name}  ({'needs building' if todo else 'up to date, rebuild'})", value=d, checked=todo))
    if all(c.disabled for c in choices):
        console.print("[red]Every song has a problem. Fix them first (see the table).[/]")
        return
    picked = questionary.checkbox(
        "Build which songs? (space to toggle, enter to confirm)",
        choices=choices,
        validate=lambda xs: bool(xs) or "Pick at least one song",
    ).ask()
    if not picked:
        return
    opts = ask_options()
    if opts is None:
        return
    run_songs(picked, opts)


def add_menu(songs_dir: Path) -> None:
    src_text = questionary.path(
        "Path to the score file (.mxl / .musicxml / .xml / .mscz):",
        validate=validate_score_path,
    ).ask()
    if not src_text:
        return
    src = clean_path(src_text)
    name = questionary.text(
        "Song name (folder name):",
        default=slugify(src.stem),
        validate=lambda s: bool(slugify(s)) or "Enter a name",
    ).ask()
    if not name:
        return
    name = slugify(name)
    dest_dir = songs_dir / name
    if dest_dir.exists() and any(p for p in dest_dir.iterdir() if not p.name.startswith(".")):
        if not questionary.confirm(
            f"songs/{name}/ already exists. Replace its files with this score?", default=False
        ).ask():
            return
        for p in dest_dir.iterdir():
            if p.is_file():
                p.unlink()
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    shutil.copy2(src, dest)
    console.print(f"[green]Added[/] songs/{name}/{src.name}")
    if questionary.confirm("Build its learning versions now?", default=True).ask():
        opts = ask_options()
        if opts is not None:
            run_songs([dest_dir], opts)


def open_file(path: Path) -> None:
    """Open a file with MuseScore if available, else the OS default app."""
    from .cli import find_musescore

    exe = find_musescore()
    if exe:
        cmd = [exe, str(path)]
    elif shutil.which("wslview"):
        cmd = ["wslview", str(path)]
    elif shutil.which("explorer.exe"):  # WSL without wslu
        win = subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True).stdout.strip()
        cmd = ["explorer.exe", win]
    elif shutil.which("xdg-open"):
        cmd = ["xdg-open", str(path)]
    elif shutil.which("open"):
        cmd = ["open", str(path)]
    else:
        console.print(f"[red]Don't know how to open files here.[/] It's at {path}")
        return
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    console.print(f"[green]Opened[/] {path.name}\n")


def open_menu(songs_dir: Path) -> None:
    rows = [(d, *song_status(d)) for d in song_dirs(songs_dir)]
    rows = [(d, s, raw) for d, s, raw in rows if s is not None]
    if not rows:
        console.print("[dim]No songs yet.[/]\n")
        return
    song = questionary.select("Which song?", choices=[Choice(d.name, value=(d, raw)) for d, _, raw in rows]).ask()
    if not song:
        return
    d, raw = song
    choices = [Choice(f"{VARIANT_LABELS['original']}  ({raw})", value=d / raw)]
    for key in VARIANTS:
        p = variant_path(d, key)
        choices.append(Choice(VARIANT_LABELS[key], value=p, disabled=None if p.exists() else "not built yet"))
    picked = questionary.select("Which version?", choices=choices).ask()
    if picked:
        open_file(picked)


def run(songs_dir: Path) -> int:
    songs_dir.mkdir(parents=True, exist_ok=True)
    console.print("[bold]🎹 keylayers[/] [dim](pianoplayer wrapper; Ctrl-C to go back)[/]\n")
    while True:
        show_songs(songs_dir)
        action = questionary.select(
            "What do you want to do?",
            choices=[
                Choice("Build learning versions", "finger"),
                Choice("Add a song", "add"),
                Choice("Open a score", "open"),
                Choice("Open pianoplayer GUI", "gui"),
                Choice("Quit", "quit"),
            ],
        ).ask()
        console.print()
        if action in (None, "quit"):
            return 0
        if action == "finger":
            finger_menu(songs_dir)
        elif action == "add":
            add_menu(songs_dir)
        elif action == "open":
            open_menu(songs_dir)
        elif action == "gui":
            console.print("[dim]Opening the pianoplayer GUI. Close its window to come back here.[/]")
            launch_gui(songs_dir)
            console.print()
