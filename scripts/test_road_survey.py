import unittest

from shapely.geometry import Point, box, mapping, shape
from shapely.ops import transform

from road_survey import TO_LONLAT, build_road_survey, metric


def collection(geometry, zone=None):
    return {"type": "FeatureCollection", "features": [{"type": "Feature",
        "geometry": mapping(geometry), "properties": {"LANDUSE": zone} if zone else {}}]}


class RoadSurveyTests(unittest.TestCase):
    def setUp(self):
        self.anchor = Point(121.31, 24.99)
        center = metric(self.anchor)
        self.meters = lambda geometry: transform(TO_LONLAT.transform, geometry)
        self.zoning = collection(self.meters(box(center.x-500, center.y-500,
                                                   center.x+500, center.y+500)), "商業區")
        self.red = collection(self.meters(box(center.x-500, center.y-500,
                                                center.x+500, center.y+500)))
        roads = []
        for offset in range(-400, 401, 100):
            for line in ([[(center.x+offset, center.y-400), (center.x+offset, center.y+400)],
                          [(center.x-400, center.y+offset), (center.x+400, center.y+offset)]]):
                coords = [TO_LONLAT.transform(*pair) for pair in line]
                roads.append({"type": "way", "tags": {"highway": "residential"},
                              "geometry": [{"lon": x, "lat": y} for x, y in coords]})
        self.roads = {"elements": roads * 4}  # 72 ways; unique grid still polygonizes.
        lead_point = TO_LONLAT.transform(center.x+50, center.y+50)
        self.leads = [{"id": "scout-osm-1", "longitude": lead_point[0], "latitude": lead_point[1]}]

    def test_road_faces_produce_evidence_and_exploratory_stops(self):
        plan = build_road_survey(self.zoning, self.red, {"elements": []},
                                 self.roads, self.leads, self.anchor)
        self.assertEqual(len(plan["features"]), 5)
        self.assertTrue(all(f["properties"]["approx_commercial_core_area_m2"] > 0
                            for f in plan["features"]))
        self.assertEqual(plan["diagnostic"]["evidence_faces"], 1)
        self.assertTrue(any(f["properties"]["visit_type"] == "data_gap_sample"
                            for f in plan["features"]))
        self.assertTrue(all(f["geometry"]["type"] == "Polygon" and
                            f["properties"]["legal_zone_verified"] is False
                            for f in plan["features"]))

    def test_residential_area_cannot_be_recommended(self):
        self.zoning["features"][0]["properties"]["LANDUSE"] = "住宅區"
        with self.assertRaisesRegex(ValueError, "Commercial and registered red masks"):
            build_road_survey(self.zoning, self.red, {"elements": []},
                              self.roads, self.leads, self.anchor)

    def test_apartment_in_same_road_face_excludes_lead(self):
        center = metric(self.anchor)
        corners = [(center.x+40, center.y+40), (center.x+60, center.y+40),
                   (center.x+60, center.y+60), (center.x+40, center.y+60),
                   (center.x+40, center.y+40)]
        apartment = {"type": "way", "tags": {"building": "apartments"},
                     "geometry": [{"lon": lon, "lat": lat}
                                  for lon, lat in (TO_LONLAT.transform(*p) for p in corners)]}
        plan = build_road_survey(self.zoning, self.red, {"elements": [apartment]},
                                 self.roads, self.leads, self.anchor)
        self.assertEqual(plan["diagnostic"]["excluded_highrise_faces"], 1)
        self.assertFalse(any(f["properties"]["lead_count"] for f in plan["features"]))
        self.assertTrue(all(f["properties"]["known_apartment_or_highrise_count"] == 0
                            for f in plan["features"]))

    def test_road_edge_and_residential_sliver_are_not_published(self):
        center = metric(self.anchor)
        # A thin non-commercial strip inside an otherwise commercial road face.
        strip = box(center.x+11, center.y+20, center.x+12, center.y+80)
        self.zoning["features"].append(collection(self.meters(strip), "住宅區")["features"][0])
        plan = build_road_survey(self.zoning, self.red, {"elements": []},
                                 self.roads, self.leads, self.anchor)
        for feature in plan["features"]:
            geom = metric(shape(feature["geometry"]))
            self.assertFalse(geom.intersects(strip))
            self.assertLess(geom.area, feature["properties"]["approx_road_block_area_m2"])
            self.assertEqual(feature["properties"]["municipal_map_core_overlap"], 1)
        self.assertFalse(any(f["properties"]["lead_count"] for f in plan["features"]))

    def test_sparse_roads_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "too sparse"):
            build_road_survey(self.zoning, self.red, {"elements": []},
                              {"elements": []}, self.leads, self.anchor)


if __name__ == "__main__":
    unittest.main()
