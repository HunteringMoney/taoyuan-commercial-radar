#!/usr/bin/env python3
"""Build provisional, real-location building-group leads from two source exports.

Inputs are a live municipal zoning query and an OSM Overpass export. This does
not certify the current legal plan, cadastral site, age, or developability.
"""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path

from shapely.geometry import Point, Polygon, mapping, shape
from shapely.ops import unary_union

from candidate_discovery import discover, xy_to_meters

MUNICIPAL_URL = "https://urbandatasrv.tycg.gov.tw/server/rest/services/TY_UPGIS/TYMap_SDE/MapServer/2"
OSM_URL = "https://www.openstreetmap.org/copyright"
HOUSE_LIKE_TAGS = {"house", "terrace", "detached", "semidetached_house"}
POSSIBLE_SHOPHOUSE_TAGS = {"yes", "retail", "residential"}
ALLOWED_BUILDING_TAGS = HOUSE_LIKE_TAGS | POSSIBLE_SHOPHOUSE_TAGS
MIN_ROOF_M2 = 25
MAX_ROOF_M2 = 250


def plan_survey_blocks(zones, leads):
    """Group leads by municipal commercial polygon for an ordered field visit.

    The point and walk radius are navigation guides, not cadastral or legal blocks.
    Municipal polygons are used only in memory to group leads, never published
    while reuse rights remain unresolved. Only areas containing a screened lead
    are recommended; data-poor areas
    must not be presented as lower quality development opportunities.
    """
    groups = {}
    for lead in leads:
        point = Point(lead["longitude"], lead["latitude"])
        containing = [(i, shape(zone["geometry"])) for i, zone in enumerate(zones)
                      if shape(zone["geometry"]).covers(point)]
        if not containing:
            raise ValueError("Survey lead is outside municipal commercial geometry")
        index, zone = min(containing, key=lambda item: item[1].area)
        groups.setdefault(index, {"zone": zone, "leads": []})["leads"].append(lead)
    blocks = []
    for group in groups.values():
        members = group["leads"]
        lead = min(members, key=lambda item: item["id"])
        tags = [entry for member in members for entry in member["building_tag_evidence"]]
        explicit_house = any(t["building"] in HOUSE_LIKE_TAGS for t in tags)
        known_lowrise = any(t.get("building:levels") is not None for t in tags)
        evidence_band = "OSM 明確標示住宅型態" if explicit_house else (
            "OSM 有低樓層標記" if known_lowrise else "僅有小型建物輪廓")
        # Evidence completeness orders the walk list; it is not a development score.
        priority = 0 if explicit_house else (1 if known_lowrise else 2)
        canonical = json.dumps(mapping(group["zone"]), sort_keys=True)
        block_id = "walk-" + hashlib.sha256(canonical.encode()).hexdigest()[:10]
        blocks.append({"type": "Feature", "geometry": mapping(Point(lead["longitude"], lead["latitude"])), "properties": {
            "id": block_id, "status": "field_survey_area_pending_plan_and_form_review",
            "source": MUNICIPAL_URL, "boundary_basis": "navigation_circle_around_screened_lead_not_zoning_boundary",
            "visit_radius_m": 100,
            "legal_zone_verified": False, "building_form_verified": False,
            "priority_basis": evidence_band, "priority_order": priority,
            "lead_count": len(members), "lead_ids": sorted(m["id"] for m in members),
            "building_footprint_count": sum(m["building_footprint_count"] for m in members),
            "latitude": lead["latitude"], "longitude": lead["longitude"],
            "field_checklist": ["現場確認是否為連續透天或街屋", "確認實際出入口與臨路條件",
                                "逐筆核對地號及最新都市計畫分區", "記錄空屋、使用現況與可整合性"],
            "disclaimer": "100 公尺走訪圈可能含非商業區；僅查市府圖台商業區，非地籍基地或開發認證"}})
    blocks.sort(key=lambda f: (f["properties"]["priority_order"],
                               -f["properties"]["lead_count"], f["properties"]["id"]))
    for rank, block in enumerate(blocks, 1):
        block["properties"]["visit_order"] = rank
    return {"type": "FeatureCollection", "features": blocks}


def build(zoning, parcel, osm, red_scope, radius_m=1500, min_buildings=1,
          min_roof_m2=MIN_ROOF_M2, max_roof_m2=MAX_ROOF_M2,
          max_known_levels=4, max_known_height_m=18, min_red_overlap=0.95,
          allowed_building_tags=None):
    allowed_building_tags = set(ALLOWED_BUILDING_TAGS if allowed_building_tags is None else allowed_building_tags)
    if len(parcel.get("features", [])) != 1:
        raise ValueError("Expected exactly one official cadastral anchor polygon")
    if not red_scope.get("features"):
        raise ValueError("Calibrated red screenshot scope is required")
    if any(f.get("properties", {}).get("verified_zoning_geometry") is not False
           for f in red_scope["features"]):
        raise ValueError("Red screenshot scope must remain a draft, not verified zoning")
    red_mask = unary_union([shape(f["geometry"]) for f in red_scope["features"]])
    anchor = shape(parcel["features"][0]["geometry"]).centroid
    if parcel["features"][0].get("properties", {}).get("LANDNO8") != "00550001":
        raise ValueError("Anchor parcel identifier mismatch")
    local_circle = xy_to_meters(anchor).buffer(radius_m)
    zones = []
    for feat in zoning.get("features", []):
        props = feat.get("properties") or {}
        if props.get("LANDUSE") != "商業區":
            continue
        geom = shape(feat["geometry"])
        if geom.is_valid and xy_to_meters(geom).intersects(local_circle):
            zones.append({"type": "Feature", "properties": {
                "使用分區": "商業區", "source_url": MUNICIPAL_URL,
                "zoning_status": "pending_plan_version_and_visual_crosscheck",
                "verified_zoning_geometry": False}, "geometry": mapping(geom)})
    if not zones:
        raise ValueError("No municipal commercial polygons by the anchor")
    boundary = unary_union([shape(f["geometry"]) for f in zones])
    buildings = []
    building_tags = {}
    for element in osm.get("elements", []):
        if element.get("type") != "way":
            continue
        tags = element.get("tags") or {}
        building_type = tags.get("building")
        if building_type not in allowed_building_tags:
            continue
        levels = tags.get("building:levels")
        if levels is not None:
            try:
                if float(levels) > max_known_levels or float(levels) <= 0:
                    continue
            except (TypeError, ValueError):
                # Unknown level formats cannot establish a low-rise lead.
                continue
        if tags.get("height"):
            try:
                height = float(str(tags["height"]).removesuffix("m").strip())
                if height > max_known_height_m or height <= 0:
                    continue
            except (TypeError, ValueError):
                continue
        if tags.get("building:part") == "yes":
            continue
        vertices = [(p["lon"], p["lat"]) for p in element.get("geometry", [])]
        if len(vertices) < 4 or vertices[0] != vertices[-1]:
            continue
        geom = Polygon(vertices)
        if not geom.is_valid or geom.area <= 0:
            continue
        roof_m2 = xy_to_meters(geom).area
        if not min_roof_m2 <= roof_m2 <= max_roof_m2:
            continue
        if not local_circle.covers(xy_to_meters(geom)) or not boundary.covers(geom):
            continue
        # Anti-aliased map edges and a few-metre registration error can leave
        # thin strips outside the red raster. Require at least 95% red overlap;
        # the whole footprint must still be within the municipal commercial zone.
        if geom.intersection(red_mask).area / geom.area < min_red_overlap:
            continue
        buildings.append({"type": "Feature", "properties": {"osm_id": element["id"]}, "geometry": mapping(geom)})
        building_tags[element["id"]] = {"building": building_type, "building:levels": levels}
    leads = discover(zones, buildings, min_buildings=min_buildings, zoning_verified=False)
    for lead in leads:
        if lead["source_building_ids"]:
            lead["id"] = "scout-osm-" + str(min(lead["source_building_ids"]))
        lead["screening_profile"] = "townhouse_first"
        lead["building_form_verified"] = False
        lead["building_form_status"] = "透天或街屋型態待查"
        lead["building_tag_evidence"] = [{"osm_id": identifier, **building_tags[identifier]}
                                         for identifier in lead["source_building_ids"]]
        tags = lead["building_tag_evidence"]
        lead["explicit_house_count"] = sum(t["building"] in HOUSE_LIKE_TAGS for t in tags)
        lead["known_lowrise_count"] = sum(t.get("building:levels") is not None for t in tags)
        lead["adjacent_group"] = len(tags) >= 2
        lead["evidence_status"] = "相鄰建物群待查" if lead["adjacent_group"] else "單棟線索待查"
        lead["reason"] = "小型非公寓建物輪廓；需現勘確認是否為透天或街屋，以及地籍、屋齡與道路條件"
        lead["maps_url"] = "https://www.openstreetmap.org/?mlat={latitude}&mlon={longitude}#map=18/{latitude}/{longitude}".format(**lead)
        lead["building_source"] = "OpenStreetMap contributors (ODbL)"
        lead["building_source_url"] = OSM_URL
        lead["parcel_no"] = None
        lead["building_age"] = None
        lead["legal_zone_verified"] = False
    scope = {"type": "FeatureCollection", "features": zones}
    report = {"generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
              "status": "provisional_real_location_leads_pending_verification",
              "anchor_source": MUNICIPAL_URL.replace("/2", "/1"),
              "anchor_parcel": "桃園段中南小段 55-1",
              "anchor_centroid": [round(anchor.x, 8), round(anchor.y, 8)],
              "pilot_radius_m": radius_m, "municipal_source": MUNICIPAL_URL,
              "screening_profile": "townhouse_first",
              "building_form_rule": f"OSM {','.join(sorted(allowed_building_tags))}; {min_roof_m2}-{max_roof_m2} m2 roof footprint; no known >{max_known_levels} levels or >{max_known_height_m} m height; shape unverified",
              "osm_source": OSM_URL, "osm_ways_in_export": len(osm.get("elements", [])),
              "commercial_polygons_selected": len(zones),
              "red_scope_rule": f"at least {min_red_overlap:.0%} footprint overlap; 100% inside municipal commercial polygon",
              "buildings_wholly_inside_commercial_and_radius": len(buildings),
              "candidate_count": len(leads), "targets": leads,
              "survey_blocks": plan_survey_blocks(zones, leads),
              "pending": ["Independent review of the seven screenshot control points", "Official plan effective version and zoning crosscheck", "Cadastral boundaries for each group", "Field review"]}
    return scope, report


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--zoning", required=True)
    p.add_argument("--parcel", required=True)
    p.add_argument("--osm", required=True)
    p.add_argument("--red-scope", required=True)
    p.add_argument("--scope-output", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--radius-m", type=float, default=350)
    p.add_argument("--min-buildings", type=int, default=3)
    a = p.parse_args()
    inputs = [json.loads(Path(x).read_text(encoding="utf-8")) for x in (a.zoning, a.parcel, a.osm, a.red_scope)]
    scope, report = build(*inputs, radius_m=a.radius_m, min_buildings=a.min_buildings)
    Path(a.scope_output).parent.mkdir(parents=True, exist_ok=True)
    Path(a.output).parent.mkdir(parents=True, exist_ok=True)
    Path(a.scope_output).write_text(json.dumps(scope, ensure_ascii=False, indent=2), encoding="utf-8")
    Path(a.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("commercial_polygons_selected", "buildings_wholly_inside_commercial_and_radius", "candidate_count")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
