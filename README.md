# keylayers

You put a piano score in a folder, and keylayers makes copies of it with note names, fingerings, or both written in. Learn from the version with the most help, then switch to one with less, until you're reading the original. Fingerings come from [pianoplayer](https://github.com/marcomusy/pianoplayer), and [uv](https://docs.astral.sh/uv/) installs everything.

## Setup

```bash
# once: install uv (https://docs.astral.sh/uv/getting-started/installation/)
curl -LsSf https://astral.sh/uv/install.sh | sh

uv sync
```

## Interactive

```bash
uv run keylayers
```

You get a table of your songs showing which versions each one has, and a menu with these entries:

- Build learning versions: pick the songs, then choose all versions or just note names (fast). For fingerings it also asks for hand size, which hands, and how many measures.
- Add a song: paste the path to a score (Windows paths work under WSL). It gets copied into `songs/<name>/`, and you can build it right away.
- Open a score: opens any version of a song in MuseScore, or in your default app if MuseScore isn't found.
- Open pianoplayer GUI: pianoplayer's own window, if you want its advanced options.

## Files

Each song gets its own folder. The original score can have any name. `songs/example-bach-invention-4/` is a complete example: Bach's Invention No. 4 (public domain; the MusicXML is from pianoplayer's repo) with all three versions already built, so you can open them and see what you'll get.

```
songs/the-scientist/
├── the-scientist.mxl                          original (yours)
├── the-scientist-note-names-fingered.musicxml note names + fingerings
├── the-scientist-note-names.musicxml          note names only
└── the-scientist-fingered.musicxml            fingerings only
```

Every version is built from the original, so going back a step just means opening a file with less on it. I'd go note names + fingerings, then fingerings, then the original. If you'd rather work out the fingering yourself, start from the note-names version instead.

Everything in `songs/` except folders starting with `example-` is gitignored, so your own scores stay on your machine.

Note names (C, F♯, B♭…) go above each staff as tagged lyrics, so they never mix with the song's real lyrics. A chord gets one name per note, stacked with the highest on top. The held-over half of a tied note isn't labelled a second time.

## Command line

```bash
uv run keylayers the-scientist                 # build all versions of one song
uv run keylayers --all                         # every song (skips what's already up to date)
uv run keylayers the-scientist --names-only    # just the note-names version (no pianoplayer, instant)
uv run keylayers the-scientist --hand-size S   # XXS XS S M L XL XXL
uv run keylayers the-scientist -n 8            # finger only the first 8 measures (quick preview)
uv run keylayers the-scientist -r              # right hand fingering only (-l for left)
uv run keylayers the-scientist -f              # rebuild even if up to date
uv run keylayers the-scientist -- -d 7 -b      # anything after -- goes straight to pianoplayer
uv run keylayers --gui                         # pianoplayer's own GUI
```

keylayers rebuilds a version when the original score is newer than it or when you pass `-f`. It also rebuilds the fingered versions whenever you give a fingering option: `--hand-size`, `-r`, `-l`, `-n`, or pianoplayer args after `--`.

pianoplayer's own GUI (`--gui`) ignores the naming scheme above. It saves to whatever filename you pick, and the default is `output.xml` in `songs/`.

### Input formats

| Format | Supported |
| --- | --- |
| `.mxl`, `.musicxml`, `.xml` | Yes. This is the best choice: MuseScore exports it, and most score sites offer it as a download |
| `.mscz`, `.mscx` | Only if a MuseScore binary is on your PATH (`mscore` or `musescore`) or you point `MUSESCORE=/path/to/mscore` at one. Otherwise, export to MusicXML from MuseScore |
| `.mid`, `.midi` | No, because pianoplayer can't write MusicXML from MIDI. Import the MIDI into MuseScore and export it as MusicXML |

### Fingerings already in your score

If your original score already has some fingerings, pianoplayer keeps them, works the rest out around them, and shows them circled. A fingering written on a chord also applies to exact repeats of that chord until a different one comes along, which is how arrangers usually mean it. Those repeats show as plain numbers, so circled always means "written in the original".

That's also how you fix a passage you don't like: add a fingering or two in MuseScore, save the original, and run keylayers again. One fingering on the first chord of a bar covers the whole bar if the chord repeats.

keylayers also fills in a note pianoplayer left blank inside a repeated chord, copying the chord before it. Tied notes stay blank on purpose, since you're still holding them.

### Tips

With a vocal or guitar part above the piano, pianoplayer may finger the wrong staves. Either delete the extra parts before you export, or set the routing yourself: `uv run keylayers song -- --manual-routing -rpart 1 -lpart 1 --rstaff 1 --lstaff 2`.

Fingering long scores takes a while. A 2-page Bach invention takes about 45 s, and a full Mozart sonata movement about 2 minutes, so try `-n 8` first for a quick preview.

## Development

```bash
uv run pytest
```

The tests cover note names (chords, voices, ties, accidentals, lyrics), the fingering fixes, and the committed example song. GitHub Actions runs them on every push.
