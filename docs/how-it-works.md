# How it works

This page explains what each step does, why, and which Takeout quirks it deals
with. Read it if a result surprises you or before you change the code.

## The pipeline

```
Takeout parts (.zip/.tgz)
   │  extract         unpack everything except the trash into a staging folder
   ▼
stage/                photos + .json sidecars, in Google's album folders
   │  exif            sidecar → metadata inside each file (stage only)
   ▼
stage/ (enriched)
   │  sort            copy into the library by capture date, skip known content
   ▼
library/YYYY/MM/YYYY-MM-DD_HH-MM-SS.ext
```

Maintenance commands work on a finished library: `dedupe`, `detrash`, `reorg`,
`merge`, `report`.

## Matching a photo to its `.json`

Google writes one JSON "sidecar" per photo, in the same album folder. Its name is
derived from the photo's name, but not consistently. For each sidecar the tool tries,
**always within the same folder**:

1. **The exact name** after normalising the sidecar name:
   - drop `.json`
   - take off a trailing counter `(n)` and remember it
   - drop `.supplemental-metadata`, or any truncated start of it
     (`.supplemental-me`, `.suppl`, `.su`) — Google cuts long names at 51 characters
   - put the counter back before the extension: `IMG.jpg(1).json` → `IMG(1).jpg`
2. **The `title` field** inside the JSON, which holds the original file name.
3. **A prefix match** for names Google truncated: the photo name starts with the
   sidecar's name, or the other way round (only for stems of 10+ characters). The
   closest length wins.
4. **A name that exists exactly once** in the whole export, as a last resort.

Earlier steps beat later ones, so a fuzzy prefix match can never take metadata away
from an exact match. Matching never uses the file name alone across folders, because
`IMG_0001.jpg` typically exists in several year folders with different content.

After that, files **without** a sidecar borrow metadata from a sibling in the same
folder:

- **Edited copies** — `IMG_1-edited.jpg` (or `-bewerkt`, `-bearbeitet`, `-modifié`,
  `-editado`, `-modificato`, …) takes the metadata of `IMG_1.*`.
- **Live / Motion Photos** — `IMG_1.MP4` next to `IMG_1.HEIC` takes the photo's.

The index is cached as `_doggy_bag_index.json` in the stage, and `exif` prints how
many files were matched by each rule.

JSON files without `photoTakenTime` or `geoData` (album `metadata.json`, comments,
shared-album info) are ignored.

## Writing metadata (`exif`)

All writes go through **one exiftool process** with one isolated block per file,
separated by `-execute`. Plain repeated exiftool arguments are "sticky": a value set
for one file carries over to the next, which silently gives photos the wrong date.

Per file:

| Kind | Written | Only if |
|---|---|---|
| Photo / RAW | `DateTimeOriginal`, `CreateDate` (local time), `OffsetTimeOriginal`, `OffsetTimeDigitized` | no valid `DateTimeOriginal` yet (or `--overwrite-dates`) |
| Photo / RAW | `GPSLatitude/Longitude` + refs | sidecar has a location and the file has none |
| Photo / RAW | `ImageDescription` | sidecar has a description and the file has none |
| Video | `QuickTime:CreateDate`, `TrackCreateDate`, `MediaCreateDate` in UTC | no valid `QuickTime:CreateDate` yet (or `--overwrite-dates`) |
| Any written file | `FileModifyDate` = capture time | a date was written |

A date counts as missing when it is empty, starts with `0000`, or is before 1970
(ffmpeg writes 1904-01-01 when it has no date).

Existing values are never blanked: a tag is only written when there is a value to
write.

## Capture time

`sort`, `adopt` and `reorg` decide the capture time in this order:

1. **Embedded in the file** — `DateTimeOriginal` / `CreateDate` (EXIF or XMP) for
   photos, `QuickTime:CreateDate` (UTC, converted to `--tz`) for videos.
2. **The Google sidecar** (`sort` only), converted from UTC to `--tz`.
3. **A date in the file name** — `IMG_20200704_123456`, `PXL_20200704_123456789`,
   `Screenshot_2020-07-04-12-34-56`, `2020-07-04 12.34.56`, `VID-20200704-WA0001`.
4. Otherwise the file goes to `unknown/` (`sort`, `adopt`) or is left alone (`reorg`).

The file's modification time is never used to decide the date: copying files resets
it.

## Naming without overwrites

Target names are planned **in memory**: every path already in the library and every
name handed out in this run is reserved (case-insensitively). Checking the disk with
"does this file exist?" during planning is a classic bug: two photos taken in the same
second both see a free name, and the second copy overwrites the first.

Files are processed oldest first, then by source path, so the same input always gives
the same `_1`, `_2` suffixes.

`reorg` treats a file as correctly placed when it is in the right folder and its name
is the wanted name with an optional `_N` suffix. That makes a second run a no-op.

## Duplicates

Files are compared by size first, and only same-size files are hashed (SHA-256). Two
files are duplicates only if their bytes are identical.

- `sort` and `adopt` check every incoming file against the library and against
  everything copied earlier in the same run.
- `dedupe` groups identical files inside a library and keeps one per group: a name
  without an `_N` suffix first, then the shortest path, then alphabetical.
- `merge` keeps the first source's copy and records every duplicate in its manifest.

Because `exif` writes the same metadata into identical photos (album copy and year
copy share the same sidecar data), they stay byte-identical and are deduplicated.

## Trash

Takeout includes everything that was in the Google Photos trash at export time, in a
folder named after the account language. Each of those sidecars also has
`"trashed": true`.

- `extract` skips trash folders (`--include-trash` to keep them).
- `sort` additionally skips anything whose sidecar says `trashed`
  (`--include-trashed` to keep it).
- `detrash` cleans libraries that were built before: it hashes the trash items
  straight from the archives and quarantines library files with identical content,
  **unless** the same content also exists outside the trash (for example a photo you
  deleted from one album but kept in another).

## Merge

`merge` is built so that an interrupted or failed run never leaves a half-finished
library under the final name:

1. **Plan** — walk all sources (no symlinks, no junk files), hash each file, record
   `COPY` or `DUPLICATE` and the destination in a TSV manifest, written atomically.
2. **Apply** — copy each `COPY` row into `<out>.building` through a temp file, hashing
   while copying and fsyncing before renaming. Files already in `.building` are
   checked and counted as resumed.
3. **Verify** — the set of files in `.building` must equal the plan exactly.
4. **Publish** — rename `<out>.building` to `<out>`.

## Files the tool writes

| Path | What |
|---|---|
| `<stage>/_doggy_bag_index.json` | sidecar matching result |
| `<library>.doggybag/manifests/*.tsv` | one manifest per run (dry runs end in `-dryrun`) |
| `<library>.doggybag/quarantine/<run>/` | files moved by `dedupe` / `detrash` |
| `<out>.manifest.tsv`, `<out>.building/` | merge plan and work-in-progress |

## Web interface

`doggy-bag gui` starts a small HTTP server from the Python standard library and
opens one page in your browser.

- **Folders** are chosen through the server: browsers do not give web pages real
  folder paths, so the page asks the server to list folders on this computer.
- **Tasks** are the normal commands, started as a child process
  (`python -m doggy_bag <command> ...`). Only Doggy Bag's own commands can be
  started. One task runs at a time.
- **Progress** comes from lines like `@@progress 250 990 Writing metadata` that the
  commands print only when the environment variable `DOGGY_BAG_PROGRESS=1` is set.
  The page polls the server twice a second and hides those lines from the log.
- **Stop** sends SIGTERM. The command turns it into a normal interrupt so cleanup
  code runs: copies go through a `.doggy-part` temp file and are renamed only when
  complete, unpacking goes through `.part`, and exiftool's `_exiftool_tmp` files are
  removed. Files finished before the stop stay; rerunning continues.
- **Security**: the server listens on 127.0.0.1 only and checks the `Host` header
  (against DNS rebinding). The page address carries a random key that every request
  must repeat, so other web sites in the same browser cannot start tasks. The page
  loads nothing from the internet.
