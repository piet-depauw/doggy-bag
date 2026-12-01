"""Thin wrapper around the exiftool command-line program."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from typing import Optional

from .common import is_video, log, parse_exif_dt, to_local, valid_date_str, warn

# Read with group prefixes so EXIF:CreateDate and QuickTime:CreateDate do not
# collapse into one "CreateDate" key.
READ_TAGS = [
    "-EXIF:DateTimeOriginal", "-EXIF:CreateDate",
    "-XMP:DateTimeOriginal", "-XMP:CreateDate",
    "-QuickTime:CreateDate",
    "-GPSLatitude#", "-GPSLongitude#",
    "-EXIF:ImageDescription",
]


def require() -> str:
    exe = shutil.which("exiftool")
    if not exe:
        raise SystemExit(
            "exiftool not found. Install it first:\n"
            "  Debian/Ubuntu: sudo apt install libimage-exiftool-perl\n"
            "  macOS:         brew install exiftool\n"
            "  Windows:       https://exiftool.org/  (rename to exiftool.exe, add to PATH)")
    return exe


def read(root: str) -> dict[str, dict]:
    """Read capture metadata for every supported file under root.

    Returns {absolute path: {"EXIF:DateTimeOriginal": ..., ...}}.  QuickTime
    dates are returned raw (UTC by spec) - see embedded_capture().
    """
    exe = require()
    root = os.path.abspath(root)
    cmd = [exe, "-j", "-G0", "-q", "-q", "-fast", "-r",
           "-charset", "filename=utf8", *READ_TAGS, root]
    proc = subprocess.run(cmd, capture_output=True)
    out: dict[str, dict] = {}
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace") or "[]")
    except json.JSONDecodeError:
        warn("could not parse exiftool output; continuing without embedded dates")
        return out
    for rec in data:
        src = rec.pop("SourceFile", None)
        if src:
            out[os.path.normcase(os.path.abspath(src))] = rec
    return out


def lookup(meta: dict[str, dict], path: str) -> dict:
    return meta.get(os.path.normcase(os.path.abspath(path)), {})


def embedded_capture(rec: dict, path: str, tz) -> Optional[datetime]:
    """Capture time stored in the file itself, as naive local time."""
    if is_video(path):
        v = rec.get("QuickTime:CreateDate")
        if valid_date_str(v):
            dt = parse_exif_dt(v)
            if dt is not None:
                return to_local(dt, tz).replace(tzinfo=None)
        return None
    for key in ("EXIF:DateTimeOriginal", "XMP:DateTimeOriginal",
                "EXIF:CreateDate", "XMP:CreateDate"):
        dt = parse_exif_dt(rec.get(key))
        if dt is not None:
            return dt
    return None


def has_capture(rec: dict, path: str) -> bool:
    if is_video(path):
        return valid_date_str(rec.get("QuickTime:CreateDate"))
    return valid_date_str(rec.get("EXIF:DateTimeOriginal"))


def has_gps(rec: dict) -> bool:
    lat, lon = rec.get("Composite:GPSLatitude", rec.get("EXIF:GPSLatitude")), \
        rec.get("Composite:GPSLongitude", rec.get("EXIF:GPSLongitude"))
    try:
        return not (abs(float(lat)) < 1e-6 and abs(float(lon)) < 1e-6)
    except (TypeError, ValueError):
        return False


def sanitize(v: str) -> str:
    return " ".join(v.replace("\r", " ").replace("\n", " ").split())


TEMP_SUFFIX = "_exiftool_tmp"


def remove_temp(path: str) -> bool:
    try:
        os.remove(path + TEMP_SUFFIX)
        return True
    except OSError:
        return False


def clean_temps(root: str) -> int:
    """Remove exiftool temp files left by a killed run (originals are intact)."""
    n = 0
    for cur, _dirs, files in os.walk(root):
        for f in files:
            if f.endswith(TEMP_SUFFIX) and os.path.exists(os.path.join(cur, f[:-len(TEMP_SUFFIX)])):
                try:
                    os.remove(os.path.join(cur, f))
                    n += 1
                except OSError:
                    pass
    return n


def write_blocks(blocks: list[list[str]]) -> tuple[int, int, int]:
    """Run one exiftool process over many isolated per-file blocks.

    Plain repeated arguments are "sticky" in exiftool (a tag set for one file
    is also applied to the next), so every file gets its own block separated
    by -execute.  Returns (updated, unchanged, failed).
    """
    if not blocks:
        return 0, 0, 0
    exe = require()
    fd, argfile = tempfile.mkstemp(prefix="doggy-bag-", suffix=".args")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for i, block in enumerate(blocks):
                if i:
                    fh.write("-execute\n")
                for a in block:
                    # one argument per line; callers sanitize tag values
                    fh.write(a.replace("\n", " ").replace("\r", " ") + "\n")
        try:
            proc = subprocess.run(
                [exe, "-@", argfile, "-common_args",
                 "-charset", "filename=utf8", "-overwrite_original", "-P", "-m",
                 "-api", "QuickTimeUTC=1"],
                capture_output=True)
        except BaseException:
            # Interrupted: exiftool was killed mid-write.  The original file is
            # intact, but its temp copy would block the next run.
            for block in blocks:
                remove_temp(block[-1])
            raise
    finally:
        try:
            os.remove(argfile)
        except OSError:
            pass
    text = proc.stdout.decode("utf-8", "replace")
    upd = sum(int(n) for n in re.findall(r"(\d+) image files? updated", text))
    unch = sum(int(n) for n in re.findall(r"(\d+) image files? unchanged", text))
    fail = sum(int(n) for n in re.findall(r"(\d+) files? weren't updated due to errors", text))
    errs = [l for l in proc.stderr.decode("utf-8", "replace").splitlines()
            if l.startswith("Error")]
    for line in errs[:10]:
        warn("exiftool: " + line)
    if len(errs) > 10:
        warn(f"exiftool: ... and {len(errs) - 10} more errors")
    if proc.returncode >= 2 and not upd:
        log("exiftool exited with code %d" % proc.returncode)
    return upd, unch, fail
