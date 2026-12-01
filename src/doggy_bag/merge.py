"""Merge several libraries into a NEW one, keeping one copy of each content.

Sources are only read.  The merge runs in two steps:

  plan   hash every source file (size + SHA-256) and write a TSV manifest
  apply  copy each unique file into <out>.building, hashing while copying,
         check the finished tree matches the plan exactly, then rename
         <out>.building -> <out>

An interrupted apply resumes from the same manifest.  Relative paths are kept
as they are in the sources; when two sources hold DIFFERENT content under the
same path, the later one gets an _1, _2 ... suffix.
"""
from __future__ import annotations

import csv
import hashlib
import os
import shutil
import time
from typing import Optional

from .common import NamePlanner, Progress, is_junk, log, warn

COLUMNS = ["source", "source_rel", "size", "mtime_ns", "sha256", "action", "dest_rel", "note"]
CHUNK = 8 * 1024 * 1024


def _iter_sources(roots: list[str]):
    for root in roots:
        for cur, dirs, files in os.walk(root):
            keep = []
            for d in sorted(dirs):
                if os.path.islink(os.path.join(cur, d)):
                    warn(f"skipping symlinked folder {os.path.join(cur, d)}")
                elif not d.endswith((".doggybag", ".building")):
                    keep.append(d)
            dirs[:] = keep
            for f in sorted(files):
                p = os.path.join(cur, f)
                if is_junk(f):
                    continue
                if os.path.islink(p) or not os.path.isfile(p):
                    warn(f"skipping non-regular file {p}")
                    continue
                yield root, p, os.path.relpath(p, root)


def _hash(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def plan(sources: list[str], out: str, manifest: str, progress: int) -> int:
    roots = [os.path.abspath(s) for s in sources]
    for r in roots:
        if not os.path.isdir(r):
            raise SystemExit(f"source folder missing: {r}")
        if r == out or out.startswith(r + os.sep) or r.startswith(out + os.sep):
            raise SystemExit(f"output must not overlap a source: {r} vs {out}")
    if len(set(roots)) != len(roots):
        raise SystemExit("the same source was given twice")
    planner = NamePlanner()
    first: dict[tuple[int, str], str] = {}
    files = total = dups = dup_bytes = collisions = 0
    t0 = time.monotonic()
    tmp = manifest + ".tmp"
    os.makedirs(os.path.dirname(manifest) or ".", exist_ok=True)
    count = Progress("Counting files")
    expected = sum(1 for _ in _iter_sources(roots))
    count.finish()
    prog = Progress("Hashing source files", expected)
    try:
        with open(tmp, "x", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=COLUMNS, delimiter="\t", lineterminator="\n")
            w.writeheader()
            for _root, src, rel in _iter_sources(roots):
                before = os.stat(src)
                digest = _hash(src)
                after = os.stat(src)
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise SystemExit(f"source changed while hashing: {src}")
                files += 1
                prog.step()
                total += after.st_size
                key = (after.st_size, digest)
                if key in first:
                    action, dest, note = "DUPLICATE", first[key], "same size and SHA-256"
                    dups += 1
                    dup_bytes += after.st_size
                else:
                    d, name = os.path.split(rel)
                    stem, ext = os.path.splitext(name)
                    dest = planner.reserve(d, stem, ext)
                    if dest != rel:
                        collisions += 1
                        note = "different content under the same name; renamed"
                    else:
                        note = "unique"
                    action = "COPY"
                    first[key] = dest
                w.writerow({"source": src, "source_rel": rel, "size": after.st_size,
                            "mtime_ns": after.st_mtime_ns, "sha256": digest,
                            "action": action, "dest_rel": dest, "note": note})
                if progress and files % progress == 0:
                    log(f"  hashed {files:,} files, {total / 2**30:.1f} GiB, "
                        f"{dups:,} duplicates, {(time.monotonic() - t0) / 60:.1f} min")
        os.replace(tmp, manifest)
        prog.finish()
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    log("merge plan:")
    log(f"  files examined     {files:,}")
    log(f"  unique contents    {files - dups:,}")
    log(f"  duplicates         {dups:,} ({dup_bytes / 2**30:.2f} GiB not copied)")
    log(f"  renamed collisions {collisions:,}")
    log(f"  manifest           {manifest}")
    return 0


def _copy_verified(src: str, target: str, size: int, mtime_ns: int, digest: str) -> None:
    st = os.stat(src)
    if (st.st_size, st.st_mtime_ns) != (size, mtime_ns):
        raise SystemExit(f"source changed since the plan: {src}")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = f"{target}.merge-tmp-{os.getpid()}"
    h = hashlib.sha256()
    n = 0
    try:
        with open(src, "rb") as r, open(tmp, "xb") as w:
            for block in iter(lambda: r.read(CHUNK), b""):
                h.update(block)
                w.write(block)
                n += len(block)
            w.flush()
            os.fsync(w.fileno())
        if n != size or h.hexdigest() != digest:
            raise SystemExit(f"source content changed since the plan: {src}")
        shutil.copystat(src, tmp)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def apply(out: str, manifest: str, progress: int) -> int:
    build = out + ".building"
    if os.path.exists(out):
        raise SystemExit(f"output already exists; refusing to overwrite: {out}")
    if not os.path.isfile(manifest):
        raise SystemExit(f"plan manifest missing: {manifest}")
    os.makedirs(build, exist_ok=True)
    copied = resumed = dups = 0
    expected: set[str] = set()
    with open(manifest, newline="", encoding="utf-8") as fh:
        rows = sum(1 for _ in fh) - 1
    prog = Progress("Copying unique files", max(rows, 0))
    with open(manifest, newline="", encoding="utf-8") as fh:
        r = csv.DictReader(fh, delimiter="\t")
        if r.fieldnames != COLUMNS:
            raise SystemExit("manifest has an unexpected format")
        for row in r:
            rel = row["dest_rel"]
            if os.path.isabs(rel) or ".." in rel.replace("\\", "/").split("/"):
                raise SystemExit(f"unsafe destination in manifest: {rel}")
            size, mt, digest = int(row["size"]), int(row["mtime_ns"]), row["sha256"]
            target = os.path.join(build, rel)
            prog.step()
            if row["action"] == "DUPLICATE":
                dups += 1
                continue
            if row["action"] != "COPY":
                raise SystemExit(f"unknown action in manifest: {row['action']}")
            if rel in expected:
                raise SystemExit(f"two files planned for one destination: {rel}")
            expected.add(rel)
            if os.path.exists(target):
                if os.path.getsize(target) != size or _hash(target) != digest:
                    raise SystemExit(f"existing build file does not match the plan: {target}")
                resumed += 1
            else:
                _copy_verified(row["source"], target, size, mt, digest)
                copied += 1
            if progress and (copied + resumed) % progress == 0:
                log(f"  copied {copied:,}, resumed {resumed:,}")

    prog.finish()
    Progress("Verifying the result")
    actual = set()
    for cur, _dirs, files in os.walk(build):
        for f in files:
            if ".merge-tmp-" in f:
                os.remove(os.path.join(cur, f))      # leftover from a crash
                continue
            actual.add(os.path.relpath(os.path.join(cur, f), build))
    norm = {os.path.normpath(e) for e in expected}
    if actual != norm:
        raise SystemExit(f"build does not match plan: extra {sorted(actual - norm)[:5]}, "
                         f"missing {sorted(norm - actual)[:5]}")
    os.rename(build, out)
    log("merge complete:")
    log(f"  copied        {copied:,}")
    log(f"  resumed       {resumed:,}")
    log(f"  duplicates    {dups:,} (not copied)")
    log(f"  files in out  {len(actual):,}")
    log(f"  output        {out}")
    return 0


def cmd_merge(sources: list[str], out: str, manifest: Optional[str],
              plan_only: bool, progress: int) -> int:
    out = os.path.abspath(out).rstrip("/\\")
    manifest = os.path.abspath(manifest or out + ".manifest.tsv")
    if os.path.exists(out):
        raise SystemExit(f"output already exists: {out}")
    if os.path.exists(manifest):
        log(f"merge: existing plan found, resuming: {manifest}")
    else:
        if not sources:
            raise SystemExit("--sources is required for a new merge")
        if os.path.exists(out + ".building"):
            raise SystemExit(f"{out}.building exists without a manifest; remove it first")
        plan(sources, out, manifest, progress)
    if plan_only:
        log("plan only: nothing copied. Run again without --plan-only to copy.")
        return 0
    return apply(out, manifest, progress)
