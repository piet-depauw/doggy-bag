"""Full pipeline on synthetic Takeout archives.  Needs exiftool on PATH."""
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout, redirect_stderr

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from doggy_bag.cli import main  # noqa: E402
from tests.fixtures_media import JPEG_B64, MP4_B64  # noqa: E402

JPEG = base64.b64decode(JPEG_B64)
MP4 = base64.b64decode(MP4_B64)
ROOT = "Takeout/Google Photos"
TZ = "Europe/Brussels"


def jpeg(tag: str) -> bytes:
    """A valid JPEG with unique content (a COM segment after SOI)."""
    body = tag.encode()
    seg = b"\xff\xfe" + (len(body) + 2).to_bytes(2, "big") + body
    return JPEG[:2] + seg + JPEG[2:]


def sidecar(ts: int, title: str, **extra) -> bytes:
    js = {"title": title, "photoTakenTime": {"timestamp": str(ts)},
          "creationTime": {"timestamp": "1700000000"}}
    js.update(extra)
    return json.dumps(js).encode()


def run(*argv) -> str:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = main(list(argv))
    if rc != 0:
        raise AssertionError(f"exit {rc} for {argv}\n{out.getvalue()}\n{err.getvalue()}")
    return out.getvalue()


def exif(path: str, *tags: str) -> dict:
    proc = subprocess.run(["exiftool", "-j", "-G0", *tags, path], capture_output=True, text=True)
    return json.loads(proc.stdout)[0]


def files(root: str) -> list:
    out = []
    for cur, _d, fs in os.walk(root):
        for f in fs:
            out.append(os.path.relpath(os.path.join(cur, f), root).replace(os.sep, "/"))
    return sorted(out)


@unittest.skipUnless(shutil.which("exiftool"), "exiftool not installed")
class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="doggy-bag-test-")
        t = cls.tmp

        def p(*parts):
            return os.path.join(t, *parts)

        # camera photo: real EXIF date that must survive
        cam = os.path.join(t, "cam.jpg")
        with open(cam, "wb") as fh:
            fh.write(jpeg("camera"))
        subprocess.run(["exiftool", "-q", "-overwrite_original",
                        "-DateTimeOriginal=2019:01:01 12:00:00", cam], check=True)
        with open(cam, "rb") as fh:
            cam_bytes = fh.read()

        y20 = f"{ROOT}/Photos from 2020"
        long_name = "A_very_long_file_name_that_google_truncates_x.jpg"
        media_a = {
            f"{y20}/IMG_0001.jpg": jpeg("one"),
            f"{ROOT}/Holiday/IMG_0001.jpg": jpeg("one"),          # album copy
            f"{y20}/IMG_0002.jpg": cam_bytes,
            f"{y20}/IMG_0002-edited.jpg": jpeg("two-edited"),
            f"{y20}/IMG_0003.jpg": jpeg("three"),
            f"{y20}/IMG_0003(1).jpg": jpeg("three-b"),
            f"{y20}/{long_name}": jpeg("long"),
            f"{y20}/PXL_late.jpg": jpeg("late"),                  # 22:30 UTC
            f"{y20}/burst_a.jpg": jpeg("burst-a"),
            f"{y20}/burst_b.jpg": jpeg("burst-b"),
            f"{y20}/VID_0001.mp4": MP4,
            f"{ROOT}/Trash/IMG_9999.jpg": jpeg("trashed"),
        }
        side_a = {
            f"{y20}/IMG_0001.jpg.supplemental-metadata.json": sidecar(
                1593856800, "IMG_0001.jpg", description="Beach",
                geoData={"latitude": 50.85, "longitude": 4.35}),
            f"{ROOT}/Holiday/IMG_0001.jpg.supplemental-metadata.json": sidecar(
                1593856800, "IMG_0001.jpg", description="Beach",
                geoData={"latitude": 50.85, "longitude": 4.35}),
            f"{ROOT}/Holiday/metadata.json": json.dumps({"title": "Holiday"}).encode(),
            f"{y20}/IMG_0002.jpg.json": sidecar(1600000000, "IMG_0002.jpg"),
            f"{y20}/IMG_0003.jpg.json": sidecar(1590000000, "IMG_0003.jpg"),
            f"{y20}/IMG_0003.jpg(1).json": sidecar(1590000100, "IMG_0003.jpg"),
            f"{y20}/A_very_long_file_name_that_google_trunc.json": sidecar(1580000000, long_name),
            f"{y20}/PXL_late.jpg.json": sidecar(1593556200, "PXL_late.jpg"),   # 2020-06-30 22:30Z
            f"{y20}/burst_a.jpg.json": sidecar(1595000000, "burst_a.jpg"),
            f"{y20}/burst_b.jpg.json": sidecar(1595000000, "burst_b.jpg"),
            f"{y20}/VID_0001.mp4.json": sidecar(1609543800, "VID_0001.mp4"),   # 2021-01-01 23:30Z
            f"{ROOT}/Trash/IMG_9999.jpg.json": sidecar(1590000000, "IMG_9999.jpg", trashed=True),
        }
        os.makedirs(p("zips-a"))
        # Google splits media and their sidecars over different parts
        with zipfile.ZipFile(p("zips-a", "takeout-001.zip"), "w") as z:
            for k, v in media_a.items():
                z.writestr(k, v)
        with zipfile.ZipFile(p("zips-a", "takeout-002.zip"), "w") as z:
            for k, v in side_a.items():
                z.writestr(k, v)
        with open(p("zips-a", "._takeout-001.zip"), "wb") as fh:   # macOS junk
            fh.write(b"\x00" * 64)

        os.makedirs(p("zips-b"))
        with zipfile.ZipFile(p("zips-b", "takeout-b.zip"), "w") as z:
            z.writestr(f"{y20}/IMG_0001.jpg", jpeg("one"))
            z.writestr(f"{y20}/IMG_0001.jpg.supplemental-metadata.json", side_a[
                f"{y20}/IMG_0001.jpg.supplemental-metadata.json"])
            z.writestr(f"{y20}/IMG_B1.jpg", jpeg("b-only"))
            z.writestr(f"{y20}/IMG_B1.jpg.json", sidecar(1500000000, "IMG_B1.jpg"))

        cls.stage_a, cls.stage_b, cls.lib = p("stage-a"), p("stage-b"), p("Photos")
        run("extract", "--zips", p("zips-a"), "--stage", cls.stage_a)
        run("exif", "--stage", cls.stage_a, "--tz", TZ)
        run("sort", "--stage", cls.stage_a, "--library", cls.lib, "--tz", TZ)
        run("extract", "--zips", p("zips-b"), "--stage", cls.stage_b)
        run("exif", "--stage", cls.stage_b, "--tz", TZ)
        cls.sort_b_out = run("sort", "--stage", cls.stage_b, "--library", cls.lib, "--tz", TZ)
        cls.p = staticmethod(p)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_library_contents(self):
        self.assertEqual(files(self.lib), [
            "2017/07/2017-07-14_04-40-00.jpg",          # only in takeout B
            "2019/01/2019-01-01_12-00-00.jpg",          # camera EXIF kept, not sidecar
            "2020/01/2020-01-26_01-53-20.jpg",          # truncated-name sidecar
            "2020/05/2020-05-20_20-40-00.jpg",          # IMG_0003
            "2020/05/2020-05-20_20-41-40.jpg",          # IMG_0003(1)
            "2020/07/2020-07-01_00-30-00.jpg",          # 22:30 UTC -> next day local
            "2020/07/2020-07-04_12-00-00.jpg",          # IMG_0001 once (album copy deduped)
            "2020/07/2020-07-17_17-33-20.jpg",          # burst_a
            "2020/07/2020-07-17_17-33-20_1.jpg",        # burst_b, same second
            "2020/09/2020-09-13_14-26-40.jpg",          # edited copy borrows IMG_0002 sidecar
            "2021/01/2021-01-02_00-30-00.mp4",          # video, UTC -> local
        ])

    def test_trash_never_extracted(self):
        self.assertFalse(os.path.exists(os.path.join(self.stage_a, ROOT, "Trash")))

    def test_second_takeout_merged_without_duplicates(self):
        self.assertIn("1 duplicate(s) skipped", self.sort_b_out)

    def test_metadata_written(self):
        f = os.path.join(self.lib, "2020/07/2020-07-04_12-00-00.jpg")
        e = exif(f, "-DateTimeOriginal", "-OffsetTimeOriginal", "-GPSLatitude#",
                 "-GPSLongitude#", "-ImageDescription")
        self.assertEqual(e["EXIF:DateTimeOriginal"], "2020:07:04 12:00:00")
        self.assertEqual(e["EXIF:OffsetTimeOriginal"], "+02:00")
        self.assertAlmostEqual(e["Composite:GPSLatitude"], 50.85, places=5)
        self.assertAlmostEqual(e["Composite:GPSLongitude"], 4.35, places=5)
        self.assertEqual(e["EXIF:ImageDescription"], "Beach")

    def test_video_stored_as_utc(self):
        f = os.path.join(self.lib, "2021/01/2021-01-02_00-30-00.mp4")
        self.assertEqual(exif(f, "-QuickTime:CreateDate")["QuickTime:CreateDate"],
                         "2021:01:01 23:30:00")

    def test_camera_date_not_overwritten(self):
        f = os.path.join(self.lib, "2019/01/2019-01-01_12-00-00.jpg")
        self.assertEqual(exif(f, "-DateTimeOriginal")["EXIF:DateTimeOriginal"], "2019:01:01 12:00:00")

    def test_exif_is_idempotent(self):
        out = run("exif", "--stage", self.stage_a, "--tz", TZ, "--dry-run")
        self.assertIn("0 file(s) to update", out)

    def test_reorg_is_idempotent_and_relayouts(self):
        lib = self.p("reorg-lib")
        shutil.copytree(self.lib, lib)
        self.assertIn("0 to move/rename", run("reorg", "--library", lib, "--tz", TZ))
        run("reorg", "--library", lib, "--tz", TZ, "--layout", "{Y}/{Y}-{m}", "--apply")
        self.assertIn("2020/2020-07/2020-07-17_17-33-20_1.jpg", files(lib))
        self.assertEqual(len(files(lib)), len(files(self.lib)))
        again = run("reorg", "--library", lib, "--tz", TZ, "--layout", "{Y}/{Y}-{m}", "--apply")
        self.assertIn("0 to move/rename", again)
        self.assertFalse(os.path.exists(os.path.join(lib, "2020", "07")))   # emptied folder removed

    def test_dedupe(self):
        lib = self.p("dedupe-lib")
        shutil.copytree(self.lib, lib)
        a = os.path.join(lib, "2020/07/2020-07-04_12-00-00.jpg")
        shutil.copy2(a, os.path.join(lib, "2020/07/2020-07-04_12-00-00_7.jpg"))
        shutil.copy2(a, os.path.join(lib, "2019/01/a_much_longer_name_for_a_copy.jpg"))
        self.assertIn("2 redundant", run("dedupe", "--library", lib))
        self.assertEqual(len(files(lib)), len(files(self.lib)) + 2)       # dry run
        run("dedupe", "--library", lib, "--apply")
        self.assertEqual(files(lib), files(self.lib))                     # clean name kept
        q = os.path.join(lib + ".doggybag", "quarantine")
        self.assertEqual(sum(len(f) for _c, _d, f in os.walk(q)), 2)

    def test_detrash(self):
        lib = self.p("detrash-lib")
        shutil.copytree(self.lib, lib)
        with open(os.path.join(lib, "2020", "oops.jpg"), "wb") as fh:
            fh.write(jpeg("trashed"))
        out = run("detrash", "--takeout", self.p("zips-a"), "--library", lib, "--apply")
        self.assertIn("moved 1 library file", out)
        self.assertEqual(files(lib), files(self.lib))

    def test_adopt_uses_filename_date(self):
        src = self.p("loose")
        os.makedirs(src)
        with open(os.path.join(src, "IMG_20180505_101010.jpg"), "wb") as fh:
            fh.write(jpeg("loose"))
        with open(os.path.join(src, "nodate.jpg"), "wb") as fh:
            fh.write(jpeg("nodate"))
        lib = self.p("adopt-lib")
        run("adopt", "--src", src, "--library", lib)
        self.assertEqual(files(lib), ["2018/05/2018-05-05_10-10-10.jpg", "unknown/nodate.jpg"])
        self.assertEqual(len(os.listdir(src)), 2)                          # copied, not moved

    def test_merge(self):
        lib2 = self.p("lib-b-only")
        run("sort", "--stage", self.stage_b, "--library", lib2, "--tz", TZ)
        out = self.p("merged")
        log = run("merge", "--sources", self.lib, lib2, "--out", out, "--progress-every", "0")
        self.assertIn("duplicates    2", log)
        self.assertEqual(files(out), files(self.lib))
        with self.assertRaises(SystemExit):
            run("merge", "--sources", self.lib, lib2, "--out", out)          # never overwrites

    def test_tgz_and_truncated_name_without_title(self):
        import tarfile
        long_name = "Another_really_long_file_name_cut_off_by_google.jpg"
        sc = json.dumps({"photoTakenTime": {"timestamp": "1262347200"}}).encode()  # 2010-01-01 12:00Z
        tgz = self.p("t.tgz")
        with tarfile.open(tgz, "w:gz") as tf:
            for name, data in ((f"{ROOT}/Album/{long_name}", jpeg("tgz")),
                               (f"{ROOT}/Album/Another_really_long_file_name_cut_.json", sc),
                               ("../escape.jpg", jpeg("evil"))):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        stage, lib = self.p("stage-tgz"), self.p("lib-tgz")
        run("extract", "--zips", tgz, "--stage", stage)
        self.assertFalse(os.path.exists(self.p("escape.jpg")))             # zip-slip blocked
        out = run("exif", "--stage", stage, "--tz", TZ)
        self.assertIn("prefix 1", out)
        run("sort", "--stage", stage, "--library", lib, "--tz", TZ)
        self.assertEqual(files(lib), ["2010/01/2010-01-01_13-00-00.jpg"])

    def test_keep_original_names(self):
        lib = self.p("orig-names")
        run("sort", "--stage", self.stage_b, "--library", lib, "--tz", TZ,
            "--layout", "{Y}", "--name", "{orig}")
        self.assertEqual(files(lib), ["2017/IMG_B1.jpg", "2020/IMG_0001.jpg"])

    def test_reports(self):
        self.assertIn("unmatched sidecars   0", run("report", "--stage", self.stage_a))
        self.assertIn("files      11", run("report", "--library", self.lib))


if __name__ == "__main__":
    unittest.main()
