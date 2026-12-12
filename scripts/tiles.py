"""시·도별 오프라인 지도 DB를 만든다.

OpenFreeMap이 매주 올리는 전 세계 PMTiles(약 90GB)에서 시·도 경계 다각형이 덮는 확대 0~14 타일만 범위 요청으로 받아,
MapLibre Native 오프라인 DB(스키마 버전 6) 형식으로 시·도마다 파일 하나에 담는다. 워치는 이 파일을
OfflineManager.mergeOfflineRegions로 합친다. 타일 주소는 RouteOn 워치가 쓰는 고정 주소(TILE_URL)에 맞춘다.

사용: python3 scripts/tiles.py --regions regions.geojson --out out [--planet URL] [--only KR-50,KR-11]
"""
import argparse
import concurrent.futures
import datetime
import gzip
import hashlib
import json
import math
import os
import re
import sqlite3
import struct
import sys
import time
import urllib.request
from bisect import bisect_right

FILES = "https://btrfs.openfreemap.com/files.txt"
PLANET_BASE = "https://btrfs.openfreemap.com/"
# RouteOn 워치 지도 스타일과 그 스타일이 가리키는 타일 주소(워치의 MapTiles.STYLE, MapTiles.STABLE과 같아야 한다).
STYLE_URL = "https://tiles.openfreemap.org/styles/dark?routeon=1"
TILE_URL = "https://tiles.openfreemap.org/planet/routeon/{z}/{x}/{y}.pbf"
MAX_ZOOM = 14
USER_AGENT = "pmtiles-extract/1.0"
PARALLEL = 4
GAP = 64 * 1024  # 이보다 가까운 타일끼리는 한 번의 범위 요청으로 받는다.
MAX_RANGE = 16 * 1024 * 1024

# MapLibre Native platform/default/include/mbgl/storage/offline_schema.sql(android-v11.13.5)과 같다.
SCHEMA = """
CREATE TABLE resources (
  id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
  url TEXT NOT NULL,
  kind INTEGER NOT NULL,
  expires INTEGER,
  modified INTEGER,
  etag TEXT,
  data BLOB,
  compressed INTEGER NOT NULL DEFAULT 0,
  accessed INTEGER NOT NULL,
  must_revalidate INTEGER NOT NULL DEFAULT 0,
  UNIQUE (url)
);
CREATE TABLE tiles (
  id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
  url_template TEXT NOT NULL,
  pixel_ratio INTEGER NOT NULL,
  z INTEGER NOT NULL,
  x INTEGER NOT NULL,
  y INTEGER NOT NULL,
  expires INTEGER,
  modified INTEGER,
  etag TEXT,
  data BLOB,
  compressed INTEGER NOT NULL DEFAULT 0,
  accessed INTEGER NOT NULL,
  must_revalidate INTEGER NOT NULL DEFAULT 0,
  UNIQUE (url_template, pixel_ratio, z, x, y)
);
CREATE TABLE regions (
  id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
  definition TEXT NOT NULL,
  description BLOB
);
CREATE TABLE region_resources (
  region_id INTEGER NOT NULL REFERENCES regions(id) ON DELETE CASCADE,
  resource_id INTEGER NOT NULL REFERENCES resources(id),
  UNIQUE (region_id, resource_id)
);
CREATE TABLE region_tiles (
  region_id INTEGER NOT NULL REFERENCES regions(id) ON DELETE CASCADE,
  tile_id INTEGER NOT NULL REFERENCES tiles(id),
  UNIQUE (region_id, tile_id)
);
CREATE INDEX resources_accessed ON resources (accessed);
CREATE INDEX tiles_accessed ON tiles (accessed);
CREATE INDEX region_resources_resource_id ON region_resources (resource_id);
CREATE INDEX region_tiles_tile_id ON region_tiles (tile_id);
PRAGMA user_version = 6;
"""


def log(*args):
    print(*args, file=sys.stderr, flush=True)


def http_get(url, start=None, length=None, tries=5):
    headers = {"User-Agent": USER_AGENT}
    if start is not None:
        headers["Range"] = f"bytes={start}-{start + length - 1}"
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120) as r:
                if start is not None and r.status != 206:
                    raise IOError(f"범위 요청이 안 됨: HTTP {r.status}")
                data = r.read()
            if length is not None and len(data) != length:
                raise IOError(f"받은 길이 {len(data)} != {length}")
            return data
        except Exception as e:  # 네트워크 오류는 잠시 쉬었다 다시 받는다.
            if attempt == tries - 1:
                raise
            log(f"  다시 받기({attempt + 1}): {e}")
            time.sleep(5 * (attempt + 1))


def latest_planet():
    """files.txt에서 가장 최근 전 세계 PMTiles(…/planet/<버전>/tiles.pmtiles)."""
    names = re.findall(r"^areas/planet/([0-9]{8}_[0-9]{6}_pt)/tiles\.pmtiles$", http_get(FILES).decode(), re.M)
    if not names:
        raise SystemExit("files.txt에 전 세계 PMTiles가 없어요")
    version = sorted(names)[-1]
    return f"{PLANET_BASE}areas/planet/{version}/tiles.pmtiles", version


# --- PMTiles v3 (https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md) ---

def varint(b, pos):
    shift = res = 0
    while True:
        c = b[pos]
        pos += 1
        res |= (c & 0x7F) << shift
        if c < 0x80:
            return res, pos
        shift += 7


def decode_directory(b):
    n, pos = varint(b, 0)
    ids, runs, lens, offs = [], [], [], []
    last = 0
    for _ in range(n):
        v, pos = varint(b, pos)
        last += v
        ids.append(last)
    for _ in range(n):
        v, pos = varint(b, pos)
        runs.append(v)
    for _ in range(n):
        v, pos = varint(b, pos)
        lens.append(v)
    for i in range(n):
        v, pos = varint(b, pos)
        offs.append(offs[i - 1] + lens[i - 1] if v == 0 and i > 0 else v - 1)
    return ids, runs, offs, lens


def tile_id(z, x, y):
    """확대 z의 (x, y) 타일 번호(힐베르트 곡선 순서)."""
    acc = ((1 << (2 * z)) - 1) // 3
    n = 1 << z
    d = 0
    s = n >> 1
    while s > 0:
        rx = 1 if x & s else 0
        ry = 1 if y & s else 0
        d += s * s * ((3 * rx) ^ ry)
        if ry == 0:
            if rx == 1:
                x, y = n - 1 - x, n - 1 - y
            x, y = y, x
        s >>= 1
    return acc + d


class Archive:
    def __init__(self, url):
        self.url = url
        head = http_get(url, 0, 16384)
        if head[:7] != b"PMTiles" or head[7] != 3:
            raise SystemExit("PMTiles v3 파일이 아니에요")
        (root_off, root_len, _, _, self.leaf_off, _, self.data_off, _, self.count, _, _) = struct.unpack_from("<11Q", head, 8)
        _, self.dir_comp, self.tile_comp, self.tile_type, self.min_zoom, self.max_zoom = struct.unpack_from("<6B", head, 96)
        if self.tile_type != 1 or self.tile_comp != 2 or self.dir_comp != 2:
            raise SystemExit(f"벡터 타일(gzip)이 아니에요: type={self.tile_type} tile={self.tile_comp} dir={self.dir_comp}")
        self.root = decode_directory(gzip.decompress(head[root_off:root_off + root_len]))
        self.leaves = {}

    def find(self, tid):
        """타일 번호 → (파일 안 위치, 길이). 없으면 None."""
        ids, runs, offs, lens = self.root
        for _ in range(4):
            i = bisect_right(ids, tid) - 1
            if i < 0:
                return None
            if runs[i] == 0:
                key = offs[i]
                if key not in self.leaves:
                    raw = http_get(self.url, self.leaf_off + offs[i], lens[i])
                    self.leaves[key] = decode_directory(gzip.decompress(raw))
                ids, runs, offs, lens = self.leaves[key]
                continue
            return (self.data_off + offs[i], lens[i]) if tid < ids[i] + runs[i] else None
        return None


# --- 타일 범위 ---

def tx(lon, z):
    return (lon + 180) / 360 * (1 << z)


def ty(lat, z):
    r = math.radians(lat)
    return (1 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2 * (1 << z)


def lon_of(x, z):
    return x / (1 << z) * 360 - 180


def lat_of(y, z):
    return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / (1 << z)))))


def inside(rings, lng, lat):
    c = False
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
            if (y1 > lat) != (y2 > lat) and lng < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
                c = not c
    return c


def cover(geometry, z=MAX_ZOOM):
    """다각형에 닿는 확대 0~z 타일. 경계가 지나는 타일 둘레로 한 칸씩 더 넣어, MapLibre가 같은 다각형으로 셈하는
    타일(util::TileCover)이 모두 들어가게 한다. 더 낮은 확대는 확대 z 타일의 부모다."""
    rings = [ring for polygon in geometry["coordinates"] for ring in polygon]
    edge = set()
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
            ax, ay, bx, by = tx(x1, z), ty(y1, z), tx(x2, z), ty(y2, z)
            steps = max(1, int(max(abs(bx - ax), abs(by - ay)) * 8))
            for k in range(steps + 1):
                f = k / steps
                edge.add((int(ax + (bx - ax) * f), int(ay + (by - ay) * f)))
    n = 1 << z
    tiles = {(x + dx, y + dy) for x, y in edge for dx in (-1, 0, 1) for dy in (-1, 0, 1) if 0 <= x + dx < n and 0 <= y + dy < n}
    lngs = [p[0] for r in rings for p in r]
    lats = [p[1] for r in rings for p in r]
    for x in range(int(tx(min(lngs), z)), int(tx(max(lngs), z)) + 1):
        for y in range(int(ty(max(lats), z)), int(ty(min(lats), z)) + 1):
            if (x, y) not in tiles and inside(rings, lon_of(x + 0.5, z), lat_of(y + 0.5, z)):
                tiles.add((x, y))
    out = {(z, x, y) for x, y in tiles}
    level = tiles
    for zz in range(z - 1, -1, -1):
        level = {(x >> 1, y >> 1) for x, y in level}
        out |= {(zz, x, y) for x, y in level}
    return out


def fetch_all(archive, spans):
    """(위치, 길이) 목록을 가까운 것끼리 묶어 범위 요청으로 받는다. 반환: 위치 → 바이트."""
    spans = sorted(set(spans))
    groups, cur = [], []
    for off, length in spans:
        if cur and (off - (cur[-1][0] + cur[-1][1]) > GAP or off + length - cur[0][0] > MAX_RANGE):
            groups.append(cur)
            cur = []
        cur.append((off, length))
    if cur:
        groups.append(cur)
    total = sum(g[-1][0] + g[-1][1] - g[0][0] for g in groups)
    log(f"타일 {len(spans):,}개를 범위 요청 {len(groups):,}번으로 받아요({total / 1e6:.1f}MB)")

    def one(group):
        start = group[0][0]
        blob = http_get(archive.url, start, group[-1][0] + group[-1][1] - start)
        return {off: blob[off - start:off - start + length] for off, length in group}

    data = {}
    with concurrent.futures.ThreadPoolExecutor(PARALLEL) as pool:
        for i, part in enumerate(pool.map(one, groups)):
            data.update(part)
            if (i + 1) % 200 == 0:
                log(f"  {i + 1:,}/{len(groups):,}")
    return data


def definition(geometry):
    """MapLibre OfflineGeometryRegionDefinition과 같은 꼴. 확대·화면 배율은 실수로 써야 MapLibre가 읽는다."""
    return json.dumps({
        "style_url": STYLE_URL,
        "geometry": geometry,
        "min_zoom": 0.0,
        "max_zoom": float(MAX_ZOOM),
        "pixel_ratio": 2.0,
        "include_ideographs": False,
    }, separators=(",", ":"))


def write_db(path, region_id, geometry, tiles, found, data, stamp):
    tmp = path + ".part"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    con.execute("PRAGMA journal_mode=OFF")
    con.execute("PRAGMA synchronous=OFF")
    con.executescript(SCHEMA)
    rows = []
    for z, x, y in sorted(tiles):
        hit = found[(z, x, y)]
        # PMTiles의 gzip 타일을 그대로 넣고 compressed=1로 둔다. MapLibre는 gzip·zlib을 알아서 푼다(CompressionFormat::DETECT).
        # 원본에 없는 타일은 data를 비워(NULL) 내용 없음으로 둔다. 그래야 워치가 그 타일을 서버에서 받으려 하지 않는다.
        blob = data[hit[0]] if hit else None
        rows.append((TILE_URL, z, x, y, stamp, blob, 1 if blob else 0, stamp))
    con.executemany(
        "INSERT INTO tiles (url_template, pixel_ratio, z, x, y, expires, modified, etag, data, compressed, accessed, must_revalidate) "
        "VALUES (?, 1, ?, ?, ?, NULL, ?, NULL, ?, ?, ?, 0)", rows)
    con.execute("INSERT INTO regions (id, definition, description) VALUES (1, ?, ?)",
                (definition(geometry), f"area:{region_id}".encode()))
    con.execute("INSERT INTO region_tiles (region_id, tile_id) SELECT 1, id FROM tiles")
    con.commit()
    con.close()
    os.replace(tmp, path)
    return len(rows)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--regions", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--planet", help="PMTiles 주소. 없으면 files.txt에서 가장 최근 것")
    ap.add_argument("--only", help="쉼표로 나눈 지역 id(시험용)")
    args = ap.parse_args()

    features = json.load(open(args.regions, encoding="utf-8"))["features"]
    if args.only:
        wanted = set(args.only.split(","))
        features = [f for f in features if f["properties"]["id"] in wanted]
    if args.planet:
        url = args.planet
        m = re.search(r"([0-9]{8}_[0-9]{6})_pt", url)
        version = m.group(0) if m else "unknown"
    else:
        url, version = latest_planet()
    m = re.match(r"([0-9]{8})_([0-9]{6})", version)
    stamp = int(datetime.datetime.strptime(m.group(0), "%Y%m%d_%H%M%S").replace(tzinfo=datetime.timezone.utc).timestamp()) if m else int(time.time())
    log(f"원본: {url}")

    archive = Archive(url)
    covers = {f["properties"]["id"]: cover(f["geometry"]) for f in features}
    everything = sorted(set().union(*covers.values()), key=lambda t: tile_id(*t))
    found = {t: archive.find(tile_id(*t)) for t in everything}
    log(f"목차 {len(archive.leaves)}개를 읽었어요. 타일 {len(everything):,}개 중 원본에 없는 것 {sum(1 for v in found.values() if v is None)}개")
    data = fetch_all(archive, [v for v in found.values() if v])

    os.makedirs(args.out, exist_ok=True)
    result = {"source": url, "version": version, "regions": {}}
    for f in features:
        rid = f["properties"]["id"]
        path = os.path.join(args.out, f"{rid}.map.db")
        n = write_db(path, rid, f["geometry"], covers[rid], found, data, stamp)
        size = os.path.getsize(path)
        result["regions"][rid] = {"file": os.path.basename(path), "bytes": size, "sha256": sha256(path), "tiles": n}
        log(f"{rid} {f['properties']['name']}: 타일 {n:,}개, {size / 1e6:.1f}MB")
    with open(os.path.join(args.out, "tiles.json"), "w", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
