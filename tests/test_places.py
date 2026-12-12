import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import places  # noqa: E402


def row(**tags):
    return places.to_row({k.replace("__", ":"): v for k, v in tags.items()}, 37.5665, 126.978)


class RowTest(unittest.TestCase):
    """RouteOn core OfflineDataTest의 장소 시험을 옮겼다(예전 Overpass CSV 한 줄 → 지금은 태그)."""

    def test_korean_name_kind_and_address(self):
        r = row(name="온누리약국", name__en="Onnuri Pharmacy", amenity="pharmacy", addr__street="세종대로", addr__housenumber="110")
        name, kind, addr, _, _, key, name_key = r
        self.assertEqual(("온누리약국", "약국", "세종대로 110", "온누리약국"), (name, kind, addr, name_key))
        self.assertIn("onnuripharmacy", key)
        self.assertIn("세종대로110", key)

    def test_prefers_korean_name_when_name_is_english_only(self):
        r = row(name="COEX", name__ko="코엑스", building="commercial")
        self.assertEqual("코엑스", r[0])
        self.assertIn("coex", r[5].split("|"))

    def test_station_name_gets_station_suffix(self):
        r = row(name="잠실", name__en="Jamsil", railway="station")
        self.assertEqual("잠실역", r[0])
        self.assertEqual("잠실역", r[6])
        self.assertTrue({"잠실역", "잠실", "jamsil"} <= set(r[5].split("|")))
        self.assertEqual("서울역", row(name="서울역", railway="station")[0])

    def test_station_suffix_only_for_named_rail_stations(self):
        self.assertEqual("한강대로 405", row(building="train_station", addr__street="한강대로", addr__housenumber="405")[0])
        pier = row(name="여의도선착장", public_transport="station")
        self.assertEqual(("여의도선착장", "터미널"), (pier[0], pier[1]))

    def test_airport_and_beach_kinds(self):
        self.assertEqual("공항", row(name="제주국제공항", aeroway="aerodrome")[1])
        beach = row(name="해운대 해수욕장", natural="beach")
        self.assertEqual(("해변", "해운대해수욕장"), (beach[1], beach[6]))

    def test_unnamed_building_with_address_is_named_by_address(self):
        r = row(building="yes", addr__street="테헤란로", addr__housenumber="152")
        self.assertEqual(("테헤란로 152", "테헤란로152"), (r[0], r[6]))

    def test_row_without_name_or_address_is_skipped(self):
        self.assertIsNone(row(building="yes"))

    def test_normalize_ignores_spaces_case_and_punctuation(self):
        self.assertEqual("서울역", places.normalize("서울 역"))
        self.assertEqual("coex", places.normalize("C.O.E.X"))
        self.assertEqual("주신세계마트", places.normalize("(주)신세계마트"))
        self.assertEqual("i", places.normalize("İ"))
        self.assertEqual("카페", places.normalize("카페☕"))


class FilterTest(unittest.TestCase):
    def test_same_conditions_as_overpass_query(self):
        self.assertTrue(places.wanted({"name": "약국", "healthcare": "pharmacy"}))
        self.assertTrue(places.wanted({"addr:street": "테헤란로", "addr:housenumber": "152"}))
        self.assertTrue(places.wanted({"name": "강남", "railway": "subway_entrance"}))
        self.assertFalse(places.wanted({"amenity": "cafe"}))
        self.assertFalse(places.wanted({"name": "1번 승강장", "railway": "platform"}))
        self.assertFalse(places.wanted({"name": "한강", "natural": "water"}))
        self.assertFalse(places.wanted({"addr:street": "테헤란로"}))


class ExportTest(unittest.TestCase):
    def test_center_is_middle_of_bounding_box(self):
        self.assertEqual((37.5, 127.0), places.center({"type": "Point", "coordinates": [127.0, 37.5]}))
        poly = {"type": "Polygon", "coordinates": [[[127.0, 37.0], [127.2, 37.0], [127.2, 37.4], [127.0, 37.0]]]}
        self.assertEqual((37.2, 127.1), places.center(poly))

    def test_reads_osmium_geojsonseq_and_writes_db(self):
        lines = [
            "\x1e" + json.dumps({"type": "Feature", "geometry": {"type": "Point", "coordinates": [127.1, 37.5]},
                                 "properties": {"@type": "node", "@id": 1, "name": "잠실", "railway": "station"}}),
            json.dumps({"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[127.0, 37.0], [127.2, 37.2]]},
                        "properties": {"@type": "way", "@id": 2, "highway": "residential", "name": "길"}}),
            "",
        ]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x.places.db")
            self.assertEqual(1, places.write(path, lines))
            con = sqlite3.connect(path)
            self.assertEqual(places.SCHEMA_VERSION, con.execute("PRAGMA user_version").fetchone()[0])
            self.assertEqual(("잠실역", "역", "", 37.5, 127.1, "잠실역|잠실|역", "잠실역"), con.execute("SELECT * FROM place").fetchone())
            con.close()


if __name__ == "__main__":
    unittest.main()
