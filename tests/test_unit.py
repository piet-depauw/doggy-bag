import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from doggy_bag.common import (  # noqa: E402
    NamePlanner, already_fits, date_from_name, get_tz, in_trash, parse_exif_dt,
    render, target_for, to_local, trash_names, valid_date_str,
)
from doggy_bag.takeout import _safe_name, parse_sidecar, sidecar_candidates  # noqa: E402


class SidecarNames(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(sidecar_candidates("IMG_1.jpg.json"), (["IMG_1.jpg"], None))

    def test_supplemental(self):
        self.assertEqual(sidecar_candidates("IMG_1.jpg.supplemental-metadata.json")[0], ["IMG_1.jpg"])

    def test_truncated_supplemental(self):
        for n in ("IMG_1.jpg.supplemental-me.json", "IMG_1.jpg.suppl.json", "IMG_1.jpg.su.json"):
            self.assertEqual(sidecar_candidates(n)[0], ["IMG_1.jpg"], n)

    def test_counter(self):
        c, n = sidecar_candidates("IMG_1.jpg(1).json")
        self.assertEqual(n, "1")
        self.assertEqual(c[0], "IMG_1(1).jpg")
        c, _ = sidecar_candidates("IMG_1.jpg.supplemental-metadata(2).json")
        self.assertEqual(c[0], "IMG_1(2).jpg")

    def test_extension_not_mistaken_for_suffix(self):
        self.assertEqual(sidecar_candidates("clip.mp4.json")[0], ["clip.mp4"])


class Sidecar(unittest.TestCase):
    def test_parse(self):
        m = parse_sidecar({"title": "a.jpg", "photoTakenTime": {"timestamp": "1593856800"},
                           "geoData": {"latitude": 0.0, "longitude": 0.0},
                           "geoDataExif": {"latitude": 50.85, "longitude": 4.35},
                           "description": "  hi  ", "trashed": True})
        self.assertEqual(m["date"], "2020-07-04T10:00:00+00:00")
        self.assertEqual(m["gps"], [50.85, 4.35])     # falls back to geoDataExif
        self.assertEqual(m["desc"], "hi")
        self.assertTrue(m["trashed"])

    def test_zero_gps_is_no_gps(self):
        self.assertIsNone(parse_sidecar({"photoTakenTime": {"timestamp": "1"},
                                         "geoData": {"latitude": 0, "longitude": 0}})["gps"])


class Dates(unittest.TestCase):
    def test_valid(self):
        self.assertFalse(valid_date_str("0000:00:00 00:00:00"))
        self.assertFalse(valid_date_str("1904:01:01 00:00:00"))
        self.assertTrue(valid_date_str("2020:07:04 12:00:00"))

    def test_parse_exif(self):
        self.assertEqual(parse_exif_dt("2020:07:04 12:00:00+02:00"), datetime(2020, 7, 4, 12))
        self.assertEqual(parse_exif_dt("2020:07:04 12:00:00.123"), datetime(2020, 7, 4, 12))

    def test_name(self):
        cases = {
            "IMG_20200704_123456.jpg": datetime(2020, 7, 4, 12, 34, 56),
            "PXL_20200704_123456789.jpg": datetime(2020, 7, 4, 12, 34, 56),
            "Screenshot_2020-07-04-12-34-56.png": datetime(2020, 7, 4, 12, 34, 56),
            "2020-07-04 12.34.56.jpg": datetime(2020, 7, 4, 12, 34, 56),
            "VID-20200704-WA0001.mp4": datetime(2020, 7, 4),
            "holiday.jpg": None,
            "IMG_1234.jpg": None,
            "20201399.jpg": None,
        }
        for name, want in cases.items():
            self.assertEqual(date_from_name(name), want, name)

    def test_dst(self):
        tz = get_tz("Europe/Brussels")
        summer = to_local(datetime(2020, 6, 30, 22, 30, tzinfo=timezone.utc), tz)
        winter = to_local(datetime(2021, 1, 1, 23, 30, tzinfo=timezone.utc), tz)
        self.assertEqual(summer.replace(tzinfo=None), datetime(2020, 7, 1, 0, 30))
        self.assertEqual(winter.replace(tzinfo=None), datetime(2021, 1, 2, 0, 30))


class Naming(unittest.TestCase):
    def test_render(self):
        dt = datetime(2020, 7, 4, 1, 2, 3)
        self.assertEqual(render("{Y}/{Y}-{m}", dt, "x"), "2020/2020-07")
        self.assertEqual(render("{Y}-{m}-{d}_{H}-{M}-{S}", dt, "x"), "2020-07-04_01-02-03")
        self.assertEqual(target_for(None, "a.JPG", "{Y}", "{Y}"), ("unknown", "a", ".JPG"))

    def test_planner_is_memory_based_and_case_insensitive(self):
        p = NamePlanner()
        p.occupy(os.path.join("2020", "07", "A.jpg"))
        self.assertEqual(p.reserve(os.path.join("2020", "07"), "a", ".JPG"),
                         os.path.join("2020", "07", "a_1.JPG"))
        self.assertEqual(p.reserve(os.path.join("2020", "07"), "a", ".JPG"),
                         os.path.join("2020", "07", "a_2.JPG"))

    def test_already_fits(self):
        d = os.path.join("2020", "07")
        self.assertTrue(already_fits(os.path.join(d, "s.jpg"), d, "s", ".jpg"))
        self.assertTrue(already_fits(os.path.join(d, "s_3.jpg"), d, "s", ".jpg"))
        self.assertFalse(already_fits(os.path.join(d, "s_x.jpg"), d, "s", ".jpg"))
        self.assertFalse(already_fits(os.path.join("2020", "08", "s.jpg"), d, "s", ".jpg"))


class Safety(unittest.TestCase):
    def test_zip_slip(self):
        self.assertIsNone(_safe_name("../evil.jpg"))
        self.assertIsNone(_safe_name("a/../../evil.jpg"))
        self.assertIsNone(_safe_name("C:/evil.jpg"))
        self.assertEqual(_safe_name("/Takeout/x.jpg"), "Takeout/x.jpg")

    def test_trash_detection(self):
        t = trash_names(["Mülleimer"])
        self.assertTrue(in_trash("Takeout/Google Foto_s/Prullenbak/a.jpg", t))
        self.assertTrue(in_trash("Takeout/Google Fotos/mülleimer/a.jpg", t))
        self.assertFalse(in_trash("Takeout/Google Photos/Trash.jpg", t))  # file, not folder


if __name__ == "__main__":
    unittest.main()
