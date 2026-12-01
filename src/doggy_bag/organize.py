"""Put media into a dated library (sort, adopt) and re-file a library (reorg)."""
from __future__ import annotations

import os
from datetime import datetime
from typing import Optional

from . import exiftool
from .common import (
    ContentIndex, Manifest, NamePlanner, Progress, already_fits, date_from_name,
    PART_SUFFIX, safe_copy,
    iter_files, log, remove_empty_dirs, set_mtime, stamp, target_for, to_local,
    work_dir_for,
)
from .takeout import list_stage_media, load_or_build_index


def capture_time(path: str, rec: dict, sidecar: Optional[dict], tz,
                 use_name: bool = True) -> tuple[Optional[datetime], str]:
    """Best capture time as naive local time, plus where it came from.

    Order: date embedded in the file > Google sidecar > date in file name.
    """
    dt = exiftool.embedded_capture(rec, path, tz)
    if dt is not None:
        return dt, "embedded"
    if sidecar and sidecar.get("date"):
        return to_local(datetime.fromisoformat(sidecar["date"]), tz).replace(tzinfo=None), "sidecar"
    if use_name:
        dt = date_from_name(path)
        if dt is not None:
            return dt, "filename"
    return None, "none"


def _place(items: list[tuple[str, Optional[datetime]]], library: str, *,
           layout: str, name: str, move: bool, dedupe: bool, dry_run: bool,
           work_dir: Optional[str], label: str) -> int:
    """Copy (or move) items into the library with collision-safe names."""
    library = os.path.abspath(library)
    if not dry_run:
        os.makedirs(library, exist_ok=True)
    if not dry_run:
        for cur, _d, fs in os.walk(library):     # leftovers of a killed copy
            for f in fs:
                if f.endswith(PART_SUFFIX):
                    os.remove(os.path.join(cur, f))
    planner = NamePlanner()
    planner.occupy_tree(library)
    content = ContentIndex()
    if dedupe:
        n = content.add_tree(library)
        if n:
            log(f"{label}: {n} file(s) already in the library are checked for duplicates")

    # deterministic order: oldest first, then by source path, so two photos
    # taken in the same second always get the same base / _1 names
    items = sorted(items, key=lambda it: (it[1] or datetime.max, it[0]))
    wd = work_dir_for(library, work_dir)
    mani_path = os.path.join(wd, "manifests", f"{label}-{stamp()}{'-dryrun' if dry_run else ''}.tsv")
    done = dupes = undated = 0
    placed: dict[str, str] = {}          # path known to the index -> library rel
    prog = Progress(("Checking" if dry_run else "Moving" if move else "Copying")
                    + " files into the library", len(items))
    with Manifest(mani_path, ["source", "action", "target", "capture_time"]) as mani:
        for src, dt in items:
            prog.step()
            if dedupe:
                twin, digest = content.find(src)
                if twin:
                    dupes += 1
                    mani.row(src, "DUPLICATE", placed.get(twin) or os.path.relpath(twin, library), dt)
                    continue
            if dt is None:
                undated += 1
            rel_dir, stem, ext = target_for(dt, os.path.basename(src), layout, name)
            rel = planner.reserve(rel_dir, stem, ext)
            dest = os.path.join(library, rel)
            mani.row(src, "MOVE" if move else "COPY", rel, dt)
            done += 1
            if dedupe:
                key = src if dry_run else dest     # a path that will exist
                content.add(key, os.path.getsize(src), digest)
                placed[key] = rel
            if dry_run:
                continue
            safe_copy(src, dest, move=move)
            set_mtime(dest, dt)
    prog.finish()
    verb = ("would move" if move else "would copy") if dry_run else ("moved" if move else "copied")
    log(f"{label}: {done} file(s) {verb} into {library}"
        + (f", {dupes} duplicate(s) skipped" if dedupe else "")
        + (f", {undated} without a date -> unknown/" if undated else ""))
    log(f"{label}: manifest {mani_path}")
    if dry_run:
        log("dry-run: nothing copied or moved.")
    return 0


def cmd_sort(stage: str, library: str, *, trash: set[str], tz, layout: str,
             name: str, move: bool, dedupe: bool, include_trashed: bool,
             dry_run: bool, work_dir: Optional[str]) -> int:
    index, _ = load_or_build_index(stage, trash)
    log("sort: reading embedded dates ...")
    Progress("Reading dates")
    meta = exiftool.read(stage)
    items: list[tuple[str, Optional[datetime]]] = []
    sources: dict[str, int] = {}
    skipped_trash = 0
    for rel in list_stage_media(stage, trash):
        side = index.get(rel)
        if side and side.get("trashed") and not include_trashed:
            skipped_trash += 1
            continue
        path = os.path.join(stage, rel)
        dt, how = capture_time(path, exiftool.lookup(meta, path), side, tz)
        sources[how] = sources.get(how, 0) + 1
        items.append((path, dt))
    log("sort: capture time from " + ", ".join(f"{k} {v}" for k, v in sorted(sources.items()))
        + (f"; {skipped_trash} trashed item(s) skipped" if skipped_trash else ""))
    return _place(items, library, layout=layout, name=name, move=move, dedupe=dedupe,
                  dry_run=dry_run, work_dir=work_dir, label="sort")


def cmd_adopt(src: str, library: str, *, trash: set[str], tz, layout: str,
              name: str, move: bool, dedupe: bool, dry_run: bool,
              work_dir: Optional[str]) -> int:
    if not os.path.isdir(src):
        raise SystemExit(f"not a folder: {src}")
    lib_abs = os.path.abspath(library)
    src_abs = os.path.abspath(src)
    if lib_abs == src_abs or lib_abs.startswith(src_abs + os.sep):
        raise SystemExit("the library may not be inside the source folder")
    log("adopt: reading embedded dates ...")
    Progress("Reading dates")
    meta = exiftool.read(src)
    items = []
    sources: dict[str, int] = {}
    for p in iter_files(src, skip_dirs=trash):
        dt, how = capture_time(p, exiftool.lookup(meta, p), None, tz)
        sources[how] = sources.get(how, 0) + 1
        items.append((p, dt))
    log("adopt: capture time from " + ", ".join(f"{k} {v}" for k, v in sorted(sources.items())))
    return _place(items, library, layout=layout, name=name, move=move, dedupe=dedupe,
                  dry_run=dry_run, work_dir=work_dir, label="adopt")


def cmd_reorg(library: str, *, tz, layout: str, name: str, apply: bool,
              work_dir: Optional[str]) -> int:
    """Re-file an existing library in place.  Idempotent: a second run moves nothing."""
    library = os.path.abspath(library)
    if not os.path.isdir(library):
        raise SystemExit(f"not a folder: {library}")
    log("reorg: reading embedded dates ...")
    Progress("Reading dates")
    meta = exiftool.read(library)
    files = list(iter_files(library))        # snapshot before anything moves
    planner = NamePlanner()
    planner.occupy_tree(library)             # every current path stays reserved
    plans = []
    undated: list[str] = []
    for p in files:
        dt, _how = capture_time(p, exiftool.lookup(meta, p), None, tz)
        if dt is None:
            undated.append(p)
            continue
        plans.append((dt, p))
    plans.sort(key=lambda t: (t[0], t[1]))
    moves = []
    fine = 0
    for dt, p in plans:
        rel = os.path.relpath(p, library)
        rel_dir, stem, ext = target_for(dt, os.path.basename(p), layout, name)
        if already_fits(rel, rel_dir, stem, ext):
            fine += 1
            continue
        moves.append((p, planner.reserve(rel_dir, stem, ext), dt))

    wd = work_dir_for(library, work_dir)
    mani_path = os.path.join(wd, "manifests", f"reorg-{stamp()}{'' if apply else '-dryrun'}.tsv")
    with Manifest(mani_path, ["source", "target", "capture_time"]) as mani:
        for p, rel, dt in moves:
            mani.row(os.path.relpath(p, library), rel, dt)
    log(f"reorg: {len(files)} file(s); {fine} already in place; {len(moves)} to move/rename; "
        f"{len(undated)} without any date (left untouched)")
    for p, rel, _ in moves[:8]:
        log(f"   {os.path.relpath(p, library)}  ->  {rel}")
    if len(moves) > 8:
        log(f"   ... see {mani_path}")
    for p in undated[:5]:
        log(f"   no date: {os.path.relpath(p, library)}")
    if not apply:
        log("dry-run: nothing moved. Re-run with --apply.")
        return 0
    emptied = set()
    prog = Progress("Moving files", len(moves))
    for p, rel, dt in moves:
        prog.step()
        dest = os.path.join(library, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.exists(dest):          # cannot happen: planner reserved it
            raise SystemExit(f"refusing to overwrite {dest}")
        os.rename(p, dest)
        emptied.add(os.path.dirname(p))
    prog.finish()
    removed = remove_empty_dirs(emptied, library)
    log(f"reorg: moved {len(moves)} file(s), removed {removed} empty folder(s)")
    log(f"reorg: manifest {mani_path}")
    return 0
