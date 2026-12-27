"""Randomized reverse-geocoding acceptance test against the built Kazakhstan database.

Run: python tests/test_geocoder.py addresses.db [--samples 25]
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sqlite3
import sys

from geocoder_engine import BakeGeocoder, EARTH_RADIUS_M, normalize_text


def point_five_metres_off_line(raw_geometry: str, rng: random.Random) -> tuple[float, float]:
    """Choose a random point on a road segment, then offset it perpendicularly by 5 m."""
    coords = json.loads(raw_geometry)
    if not isinstance(coords, list) or len(coords) < 2:
        raise ValueError("road geometry has fewer than two coordinates")

    lat0 = sum(float(p[1]) for p in coords) / len(coords)
    sx = math.cos(math.radians(lat0)) * math.pi / 180.0 * EARTH_RADIUS_M
    sy = math.pi / 180.0 * EARTH_RADIUS_M
    metric = [(float(p[0]) * sx, float(p[1]) * sy) for p in coords]

    segments = []
    for a, b in zip(metric, metric[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length >= 20.0:
            segments.append((a, dx, dy, length))
    if not segments:
        raise ValueError("road has no segment long enough for a stable sample")

    a, dx, dy, length = rng.choice(segments)
    along = rng.uniform(0.2, 0.8) * length
    sign = rng.choice((-1.0, 1.0))
    x = a[0] + dx / length * along - sign * dy / length * 5.0
    y = a[1] + dy / length * along + sign * dx / length * 5.0

    lat = math.degrees(y / EARTH_RADIUS_M)
    lon = math.degrees(x / (EARTH_RADIUS_M * math.cos(math.radians(lat0))))
    return lat, lon


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("database", nargs="?", default="addresses.db")
    parser.add_argument("--samples", type=int, default=25)
    args = parser.parse_args()
    if args.samples < 5:
        parser.error("--samples must be at least 5")

    rng = random.SystemRandom()
    target = args.samples
    samples: list[tuple[str, float, float]] = []
    seen_names: set[str] = set()
    skipped_invalid_geometry = 0

    # Randomize all named road geometries, then accept only roads that can produce
    # a stable 5 m offset point. Do not spend an acceptance slot on a tiny segment.
    with sqlite3.connect(args.database) as conn:
        cursor = conn.execute(
            """SELECT name, geometry FROM roads
               WHERE TRIM(name)<>'' AND geometry<>''
               ORDER BY RANDOM()"""
        )
        for expected_name, raw_geometry in cursor:
            if expected_name in seen_names:
                continue
            try:
                lat, lon = point_five_metres_off_line(raw_geometry, rng)
            except (ValueError, TypeError, IndexError, KeyError, json.JSONDecodeError):
                skipped_invalid_geometry += 1
                continue
            seen_names.add(expected_name)
            samples.append((expected_name, lat, lon))
            if len(samples) == target:
                break

    print(
        f"CANDIDATES | usable={len(samples)} | "
        f"skipped_invalid_geometry={skipped_invalid_geometry}"
    )
    if len(samples) < target:
        print(
            f"FAIL | only {len(samples)} distinct named roads with usable geometry; "
            f"need {target}"
        )
        print(f"RESULT | passed=0 | failed={target - len(samples)} | selected={len(samples)}")
        return 1

    passed = 0
    failed = 0
    with BakeGeocoder(args.database) as geo:
        for index, (expected_name, lat, lon) in enumerate(samples, 1):
            # A zero address radius forces this acceptance check to test the road geometry,
            # not a nearby house/POI. The road search still allows a small tolerance.
            result = geo.reverse(lat, lon, radius_m=0.1, street_radius_m=25.0)
            expected = normalize_text(expected_name)
            actual = "" if result is None else normalize_text(result.name)
            ok = result is not None and result.kind == "street" and actual == expected
            if ok:
                passed += 1
                print(f"PASS | {index}/{target} | {expected_name} | offset=5m | distance={result.distance_m:.2f}m")
            else:
                failed += 1
                detail = None if result is None else {
                    "kind": result.kind,
                    "name": result.name,
                    "distance_m": round(result.distance_m, 2),
                }
                print(f"FAIL | {index}/{target} | expected={expected_name!r} | actual={detail!r}")

    print(f"RESULT | passed={passed} | failed={failed} | selected={target}")
    return 0 if failed == 0 and passed == target else 1


if __name__ == "__main__":
    sys.exit(main())
