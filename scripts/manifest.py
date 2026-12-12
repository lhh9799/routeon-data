"""out/의 시·도 파일로 manifest.json(워치가 처음 받는 목록)을 만든다.

사용: python3 scripts/manifest.py --out out --tag 2026-12-12 --osm 2026-12-11T20:21:02Z --osm-source Geofabrik
Release 설명(notes.md)도 함께 만든다.
"""
import argparse
import hashlib
import json
import os

# 워치 앱(RegionPackages.FORMAT)이 읽을 수 있는 형식. 파일 모양(장소 표, 지도 타일 목록·팩, 타일 주소)을 바꾸면 올린다.
# 2: 지도를 MapLibre DB(KR-xx.map.db) 대신 타일 목록(KR-xx.map.idx)과 팩(KR-xx.map.pack)으로 준다.
FORMAT = 2


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def entry(out, name, count):
    path = os.path.join(out, name)
    return {"file": name, "bytes": os.path.getsize(path), "sha256": sha256(path), "count": count}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--osm", required=True, help="OSM 추출본 기준 시각")
    ap.add_argument("--osm-source", default="Geofabrik", help="OSM 추출본을 받은 곳")
    ap.add_argument("--regions", default="regions.geojson")
    args = ap.parse_args()
    tiles = json.load(open(os.path.join(args.out, "tiles.json"), encoding="utf-8"))
    places = json.load(open(os.path.join(args.out, "places.json"), encoding="utf-8"))
    regions = {}
    for rid in sorted(tiles["regions"]):
        regions[rid] = {
            "places": entry(args.out, f"{rid}.places.db", places[rid]),
            "map": entry(args.out, f"{rid}.map.idx", tiles["regions"][rid]["tiles"]),
            "pack": entry(args.out, f"{rid}.map.pack", tiles["regions"][rid]["blobs"]),
        }
    manifest = {"format": FORMAT, "tag": args.tag, "osm": args.osm.strip(), "tiles": tiles["version"], "regions": regions}
    with open(os.path.join(args.out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    names = {f["properties"]["id"]: f["properties"]["name"] for f in json.load(open(args.regions, encoding="utf-8"))["features"]}
    lines = [
        f"- 장소: OpenStreetMap 한국 추출본({args.osm_source.strip()}), {manifest['osm']} 기준",
        f"- 지도: OpenFreeMap 전 세계 벡터 타일 {manifest['tiles']}에서 시·도 경계에 드는 확대 0~14 타일",
        "- © OpenStreetMap 기여자, [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) · 지도 타일 © OpenMapTiles, OpenFreeMap",
        "",
        "| 지역 | 장소 | 장소 DB | 지도 타일 | 지도 팩 |",
        "|---|---:|---:|---:|---:|",
    ]
    for rid, r in regions.items():
        lines.append(f"| {rid} {names.get(rid, '')} | {r['places']['count']:,} | {r['places']['bytes'] / 1e6:.1f}MB "
                     f"| {r['map']['count']:,} | {r['pack']['bytes'] / 1e6:.1f}MB |")
    with open(os.path.join(args.out, "notes.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
