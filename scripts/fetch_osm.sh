#!/usr/bin/env bash
# OpenStreetMap 한국 추출본을 받는다. OSM 본가(planet.openstreetmap.org)는 전 세계 파일(약 96GB)만 주므로 나라별로
# 잘라 올리는 곳에서 받는다. 먼저 Geofabrik에서 받고, 실행기가 Geofabrik에 연결되지 않으면(일부 GitHub 실행기의 IP 대역이
# 막혀 있다. 2026-12-12 세 번 중 두 번) geo2day(옛 OSMToday, 매일 갱신)에서 받는다.
# geo2day가 함께 올리는 MD5는 파일과 맞지 않을 때가 있어(2026-12-12) 확인하지 않는다. 받은 파일은 다음 단계에서 osmium이 끝까지 읽는다.
#
# 사용: bash scripts/fetch_osm.sh work
# 결과: work/south-korea.osm.pbf, work/osm-source.txt(받은 곳), work/osm-time.txt(데이터 기준 시각)
set -euo pipefail
dir=$1
pbf="$dir/south-korea.osm.pbf"
mkdir -p "$dir"
get() { curl -fsSL --retry 2 --retry-delay 20 --retry-all-errors -o "$1" "$2"; }

if get "$pbf" https://download.geofabrik.de/asia/south-korea-latest.osm.pbf &&
   get "$pbf.md5" https://download.geofabrik.de/asia/south-korea-latest.osm.pbf.md5 &&
   echo "$(cut -d' ' -f1 "$pbf.md5")  $pbf" | md5sum -c -; then
  echo "Geofabrik" > "$dir/osm-source.txt"
else
  echo "Geofabrik에서 받지 못해 geo2day에서 받아요" >&2
  get "$pbf" https://geo2day.com/asia/south_korea.pbf
  echo "geo2day" > "$dir/osm-source.txt"
fi

# Geofabrik 파일은 머리글에 기준 시각이 있고, geo2day 파일은 없어 가장 늦은 객체 시각을 쓴다.
time=$(osmium fileinfo -g header.option.osmosis_replication_timestamp "$pbf" || true)
[ -n "$time" ] || time=$(osmium fileinfo -e -g data.timestamp.last "$pbf")
echo "$time" | tee "$dir/osm-time.txt"
