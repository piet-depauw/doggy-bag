"""Remove byte-identical duplicates and Google-trash content from a library.

Nothing is ever deleted: files are moved to a quarantine folder next to the
library, with a TSV manifest that maps every moved file back to its origin.
"""
from __future__ import annotations

import os
import re
import shutil
from typing import Optional

from .common import (
    Manifest, Progress, iter_files, log, remove_empty_dirs, sha256_file, sha256_stream,
    stamp, work_dir_for, in_trash, is_media,
)
from .takeout import iter_takeout

_SUFFIX = re.compile(r"_\d+$")


def _keeper_key(path: str):
    """Prefer clean names (no _N suffix), then shorter paths, then alphabetical."""
    stem = os.path.splitext(os.path.basename(path))[0]
    return (1 if _SUFFIX.search(stem) else 0, len(path), path)


def _quarantine(path: str, library: str, qroot: str) -> str:
    dest = os.path.join(qroot, os.path.relpath(path, library))
    base, ext = os.path.splitext(dest)
    i = 1
    while os.path.exists(dest):
        dest = f"{base}_{i}{ext}"
        i += 1
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.move(path, dest)
    return dest


def cmd_dedupe(library: str, *, apply: bool, all_files: bool,
               work_dir: Optional[str]) -> int:
    library = os.path.abspath(library)
    by_size: dict[int, list[str]] = {}
    n = 0
    scan = Progress("Scanning library")
    for p in iter_files(library, media_only=not all_files):
        by_size.setdefault(os.path.getsize(p), []).append(p)
        n += 1
        scan.step()
    scan.finish()
    log(f"dedupe: {n} file(s) in {library}")
    groups: list[list[str]] = []
    hashed = 0
    todo = sum(len(v) for k, v in by_size.items() if len(v) > 1 and k)
    prog = Progress("Comparing same-size files", todo)
    for size, paths in by_size.items():
        if len(paths) < 2 or size == 0:
            continue
        by_hash: dict[str, list[str]] = {}
        for p in paths:
            by_hash.setdefault(sha256_file(p), []).append(p)
            hashed += 1
            prog.step()
        groups += [sorted(g, key=_keeper_key) for g in by_hash.values() if len(g) > 1]
    prog.finish()
    extra = sum(len(g) - 1 for g in groups)
    extra_bytes = sum(os.path.getsize(g[0]) * (len(g) - 1) for g in groups)
    log(f"dedupe: hashed {hashed} same-size file(s); {len(groups)} group(s) of identical "
        f"content; {extra} redundant {'copy' if extra == 1 else 'copies'}, {extra_bytes / 2**30:.2f} GiB")

    wd = work_dir_for(library, work_dir)
    run = f"dedupe-{stamp()}"
    qroot = os.path.join(wd, "quarantine", run)
    mani_path = os.path.join(wd, "manifests", run + ("" if apply else "-dryrun") + ".tsv")
    moved = changed = 0
    emptied = set()
    with Manifest(mani_path, ["duplicate", "kept", "sha256", "quarantined_as"]) as mani:
        for g in groups:
            keep = g[0]
            # re-check right before moving; never trust an old scan
            hk = sha256_file(keep) if apply else ""
            for dup in g[1:]:
                if not apply:
                    mani.row(os.path.relpath(dup, library), os.path.relpath(keep, library), "", "")
                    continue
                if not os.path.exists(dup) or sha256_file(dup) != hk:
                    changed += 1
                    continue
                dest = _quarantine(dup, library, qroot)
                emptied.add(os.path.dirname(dup))
                mani.row(os.path.relpath(dup, library), os.path.relpath(keep, library),
                         hk, os.path.relpath(dest, wd))
                moved += 1
    for g in groups[:5]:
        log(f"   keep {os.path.relpath(g[0], library)}  (+{len(g) - 1} copy: "
            f"{os.path.relpath(g[1], library)})")
    log(f"dedupe: manifest {mani_path}")
    if not apply:
        log("dry-run: nothing moved. Re-run with --apply.")
        return 0
    remove_empty_dirs(emptied, library)
    log(f"dedupe: moved {moved} file(s) to {qroot}"
        + (f"; {changed} skipped because they changed since the scan" if changed else ""))
    return 0


def cmd_detrash(takeout: list[str], library: str, *, trash: set[str],
                apply: bool, work_dir: Optional[str]) -> int:
    """Quarantine library files whose content was in Google's trash at export."""
    library = os.path.abspath(library)
    log("detrash: hashing trash items in the takeout ...")
    Progress("Reading Google's trash from the takeout")
    trash_hash: dict[str, str] = {}      # sha256 -> name in takeout
    trash_sizes: set[int] = set()
    for e in iter_takeout(takeout):
        if in_trash(e.name, trash) and is_media(e.name):
            with e.open() as fh:
                d, _ = sha256_stream(fh)
            trash_hash[d] = e.name
            trash_sizes.add(e.size)
    log(f"detrash: {len(trash_hash)} unique trashed item(s)")
    if not trash_hash:
        log("detrash: nothing to do (no trash folder found; see --trash-name)")
        return 0
    # Safety net: identical content that ALSO exists outside the trash is kept.
    kept: set[str] = set()
    Progress("Checking the rest of the takeout")
    for e in iter_takeout(takeout):
        if e.size in trash_sizes and is_media(e.name) and not in_trash(e.name, trash):
            with e.open() as fh:
                d, _ = sha256_stream(fh)
            if d in trash_hash:
                kept.add(d)
    if kept:
        log(f"detrash: {len(kept)} trashed item(s) also exist outside the trash and stay")

    wd = work_dir_for(library, work_dir)
    run = f"detrash-{stamp()}"
    qroot = os.path.join(wd, "quarantine", run)
    mani_path = os.path.join(wd, "manifests", run + ("" if apply else "-dryrun") + ".tsv")
    hits = 0
    emptied = set()
    lib_files = list(iter_files(library))
    prog = Progress("Checking library", len(lib_files))
    with Manifest(mani_path, ["library_file", "trash_item", "sha256", "quarantined_as"]) as mani:
        for p in lib_files:
            prog.step()
            if os.path.getsize(p) not in trash_sizes:
                continue
            d = sha256_file(p)
            if d not in trash_hash or d in kept:
                continue
            hits += 1
            dest = ""
            if apply:
                dest = os.path.relpath(_quarantine(p, library, qroot), wd)
                emptied.add(os.path.dirname(p))
            mani.row(os.path.relpath(p, library), trash_hash[d], d, dest)
    prog.finish()
    if apply:
        remove_empty_dirs(emptied, library)
    verb = "moved" if apply else "would move"
    log(f"detrash: {verb} {hits} library file(s) to quarantine")
    log(f"detrash: manifest {mani_path}")
    if not apply:
        log("dry-run: nothing moved. Re-run with --apply.")
    return 0
