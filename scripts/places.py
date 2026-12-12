"""시·도별 오프라인 장소 DB를 만든다.

osmium export(GeoJSONSeq, 속성 @type·@id)로 뽑은 OpenStreetMap 객체에서 이름 있는 시설·건물과 도로명 주소가 있는 건물을 골라
RouteOn 워치가 찾는 SQLite 표(place)에 넣는다. 고르는 조건과 이름·종류·검색 글자를 만드는 방법은 RouteOn이 예전에
Overpass API에서 받을 때(core OverpassPlaces, PlaceText)와 같다. 좌표는 Overpass `out center`처럼 객체를 감싸는 사각형의 가운데다.

사용: python3 scripts/places.py <입력.geojsonseq> <출력.places.db>
"""
import json
import os
import sqlite3
import sys
import unicodedata

# 표 버전(PRAGMA user_version). 표 모양을 바꾸면 올리고, manifest.py FORMAT도 올려 예전 워치 앱이 받지 않게 한다.
SCHEMA_VERSION = 1

RAIL = {"station", "halt", "subway_entrance"}
AEROWAY = {"aerodrome", "terminal"}
NATURAL = {"peak", "volcano", "beach"}
NAMED_KEYS = ("amenity", "shop", "tourism", "leisure", "office", "historic", "place", "building", "healthcare")

AMENITY = {
    "restaurant": "음식점", "cafe": "카페", "fast_food": "패스트푸드", "bar": "술집", "pub": "술집",
    "food_court": "푸드코트", "pharmacy": "약국", "hospital": "병원", "clinic": "의원", "doctors": "의원",
    "dentist": "치과", "bank": "은행", "atm": "ATM", "school": "학교", "university": "대학교",
    "college": "대학", "kindergarten": "유치원", "library": "도서관", "police": "경찰서",
    "fire_station": "소방서", "post_office": "우체국", "townhall": "관공서", "place_of_worship": "종교시설",
    "parking": "주차장", "fuel": "주유소", "charging_station": "충전소", "toilets": "화장실",
    "bicycle_rental": "자전거 대여소", "cinema": "영화관", "theatre": "공연장", "marketplace": "시장",
    "bus_station": "버스터미널", "exhibition_centre": "전시장", "conference_centre": "컨벤션센터",
    "community_centre": "주민센터", "veterinary": "동물병원",
}
SHOP = {
    "convenience": "편의점", "supermarket": "마트", "department_store": "백화점", "mall": "쇼핑몰",
    "bakery": "빵집", "clothes": "옷 가게", "hairdresser": "미용실", "beauty": "미용", "optician": "안경점",
    "mobile_phone": "휴대폰 가게", "cosmetics": "화장품", "books": "서점", "bicycle": "자전거 가게",
    "car_repair": "정비소", "laundry": "세탁소", "florist": "꽃집", "electronics": "전자제품",
}
TOURISM = {
    "hotel": "호텔", "motel": "모텔", "guest_house": "게스트하우스", "hostel": "호스텔", "museum": "박물관",
    "gallery": "미술관", "attraction": "명소", "viewpoint": "전망대", "information": "안내소",
    "camp_site": "캠핑장", "theme_park": "놀이공원", "zoo": "동물원", "artwork": "예술품",
}
LEISURE = {
    "park": "공원", "playground": "놀이터", "sports_centre": "체육관", "fitness_centre": "헬스장",
    "stadium": "경기장", "swimming_pool": "수영장", "pitch": "운동장", "golf_course": "골프장",
}
PLACE = {
    "city": "시", "town": "읍", "village": "마을", "suburb": "동네", "quarter": "동네",
    "neighbourhood": "동네", "hamlet": "마을", "island": "섬",
}
BUILDING = {
    "apartments": "아파트", "school": "학교", "university": "대학교", "hospital": "병원",
    "church": "교회", "commercial": "상가", "office": "사무 건물", "train_station": "역",
}
LETTER_OR_DIGIT = {"Lu", "Ll", "Lt", "Lm", "Lo", "Nd"}


def normalize(s):
    """워치의 PlaceText.normalize와 같다: 글자·숫자만 남기고 소문자로. 워치(Kotlin)는 UTF-16 단위로 보므로
    기본 다국어 평면 밖의 글자(이모지 등)는 버린다."""
    out = []
    for c in s:
        if ord(c) > 0xFFFF or unicodedata.category(c) not in LETTER_OR_DIGIT:
            continue
        low = c.lower()
        out.append(low[0] if low else c)  # Java Character.toLowerCase처럼 한 글자로(İ → i)
    return "".join(out)


def has_hangul(s):
    return any("가" <= c <= "힣" or "ㄱ" <= c <= "ㆎ" for c in s)


def kind(t):
    amenity, shop, railway = t.get("amenity", ""), t.get("shop", ""), t.get("railway", "")
    if amenity in AMENITY:
        return AMENITY[amenity]
    if shop in SHOP:
        return SHOP[shop]
    if railway in ("station", "halt"):
        return "역"
    if t.get("public_transport") == "station":
        return "터미널"  # 기차역이 아닌 정거장(버스·배)
    if railway == "subway_entrance":
        return "지하철 출입구"
    if t.get("aeroway") == "aerodrome":
        return "공항"
    if t.get("aeroway") == "terminal":
        return "공항 터미널"
    if t.get("tourism", "") in TOURISM:
        return TOURISM[t["tourism"]]
    if t.get("leisure", "") in LEISURE:
        return LEISURE[t["leisure"]]
    if t.get("historic"):
        return "유적"
    if t.get("office"):
        return "사무실"
    if shop:
        return "가게"
    if t.get("place", "") in PLACE:
        return PLACE[t["place"]]
    if t.get("natural") in ("peak", "volcano"):
        return "산"
    if t.get("natural") == "beach":
        return "해변"
    return BUILDING.get(t.get("building", ""), "")


def wanted(t):
    """RouteOn이 Overpass에 묻던 조건과 같다."""
    if "addr:street" in t and "addr:housenumber" in t:
        return True
    if "name" not in t:
        return False
    return (any(k in t for k in NAMED_KEYS) or t.get("railway") in RAIL or t.get("public_transport") == "station"
            or t.get("aeroway") in AEROWAY or t.get("natural") in NATURAL)


def to_row(t, lat, lng):
    """태그와 좌표 → (name, kind, addr, lat, lng, k, nk). 이름도 주소도 없으면 None."""
    raw = t.get("name", "").strip()
    name_ko = t.get("name:ko", "").strip()
    name_en = t.get("name:en", "").strip()
    street = t.get("addr:street", "").strip()
    number = t.get("addr:housenumber", "").strip()
    address = f"{street} {number}" if street and number else ""
    # 이름이 영어뿐이고 한국어 이름이 따로 있으면 한국어 이름을 보인다.
    if name_ko and not has_hangul(raw):
        name = name_ko
    elif raw:
        name = raw
    else:
        name = address
    if not name:
        return None
    k = kind(t)
    # OpenStreetMap 기차·지하철역 이름에는 '역'이 없다("잠실"). 사람들이 찾는 대로 "잠실역"으로 보이고 찾게 한다.
    rail_station = t.get("railway") in ("station", "halt")
    named = bool(raw or name_ko)
    shown = f"{name}역" if rail_station and named and k == "역" and not name.endswith("역") and has_hangul(name) else name
    keys = []
    for s in (shown, name, name_en, raw if raw != name else "", k, address):
        n = normalize(s)
        if n and n not in keys:
            keys.append(n)
    return shown, k, address, lat, lng, "|".join(keys), normalize(shown)


def center(geometry):
    """객체를 감싸는 사각형의 가운데(위도, 경도). Overpass `out center`와 같다."""
    xs, ys = [], []

    def walk(c):
        if isinstance(c[0], (int, float)):
            xs.append(c[0])
            ys.append(c[1])
        else:
            for part in c:
                walk(part)

    walk(geometry["coordinates"])
    if not xs:
        return None
    return round((min(ys) + max(ys)) / 2, 7), round((min(xs) + max(xs)) / 2, 7)


def rows(lines):
    seen = set()
    for line in lines:
        line = line.strip().lstrip("\x1e")
        if not line:
            continue
        feature = json.loads(line)
        props = feature.get("properties", {})
        # 닫힌 길은 선과 면으로 두 번 나올 수 있다. 객체마다 한 번만 넣는다.
        oid = (props.get("@type"), props.get("@id"))
        if oid[1] is not None:
            if oid in seen:
                continue
            seen.add(oid)
        tags = {k: v for k, v in props.items() if not k.startswith("@") and isinstance(v, str)}
        if not wanted(tags) or not feature.get("geometry"):
            continue
        c = center(feature["geometry"])
        if c is None:
            continue
        row = to_row(tags, *c)
        if row:
            yield row


def write(path, source):
    tmp = path + ".part"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    con.execute("PRAGMA journal_mode=OFF")
    con.execute("PRAGMA synchronous=OFF")
    con.execute("CREATE TABLE place(name TEXT NOT NULL, kind TEXT NOT NULL, addr TEXT NOT NULL, lat REAL NOT NULL, lng REAL NOT NULL, k TEXT NOT NULL, nk TEXT NOT NULL)")
    con.executemany("INSERT INTO place VALUES(?,?,?,?,?,?,?)", rows(source))
    con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    con.commit()
    count = con.execute("SELECT count(*) FROM place").fetchone()[0]
    con.close()
    os.replace(tmp, path)
    return count


def main():
    with open(sys.argv[1], encoding="utf-8") as src:
        count = write(sys.argv[2], src)
    print(f"{os.path.basename(sys.argv[2])}: 장소 {count:,}곳", file=sys.stderr)


if __name__ == "__main__":
    main()
