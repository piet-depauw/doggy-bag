"""Google Takeout specifics: archives, JSON sidecars, writing metadata back."""
from __future__ import annotations

import json
import os
import re
import tarfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterator, Optional

from . import exiftool
from .common import (
    EDITED_SUFFIXES, NO_EMBED_EXT, Progress, ext_of, fmt_exif, fmt_offset,
    in_trash, is_junk, is_media, is_video, log, to_local, warn,
)

INDEX_NAME = "_doggy_bag_index.json"
BATCH = 250                      # files per exiftool process (progress granularity)
SUPPLEMENTAL = ".supplemental-metadata"
ARCHIVE_SUFFIXES = (".zip", ".tgz", ".tar.gz", ".tar")


# --------------------------------------------------------------------------- #
# archives
# --------------------------------------------------------------------------- #
@dataclass
class Entry:
    name: str                      # posix relative path inside the archive
    size: int
    open: Callable                 # -> binary file object


def _safe_name(name: str) -> Optional[str]:
    """Reject absolute paths and '..' (zip-slip)."""
    n = name.replace("\\", "/").lstrip("/")
    parts = [p for p in n.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts) or re.match(r"^[A-Za-z]:", parts[0]):
        return None
    return "/".join(parts)


def find_archives(sources: list[str]) -> list[str]:
    found: list[str] = []
    for s in sources:
        if os.path.isdir(s):
            for f in sorted(os.listdir(s)):
                if f.startswith(".") or not f.lower().endswith(ARCHIVE_SUFFIXES):
                    continue   # also skips macOS "._name.zip" resource forks
                found.append(os.path.join(s, f))
        elif os.path.isfile(s) and s.lower().endswith(ARCHIVE_SUFFIXES):
            found.append(s)
        else:
            warn(f"not an archive or folder: {s}")
    return found


def count_entries(archives: list[str]) -> Optional[int]:
    """Number of files in all archives, if cheap to know (zip only)."""
    total = 0
    for a in archives:
        if not a.lower().endswith(".zip"):
            return None
        try:
            with zipfile.ZipFile(a) as zf:
                total += sum(1 for i in zf.infolist() if not i.is_dir())
        except (zipfile.BadZipFile, OSError):
            pass
    return total


def iter_archive(path: str) -> Iterator[Entry]:
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = _safe_name(info.filename)
                if name is None:
                    warn(f"skipping unsafe path in {os.path.basename(path)}: {info.filename}")
                    continue
                yield Entry(name, info.file_size, lambda i=info: zf.open(i))
    else:
        with tarfile.open(path, "r|*") as tf:
            for m in tf:
                if not m.isfile():
                    continue
                name = _safe_name(m.name)
                if name is None:
                    warn(f"skipping unsafe path in {os.path.basename(path)}: {m.name}")
                    continue
                yield Entry(name, m.size, lambda mm=m: tf.extractfile(mm))


def iter_folder(root: str) -> Iterator[Entry]:
    for cur, dirs, files in os.walk(root):
        dirs.sort()
        for f in sorted(files):
            p = os.path.join(cur, f)
            if os.path.islink(p):
                continue
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            yield Entry(rel, os.path.getsize(p), lambda pp=p: open(pp, "rb"))


def iter_takeout(sources: list[str]) -> Iterator[Entry]:
    """Entries from archives, or from already-extracted folders."""
    archives = find_archives(sources)
    if archives:
        for a in archives:
            try:
                yield from iter_archive(a)
            except (zipfile.BadZipFile, tarfile.TarError, EOFError) as e:
                warn(f"{os.path.basename(a)} is damaged or incomplete ({e}); skipped")
        return
    for s in sources:
        if os.path.isdir(s):
            yield from iter_folder(s)


# --------------------------------------------------------------------------- #
# extract
# --------------------------------------------------------------------------- #
def cmd_extract(sources: list[str], stage: str, trash: set[str],
                include_trash: bool, dry_run: bool) -> int:
    archives = find_archives(sources)
    if not archives:
        warn("no .zip / .tgz archives found")
        return 1
    log(f"extract: {len(archives)} archive(s) -> {stage}")
    written = existing = trashed = bad = 0
    prog = Progress("Unpacking archives", count_entries(archives))
    for a in archives:
        log(f"  {os.path.basename(a)}")
        try:
            for e in iter_archive(a):
                prog.step()
                if is_junk(os.path.basename(e.name)):
                    continue
                if not include_trash and in_trash(e.name, trash):
                    trashed += 1
                    continue
                dest = os.path.join(stage, *e.name.split("/"))
                if os.path.exists(dest) and os.path.getsize(dest) == e.size:
                    existing += 1
                    continue
                written += 1
                if dry_run:
                    continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                tmp = dest + ".part"
                try:
                    with e.open() as src, open(tmp, "wb") as out:
                        for block in iter(lambda: src.read(1 << 20), b""):
                            out.write(block)
                    os.replace(tmp, dest)
                except BaseException:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                    raise
        except (zipfile.BadZipFile, tarfile.TarError, EOFError, OSError) as ex:
            bad += 1
            warn(f"{os.path.basename(a)}: {ex} - re-download this part")
    prog.finish()
    verb = "would write" if dry_run else "written"
    log(f"extract: {written} file(s) {verb}, {existing} already present, "
        f"{trashed} in trash folders skipped, {bad} damaged archive(s)")
    return 1 if bad else 0


# --------------------------------------------------------------------------- #
# sidecars
# --------------------------------------------------------------------------- #
def sidecar_candidates(sidecar_name: str) -> tuple[list[str], Optional[str]]:
    """Media names a sidecar may belong to, plus the '(n)' counter if any.

    IMG_1.jpg.json                              -> IMG_1.jpg
    IMG_1.jpg.supplemental-metadata.json        -> IMG_1.jpg
    IMG_1.jpg.supplemental-me.json  (truncated) -> IMG_1.jpg
    IMG_1.jpg(1).json                           -> IMG_1(1).jpg
    IMG_1.jpg.supplemental-metadata(1).json     -> IMG_1(1).jpg
    """
    b = sidecar_name
    if b.lower().endswith(".json"):
        b = b[:-5]
    counter = None
    m = re.search(r"\((\d+)\)$", b)
    if m:
        counter = m.group(1)
        b = b[:m.start()]
    dot = b.rfind(".")
    if dot > 0:
        tail = b[dot:].lower()
        if len(tail) >= 3 and SUPPLEMENTAL.startswith(tail):
            b = b[:dot]
    if counter is None:
        return [b], None
    stem, ext = os.path.splitext(b)
    return [f"{stem}({counter}){ext}", f"{b}({counter})"], counter


def parse_sidecar(js: dict) -> dict:
    out = {"date": None, "gps": None, "desc": None, "trashed": bool(js.get("trashed")),
           "title": js.get("title") if isinstance(js.get("title"), str) else None}
    for key in ("photoTakenTime", "creationTime"):
        ts = (js.get(key) or {}).get("timestamp")
        if ts:
            try:
                out["date"] = datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat()
                break
            except (ValueError, OSError, OverflowError):
                pass
    for key in ("geoData", "geoDataExif"):
        geo = js.get(key) or {}
        lat, lon = geo.get("latitude"), geo.get("longitude")
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) \
                and not (abs(lat) < 1e-6 and abs(lon) < 1e-6):
            out["gps"] = [float(lat), float(lon)]
            break
    desc = js.get("description")
    if isinstance(desc, str) and desc.strip():
        out["desc"] = desc.strip()
    return out


def _is_media_sidecar(js) -> bool:
    return isinstance(js, dict) and ("photoTakenTime" in js or "geoData" in js)


def build_index(stage: str, trash: set[str]) -> tuple[dict[str, dict], list[str]]:
    """Map every media file (path relative to stage) to its sidecar metadata.

    Sidecars always sit in the same album folder as their media, and the same
    file name recurs across albums, so matching never leaves the folder
    (except for a last-resort globally unique name).
    """
    media_by_dir: dict[str, dict[str, str]] = {}   # dir -> {casefold name: name}
    sidecars: list[tuple[str, str]] = []           # (dir, name)
    for cur, dirs, files in os.walk(stage):
        dirs[:] = sorted(d for d in dirs if d.lower() not in trash)
        rd = os.path.relpath(cur, stage)
        rd = "" if rd == "." else rd
        for f in sorted(files):
            if is_junk(f) or f.startswith("_"):
                continue
            if is_media(f):
                media_by_dir.setdefault(rd, {})[f.casefold()] = f
            elif f.lower().endswith(".json"):
                sidecars.append((rd, f))

    all_names: dict[str, list[str]] = {}
    for d, names in media_by_dir.items():
        for f in names.values():
            all_names.setdefault(f.casefold(), []).append(os.path.join(d, f))

    index: dict[str, dict] = {}
    rank: dict[str, int] = {}
    unmatched: list[str] = []

    def assign(rel: str, meta: dict, quality: int, via: str, sc: str) -> None:
        old = rank.get(rel)
        better = old is None or quality < old or (
            quality == old and index[rel]["date"] is None and meta["date"] is not None)
        if better:
            index[rel] = {**meta, "sidecar": sc, "via": via}
            rank[rel] = quality

    for d, f in sidecars:
        sc_rel = os.path.join(d, f)
        try:
            with open(os.path.join(stage, sc_rel), encoding="utf-8") as fh:
                js = json.load(fh)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not _is_media_sidecar(js):
            continue
        meta = parse_sidecar(js)
        names = media_by_dir.get(d, {})
        cands, counter = sidecar_candidates(f)
        hit = None
        # 1. exact name in the same folder
        for c in cands:
            if c.casefold() in names:
                hit, q, via = names[c.casefold()], 0, "sidecar"
                break
        # 2. the 'title' field (original file name) in the same folder
        if hit is None and meta["title"] and counter is None:
            t = meta["title"].casefold()
            if t in names:
                hit, q, via = names[t], 1, "title"
        # 3. truncated long names, same folder
        if hit is None:
            best = None
            for c in cands:
                cf = c.casefold()
                for low, real in names.items():
                    stem = os.path.splitext(low)[0]
                    if low.startswith(cf) or (len(stem) >= 10 and cf.startswith(stem)):
                        score = abs(len(low) - len(cf))
                        if best is None or score < best[0]:
                            best = (score, real)
            if best:
                hit, q, via = best[1], 2, "prefix"
        # 4. a name that exists exactly once in the whole export
        if hit is None:
            for c in cands:
                paths = all_names.get(c.casefold(), [])
                if len(paths) == 1:
                    rel = paths[0]
                    assign(rel, meta, 3, "global", sc_rel)
                    break
            else:
                unmatched.append(sc_rel)
            continue
        assign(os.path.join(d, hit), meta, q, via, sc_rel)

    # Media without a sidecar: edited copies and Live/Motion Photo videos
    # borrow the metadata of their original in the same folder.
    for d, names in media_by_dir.items():
        by_stem: dict[str, list[str]] = {}
        for real in names.values():
            by_stem.setdefault(os.path.splitext(real)[0].casefold(), []).append(real)
        for real in sorted(names.values()):
            rel = os.path.join(d, real)
            if rel in index:
                continue
            stem, ext = os.path.splitext(real)
            low = stem.casefold()
            donor, via = None, None
            for suf in EDITED_SUFFIXES:
                if low.endswith(suf):
                    for cand in by_stem.get(low[: -len(suf)], []):
                        if os.path.join(d, cand) in index:
                            donor, via = cand, "edited"
                            break
                    break
            if donor is None:
                for cand in by_stem.get(low, []):
                    if cand != real and os.path.join(d, cand) in index:
                        donor, via = cand, "live-photo"
                        break
            if donor:
                src = index[os.path.join(d, donor)]
                index[rel] = {**src, "via": via}
    return index, unmatched


def load_or_build_index(stage: str, trash: set[str], rebuild: bool = False):
    cache = os.path.join(stage, INDEX_NAME)
    if os.path.exists(cache) and not rebuild:
        with open(cache, encoding="utf-8") as fh:
            data = json.load(fh)
        return data["index"], data["unmatched"]
    index, unmatched = build_index(stage, trash)
    with open(cache, "w", encoding="utf-8") as fh:
        json.dump({"index": index, "unmatched": unmatched}, fh, indent=1, ensure_ascii=False)
    return index, unmatched


def list_stage_media(stage: str, trash: set[str]) -> list[str]:
    out = []
    for cur, dirs, files in os.walk(stage):
        dirs[:] = sorted(d for d in dirs if d.lower() not in trash)
        for f in sorted(files):
            if is_media(f) and not is_junk(f):
                out.append(os.path.relpath(os.path.join(cur, f), stage))
    return out


# --------------------------------------------------------------------------- #
# exif
# --------------------------------------------------------------------------- #
def cmd_exif(stage: str, trash: set[str], tz, dry_run: bool, overwrite: bool) -> int:
    if not dry_run:
        n = exiftool.clean_temps(stage)
        if n:
            log(f"exif: removed {n} temporary file(s) left by an interrupted run")
    log(f"exif: indexing {stage} ...")
    Progress("Matching photos to their .json files")
    index, unmatched = load_or_build_index(stage, trash, rebuild=True)
    total = len(list_stage_media(stage, trash))
    dated = sum(1 for m in index.values() if m.get("date"))
    vias: dict[str, int] = {}
    for m in index.values():
        vias[m["via"]] = vias.get(m["via"], 0) + 1
    log(f"exif: {total} media file(s); {len(index)} matched to metadata "
        f"({', '.join(f'{k} {v}' for k, v in sorted(vias.items()))}); "
        f"{dated} with a date; {len(unmatched)} sidecar(s) without media")
    for u in unmatched[:5]:
        log(f"      no media for: {u}")

    log("exif: reading existing metadata ...")
    Progress("Reading existing metadata")
    meta = exiftool.read(stage)
    blocks: list[list[str]] = []
    keep_date = 0
    for rel, m in sorted(index.items()):
        if m.get("trashed"):
            continue
        path = os.path.abspath(os.path.join(stage, rel))
        if "\n" in path or "\r" in path or not os.path.exists(path):
            continue
        rec = exiftool.lookup(meta, path)
        ext = ext_of(rel)
        utc = datetime.fromisoformat(m["date"]) if m.get("date") else None
        local = to_local(utc, tz) if utc else None
        args: list[str] = []
        write_date = utc is not None and (overwrite or not exiftool.has_capture(rec, path))
        if utc is not None and not write_date:
            keep_date += 1
        if ext in NO_EMBED_EXT:
            pass
        elif is_video(rel):
            if write_date:
                v = fmt_exif(utc.astimezone(timezone.utc)) + "+00:00"
                args += [f"-QuickTime:CreateDate={v}",
                         f"-QuickTime:TrackCreateDate={v}",
                         f"-QuickTime:MediaCreateDate={v}"]
        else:
            if write_date:
                off = fmt_offset(local)
                args += [f"-EXIF:DateTimeOriginal={fmt_exif(local)}",
                         f"-EXIF:CreateDate={fmt_exif(local)}",
                         f"-EXIF:OffsetTimeOriginal={off}",
                         f"-EXIF:OffsetTimeDigitized={off}"]
            gps = m.get("gps")
            if gps and not exiftool.has_gps(rec):
                lat, lon = gps
                args += [f"-GPSLatitude={abs(lat):.8f}", f"-GPSLatitudeRef={'N' if lat >= 0 else 'S'}",
                         f"-GPSLongitude={abs(lon):.8f}", f"-GPSLongitudeRef={'E' if lon >= 0 else 'W'}"]
            if m.get("desc") and not rec.get("EXIF:ImageDescription"):
                args.append("-EXIF:ImageDescription=" + exiftool.sanitize(m["desc"]))
        if write_date:
            args.append(f"-FileModifyDate={fmt_exif(local)}{fmt_offset(local)}")
        if args:
            blocks.append(args + [path])

    log(f"exif: {keep_date} file(s) keep their own capture date; "
        f"{len(blocks)} file(s) to update")
    if dry_run:
        log("dry-run: nothing written.")
        return 0
    upd = unch = fail = 0
    prog = Progress("Writing metadata", len(blocks))
    for i in range(0, len(blocks), BATCH):
        batch = blocks[i:i + BATCH]
        u, c, f = exiftool.write_blocks(batch)
        upd, unch, fail = upd + u, unch + c, fail + f
        prog.step(len(batch))
    prog.finish()
    log(f"exif: {upd} updated, {unch} unchanged, {fail} failed")
    return 1 if fail and not upd else 0


# --------------------------------------------------------------------------- #
# report
# --------------------------------------------------------------------------- #
def cmd_report_stage(stage: str, trash: set[str]) -> int:
    index, unmatched = load_or_build_index(stage, trash)
    media = list_stage_media(stage, trash)
    photos = sum(1 for r in media if not is_video(r))
    videos = len(media) - photos
    nometa = sum(1 for r in media if r not in index)
    log(f"stage report: {stage}")
    log(f"  photos               {photos}")
    log(f"  videos               {videos}")
    log(f"  matched to metadata  {len(index)}")
    log(f"  without metadata     {nometa}")
    log(f"  with date            {sum(1 for m in index.values() if m.get('date'))}")
    log(f"  with GPS             {sum(1 for m in index.values() if m.get('gps'))}")
    log(f"  with description     {sum(1 for m in index.values() if m.get('desc'))}")
    log(f"  marked trashed       {sum(1 for m in index.values() if m.get('trashed'))}")
    log(f"  unmatched sidecars   {len(unmatched)}")
    return 0
