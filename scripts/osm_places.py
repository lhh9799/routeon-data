"""한국 OSM 추출본(Geofabrik)을 시·도 경계로 나눠 시·도별 장소 DB를 만든다. osmium-tool이 있어야 한다.

1) 시·도 경계 relation 17개를 뽑아(osmium getid) 다각형으로 내보내고(osmium export), 시·도마다 그 relation의 다각형만
   GeoJSON 파일 하나로 둔다. 경계 파일에 하위 행정구역 relation이 섞이면 osmium extract가 고리를 모두 합쳐 잘못 자르기 때문이다.
2) 한 번에 시·도 17곳으로 자른다(osmium extract, smart: 경계에 걸친 길·다각형도 통째로 넣는다). Overpass의 area 질의처럼
   경계에 걸친 객체는 양쪽 시·도에 모두 든다.
3) 이름이나 번지가 있는 객체만 남겨(osmium tags-filter) GeoJSONSeq로 뽑고(osmium export) places.py로 DB를 만든다.

사용: python3 scripts/osm_places.py --regions regions.geojson --pbf work/south-korea.osm.pbf --work work --out out
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))
import places  # noqa: E402

EXPORT = ["osmium", "export", "--overwrite", "-f", "geojsonseq", "-x", "print_record_separator=false", "--attributes", "type,id"]


def run(*cmd):
    print("+", " ".join(cmd), file=sys.stderr, flush=True)
    subprocess.run(cmd, check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--regions", required=True)
    ap.add_argument("--pbf", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    work = os.path.abspath(args.work)
    os.makedirs(work, exist_ok=True)
    os.makedirs(args.out, exist_ok=True)
    features = json.load(open(args.regions, encoding="utf-8"))["features"]
    ids = [(f["properties"]["id"], f["properties"]["relation"]) for f in features]

    # 1) 경계
    boundaries = os.path.join(work, "boundaries.osm.pbf")
    shapes = os.path.join(work, "boundaries.geojsonseq")
    run("osmium", "getid", "--add-referenced", "--overwrite", "-o", boundaries, args.pbf, *[f"r{rel}" for _, rel in ids])
    run(*EXPORT, "--geometry-types", "polygon", "-o", shapes, boundaries)
    polygons = {}
    with open(shapes, encoding="utf-8") as src:
        for line in src:
            line = line.strip().lstrip("\x1e")
            if line:
                feature = json.loads(line)
                if feature["properties"].get("@type") == "relation":
                    polygons[feature["properties"]["@id"]] = feature
    extracts = []
    for rid, rel in ids:
        if rel not in polygons:
            raise SystemExit(f"{rid} 경계(relation {rel})를 다각형으로 만들지 못했어요")
        shape = os.path.join(work, f"boundary-{rid}.geojson")
        with open(shape, "w", encoding="utf-8") as f:
            json.dump({"type": "Feature", "properties": {}, "geometry": polygons[rel]["geometry"]}, f)
        extracts.append({"output": f"{rid}.osm.pbf", "polygon": {"file_name": shape, "file_type": "geojson"}})

    # 2) 시·도로 자르기
    config = os.path.join(work, "extracts.json")
    with open(config, "w", encoding="utf-8") as f:
        json.dump({"directory": work, "extracts": extracts}, f)
    run("osmium", "extract", "--overwrite", "--strategy", "smart", "--config", config, args.pbf)

    # 3) 장소
    counts = {}
    for rid, _ in ids:
        part = os.path.join(work, f"{rid}.osm.pbf")
        poi = os.path.join(work, f"{rid}-poi.osm.pbf")
        seq = os.path.join(work, f"{rid}.geojsonseq")
        run("osmium", "tags-filter", "--overwrite", "-o", poi, part, "nwr/name", "nwr/addr:housenumber")
        run(*EXPORT, "--geometry-types", "point,linestring,polygon", "-o", seq, poi)
        with open(seq, encoding="utf-8") as src:
            counts[rid] = places.write(os.path.join(args.out, f"{rid}.places.db"), src)
        print(f"{rid}: 장소 {counts[rid]:,}곳", file=sys.stderr, flush=True)
        for p in (part, poi, seq):
            os.remove(p)
    with open(os.path.join(args.out, "places.json"), "w", encoding="utf-8") as f:
        json.dump(counts, f, indent=1)


if __name__ == "__main__":
    main()
