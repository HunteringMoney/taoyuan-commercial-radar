#!/usr/bin/env python3
"""Build provisional, real-location building-group leads from two source exports.

Inputs are a live municipal zoning query and an OSM Overpass export. This does
not certify the current legal plan, cadastral site, age, or developability.
"""
import argparse
import datetime as dt
import json
from pathlib import Path

from shapely.geometry import Polygon, mapping, shape
from shapely.ops import unary_union

from candidate_discovery import discover, xy_to_meters

MUNICIPAL_URL = "https://urbandatasrv.tycg.gov.tw/server/rest/services/TY_UPGIS/TYMap_SDE/MapServer/2"
OSM_URL = "https://www.openstreetmap.org/copyright"
HOUSE_LIKE_TAGS = {"house", "terrace", "detached", "semidetached_house"}
POSSIBLE_SHOPHOUSE_TAGS = {"yes", "retail"}
ALLOWED_BUILDING_TAGS = HOUSE_LIKE_TAGS | POSSIBLE_SHOPHOUSE_TAGS
MIN_ROOF_M2 = 25
MAX_ROOF_M2 = 250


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
