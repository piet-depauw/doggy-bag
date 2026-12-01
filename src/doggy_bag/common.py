"""Shared helpers: file types, hashing, dates, collision-safe naming, manifests."""
from __future__ import annotations

import csv
import hashlib
import os
import re
import sys
from datetime import datetime, timezone, tzinfo
from typing import Iterable, Iterator, Optional

# --------------------------------------------------------------------------- #
# file types
# --------------------------------------------------------------------------- #
PHOTO_EXT = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".bmp",
    ".tif", ".tiff", ".avif",
}
RAW_EXT = {".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2"}
VIDEO_EXT = {
    ".mp4", ".mov", ".m4v", ".avi", ".mkv", ".3gp", ".mpg", ".mpeg", ".webm",
}
MEDIA_EXT = PHOTO_EXT | RAW_EXT | VIDEO_EXT

# Containers exiftool cannot write capture dates into.  For these only the
# file modification time is set.
NO_EMBED_EXT = {".bmp", ".gif", ".avi", ".mkv", ".webm", ".mpg", ".mpeg"}

JUNK_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}

# Google localises the trash folder name to the account language.  Any path
# component matching one of these (case-insensitive) is treated as trash.
# Extend with --trash-name if your export uses another name.
DEFAULT_TRASH_NAMES = {
    "trash", "bin", "recently deleted",          # en
    "prullenbak",                                # nl
    "papierkorb",                                # de
    "corbeille",                                 # fr
    "papelera",                                  # es
    "cestino",                                   # it
    "lixeira", "lixo",                           # pt
    "kosz",                                      # pl
    "papperskorg",                               # sv
    "papirkurv",                                 # da / nb
    "roskakori",                                 # fi
}

# Suffixes Google appends to edited copies ("IMG_1-edited.jpg"), per language.
EDITED_SUFFIXES = (
    "-edited", "-bewerkt", "-bearbeitet", "-modifié", "-editado",
    "-modificato", "-redigeret", "-redigert", "-muokattu", "-edytowane",
    "-redigerad",
)


def log(msg: str = "") -> None:
    print(msg, flush=True)


def warn(msg: str) -> None:
    print("warning: " + msg, file=sys.stderr, flush=True)


def ext_of(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def is_media(name: str) -> bool:
    return ext_of(name) in MEDIA_EXT


def is_video(name: str) -> bool:
    return ext_of(name) in VIDEO_EXT


def is_junk(name: str) -> bool:
    """macOS AppleDouble files, Finder/Explorer metadata."""
    return name.startswith("._") or name.lower() in JUNK_NAMES


def trash_names(extra: Iterable[str] = ()) -> set[str]:
    return DEFAULT_TRASH_NAMES | {e.strip().lower() for e in extra if e.strip()}


def in_trash(relpath: str, names: set[str]) -> bool:
    parts = re.split(r"[\\/]", relpath)
    return any(p.lower() in names for p in parts[:-1])


def iter_files(root: str, *, media_only: bool = True,
               skip_dirs: Optional[set[str]] = None) -> Iterator[str]:
    """Yield absolute paths of regular files under root, sorted, no symlinks."""
    skip = {s.lower() for s in (skip_dirs or set())}
    for cur, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs
                         if d.lower() not in skip
                         and not os.path.islink(os.path.join(cur, d)))
        for f in sorted(files):
            if is_junk(f) or (media_only and not is_media(f)):
                continue
            p = os.path.join(cur, f)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            yield p


# --------------------------------------------------------------------------- #
# hashing
# --------------------------------------------------------------------------- #
CHUNK = 1 << 20


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def sha256_stream(fh) -> tuple[str, int]:
    h = hashlib.sha256()
    n = 0
    for block in iter(lambda: fh.read(CHUNK), b""):
        h.update(block)
        n += len(block)
    return h.hexdigest(), n


class ContentIndex:
    """Find byte-identical files cheaply: group by size, hash lazily."""

    def __init__(self) -> None:
        self.by_size: dict[int, list[str]] = {}
        self._hash: dict[str, str] = {}

    def add(self, path: str, size: int, digest: Optional[str] = None) -> None:
        self.by_size.setdefault(size, []).append(path)
        if digest:
            self._hash[path] = digest

    def add_tree(self, root: str, media_only: bool = True) -> int:
        n = 0
        if os.path.isdir(root):
            for p in iter_files(root, media_only=media_only):
                self.add(p, os.path.getsize(p))
                n += 1
        return n

    def digest_of(self, path: str) -> str:
        d = self._hash.get(path)
        if d is None:
            d = sha256_file(path)
            self._hash[path] = d
        return d

    def find(self, path: str) -> tuple[Optional[str], Optional[str]]:
        """Return (existing identical path or None, digest of path or None).

        The digest is only computed when a same-size candidate exists.
        """
        size = os.path.getsize(path)
        cands = self.by_size.get(size)
        if not cands:
            return None, None
        digest = sha256_file(path)
        for c in cands:
            if c != path and self.digest_of(c) == digest:
                return c, digest
        return None, digest


# --------------------------------------------------------------------------- #
# dates and time zones
# --------------------------------------------------------------------------- #
def get_tz(name: Optional[str]) -> Optional[tzinfo]:
    """None means 'system local time' (DST-aware via datetime.astimezone())."""
    if not name or name.lower() == "local":
        return None
    if name.upper() == "UTC":
        return timezone.utc
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception as e:  # noqa: BLE001
        raise SystemExit(
            f"unknown time zone {name!r} ({e}). Use an IANA name such as "
            "'Europe/Brussels'. On Windows run: pip install tzdata") from e


def to_local(dt_utc: datetime, tz: Optional[tzinfo]) -> datetime:
    """Aware UTC datetime -> aware datetime in tz (or system local)."""
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    return dt_utc.astimezone(tz) if tz is not None else dt_utc.astimezone()


def valid_date_str(value) -> bool:
    """A real capture date: not empty, not 0000:00:00, not the 1904 epoch."""
    if value is None:
        return False
    s = str(value).strip()
    if len(s) < 10 or s.startswith("0000") or not s[:4].isdigit():
        return False
    return int(s[:4]) >= 1970


def parse_exif_dt(value) -> Optional[datetime]:
    """'YYYY:MM:DD HH:MM:SS[.sss][+hh:mm]' -> naive datetime (offset dropped)."""
    if not valid_date_str(value):
        return None
    s = str(value).strip().replace("-", ":", 2).replace("T", " ")
    try:
        return datetime.strptime(s[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        try:
            return datetime.strptime(s[:10], "%Y:%m:%d")
        except ValueError:
            return None


def fmt_exif(dt: datetime) -> str:
    return dt.strftime("%Y:%m:%d %H:%M:%S")


def fmt_offset(dt: datetime) -> str:
    off = dt.utcoffset()
    if off is None:
        return "+00:00"
    mins = int(off.total_seconds() // 60)
    sign = "+" if mins >= 0 else "-"
    mins = abs(mins)
    return f"{sign}{mins // 60:02d}:{mins % 60:02d}"


_NAME_DATE = re.compile(
    r"(?<!\d)((?:19|20)\d\d)[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])"
    r"(?:[ _T.-]?([01]\d|2[0-3])[-_.:h]?([0-5]\d)[-_.:m]?([0-5]\d))?")


def date_from_name(name: str) -> Optional[datetime]:
    """IMG_20200704_123456.jpg, 2020-07-04 12.34.56.png, VID-20200704-WA0001.mp4 ..."""
    stem = os.path.splitext(os.path.basename(name))[0]
    for m in _NAME_DATE.finditer(stem):
        end = m.end()
        if m.group(4) is None and end < len(stem) and stem[end].isdigit():
            continue
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh = int(m.group(4) or 0)
        mi = int(m.group(5) or 0)
        ss = int(m.group(6) or 0)
        try:
            return datetime(y, mo, d, hh, mi, ss)
        except ValueError:
            continue
    return None


# --------------------------------------------------------------------------- #
# collision-safe naming
# --------------------------------------------------------------------------- #
TOKENS_HELP = "{Y} {m} {d} {H} {M} {S} (capture time), {orig} (original file stem)"


def render(template: str, dt: Optional[datetime], orig_stem: str) -> str:
    if dt is None:
        vals = dict(Y="0000", m="00", d="00", H="00", M="00", S="00")
    else:
        vals = dict(Y=f"{dt.year:04d}", m=f"{dt.month:02d}", d=f"{dt.day:02d}",
                    H=f"{dt.hour:02d}", M=f"{dt.minute:02d}", S=f"{dt.second:02d}")
    return template.format(orig=orig_stem, **vals)


def check_template(template: str, what: str) -> str:
    try:
        render(template, datetime(2000, 1, 2, 3, 4, 5), "x")
    except (KeyError, IndexError, ValueError) as e:
        raise SystemExit(f"bad {what} template {template!r}: {e}. "
                         f"Available: {TOKENS_HELP}") from e
    if what == "name" and ("/" in template or "\\" in template):
        raise SystemExit("--name may not contain a path separator; use --layout")
    return template


def target_for(dt: Optional[datetime], src_name: str, layout: str,
               name: str) -> tuple[str, str, str]:
    """-> (relative dir, stem, extension).  Undated files go to unknown/."""
    stem, ext = os.path.splitext(src_name)
    if dt is None:
        return "unknown", stem, ext
    rel_dir = os.path.normpath(render(layout, dt, stem))
    if rel_dir.startswith("..") or os.path.isabs(rel_dir):
        raise SystemExit(f"layout escapes the library: {layout!r}")
    return rel_dir, render(name, dt, stem), ext


class NamePlanner:
    """Reserve unique relative paths in memory.

    Never asks the disk during planning: two sources that want the same name
    in one run would both see 'free' and the second copy would overwrite the
    first.  Keys are case-folded so the result is safe on case-insensitive
    file systems (macOS, Windows).
    """

    def __init__(self) -> None:
        self.taken: set[str] = set()

    @staticmethod
    def key(rel: str) -> str:
        return rel.replace("\\", "/").casefold()

    def occupy(self, rel: str) -> None:
        self.taken.add(self.key(rel))

    def occupy_tree(self, root: str) -> None:
        if os.path.isdir(root):
            for p in iter_files(root, media_only=False):
                self.occupy(os.path.relpath(p, root))

    def reserve(self, rel_dir: str, stem: str, ext: str) -> str:
        i = 0
        while True:
            s = stem if i == 0 else f"{stem}_{i}"
            rel = os.path.join(rel_dir, s + ext)
            if self.key(rel) not in self.taken:
                self.taken.add(self.key(rel))
                return rel
            i += 1


def already_fits(current_rel: str, rel_dir: str, stem: str, ext: str) -> bool:
    """True if current_rel is rel_dir/stem[_N]ext - i.e. needs no move."""
    cur_dir, cur_name = os.path.split(current_rel)
    cur_stem, cur_ext = os.path.splitext(cur_name)
    if os.path.normpath(cur_dir or ".").casefold() != os.path.normpath(rel_dir).casefold():
        return False
    if cur_ext.casefold() != ext.casefold():
        return False
    return re.fullmatch(re.escape(stem) + r"(_\d+)?", cur_stem, re.IGNORECASE) is not None


# --------------------------------------------------------------------------- #
# work dir and manifests
# --------------------------------------------------------------------------- #
def work_dir_for(library: str, override: Optional[str]) -> str:
    """Manifests and quarantine live NEXT TO the library, never inside it."""
    if override:
        return os.path.abspath(override)
    lib = os.path.abspath(library).rstrip("/\\")
    return lib + ".doggybag"


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


class Manifest:
    """Tab-separated log of every planned or performed action."""

    def __init__(self, path: str, columns: list[str]) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path = path
        self._fh = open(path, "w", newline="", encoding="utf-8")
        self._w = csv.writer(self._fh, delimiter="\t", lineterminator="\n")
        self._w.writerow(columns)

    def row(self, *values) -> None:
        self._w.writerow(["" if v is None else v for v in values])

    def close(self) -> None:
        self._fh.close()

    def __enter__(self) -> "Manifest":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def set_mtime(path: str, dt: Optional[datetime]) -> None:
    """Align the file mtime with the capture time (naive = local)."""
    if dt is None:
        return
    try:
        ts = dt.timestamp()
        os.utime(path, (ts, ts))
    except (OSError, OverflowError, ValueError):
        pass


def remove_empty_dirs(dirs: Iterable[str], stop_at: str) -> int:
    """Remove the given directories (and empty parents) if empty."""
    stop = os.path.abspath(stop_at)
    removed = 0
    for d in sorted(set(dirs), key=len, reverse=True):
        cur = os.path.abspath(d)
        while cur != stop and cur.startswith(stop + os.sep):
            try:
                os.rmdir(cur)
                removed += 1
            except OSError:
                break
            cur = os.path.dirname(cur)
    return removed


# --------------------------------------------------------------------------- #
# progress (machine-readable, for the web UI) and interrupt-safe copies
# --------------------------------------------------------------------------- #
PROGRESS_ENV = "DOGGY_BAG_PROGRESS"
PROGRESS_PREFIX = "@@progress "


class Progress:
    """Emit '@@progress <done> <total|-> <label>' lines when the web UI runs us.

    Silent on a normal terminal.  Throttled to a few lines per second.
    """

    def __init__(self, label: str, total: Optional[int] = None) -> None:
        self.label = label
        self.total = total
        self.done = 0
        self._last = 0.0
        self.on = os.environ.get(PROGRESS_ENV) == "1"
        self._emit(force=True)

    def step(self, n: int = 1) -> None:
        self.done += n
        self._emit()

    def finish(self) -> None:
        if self.total is None:
            self.total = self.done
        self.done = max(self.done, self.total)
        self._emit(force=True)

    def _emit(self, force: bool = False) -> None:
        if not self.on:
            return
        import time
        now = time.monotonic()
        if not force and now - self._last < 0.25 and (self.total is None or self.done < self.total):
            return
        self._last = now
        total = "-" if self.total is None else str(self.total)
        print(f"{PROGRESS_PREFIX}{self.done} {total} {self.label}", flush=True)


PART_SUFFIX = ".doggy-part"


def safe_copy(src: str, dest: str, move: bool = False) -> None:
    """Copy (or move) so that an interrupted run never leaves a half file at dest."""
    import shutil
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if move:
        try:
            os.rename(src, dest)          # same file system: atomic
            return
        except OSError:
            pass
    tmp = dest + PART_SUFFIX
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    if move:
        os.remove(src)
