#!/usr/bin/env python3
"""Publish only provisional lead JSON and refresh status to GitHub Pages docs.

Never writes docs/targets.json or marks a lead as a verified development site.
"""
import argparse
import json
from pathlib import Path
from shapely.geometry import shape


def sync(result_path, report_path, docs_dir):
    docs = Path(docs_dir)
    docs.mkdir(parents=True, exist_ok=True)
    report_file = Path(report_path)
    report = json.loads(report_file.read_text(encoding="utf-8")) if report_file.exists() else {
        "status": "failed_closed", "error": "pilot refresh did not produce a report", "checked_at": None}
    status = {"checked_at": report.get("checked_at"), "status": report.get("status"),
              "candidate_count": report.get("candidate_count"),
              "visit_stop_count": report.get("visit_stop_count"),
              "official_verified_targets": 0, "error": report.get("error")}
    existing = docs / "pilot_scout_candidates.json"
    if existing.exists():
        try:
            status["last_candidate_generated_at"] = json.loads(existing.read_text(encoding="utf-8")).get("generated_at")
        except (ValueError, OSError):
            status["last_candidate_generated_at"] = None
    if report.get("status") == "provisional_candidates_updated":
        candidate_file = Path(result_path)
        if not candidate_file.exists():
            raise ValueError("Successful refresh has no candidate output")
        data = json.loads(candidate_file.read_text(encoding="utf-8"))
        leads = data.get("targets")
        if not isinstance(leads, list) or data.get("candidate_count") != len(leads):
            raise ValueError("Candidate count mismatch")
        if data.get("status") != "provisional_real_location_leads_pending_verification":
            raise ValueError("Candidate output has wrong verification state")
        if data.get("screening_profile") != "townhouse_first":
            raise ValueError("Candidate output is not from townhouse-first screening")
        for lead in leads:
            if lead.get("legal_zone_verified") is not False or lead.get("parcel_no") is not None or lead.get("building_age") is not None:
                raise ValueError("Candidate wrongly claims legal zoning, parcel, or age")
            if lead.get("status") != "pending_official_zoning_and_field_review":
                raise ValueError("Candidate is missing pending-review status")
            if lead.get("screening_profile") != "townhouse_first" or lead.get("building_form_verified") is not False:
                raise ValueError("Candidate wrongly claims a verified building form")
            tags = lead.get("building_tag_evidence")
            if not isinstance(tags, list) or not tags or any(
                    entry.get("building") not in {"house", "terrace", "detached", "semidetached_house", "yes", "retail"}
                    for entry in tags):
                raise ValueError("Candidate has excluded or missing building tags")
        blocks = data.get("survey_blocks")
        if not isinstance(blocks, dict) or blocks.get("type") != "FeatureCollection" or not isinstance(blocks.get("features"), list):
            raise ValueError("Survey block collection missing")
        if len(blocks["features"]) > len(leads):
            raise ValueError("More recommended blocks than screened leads")
        lead_ids = {lead["id"] for lead in leads}
        seen = set()
        for rank, block in enumerate(blocks["features"], 1):
            props = block.get("properties") or {}
            members = props.get("lead_ids")
            geom = block.get("geometry") or {}
            if block.get("type") != "Feature" or geom.get("type") != "Point" or props.get("visit_order") != rank:
                raise ValueError("Survey block geometry or visit order missing")
            if (geom.get("coordinates") != [props.get("longitude"), props.get("latitude")]
                    or props.get("visit_radius_m") != 100
                    or props.get("boundary_basis") != "navigation_circle_around_screened_lead_not_zoning_boundary"):
                raise ValueError("Survey block is not a limited navigation circle")
            if props.get("status") != "field_survey_area_pending_plan_and_form_review" or props.get("legal_zone_verified") is not False or props.get("building_form_verified") is not False:
                raise ValueError("Survey block wrongly claims verification")
            if not isinstance(members, list) or not members or not set(members) <= lead_ids or seen.intersection(members):
                raise ValueError("Survey block references missing or duplicate leads")
            seen.update(members)
        if seen != lead_ids:
            raise ValueError("Not all screened leads have a survey block")
        road_plan = data.get("road_survey") or {}
        road_stops = road_plan.get("features")
        if (road_plan.get("type") != "FeatureCollection" or road_plan.get("license") != "ODbL; © OpenStreetMap contributors"
                or not isinstance(road_stops, list) or not 0 <= len(road_stops) <= 5):
            raise ValueError("Road-bounded visit plan missing or invalid")
        point_check = data.get("road_survey_point_crosscheck") or {}
        if point_check.get("checked_block_count") != len(road_stops) or point_check.get("legal_verification") is not False:
            raise ValueError("Road visit points lack public map crosscheck")
        for rank, stop in enumerate(road_stops, 1):
            props = stop.get("properties") or {}
            geom = shape(stop.get("geometry"))
            if geom.is_empty or not geom.is_valid or geom.geom_type not in ("Polygon", "MultiPolygon"):
                raise ValueError("Road visit polygon invalid")
            if (props.get("visit_order") != rank or props.get("status") != "road_walk_pending_field_and_plan_review"
                    or props.get("boundary_basis") != "osm_road_inset_fully_screened_not_cadastral_or_legal_boundary"
                    or props.get("source") != "https://www.openstreetmap.org/copyright"):
                raise ValueError("Road visit source or order invalid")
            if props.get("legal_zone_verified") is not False or props.get("building_form_verified") is not False:
                raise ValueError("Road visit wrongly claims verification")
            if props.get("visit_type") not in {"screened_building_lead", "data_gap_sample"}:
                raise ValueError("Road visit type invalid")
            if (props.get("municipal_map_core_overlap") != 1 or props.get("red_draft_core_overlap") != 1
                    or props.get("screened_geometry_rule") != "whole_osm_inset_inside_commercial_with_1m_margin_and_red_mask"):
                raise ValueError("Road visit crosses excluded zone")
            if not set(props.get("lead_ids") or []) <= lead_ids:
                raise ValueError("Road visit references unknown building lead")
        existing.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        status["last_candidate_generated_at"] = data.get("generated_at")
    (docs / "pilot_refresh_status.json").write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return status


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--result", required=True)
    p.add_argument("--report", required=True)
    p.add_argument("--docs", required=True)
    a = p.parse_args()
    print(json.dumps(sync(a.result, a.report, a.docs), ensure_ascii=False))


if __name__ == "__main__":
    main()
