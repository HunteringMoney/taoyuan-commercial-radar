import unittest
import json
import tempfile
from pathlib import Path

from shapely.geometry import box

from refresh_pilot import crosscheck_building_points, load_focus, survey_cadastral_precheck, TO_LOCAL
from shapely.geometry import mapping
from shapely.ops import transform


class PublicMapCrosscheckTests(unittest.TestCase):
    def setUp(self):
        footprint = box(121.3126, 24.9961, 121.3127, 24.9962)
        self.osm = {"elements": [{"type": "way", "id": 123, "geometry": [
            {"lon": x, "lat": y} for x, y in footprint.exterior.coords]}]}
        self.candidates = {"targets": [{"source_building_ids": [123]}]}

    def test_each_selected_building_requires_commercial_point_lookup(self):
        calls = []

        def query(_opener, _token, key, **fields):
            calls.append(key)
            if key == "GetSectLandByPoint":
                self.assertIn("x", fields)
                return [{"section": "0004", "parno": "0014-0002"}], "point-hash"
            return [{"zone_name": "商業區"}], "zone-hash"

        result = crosscheck_building_points(self.candidates, self.osm, object(), "test", query)
        self.assertEqual(calls, ["GetSectLandByPoint", "GetUsezoneBySectLand"])
        self.assertEqual(result["checked_building_count"], 1)
        self.assertFalse(result["legal_verification"])
        self.assertNotIn("section", str(result))
        self.assertNotIn("0014", str(result))

    def test_residential_or_mixed_result_stops_refresh(self):
        def query(_opener, _token, key, **_fields):
            if key == "GetSectLandByPoint":
                return [{"section": "0004", "parno": "0014-0002"}], "point-hash"
            return [{"zone_name": "商業區"}, {"zone_name": "住宅區"}], "zone-hash"

        with self.assertRaisesRegex(ValueError, "not wholly commercial"):
            crosscheck_building_points(self.candidates, self.osm, object(), "test", query)

    def test_genuine_zero_candidate_refresh_can_succeed(self):
        def query(*_args, **_kwargs):
            self.fail("No point lookups should run for zero candidates")

        result = crosscheck_building_points({"targets": []}, self.osm, object(), "test", query)
        self.assertEqual(result["checked_building_count"], 0)
        self.assertEqual(result["status"], "no_selected_buildings")

    def test_cadastral_precheck_counts_only_wholly_commercial_contained_parcels(self):
        core = box(121.312, 24.996, 121.313, 24.997)
        parcel = box(121.3122, 24.9962, 121.3123, 24.9963)
        plan = {"features": [{"geometry": mapping(core), "properties": {}}]}
        def query(_opener, _token, key, **fields):
            if key == "getlandlistbygeometry":
                return [{"DistName": "桃園區", "SecNo": "0004", "LandNo": "1-2"},
                        {"DistName": "桃園區", "SecNo": "0004", "LandNo": "1-3"}], "hash"
            if key == "GetUsezoneBySectLand":
                return [{"zone_name": "商業區" if fields["land"] == "00010002" else "住宅區"}], "hash"
            return [{"section": "0004", "parno": "0001-0002",
                     "wktcadas": transform(TO_LOCAL.transform, parcel).wkt}], "hash"
        survey_cadastral_precheck(plan, object(), "test", query)
        result = plan["features"][0]["properties"]["cadastral_precheck"]
        self.assertEqual(result["parcel_intersection_count"], 2)
        self.assertEqual(result["checked_parcel_count"], 2)
        self.assertEqual(result["contained_commercial_count"], 1)
        self.assertGreater(result["approx_contained_commercial_area_m2"], 0)
        self.assertFalse(result["legal_verification"])
        self.assertNotIn("00010002", str(result))

    def test_townhouse_config_rejects_apartment_profile(self):
        focus = {"profile": "townhouse_first", "building_form_verified": False,
                 "eligible_osm_tags": ["house", "retail"], "min_buildings_per_lead": 1,
                 "search_radius_m": 1500, "roof_footprint_m2_trial_range": [25, 250],
                 "max_known_levels": 4, "max_known_height_m": 18, "min_red_overlap": 0.95}
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "scope.json"
            path.write_text(json.dumps({"development_focus": focus}))
            self.assertEqual(load_focus(path)["profile"], "townhouse_first")
            focus["eligible_osm_tags"].append("apartments")
            path.write_text(json.dumps({"development_focus": focus}))
            with self.assertRaisesRegex(ValueError, "unsupported building tags"):
                load_focus(path)


if __name__ == "__main__":
    unittest.main()
