# routeon-data

RouteOn 워치 앱이 인터넷 없이 쓰는 시·도별 지역 데이터를 만들어 Release에 올리는 저장소입니다.
워치는 공개 서버(Overpass API, OpenFreeMap 타일 서버)에서 지역을 통째로 받지 않고, 여기서 미리 만든 파일만 받습니다.

## 파일

Release마다 시·도 16곳의 파일이 있습니다. 가장 최근 목록은 `releases/latest/download/manifest.json`입니다.

| 파일 | 내용 |
|---|---|
| `manifest.json` | 지역마다 파일 이름·크기·SHA-256·개수, 데이터 기준 시각 |
| `KR-xx.places.db` | 장소(SQLite, 표 `place`). 이름 있는 시설·상점·건물·역·관광지와 도로명 주소가 있는 건물 |
| `KR-xx.map.pack` | 지도 타일 팩. 시·도 경계에 드는 확대 0~14 벡터 타일(gzip)을 타일 번호 순으로 이어 붙인 것. 같은 타일은 한 번만 |
| `KR-xx.map.idx` | 지도 타일 목록. 첫 줄은 머리(JSON: 타일 기준 시각, 타일 주소, MapLibre 영역 정의), 그 뒤로 타일마다 `z x y 위치 길이 해시` |

지역 id는 ISO 3166-2 코드입니다(KR-11 서울 … KR-50 세종). 경계는 `regions.geojson`에 있습니다.
광주와 전남은 2026년 7월 1일 전남광주통합특별시로 합쳐졌습니다. ISO 3166-2에 새 코드가 아직 없어 전남 코드(KR-46)를 씁니다.

워치는 지도를 업데이트할 때 타일 목록을 받아, 기기의 MapLibre 오프라인 DB에 든 타일과 해시(gzip 타일 SHA-256의 앞 8바이트)를
비교합니다. 없거나 바뀐 타일만 팩에서 HTTP 범위 요청으로 가져와 기존 지역에 합칩니다. 처음 받을 때는 팩 전체를 받습니다.

## 만드는 방법

GitHub Actions(`.github/workflows/build.yml`)가 매주 화요일 0시 0분(한국 시간)에 만듭니다. OpenFreeMap이 새 지도 파일을
보통 한국 시간 월요일 오전에 올리기 때문입니다. 그 밖에도 Actions 탭의
**지역 데이터 만들기** → **Run workflow**를 누르거나 `gh workflow run build.yml`을 실행하면 언제든 만듭니다.
예약 실행이 실패하면 새 실행기에서 한 번만 다시 돌립니다.
Release를 올린 뒤에는 그 목록을 저장소의 `manifest.json`으로 커밋합니다. 공개 저장소는 60일 동안 활동이 없으면
GitHub가 예약 실행을 끄는데, 이 커밋이 매주 활동이 되어 예약 실행이 이어집니다. 8주 연속 실패해 꺼지면 같은 화면에서
**Enable workflow**를 누릅니다.

1. **지도**: OpenFreeMap이 매주 올리는 전 세계 PMTiles(`https://btrfs.openfreemap.com/files.txt`의 가장 최근 `planet`)에서
   목차만 읽고, 시·도 경계 다각형에 닿는 타일만 HTTP 범위 요청으로 받습니다(`scripts/tiles.py`). 남한 전체가 약 6만 5천 타일,
   370MB입니다. 경계가 지나는 타일 둘레로 한 칸씩 더 넣어, 워치의 MapLibre가 같은 다각형으로 셈하는 타일이 모두 들어 있게 합니다.
   타일 주소는 워치가 쓰는 고정 주소(`https://tiles.openfreemap.org/planet/routeon/{z}/{x}/{y}.pbf`)로 목록에 적습니다.
2. **장소**: OpenStreetMap 한국 추출본(`scripts/fetch_osm.sh`)을 시·도 경계 relation으로 자르고(osmium extract), 이름이나 번지가 있는 객체를 골라
   (`scripts/osm_places.py`, `scripts/places.py`) SQLite에 넣습니다. 고르는 조건·이름·종류 이름은 RouteOn이 예전에
   Overpass API로 받을 때와 같습니다. 길·다각형의 좌표는 감싸는 사각형의 가운데입니다.
   OSM 본가는 전 세계 파일(약 96GB)만 주므로 나라별로 잘라 올리는 Geofabrik에서 받고, 실행기가 Geofabrik에 연결되지 않으면
   (일부 GitHub 실행기의 IP 대역이 막혀 있습니다) geo2day에서 받습니다. 둘 다 매일 갱신되는 OSM 한국 추출본입니다.
3. `scripts/manifest.py`가 목록을 만들고 Release에 올립니다. 최근 Release 2개만 남깁니다.

직접 만들려면 Python 3.10 이상과 osmium-tool이 있어야 합니다.

```sh
python3 -m unittest discover -s tests
python3 scripts/tiles.py --regions regions.geojson --out out --only KR-50
```

## 출처와 라이선스

- 장소·지도·경계 데이터: © OpenStreetMap 기여자. 이 저장소의 데이터베이스(장소 DB, 지도 타일 팩)는 [Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/)을 따릅니다.
  [OSM 저작권 안내](https://www.openstreetmap.org/copyright)
- 지도 타일: [OpenFreeMap](https://openfreemap.org/), © [OpenMapTiles](https://openmaptiles.org/)
- 장소 원본: [Geofabrik](https://download.geofabrik.de/asia/south-korea.html), 받지 못할 때는 [geo2day](https://geo2day.com/asia/south_korea.html)
- 시·도 경계(`regions.geojson`): OSM 시·도 경계 relation을 Nominatim으로 받아 0.005°만큼 단순화한 것
