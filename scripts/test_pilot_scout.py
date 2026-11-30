import unittest

from shapely.geometry import box, mapping, shape

from pilot_scout import build


def feature(geom, props):
    return {"type": "Feature", "geometry": mapping(geom), "properties": props}


def osm_way(identifier, geom, tags=None):
    return {"type": "way", "id": identifier, "tags": tags or {"building": "yes"},
            "geometry": [{"lon": x, "lat": y} for x, y in geom.exterior.coords]}


class PilotScoutTests(unittest.TestCase):
    def test_requires_both_red_screenshot_and_commercial_geometry(self):
        commercial = {"type": "FeatureCollection", "features": [feature(
            box(121.31, 24.99, 121.311, 24.991),
            {"LANDUSE": "商業區", "MUPLAN": "桃園市都市計畫"}), feature(
            box(121.311, 24.99, 121.312, 24.991),
            {"LANDUSE": "住宅區", "MUPLAN": "桃園市都市計畫"})]}
        parcel = {"type": "FeatureCollection", "features": [feature(
            box(121.3101, 24.9901, 121.3102, 24.9902), {"LANDNO8": "00550001"})]}
        red = {"type": "FeatureCollection", "features": [feature(
            box(121.3101, 24.9901, 121.312, 24.9909), {"verified_zoning_geometry": False})]}
        ways = [osm_way(i + 1, box(121.3102 + i * 0.0001, 24.9902,
                                  121.31027 + i * 0.0001, 24.99027)) for i in range(3)]
        ways[1]["tags"] = {"building": "residential"}  # ambiguous use within commercial zoning
        ways.append(osm_way(4, box(121.3112, 24.9902, 121.31127, 24.99027), {"building": "residential"}))  # actual residential zoning
        ways.append(osm_way(5, box(121.3106, 24.99087, 121.31067, 24.99094)))  # mostly outside red
        _, report = build(commercial, parcel, {"elements": ways}, red)
        self.assertEqual(report["candidate_count"], 1)
        lead = report["targets"][0]
        self.assertEqual(lead["source_building_ids"], [1, 2, 3])
        self.assertTrue(lead["adjacent_group"])
        self.assertEqual(lead["explicit_house_count"], 0)
        self.assertEqual(lead["id"], "scout-osm-1")
        self.assertFalse(lead["legal_zone_verified"])
        self.assertIsNone(lead["parcel_no"])
        self.assertIsNone(lead["building_age"])
        blocks = report["survey_blocks"]["features"]
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["properties"]["visit_order"], 1)
        self.assertEqual(blocks[0]["properties"]["lead_ids"], ["scout-osm-1"])
        self.assertFalse(blocks[0]["properties"]["legal_zone_verified"])
        self.assertEqual(blocks[0]["geometry"]["type"], "Point")
        self.assertTrue(box(121.31, 24.99, 121.311, 24.991).covers(shape(blocks[0]["geometry"])))
        self.assertEqual(blocks[0]["properties"]["visit_radius_m"], 100)

    def test_townhouse_profile_excludes_apartment_towers_and_large_roofs(self):
        commercial = {"type": "FeatureCollection", "features": [feature(
            box(121.31, 24.99, 121.314, 24.994), {"LANDUSE": "商業區"})]}
        parcel = {"type": "FeatureCollection", "features": [feature(
            box(121.3101, 24.9901, 121.3102, 24.9902), {"LANDNO8": "00550001"})]}
        red = {"type": "FeatureCollection", "features": [feature(
            box(121.31, 24.99, 121.314, 24.994), {"verified_zoning_geometry": False})]}
        small = box(121.3103, 24.9903, 121.3104, 24.9904)
        large = box(121.3103, 24.9903, 121.3113, 24.9913)
        ways = [osm_way(1, small, {"building": "apartments", "building:levels": "15"}),
                osm_way(2, small, {"building": "yes", "building:levels": "6"}),
                osm_way(3, large, {"building": "yes"}),
                osm_way(4, small, {"building": "retail", "building:levels": "2"})]
        _, report = build(commercial, parcel, {"elements": ways}, red)
        self.assertEqual(report["candidate_count"], 1)
        lead = report["targets"][0]
        self.assertEqual(lead["source_building_ids"], [4])
        self.assertEqual(lead["id"], "scout-osm-4")
        self.assertEqual(lead["screening_profile"], "townhouse_first")
        self.assertFalse(lead["building_form_verified"])
        self.assertEqual(report["survey_blocks"]["features"][0]["properties"]["priority_basis"],
                         "OSM 有低樓層標記")

    def test_no_leads_means_no_recommended_walk_blocks(self):
        commercial = {"type": "FeatureCollection", "features": [feature(
            box(121.31, 24.99, 121.314, 24.994), {"LANDUSE": "商業區"})]}
        parcel = {"type": "FeatureCollection", "features": [feature(
            box(121.3101, 24.9901, 121.3102, 24.9902), {"LANDNO8": "00550001"})]}
        red = {"type": "FeatureCollection", "features": [feature(
            box(121.31, 24.99, 121.314, 24.994), {"verified_zoning_geometry": False})]}
        _, report = build(commercial, parcel, {"elements": []}, red)
        self.assertEqual(report["survey_blocks"]["features"], [])


if __name__ == "__main__":
    unittest.main()
