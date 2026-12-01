# Changelog

## 0.1.0 — first public version of Doggy Bag

Packaged from a set of personal scripts that processed two real Google Photos
takeouts. Compared with those scripts:

### Added
- Web interface (`doggy-bag gui`): folder picker, one-click pipeline, progress bar
  with time estimate, live log, Stop button, remembered settings. Runs locally on
  127.0.0.1 with a one-time key; no external scripts or fonts.
- Commands stop cleanly on Ctrl+C / SIGTERM: half-copied files and exiftool temp
  files are removed, and the next run continues.
- One `doggy-bag` command with `extract`, `exif`, `sort`, `adopt`, `dedupe`,
  `detrash`, `reorg`, `merge` and `report`.
- `.tgz` / `.tar` Takeout archives, and `merge` for any number of libraries.
- `--layout` / `--name` templates and `--tz` for the photos' time zone.
- Matching for `IMG.jpg(1).json`, truncated `.supplemental-metadata` names and the
  sidecar `title` field.
- Edited copies and Live/Motion Photo videos borrow their original's metadata.
- `OffsetTimeOriginal` is written next to `DateTimeOriginal`.
- Trash folder names in more languages; `--trash-name` for others; sidecars marked
  `trashed` are skipped too.
- Manifests and quarantine in `<library>.doggybag/`, outside the library.
- Unit and end-to-end tests, GitHub Actions CI.

### Fixed
- **Dates were written in UTC instead of local time.** Photos showed 1–2 hours early
  and late-evening shots landed on the previous day. Videos were shifted again by the
  local offset.
- **`reorg` was not idempotent.** A file that already had the right name was renamed
  to `_1`, and files moved into a folder not yet visited were renamed again.
- **Same-second photos could overwrite each other** when names were planned by
  checking the disk. Names are now reserved in memory, case-insensitively.
- **Existing GPS and descriptions were erased** for photos whose sidecar had none.
- **Unsafe archive paths** (`../`) are now refused instead of extracted.
- A damaged archive part no longer stops the whole extract.
- Sidecar matching for truncated names no longer sorts the entire index per sidecar.
- `sort` copies by default; moving needs `--move`.
- Hard-coded paths and process IDs removed.
