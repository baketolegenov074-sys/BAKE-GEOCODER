import tempfile
import unittest
from pathlib import Path

from geocoder_engine import BakeGeocoder, haversine_m, normalize_text


class GeocoderEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "test.db"
        BakeGeocoder.create_database(self.db_path)
        with BakeGeocoder(self.db_path) as geo:
            geo.db.execute(
                """INSERT INTO places
                (osm_type,osm_id,kind,name,name_ru,name_kk,address,house_number,street,district,city,lat,lon)
                VALUES ('node',1,'house','','','','Жаныспаева 473','473','Жаныспаева','Нурсат','Шымкент',42.3452,69.6195)"""
            )
            geo.db.execute(
                """INSERT INTO places
                (osm_type,osm_id,kind,name,name_ru,name_kk,address,lat,lon)
                VALUES ('node',2,'poi','Школа 88','','','Шымкент',42.3453,69.6196)"""
            )
            geo.db.commit()

    def tearDown(self):
        self.temp.cleanup()

    def test_normalize_kazakh_and_abbreviations(self):
        self.assertEqual(normalize_text("Мкр. Нұрсат"), "мкр нурсат")

    def test_search_house_number(self):
        with BakeGeocoder(self.db_path) as geo:
            results = geo.search("Жаныспаева 473")
            self.assertTrue(results)
            self.assertEqual(results[0].kind, "house")

    def test_search_poi(self):
        with BakeGeocoder(self.db_path) as geo:
            results = geo.search("Школа 88")
            self.assertTrue(results)
            self.assertEqual(results[0].name, "Школа 88")

    def test_search_original_kazakh_spelling(self):
        with BakeGeocoder(self.db_path) as geo:
            results = geo.search("Нұрсат")
            self.assertTrue(results)
            self.assertEqual(results[0].kind, "house")

    def test_reverse_finds_nearest_street(self):
        with BakeGeocoder(self.db_path) as geo:
            geo.db.execute(
                """INSERT INTO roads
                (osm_id,name,city,geometry,min_lat,max_lat,min_lon,max_lon)
                VALUES (10,'Жаныспаева','Шымкент',
                '[[69.618,42.3452],[69.621,42.3452]]',
                42.3452,42.3452,69.618,69.621)"""
            )
            geo.db.commit()
            result = geo.reverse(42.3454, 69.6195, radius_m=1, street_radius_m=150)
            self.assertIsNotNone(result)
            self.assertEqual(result.kind, "street")
            self.assertEqual(result.name, "Жаныспаева")

    def test_reverse_prefers_nearest_address_or_poi(self):
        with BakeGeocoder(self.db_path) as geo:
            result = geo.reverse(42.3452, 69.6195)
            self.assertIsNotNone(result)
            self.assertEqual(result.kind, "house")
            self.assertLessEqual(result.distance_m, 40)

    def test_haversine_zero(self):
        self.assertEqual(haversine_m(42.0, 69.0, 42.0, 69.0), 0)


if __name__ == "__main__":
    unittest.main()
