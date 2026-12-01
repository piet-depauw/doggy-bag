<p align="center">
  <img src="docs/logo.png" width="200" alt="Doggy Bag logo: a white takeaway bag">
</p>

<h1 align="center">Doggy Bag</h1>

**Take your Google Photos home.** Doggy Bag turns one or more Google Photos
Takeout exports into a single, clean, deduplicated photo library on your own disk:

```
Photos/
├── 2019/
│   └── 01/
│       └── 2019-01-01_12-00-00.jpg
└── 2020/
    └── 07/
        ├── 2020-07-04_12-00-00.jpg
        ├── 2020-07-17_17-33-20.jpg
        └── 2020-07-17_17-33-20_1.jpg   ← second shot in the same second
```

- **Dates, GPS and descriptions put back into the files.** Takeout stores them in
  separate `.json` files; without them most photo apps file your pictures under the
  download date.
- **Every photo once.** The same picture appears in "Photos from 2020" *and* in every
  album it belongs to. Duplicates are detected by content (SHA-256), not by name.
- **Merge several takeouts.** Your account and your partner's, or an old and a new
  export: sort them into the same library and anything already there is skipped.
- **Google's trash stays out.** Takeout includes items that were in the trash at
  export time. They are skipped.
- **Safe by design.** Sources are never modified, nothing is ever deleted, every
  action is logged in a manifest, and anything that moves files inside your library
  runs as a dry run first.
- **Point and click, or command line.** A web interface in your own browser lets you
  pick folders and shows progress. Everything also works from the terminal.
- **Local only.** Python standard library + [exiftool](https://exiftool.org/). No
  network access, no accounts, no uploads.

Made by Piet De Pauw. Free for everyone to use ([MIT](LICENSE)). Not affiliated with
or endorsed by Google.

> Status: 0.1. It grew out of scripts used on two real takeouts of about 40,000 files
> each. This packaged version is new and tested against synthetic takeouts that
> reproduce those quirks. Keep your Takeout archives until you have checked the
> result.

---

## Contents

- [Install](#install)
- [Quick start: web interface](#quick-start-web-interface)
- [Quick start: command line](#quick-start-command-line)
- [Merging several takeouts](#merging-several-takeouts)
- [Commands](#commands)
- [Choosing your folder and file names](#choosing-your-folder-and-file-names)
- [Time zones](#time-zones)
- [Safety model](#safety-model)
- [What gets fixed](#what-gets-fixed)
- [Limitations](#limitations)
- [FAQ](#faq)
- [Related projects](#related-projects)
- [Development](#development)

---

## Install

You need **Python 3.9+** and **exiftool**.

```bash
# exiftool
sudo apt install libimage-exiftool-perl      # Debian / Ubuntu
brew install exiftool                        # macOS
# Windows: download from https://exiftool.org and put exiftool.exe on your PATH

# doggy-bag
pipx install git+https://github.com/piet-depauw/doggy-bag
# or: python3 -m pip install git+https://github.com/piet-depauw/doggy-bag
```

No install? Clone the repository and run it in place:

```bash
git clone https://github.com/piet-depauw/doggy-bag
cd doggy-bag
PYTHONPATH=src python3 -m doggy_bag --help
```

## Quick start: web interface

```bash
doggy-bag gui
```

Your browser opens a page served by Doggy Bag on your own computer.

1. **Choose folders.** Use *Browse…* to pick the folder with your Takeout archives, an
   empty working folder, and your photo library. The picker shows how many archives
   and photos each folder holds. Use *New folder…* to create one.
2. **Check the options.** Your browser's time zone is filled in.
3. Press **Run all three steps**, or run them one by one. Each step has a
   **Preview** button that shows what would happen without changing anything.

The right-hand panel shows the running task: a progress bar with counts and an
estimated time left, the full log, and a **Stop** button. Stopping is safe: no
half-written files are left behind, and running the step again continues where it
stopped. The *Library tools* tab has duplicate removal, trash removal, re-filing and
adding loose photos. The *Merge libraries* tab merges libraries. Your folder choices
are remembered in that browser.

Keep the terminal window open while you use the page; press Ctrl+C there to stop.

The page is only reachable from this computer (127.0.0.1). Its address contains a
one-time key, so other web sites open in your browser cannot use it. Use
`doggy-bag gui --no-browser` to only print the address, `--port` to pick a port.

## Quick start: command line

1. Request a Takeout of Google Photos at <https://takeout.google.com>. Choose `.zip`
   or `.tgz`, any part size. Download **all** parts into one folder — Google spreads
   photos and their `.json` files over different parts.
2. Run four commands. Use your own paths and
   [time zone](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones):

```bash
# 1. unpack all parts (trash is skipped)
doggy-bag extract --zips ~/Downloads/takeout --stage ~/takeout-stage

# 2. write dates, GPS and descriptions from the .json files into the photos
doggy-bag exif --stage ~/takeout-stage --tz Europe/Brussels

# 3. preview, then copy into your library
doggy-bag sort --stage ~/takeout-stage --library ~/Photos --tz Europe/Brussels --dry-run
doggy-bag sort --stage ~/takeout-stage --library ~/Photos --tz Europe/Brussels

# 4. check the result
doggy-bag report --library ~/Photos
```

Once you are happy with `~/Photos`, you can delete `~/takeout-stage` (it is a
throw-away working copy). Keep the original archives somewhere safe.

You need free disk space for the archives, the unpacked stage *and* the library —
roughly three times the size of your export. Use `sort --move` to make that two.

## Merging several takeouts

**Option A — one library from the start (simplest).** Run `extract` → `exif` → `sort`
for each takeout, each with its own `--stage` but the **same** `--library`. Files
whose exact content is already in the library are skipped.

```bash
doggy-bag extract --zips ~/takeout-alice --stage ~/stage-alice
doggy-bag exif    --stage ~/stage-alice --tz Europe/Brussels
doggy-bag sort    --stage ~/stage-alice --library ~/Photos --tz Europe/Brussels

doggy-bag extract --zips ~/takeout-bob --stage ~/stage-bob
doggy-bag exif    --stage ~/stage-bob --tz Europe/Brussels
doggy-bag sort    --stage ~/stage-bob --library ~/Photos --tz Europe/Brussels
```

**Option B — keep separate libraries and merge later.** If you already have two
libraries (made by this tool or any other), `merge` builds a **new** third one and
leaves both sources untouched:

```bash
doggy-bag merge --sources ~/Photos-alice ~/Photos-bob --out ~/Photos-family
```

`merge` hashes every file first and writes a plan
(`~/Photos-family.manifest.tsv`), then copies each unique file once into
`~/Photos-family.building`, checks that the result matches the plan exactly, and only
then renames it to `~/Photos-family`. If it is interrupted, run the same command
again: it resumes. Relative paths stay as they are; when both sources have
*different* content under the same path, the second gets an `_1` suffix.

Then optionally re-file everything with one naming scheme:
`doggy-bag reorg --library ~/Photos-family --apply`.

## Commands

Run `doggy-bag <command> --help` for every option.

| Command | What it does | Changes files? |
|---|---|---|
| `extract` | Unpacks `.zip` / `.tgz` parts into a staging folder. Skips the trash folder, macOS `._` files, and anything already unpacked. Blocks paths that try to escape the folder. | Writes the stage only |
| `exif` | Matches each photo/video to its `.json` and writes capture date, GPS and description into the file. Never overwrites a date the camera already wrote (unless `--overwrite-dates`). | Edits files **in the stage** |
| `sort` | Copies the stage into your library as `YYYY/MM/YYYY-MM-DD_HH-MM-SS.ext`, skipping content that is already there. | Adds to the library |
| `adopt` | Same as `sort`, for loose files without `.json` (phone backups, old folders). Date from the file's metadata, else from its name (`IMG_20200704_123456.jpg`), else `unknown/`. | Adds to the library |
| `dedupe` | Finds byte-identical files inside a library and moves the extra copies to quarantine. Keeps the copy with the cleanest name. | Only with `--apply` |
| `detrash` | Moves library files whose content was in Google's trash to quarantine. For libraries built by older tools that did not skip the trash. | Only with `--apply` |
| `reorg` | Re-files an existing library by capture date with your chosen layout. Running it twice changes nothing. Without `--apply` it is an **audit**: it lists every file that is in the wrong place. | Only with `--apply` |
| `merge` | Builds a new library from several libraries, one copy per content, verified. | Creates a new folder |
| `report` | Counts for a stage (`--stage`) or a library (`--library`). | No |
| `gui` | Opens the web interface. | Through the commands above |

Every command that writes also has `--dry-run` (or is a dry run until you add
`--apply`).

## Choosing your folder and file names

`sort`, `adopt` and `reorg` take two templates:

| Option | Default | Example result |
|---|---|---|
| `--layout` | `{Y}/{m}` | `2020/07/` |
| `--name` | `{Y}-{m}-{d}_{H}-{M}-{S}` | `2020-07-04_12-00-00.jpg` |

Tokens: `{Y}` `{m}` `{d}` `{H}` `{M}` `{S}` (capture time) and `{orig}` (original file
name without extension). The extension is always kept as is.

```bash
--layout "{Y}/{Y}-{m}"                  # 2020/2020-07/...
--layout "{Y}/{m}/{d}"                  # 2020/07/04/...
--name "{orig}"                         # keep IMG_1234.jpg
--name "{Y}{m}{d}_{H}{M}{S}_{orig}"     # 20200704_120000_IMG_1234.jpg
```

Two different photos that end up with the same name get `_1`, `_2`, … in a fixed
order (oldest first, then by source path), so a rerun produces the same names. Files
without any date go to `unknown/` with their original name.

## Time zones

Google stores capture times in UTC; photo metadata (EXIF) uses the local time on the
camera. `--tz` tells the tool which local time to use:

- **Photos** get `DateTimeOriginal` in local time **plus** `OffsetTimeOriginal`
  (e.g. `+02:00`), so apps that understand offsets show the right moment anywhere.
- **Videos** get their QuickTime dates in UTC, as the format requires.
- Daylight saving time is handled per date (`Europe/Brussels` is +01:00 in winter,
  +02:00 in summer).

Without `--tz` your computer's time zone is used. If you travelled, photos from the
trip are filed in your home time zone; camera-written dates are never changed.

## Safety model

- **Sources are read-only.** Archives are never touched. `sort`/`adopt` copy unless you
  pass `--move`. `merge` only reads its sources.
- **The stage is a working copy.** `exif` edits files in the stage, never the archives.
- **Nothing is deleted.** `dedupe` and `detrash` move files to a quarantine folder
  next to your library (`~/Photos.doggybag/quarantine/<run>/`), keeping their folder
  structure. Delete it yourself once you have checked it.
- **Everything is logged.** Each run writes a tab-separated manifest to
  `~/Photos.doggybag/manifests/` listing every file and what happened to it. Use
  `--work-dir` to put this elsewhere.
- **Checks right before acting.** `dedupe` re-hashes both files just before moving
  one; `merge` re-hashes while copying and refuses to continue if a source changed.
- **No overwrites.** New names are planned in memory and checked against everything
  already in the library, also on case-insensitive disks (macOS, Windows).

## What gets fixed

Real Takeout quirks this tool handles (see [docs/how-it-works.md](docs/how-it-works.md)
for details):

- Photos and their `.json` files spread over different archive parts.
- `.json` names: `IMG.jpg.json`, `IMG.jpg.supplemental-metadata.json`, truncated
  forms like `IMG.jpg.supplemen.json`, and `IMG.jpg(1).json` belonging to `IMG(1).jpg`.
- Long file names that Google cut off in either the photo or the `.json` name.
- The same file name in many albums and years (`IMG_0001.jpg` from 2013, 2019 and
  2021) — matching never crosses folders.
- Edited copies (`-edited`, `-bewerkt`, `-bearbeitet`, `-modifié`, …) and Live/Motion
  Photo videos without their own `.json` borrow the original's metadata.
- The trash folder under its localised name (`Trash`, `Bin`, `Prullenbak`,
  `Papierkorb`, `Corbeille`, `Papelera`, `Cestino`, `Lixeira`, `Kosz`, …). Add others
  with `--trash-name`.
- GPS `0,0` means "no location", and `geoDataExif` is used when `geoData` is empty.
- Empty dates (`0000:00:00`) and the 1904 video epoch count as "no date".

## Limitations

- **exiftool cannot write dates into** `.gif`, `.bmp`, `.avi`, `.mkv`, `.webm` and
  `.mpg`. Those files are still filed by the date from Google's `.json`, but only
  their file modification time carries the date.
- **GPS is written into photos only**, not into videos.
- **Albums are not recreated.** The library is organised by date. Album membership is
  in the stage folder names if you want to keep a record.
- **Content-identical only.** A resized or re-compressed copy of a photo is a
  different file to this tool. Google's "Storage saver" copies will not be matched to
  your originals.
- On Windows, **Stop** ends a task immediately instead of letting it clean up. Leftover
  temporary files are removed the next time you run the same step.
- Tested on Linux and macOS. Windows should work (Python + exiftool are both
  cross-platform) but is untested.

## FAQ

**Google Photos shows a different date than the camera did.**
If you corrected a date in Google Photos, the `.json` has the correction but the file
still has the camera's date. By default the camera's date wins. Run
`exif --overwrite-dates` to use Google's instead.

**Photos of other people showed up.**
Photos from shared albums that you saved to your library are part of your account and
your Takeout.

**Can I run it again on the same stage or library?**
Yes. `extract` skips files already unpacked, `exif` skips files that already have a
date, `sort` skips content already in the library, and `reorg` leaves correctly filed
files alone.

**Where do Immich / PhotoPrism / Apple Photos get the date?**
From the embedded metadata, which is exactly what `exif` writes. Import the library
folder after `sort`.

## Related projects

Check whether one of these fits better before you start:

- [Google Photos Takeout Helper](https://github.com/TheLastGimbus/GooglePhotosTakeoutHelper)
  — popular, focuses on a single takeout.
- [immich-go](https://github.com/simulot/immich-go) — imports a Takeout straight into
  an Immich server.

Doggy Bag is for people who want a plain folder library and need to combine more
than one export with an audit trail.

## Development

```bash
git clone https://github.com/piet-depauw/doggy-bag
cd doggy-bag
python3 -m unittest discover -s tests -t . -v
```

The end-to-end tests build synthetic Takeout archives with all the quirks above and
run the whole pipeline. They need exiftool and are skipped without it. See
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

Made by **Piet De Pauw**. Free for everyone to use, copy, change and share,
including commercially, at no cost, under the [MIT License](LICENSE). The only
condition is that the copyright and license notice stay with the code.
