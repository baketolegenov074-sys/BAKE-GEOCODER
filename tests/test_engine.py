import random
import tempfile
import unittest
from pathlib import Path

from geocoder_engine import BakeGeocoder, haversine_m, normalize_text


class GeocoderEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "test.db"
        self.lat = random.uniform(-55.0, 55.0)
        self.lon = random.uniform(-150.0, 150.0)
        BakeGeocoder.create_database(self.db_path)
        with BakeGeocoder(self.db_path) as geo:
            geo.db.execute(
                """INSERT INTO places
                (osm_type,osm_id,kind,name,name_ru,name_kk,address,house_number,street,lat,lon)
                VALUES ('node',1,'house','','','','Test Road 17','17','Test Road',?,?)""",
                (self.lat, self.lon),
            )
            geo.db.execute(
                """INSERT INTO places
                (osm_type,osm_id,kind,name,name_ru,name_kk,address,lat,lon)
                VALUES ('node',2,'place','Нұрсат','','','',?,?)""",
                (self.lat + 0.01, self.lon + 0.01),
            )
            geo.db.commit()

    def tearDown(self):
        self.temp.cleanup()

    def test_normalize_kazakh_and_abbreviations(self):
        self.assertEqual(normalize_text("Мкр. Нұрсат"), "мкр нурсат")

    def test_search_house_number(self):
        with BakeGeocoder(self.db_path) as geo:
            results = geo.search("Test Road 17")
            self.assertTrue(results)
            self.assertEqual(results[0].kind, "house")

    def test_search_original_kazakh_spelling(self):
        with BakeGeocoder(self.db_path) as geo:
            results = geo.search("Нұрсат")
            self.assertTrue(results)
            self.assertEqual(results[0].kind, "place")

    def test_reverse_finds_nearest_street(self):
        with BakeGeocoder(self.db_path) as geo:
            geometry = [
                [self.lon - 0.001, self.lat],
                [self.lon + 0.001, self.lat],
            ]
            import json
            geo.db.execute(
                """INSERT INTO roads
                (osm_id,name,city,geometry,min_lat,max_lat,min_lon,max_lon)
                VALUES (10,'Test Road','',?,?,?,?,?)""",
                (json.dumps(geometry), self.lat, self.lat,
                 self.lon - 0.001, self.lon + 0.001),
            )
            geo.db.commit()
            result = geo.reverse(self.lat + 0.0002, self.lon, radius_m=1, street_radius_m=150)
            self.assertIsNotNone(result)
            self.assertEqual(result.kind, "street")
            self.assertEqual(result.name, "Test Road")

    def test_reverse_ignores_closer_unnamed_road(self):
        import json

        with BakeGeocoder(self.db_path) as geo:
            roads = [
                (20, "", self.lat + 0.00031),
                (21, "Named Test Road", self.lat + 0.00035),
            ]
            for osm_id, name, road_lat in roads:
                geometry = [
                    [self.lon - 0.001, road_lat],
                    [self.lon + 0.001, road_lat],
                ]
                geo.db.execute(
                    """INSERT INTO roads
                    (osm_id,name,city,geometry,min_lat,max_lat,min_lon,max_lon)
                    VALUES (?,?,'',?,?,?,?,?)""",
                    (osm_id, name, json.dumps(geometry), road_lat, road_lat,
                     self.lon - 0.001, self.lon + 0.001),
                )
            geo.db.commit()

            result = geo.reverse(self.lat + 0.0003, self.lon, radius_m=1, street_radius_m=150)

            self.assertIsNotNone(result)
            self.assertEqual(result.kind, "street")
            self.assertEqual(result.name, "Named Test Road")

    def test_reverse_prefers_nearest_address_or_poi(self):
        with BakeGeocoder(self.db_path) as geo:
            result = geo.reverse(self.lat, self.lon)
            self.assertIsNotNone(result)
            self.assertEqual(result.kind, "house")
            self.assertLessEqual(result.distance_m, 40)

    def test_haversine_zero(self):
        self.assertEqual(haversine_m(self.lat, self.lon, self.lat, self.lon), 0)


if __name__ == "__main__":
    unittest.main()
