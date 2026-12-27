"""Streaming OSM PBF importer for BAKE-GEOCODER.

The importer writes records as it reads them; it does not retain all OSM
objects in Python memory. Geometry simplification is performed in a local
metric projection, with tolerance expressed in metres.
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
from pathlib import Path

import osmium
from shapely.geometry import LineString, Polygon
from shapely.ops import transform

from geocoder_engine import BakeGeocoder, normalize_text


PLACE_KINDS = {
    "city": {"city", "town"},
    "town": {"village", "hamlet", "suburb", "isolated_dwelling"},
}
POI_KEYS = {"amenity", "shop", "tourism", "leisure", "healthcare", "office", "education"}
ROAD_TOLERANCE_M = 1.5


def metric_geometry(coords, simplify_m: float):
    if len(coords) < 2:
        return None
    mean_lat = sum(p[1] for p in coords) / len(coords)
    sx = 111_320.0 * math.cos(math.radians(mean_lat))
    sy = 110_574.0
    line = LineString([(lon * sx, lat * sy) for lon, lat in coords])
    simplified = line.simplify(simplify_m, preserve_topology=True)
    return [[x / sx, y / sy] for x, y in simplified.coords]


def grid_cell(lat: float, lon: float) -> int:
    # Approximately 1.1 km cells; stable signed integer key.
    y = math.floor((lat + 90.0) * 100)
    x = math.floor((lon + 180.0) * 100)
    return y * 100_000 + x


class ImportHandler(osmium.SimpleHandler):
    def __init__(self, conn: sqlite3.Connection):
        super().__init__()
        self.conn = conn
        self.place_count = 0
        self.road_count = 0

    def _insert_place(self, osm_type, osm_id, kind, tags, lat, lon):
        name = tags.get("name", "")
        name_ru = tags.get("name:ru", "")
        name_kk = tags.get("name:kk", "") or tags.get("name:kz", "")
        house = tags.get("addr:housenumber", "")
        street = tags.get("addr:street", "")
        district = tags.get("addr:suburb", "") or tags.get("addr:district", "")
        city = tags.get("addr:city", "") or tags.get("is_in:city", "")
        address = " ".join(x for x in (street, house) if x)
        cur = self.conn.execute(
            """INSERT OR IGNORE INTO places
            (osm_type,osm_id,kind,name,name_ru,name_kk,address,house_number,
             street,district,city,lat,lon,importance)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (osm_type, osm_id, kind, name, name_ru, name_kk, address, house,
             street, district, city, lat, lon, 1.0 if name else 0.0)
        )
        if cur.rowcount:
            pid = cur.lastrowid
            self.conn.execute(
                "INSERT OR IGNORE INTO place_grid(cell_id,place_id) VALUES(?,?)",
                (grid_cell(lat, lon), pid)
            )
            self.place_count += 1

    def node(self, n):
        if not n.location.valid():
            return
        tags = n.tags
        lat, lon = n.location.lat, n.location.lon
        if tags.get("addr:housenumber"):
            self._insert_place("node", n.id, "house", tags, lat, lon)
        elif any(tags.get(k) for k in POI_KEYS) or tags.get("shop"):
            self._insert_place("node", n.id, "poi", tags, lat, lon)
        elif tags.get("place") in {"city", "town", "village", "hamlet", "suburb"}:
            self._insert_place("node", n.id, "place", tags, lat, lon)

    def way(self, w):
        tags = w.tags
        coords = []
        for node in w.nodes:
            if node.location.valid():
                coords.append((node.lon, node.lat))
        if len(coords) < 2:
            return

        if tags.get("highway"):
            simplified = metric_geometry(coords, ROAD_TOLERANCE_M)
            if simplified and len(simplified) >= 2:
                self.conn.execute(
                    """INSERT INTO roads
                    (osm_id,name,city,geometry,min_lat,max_lat,min_lon,max_lon)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    (w.id, tags.get("name", ""), tags.get("addr:city", ""),
                     json.dumps(simplified, separators=(",", ":")),
                     min(p[1] for p in simplified), max(p[1] for p in simplified),
                     min(p[0] for p in simplified), max(p[0] for p in simplified))
                )
                self.road_count += 1

        if tags.get("addr:housenumber"):
            # Closed building footprint -> centroid; otherwise midpoint.
            try:
                if coords[0] == coords[-1] and len(coords) >= 4:
                    geom = Polygon(coords)
                    point = geom.centroid if geom.is_valid else LineString(coords).centroid
                else:
                    point = LineString(coords).interpolate(0.5, normalized=True)
                self._insert_place("way", w.id, "house", tags, point.y, point.x)
            except Exception:
                return
        elif tags.get("building") and tags.get("name"):
            try:
                geom = Polygon(coords) if coords[0] == coords[-1] else LineString(coords)
                point = geom.centroid
                self._insert_place("way", w.id, "poi", tags, point.y, point.x)
            except Exception:
                pass


def build(pbf: Path, output: Path):
    if not pbf.is_file():
        raise FileNotFoundError(pbf)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    BakeGeocoder.create_database(output)
    conn = sqlite3.connect(output)
    try:
        conn.execute("PRAGMA synchronous=OFF")
        handler = ImportHandler(conn)
        handler.apply_file(str(pbf), locations=True)
        conn.commit()
        conn.execute("PRAGMA optimize")
        conn.commit()
        print(f"Imported places={handler.place_count}, roads={handler.road_count}")
    finally:
        conn.close()
    # VACUUM after closing the writer connection.
    conn = sqlite3.connect(output)
    try:
        conn.execute("VACUUM")
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Build offline Kazakhstan geocoder database")
    parser.add_argument("pbf", type=Path, help="OSM PBF file")
    parser.add_argument("-o", "--output", type=Path, default=Path("addresses.db"))
    args = parser.parse_args()
    build(args.pbf, args.output)


if __name__ == "__main__":
    main()
