"""Offline SQLite geocoder core for BAKE-GEOCODER.

All coordinates use WGS84 (latitude, longitude). Distances are returned in metres.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from shapely.geometry import LineString, Point
from shapely.strtree import STRtree


EARTH_RADIUS_M = 6_371_008.8
DEFAULT_REVERSE_RADIUS_M = 40.0
DEFAULT_STREET_RADIUS_M = 150.0


def normalize_text(value: str) -> str:
    """Normalize Russian/Kazakh text and common address abbreviations."""
    value = unicodedata.normalize("NFKC", value or "").casefold().replace("ё", "е")
    value = value.replace("ә", "а").replace("ғ", "г").replace("қ", "к")
    value = value.replace("ң", "н").replace("ө", "о").replace("ұ", "у")
    value = value.replace("ү", "у").replace("һ", "х").replace("і", "и")
    value = re.sub(r"\b(микрорайон|микрорайоны|мкр-н|мкр)\b", "мкр", value)
    value = re.sub(r"\b(улица|ул\.)\b", "ул", value)
    value = re.sub(r"\b(проспект|пр-т|пр.)\b", "пр", value)
    value = re.sub(r"[^\w/-]+", " ", value, flags=re.UNICODE)
    return " ".join(value.split())


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def point_to_segment_distance_m(
    lat: float, lon: float, a_lat: float, a_lon: float, b_lat: float, b_lon: float
) -> float:
    """Local equirectangular projection; accurate for short road segments."""
    mean_lat = math.radians((lat + a_lat + b_lat) / 3.0)
    scale_x = math.cos(mean_lat) * math.pi / 180.0 * EARTH_RADIUS_M
    scale_y = math.pi / 180.0 * EARTH_RADIUS_M
    px, py = lon * scale_x, lat * scale_y
    ax, ay = a_lon * scale_x, a_lat * scale_y
    bx, by = b_lon * scale_x, b_lat * scale_y
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    t = 0.0 if denom == 0 else max(0.0, min(1.0, ((px-ax)*dx + (py-ay)*dy) / denom))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS places (
    id INTEGER PRIMARY KEY,
    osm_type TEXT NOT NULL,
    osm_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    name_ru TEXT NOT NULL DEFAULT '',
    name_kk TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    house_number TEXT NOT NULL DEFAULT '',
    street TEXT NOT NULL DEFAULT '',
    district TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    importance REAL NOT NULL DEFAULT 0,
    UNIQUE(osm_type, osm_id, kind)
);
CREATE VIRTUAL TABLE IF NOT EXISTS places_fts USING fts5(
    name, name_ru, name_kk, address, house_number, street, district, city,
    content='places', content_rowid='id', tokenize='unicode61 remove_diacritics 0'
);
CREATE TRIGGER IF NOT EXISTS places_ai AFTER INSERT ON places BEGIN
  INSERT INTO places_fts(rowid,name,name_ru,name_kk,address,house_number,street,district,city)
  VALUES(new.id,new.name,new.name_ru,new.name_kk,new.address,new.house_number,new.street,new.district,new.city);
END;
CREATE TRIGGER IF NOT EXISTS places_ad AFTER DELETE ON places BEGIN
  INSERT INTO places_fts(places_fts,rowid,name,name_ru,name_kk,address,house_number,street,district,city)
  VALUES('delete',old.id,old.name,old.name_ru,old.name_kk,old.address,old.house_number,old.street,old.district,old.city);
END;
CREATE TRIGGER IF NOT EXISTS places_au AFTER UPDATE ON places BEGIN
  INSERT INTO places_fts(places_fts,rowid,name,name_ru,name_kk,address,house_number,street,district,city)
  VALUES('delete',old.id,old.name,old.name_ru,old.name_kk,old.address,old.house_number,old.street,old.district,old.city);
  INSERT INTO places_fts(rowid,name,name_ru,name_kk,address,house_number,street,district,city)
  VALUES(new.id,new.name,new.name_ru,new.name_kk,new.address,new.house_number,new.street,new.district,new.city);
END;
CREATE TABLE IF NOT EXISTS roads (
    id INTEGER PRIMARY KEY,
    osm_id INTEGER NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    geometry TEXT NOT NULL,
    min_lat REAL NOT NULL DEFAULT -90,
    max_lat REAL NOT NULL DEFAULT 90,
    min_lon REAL NOT NULL DEFAULT -180,
    max_lon REAL NOT NULL DEFAULT 180
);
CREATE INDEX IF NOT EXISTS places_kind_idx ON places(kind);
CREATE INDEX IF NOT EXISTS places_coord_idx ON places(lat, lon);
CREATE INDEX IF NOT EXISTS roads_city_idx ON roads(city);
CREATE TABLE IF NOT EXISTS districts (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    name_ru TEXT NOT NULL DEFAULT '',
    name_kk TEXT NOT NULL DEFAULT '',
    geometry TEXT NOT NULL,
    min_lat REAL NOT NULL,
    max_lat REAL NOT NULL,
    min_lon REAL NOT NULL,
    max_lon REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS districts_bbox_idx ON districts(min_lat,max_lat,min_lon,max_lon);
CREATE TABLE IF NOT EXISTS place_grid (
    cell_id INTEGER NOT NULL,
    place_id INTEGER NOT NULL REFERENCES places(id) ON DELETE CASCADE,
    PRIMARY KEY(cell_id, place_id)
);
CREATE INDEX IF NOT EXISTS place_grid_place_idx ON place_grid(place_id);
"""


@dataclass(frozen=True)
class SearchResult:
    id: int
    kind: str
    name: str
    address: str
    lat: float
    lon: float
    distance_m: Optional[float]


@dataclass(frozen=True)
class ReverseResult:
    kind: str
    name: str
    address: str
    lat: float
    lon: float
    distance_m: float


class BakeGeocoder:
    def __init__(self, database: str | Path):
        self.database = str(database)
        self._connection: Optional[sqlite3.Connection] = None

    def open(self) -> "BakeGeocoder":
        if self._connection is None:
            self._connection = sqlite3.connect(self.database)
            self._connection.row_factory = sqlite3.Row
            self._connection.execute("PRAGMA foreign_keys=ON")
        return self

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def __enter__(self) -> "BakeGeocoder":
        return self.open()

    def __exit__(self, *_: object) -> None:
        self.close()

    @property
    def db(self) -> sqlite3.Connection:
        if self._connection is None:
            self.open()
        assert self._connection is not None
        return self._connection

    @staticmethod
    def create_database(path: str | Path) -> None:
        conn = sqlite3.connect(str(path))
        try:
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()

    def search(
        self, query: str, near: Optional[tuple[float, float]] = None,
        limit: int = 20, radius_m: Optional[float] = None
    ) -> list[SearchResult]:
        generic = {"мкр", "ул", "пр", "дом"}
        terms = [t for t in normalize_text(query).split() if t not in generic]
        if not terms:
            return []
        # Match both original Kazakh spelling and normalized spelling.
        raw_tokens = [
            token for token in re.findall(r"[\w]+", unicodedata.normalize("NFKC", query).casefold())
            if normalize_text(token).split() and normalize_text(token).split()[0] not in generic
        ]
        token_groups = []
        for raw in raw_tokens:
            variants = {raw, *normalize_text(raw).split()}
            token_groups.append("(" + " OR ".join(
                '"' + token.replace('"', '""') + '"*' for token in sorted(variants) if token
            ) + ")")
        match = " AND ".join(token_groups) if token_groups else " AND ".join(
            '"' + t.replace('"', '""') + '"*' for t in terms
        )
        sql = """SELECT p.* FROM places_fts f JOIN places p ON p.id=f.rowid
                 WHERE places_fts MATCH ?"""
        params = [match]
        if near is not None and radius_m is not None:
            dlat = radius_m / 110574.0
            dlon = radius_m / max(1.0, 111320.0 * math.cos(math.radians(near[0])))
            sql += " AND p.lat BETWEEN ? AND ? AND p.lon BETWEEN ? AND ?"
            params.extend([near[0]-dlat, near[0]+dlat, near[1]-dlon, near[1]+dlon])
        sql += " LIMIT 5000"
        rows = self.db.execute(sql, params).fetchall()
        ranked = []
        for row in rows:
            distance = None
            if near is not None:
                distance = haversine_m(near[0], near[1], row["lat"], row["lon"])
                if radius_m is not None and distance > radius_m:
                    continue
            text_score = sum(
                4 if normalize_text(row[k]).startswith(" ".join(terms)) else
                2 if " ".join(terms) in normalize_text(row[k]) else 0
                for k in ("name", "name_ru", "name_kk", "address", "house_number", "street", "district", "city")
            )
            ranked.append((-(text_score), distance if distance is not None else 0.0, row))
        ranked.sort(key=lambda item: (item[0], item[1]))
        return [
            SearchResult(r["id"], r["kind"], r["name"] or r["name_ru"] or r["name_kk"],
                         r["address"], r["lat"], r["lon"], d)
            for _, d, r in ranked[:max(1, limit)]
        ]

    def reverse(
        self, lat: float, lon: float, radius_m: float = DEFAULT_REVERSE_RADIUS_M,
        street_radius_m: float = DEFAULT_STREET_RADIUS_M
    ) -> Optional[ReverseResult]:
        # Bounding box narrows candidates before exact metre-distance ranking.
        dlat = radius_m / 110_574.0
        dlon = radius_m / max(1.0, 111_320.0 * math.cos(math.radians(lat)))
        rows = self.db.execute(
            """SELECT * FROM places
               WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?
                 AND kind IN ('house','poi')""",
            (lat-dlat, lat+dlat, lon-dlon, lon+dlon)
        ).fetchall()
        candidates = []
        for row in rows:
            distance = haversine_m(lat, lon, row["lat"], row["lon"])
            if distance <= radius_m:
                candidates.append((distance, row))
        if candidates:
            distance, row = min(candidates, key=lambda item: item[0])
            return ReverseResult(row["kind"], row["name"] or row["name_ru"] or row["name_kk"],
                                 row["address"], row["lat"], row["lon"], distance)
        # Road bounding boxes narrow the candidates before segment-distance checks.
        dlat = street_radius_m / 110_574.0
        dlon = street_radius_m / max(1.0, 111_320.0 * math.cos(math.radians(lat)))
        roads = self.db.execute(
            """SELECT * FROM roads
               WHERE TRIM(name) <> ''
                 AND min_lat <= ? AND max_lat >= ?
                 AND min_lon <= ? AND max_lon >= ?""",
            (lat+dlat, lat-dlat, lon+dlon, lon-dlon)
        ).fetchall()
        road_geometries = []
        road_rows = []
        mean_lat = math.radians(lat)
        scale_x = math.cos(mean_lat) * math.pi / 180.0 * EARTH_RADIUS_M
        scale_y = math.pi / 180.0 * EARTH_RADIUS_M
        query_point = Point(lon * scale_x, lat * scale_y)
        for road in roads:
            try:
                coords = json.loads(road["geometry"])
                if len(coords) < 2:
                    continue
                geometry = LineString([(x * scale_x, y * scale_y) for x, y in coords])
                road_geometries.append(geometry)
                road_rows.append(road)
            except (ValueError, TypeError, IndexError):
                continue
        if road_geometries:
            tree = STRtree(road_geometries)
            nearby_indices = tree.query(query_point.buffer(street_radius_m))
            nearest = None
            for index in nearby_indices:
                distance = query_point.distance(road_geometries[int(index)])
                if distance <= street_radius_m and (nearest is None or distance < nearest[0]):
                    nearest = (distance, road_rows[int(index)])
            if nearest is not None:
                distance, road = nearest
                return ReverseResult("street", road["name"], road["name"], lat, lon, distance)
        # Final fallback: spatially indexed district polygons, then nearest named place.
        district_rows = self.db.execute(
            """SELECT * FROM districts
               WHERE min_lat <= ? AND max_lat >= ?
                 AND min_lon <= ? AND max_lon >= ?""",
            (lat + 0.02, lat - 0.02, lon + 0.03, lon - 0.03)
        ).fetchall()
        if district_rows:
            from shapely.geometry import shape
            point = Point(lon, lat)
            geoms, valid_rows = [], []
            for district in district_rows:
                try:
                    geom = shape(json.loads(district["geometry"]))
                    geoms.append(geom)
                    valid_rows.append(district)
                except (ValueError, TypeError):
                    continue
            if geoms:
                tree = STRtree(geoms)
                for index in tree.query(point):
                    geom = geoms[int(index)]
                    if geom.covers(point):
                        row = valid_rows[int(index)]
                        return ReverseResult(
                            "district", row["name"] or row["name_ru"] or row["name_kk"],
                            row["name"] or row["name_ru"] or row["name_kk"],
                            lat, lon, 0.0
                        )
        place = self.db.execute(
            """SELECT * FROM places WHERE kind='place'
               ORDER BY ((lat-?)*(lat-?)+(lon-?)*(lon-?)) LIMIT 1""",
            (lat, lat, lon, lon)
        ).fetchone()
        if place:
            return ReverseResult("place", place["name"] or place["name_ru"] or place["name_kk"],
                                 place["address"], place["lat"], place["lon"],
                                 haversine_m(lat, lon, place["lat"], place["lon"]))
        return None
