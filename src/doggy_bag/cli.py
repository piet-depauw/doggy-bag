"""Command-line interface: `doggy-bag <command> ...`."""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from typing import Optional

from . import __version__
from .common import (
    MEDIA_EXT, RAW_EXT, TOKENS_HELP, VIDEO_EXT, check_template, ext_of,
    get_tz, iter_files, log, trash_names,
)

DEFAULT_LAYOUT = "{Y}/{m}"
DEFAULT_NAME = "{Y}-{m}-{d}_{H}-{M}-{S}"

EPILOG = """\
typical workflow (one takeout):
  doggy-bag extract --zips ~/Downloads/takeout --stage ~/stage
  doggy-bag exif    --stage ~/stage --tz Europe/Brussels
  doggy-bag sort    --stage ~/stage --library ~/Photos --tz Europe/Brussels

more takeouts: repeat with a new --stage and the SAME --library; content that
is already in the library is skipped.  See README.md for everything else.
"""


def _layout_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--layout", default=DEFAULT_LAYOUT,
                   help=f"folder template (default {DEFAULT_LAYOUT!r}). Tokens: {TOKENS_HELP}")
    p.add_argument("--name", default=DEFAULT_NAME,
                   help=f"file name template without extension (default {DEFAULT_NAME!r}); "
                        "use '{orig}' to keep original names")


def _tz_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument("--tz", default=None,
                   help="time zone the photos were taken in, e.g. Europe/Brussels "
                        "(default: this computer's local time zone)")


def _trash_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument("--trash-name", action="append", default=[], metavar="NAME",
                   help="extra folder name to treat as Google's trash (repeatable)")


def _work_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument("--work-dir", default=None,
                   help="where manifests and quarantine go (default: <library>.doggybag next to the library)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="doggy-bag",
        description="Doggy Bag: take your Google Photos home. Turns Google Photos "
                    "Takeout exports into one clean, dated, deduplicated photo library. "
                    "Local only; nothing is uploaded.",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")

    p = sub.add_parser("extract", help="unpack Takeout .zip/.tgz archives into a staging folder")
    p.add_argument("--zips", nargs="+", required=True, metavar="PATH",
                   help="folder(s) with Takeout archives, or archive files")
    p.add_argument("--stage", required=True, help="staging folder to unpack into")
    p.add_argument("--include-trash", action="store_true",
                   help="also unpack Google's trash folder (skipped by default)")
    p.add_argument("--dry-run", action="store_true")
    _trash_arg(p)

    p = sub.add_parser("exif", help="write sidecar JSON metadata (date, GPS, description) into the files")
    p.add_argument("--stage", required=True)
    p.add_argument("--overwrite-dates", action="store_true",
                   help="replace capture dates already in the files with Google's "
                        "(use if you corrected dates in Google Photos)")
    p.add_argument("--dry-run", action="store_true")
    _tz_arg(p)
    _trash_arg(p)

    for name, helptext in (("sort", "copy a staged takeout into the library"),
                           ("adopt", "copy loose photos/videos (no sidecars) into the library")):
        p = sub.add_parser(name, help=helptext)
        if name == "sort":
            p.add_argument("--stage", required=True)
            p.add_argument("--include-trashed", action="store_true",
                           help="keep items whose sidecar says trashed: true")
        else:
            p.add_argument("--src", required=True, help="folder with media to add (searched recursively)")
        p.add_argument("--library", required=True)
        p.add_argument("--move", action="store_true",
                       help="move instead of copy (default: copy, sources stay untouched)")
        p.add_argument("--no-dedupe", action="store_true",
                       help="also copy files whose exact content is already in the library")
        p.add_argument("--dry-run", action="store_true")
        _layout_args(p)
        _tz_arg(p)
        _trash_arg(p)
        _work_arg(p)

    p = sub.add_parser("dedupe", help="quarantine byte-identical copies inside a library")
    p.add_argument("--library", required=True)
    p.add_argument("--all-files", action="store_true", help="not only photos and videos")
    p.add_argument("--apply", action="store_true", help="actually move (default: dry run)")
    _work_arg(p)

    p = sub.add_parser("detrash", help="quarantine library files that were in Google's trash")
    p.add_argument("--takeout", nargs="+", required=True, metavar="PATH",
                   help="Takeout archives or an extracted takeout that still has the trash folder")
    p.add_argument("--library", required=True)
    p.add_argument("--apply", action="store_true", help="actually move (default: dry run)")
    _trash_arg(p)
    _work_arg(p)

    p = sub.add_parser("reorg", help="re-file an existing library by capture date (dry run = audit)")
    p.add_argument("--library", required=True)
    p.add_argument("--apply", action="store_true", help="actually move (default: dry run)")
    _layout_args(p)
    _tz_arg(p)
    _work_arg(p)

    p = sub.add_parser("merge", help="merge libraries into a NEW deduplicated library")
    p.add_argument("--sources", nargs="+", default=[], metavar="LIB")
    p.add_argument("--out", required=True)
    p.add_argument("--manifest", default=None, help="default: <out>.manifest.tsv")
    p.add_argument("--plan-only", action="store_true", help="hash and plan, copy nothing")
    p.add_argument("--progress-every", type=int, default=1000, metavar="N")

    p = sub.add_parser("gui", help="open the web interface in your browser")
    p.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: a free one)")
    p.add_argument("--no-browser", action="store_true", help="only print the address")

    p = sub.add_parser("report", help="summarise a staging folder or a library")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--stage")
    g.add_argument("--library")
    _trash_arg(p)
    return ap


def report_library(library: str) -> int:
    years: Counter = Counter()
    kinds: Counter = Counter()
    size = 0
    suffixed = 0
    for p in iter_files(library, media_only=False):
        rel = os.path.relpath(p, library)
        top = rel.split(os.sep)[0] if os.sep in rel else "(top level)"
        years[top] += 1
        e = ext_of(p)
        kinds["video" if e in VIDEO_EXT else "raw" if e in RAW_EXT
              else "photo" if e in MEDIA_EXT else "other"] += 1
        size += os.path.getsize(p)
        stem = os.path.splitext(os.path.basename(p))[0]
        if stem.rsplit("_", 1)[-1].isdigit() and "_" in stem:
            suffixed += 1
    log(f"library report: {library}")
    log(f"  files      {sum(kinds.values()):,}  ({size / 2**30:.2f} GiB)")
    for k in ("photo", "raw", "video", "other"):
        if kinds[k]:
            log(f"  {k:<10} {kinds[k]:,}")
    log(f"  _N names   {suffixed:,}  (same-second shots or name collisions)")
    log("  per top-level folder:")
    for k in sorted(years):
        log(f"    {k:<14} {years[k]:,}")
    return 0


def _on_sigterm(_signum, _frame):
    # Turn "stop" from the web UI into KeyboardInterrupt so every
    # try/finally runs: half-written files are removed, exiftool is stopped.
    raise KeyboardInterrupt


def main(argv: Optional[list[str]] = None) -> int:
    import signal
    try:
        signal.signal(signal.SIGTERM, _on_sigterm)
    except (ValueError, OSError):      # not in the main thread (tests)
        pass
    try:
        return _main(argv)
    except KeyboardInterrupt:
        log("stopped. Files already processed stay; run the command again to continue.")
        return 130


def _main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    trash = trash_names(getattr(args, "trash_name", []))
    tz = get_tz(getattr(args, "tz", None))
    if hasattr(args, "layout"):
        check_template(args.layout, "layout")
        check_template(args.name, "name")

    if args.cmd == "extract":
        from .takeout import cmd_extract
        return cmd_extract(args.zips, args.stage, trash, args.include_trash, args.dry_run)
    if args.cmd == "exif":
        from .takeout import cmd_exif
        return cmd_exif(args.stage, trash, tz, args.dry_run, args.overwrite_dates)
    if args.cmd == "sort":
        from .organize import cmd_sort
        return cmd_sort(args.stage, args.library, trash=trash, tz=tz, layout=args.layout,
                        name=args.name, move=args.move, dedupe=not args.no_dedupe,
                        include_trashed=args.include_trashed, dry_run=args.dry_run,
                        work_dir=args.work_dir)
    if args.cmd == "adopt":
        from .organize import cmd_adopt
        return cmd_adopt(args.src, args.library, trash=trash, tz=tz, layout=args.layout,
                         name=args.name, move=args.move, dedupe=not args.no_dedupe,
                         dry_run=args.dry_run, work_dir=args.work_dir)
    if args.cmd == "dedupe":
        from .cleanup import cmd_dedupe
        return cmd_dedupe(args.library, apply=args.apply, all_files=args.all_files,
                          work_dir=args.work_dir)
    if args.cmd == "detrash":
        from .cleanup import cmd_detrash
        return cmd_detrash(args.takeout, args.library, trash=trash, apply=args.apply,
                           work_dir=args.work_dir)
    if args.cmd == "reorg":
        from .organize import cmd_reorg
        return cmd_reorg(args.library, tz=tz, layout=args.layout, name=args.name,
                         apply=args.apply, work_dir=args.work_dir)
    if args.cmd == "merge":
        from .merge import cmd_merge
        return cmd_merge(args.sources, args.out, args.manifest, args.plan_only,
                         args.progress_every)
    if args.cmd == "gui":
        from .gui import serve
        return serve(args.port, open_browser=not args.no_browser)
    if args.cmd == "report":
        if args.stage:
            from .takeout import cmd_report_stage
            return cmd_report_stage(args.stage, trash)
        return report_library(args.library)
    return 2


if __name__ == "__main__":
    sys.exit(main())
