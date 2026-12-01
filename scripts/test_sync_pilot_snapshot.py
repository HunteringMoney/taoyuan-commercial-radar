import json
import tempfile
import unittest
from pathlib import Path

from sync_pilot_snapshot import sync


class SnapshotTests(unittest.TestCase):
    def test_failed_refresh_preserves_last_candidate(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            docs = root / "docs"
            docs.mkdir()
            prior = {"generated_at": "2026-11-27T00:00:00Z", "targets": []}
            (docs / "pilot_scout_candidates.json").write_text(json.dumps(prior))
            report = root / "report.json"
            report.write_text(json.dumps({"status": "failed_closed", "checked_at": "2026-11-28T00:00:00Z", "error": "source unavailable"}))
            status = sync(root / "missing.json", report, docs)
            self.assertEqual(json.loads((docs / "pilot_scout_candidates.json").read_text()), prior)
            self.assertEqual(status["last_candidate_generated_at"], prior["generated_at"])
            self.assertEqual(status["status"], "failed_closed")

    def test_unverified_lead_is_saved_but_verified_claim_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            docs = root / "docs"
            report = root / "report.json"
            report.write_text(json.dumps({"status": "provisional_candidates_updated", "checked_at": "2026-11-28T00:00:00Z", "candidate_count": 1}))
            output = root / "candidates.json"
            lead = {"id": "scout-osm-123", "status": "pending_official_zoning_and_field_review", "legal_zone_verified": False,
                    "parcel_no": None, "building_age": None, "screening_profile": "townhouse_first",
                    "building_form_verified": False,
                    "building_tag_evidence": [{"osm_id": 123, "building": "yes", "building:levels": None}]}
            block = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [121, 24]},
                     "properties": {"visit_order": 1, "lead_ids": [lead["id"]],
                                    "longitude": 121, "latitude": 24, "visit_radius_m": 100,
                                    "boundary_basis": "navigation_circle_around_screened_lead_not_zoning_boundary",
                                    "status": "field_survey_area_pending_plan_and_form_review",
                                    "legal_zone_verified": False, "building_form_verified": False}}
            data = {"status": "provisional_real_location_leads_pending_verification", "screening_profile": "townhouse_first",
                    "generated_at": "2026-11-28T00:00:00Z", "candidate_count": 1, "targets": [lead],
                    "survey_blocks": {"type": "FeatureCollection", "features": [block]},
                    "road_survey_point_crosscheck": {"checked_block_count": 1, "legal_verification": False},
                    "road_survey": {"type": "FeatureCollection", "license": "ODbL; © OpenStreetMap contributors", "features": [{"type": "Feature",
                        "geometry": {"type": "Polygon", "coordinates": [[[121, 24], [121.001, 24], [121.001, 24.001], [121, 24]]]},
                        "properties": {"visit_order": 1, "status": "road_walk_pending_field_and_plan_review",
                            "boundary_basis": "osm_road_inset_fully_screened_not_cadastral_or_legal_boundary",
                            "source": "https://www.openstreetmap.org/copyright",
                            "legal_zone_verified": False, "building_form_verified": False,
                            "visit_type": "screened_building_lead", "municipal_map_core_overlap": 1,
                            "screened_geometry_rule": "whole_osm_inset_inside_commercial_with_1m_margin_and_red_mask",
                            "red_draft_core_overlap": 1, "lead_ids": [lead["id"]]} }]}}
            output.write_text(json.dumps(data))
            sync(output, report, docs)
            self.assertEqual(json.loads((docs / "pilot_scout_candidates.json").read_text())["targets"], [lead])
            lead["legal_zone_verified"] = True
            output.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                sync(output, report, docs)
            lead["legal_zone_verified"] = False
            lead["building_tag_evidence"][0]["building"] = "apartments"
            output.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "excluded or missing building tags"):
                sync(output, report, docs)
            lead["building_tag_evidence"][0]["building"] = "yes"
            block["properties"]["legal_zone_verified"] = True
            output.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "wrongly claims verification"):
                sync(output, report, docs)
            block["properties"]["legal_zone_verified"] = False
            data["road_survey"]["features"][0]["properties"]["municipal_map_core_overlap"] = 0.5
            output.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "crosses excluded zone"):
                sync(output, report, docs)


if __name__ == "__main__":
    unittest.main()
