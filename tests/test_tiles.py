import gzip
import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import tiles  # noqa: E402


def uvarint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


class PmtilesTest(unittest.TestCase):
    def test_tile_id_follows_spec(self):
        # PMTiles v3 명세의 예: 확대 1은 (0,0)=1, (0,1)=2, (1,1)=3, (1,0)=4
        self.assertEqual([0, 1, 2, 3, 4], [tiles.tile_id(0, 0, 0), tiles.tile_id(1, 0, 0), tiles.tile_id(1, 0, 1),
                                           tiles.tile_id(1, 1, 1), tiles.tile_id(1, 1, 0)])
        self.assertEqual(5, tiles.tile_id(2, 0, 0))
        self.assertEqual(366503875925, tiles.tile_id(20, 0, 0))
        ids = {tiles.tile_id(3, x, y) for x in range(8) for y in range(8)}
        self.assertEqual(set(range(21, 85)), ids)

    def test_directory_decoding(self):
        # 항목 3개: 번호 0·1·5, 반복 1·1·0(잎 목차), 길이 10·20·30, 위치 0(=처음 0), 0(=앞 항목 바로 뒤), 101(=100)
        raw = b"".join(map(uvarint, [3, 0, 1, 4, 1, 1, 0, 10, 20, 30, 1, 0, 101]))
        ids, runs, offs, lens = tiles.decode_directory(raw)
        self.assertEqual([0, 1, 5], ids)
        self.assertEqual([1, 1, 0], runs)
        self.assertEqual([0, 10, 100], offs)
        self.assertEqual([10, 20, 30], lens)


SQUARE = {"type": "MultiPolygon", "coordinates": [[[[127.0, 36.5], [127.1, 36.5], [127.1, 36.6], [127.0, 36.6], [127.0, 36.5]]]]}


class CoverTest(unittest.TestCase):
    def test_cover_contains_every_tile_touching_polygon_and_parents(self):
        got = tiles.cover(SQUARE)
        z = 14
        x0, x1 = int(tiles.tx(127.0, z)), int(tiles.tx(127.1, z))
        y0, y1 = int(tiles.ty(36.6, z)), int(tiles.ty(36.5, z))
        need = {(z, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)}
        self.assertTrue(need <= got)
        # 경계 둘레 한 칸까지만 더 들어간다.
        z14 = {(x, y) for zz, x, y in got if zz == z}
        self.assertEqual((x0 - 1, x1 + 1, y0 - 1, y1 + 1), (min(x for x, _ in z14), max(x for x, _ in z14), min(y for _, y in z14), max(y for _, y in z14)))
        for zz in range(z):
            self.assertTrue({(zz, x >> (z - zz), y >> (z - zz)) for x, y in z14} <= got)
        self.assertIn((0, 0, 0), got)

    def test_hole_is_left_out(self):
        outer = [[126.0, 36.0], [128.0, 36.0], [128.0, 37.0], [126.0, 37.0], [126.0, 36.0]]
        hole = [[126.8, 36.3], [126.8, 36.7], [127.2, 36.7], [127.2, 36.3], [126.8, 36.3]]
        got = tiles.cover({"type": "MultiPolygon", "coordinates": [[outer, hole]]}, z=12)
        self.assertNotIn((12, int(tiles.tx(127.0, 12)), int(tiles.ty(36.5, 12))), got)
        self.assertIn((12, int(tiles.tx(126.5, 12)), int(tiles.ty(36.5, 12))), got)


class DatabaseTest(unittest.TestCase):
    def test_writes_maplibre_offline_database(self):
        cover = {(0, 0, 0), (1, 1, 0)}
        mvt = gzip.compress(b"\x1a\x00")
        found = {(0, 0, 0): (100, len(mvt)), (1, 1, 0): None}
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "KR-50.map.db")
            self.assertEqual(2, tiles.write_db(path, "KR-50", SQUARE, cover, found, {100: mvt}, 1763815496))
            con = sqlite3.connect(path)
            self.assertEqual(6, con.execute("PRAGMA user_version").fetchone()[0])
            rows = con.execute("SELECT url_template, pixel_ratio, z, x, y, expires, modified, data, compressed FROM tiles ORDER BY z").fetchall()
            self.assertEqual((tiles.TILE_URL, 1, 0, 0, 0, None, 1763815496, mvt, 1), rows[0])
            self.assertEqual((None, 0), (rows[1][7], rows[1][8]))  # 원본에 없는 타일은 내용 없음
            definition, description = con.execute("SELECT definition, description FROM regions").fetchone()
            self.assertEqual(b"area:KR-50", description)
            parsed = json.loads(definition)
            self.assertEqual(tiles.STYLE_URL, parsed["style_url"])
            self.assertEqual(SQUARE, parsed["geometry"])
            # MapLibre는 확대·배율이 실수가 아니면 영역을 읽지 못한다.
            self.assertIn('"min_zoom":0.0', definition)
            self.assertIn('"max_zoom":14.0', definition)
            self.assertIn('"pixel_ratio":2.0', definition)
            self.assertEqual(2, con.execute("SELECT count(*) FROM region_tiles WHERE region_id = 1").fetchone()[0])
            con.close()


if __name__ == "__main__":
    unittest.main()
