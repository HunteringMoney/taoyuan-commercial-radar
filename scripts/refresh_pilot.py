#!/usr/bin/env python3
"""Refresh provisional Taoyuan pilot leads from public map UI and OSM.

The municipal same-host requests mirror public map lookups. Raw cadastral,
zoning, and OSM geometry stays in memory; the output remains pending review.
"""
import argparse
import datetime as dt
import hashlib
import http.cookiejar
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path

from pyproj import Transformer
from shapely import wkt
from shapely.geometry import Polygon, mapping, shape
from shapely.ops import transform

from pilot_scout import ALLOWED_BUILDING_TAGS, build
from road_survey import build_road_survey

MAP_BASE = "https://urplanning.tycg.gov.tw/gisMap/"
OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://ovp.dresel.systems/api-as/interpreter",
)
PARCEL = {"section": "0002", "land": "00550001"}
TRANSFORM = Transformer.from_crs("EPSG:3826", "EPSG:4326", always_xy=True)
TO_LOCAL = Transformer.from_crs("EPSG:4326", "EPSG:3826", always_xy=True)


def official_session():
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    req = urllib.request.Request(MAP_BASE + "Map.aspx", headers={"User-Agent": "TaoyuanCommercialRadar/0.2", "Accept": "text/html"})
    with opener.open(req, timeout=25) as response:
        page = response.read(2_000_000).decode("utf-8", "replace")
    match = re.search(r'id=["\']hdToken["\'][^>]*value=["\']([^"\']+)', page)
    if not match:
        raise ValueError("Official map request token missing")
    return opener, match.group(1)


def official_query(opener, token, key, **fields):
    data = urllib.parse.urlencode({"key": key, "timeStamp": token, "timeName": "TWFwVG9rZW4=", **fields}).encode()
    req = urllib.request.Request(MAP_BASE + "ajax/datahandler.ashx", data=data, headers={
        "User-Agent": "TaoyuanCommercialRadar/0.2", "Referer": MAP_BASE + "Map.aspx",
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    with opener.open(req, timeout=30) as response:
        raw = response.read(2_000_000)
    result = json.loads(raw)
    if result.get("MSGCODE") != 200 or not result.get("DATA"):
        raise ValueError("Official map query failed: " + key)
    return result["DATA"], hashlib.sha256(raw).hexdigest()


def lonlat(wkt_string):
    geom = transform(TRANSFORM.transform, wkt.loads(wkt_string))
    if not geom.is_valid:
        repaired = geom.buffer(0)
        if geom.area <= 0 or abs(repaired.area - geom.area) / geom.area > 1e-6:
            raise ValueError("Official WKT changed area during topology repair")
        geom = repaired
    if geom.is_empty or not geom.is_valid or geom.geom_type not in ("Polygon", "MultiPolygon"):
        raise ValueError("Invalid official WKT geometry")
    return geom


def fetch_official():
    opener, token = official_session()
    parcel_rows, parcel_hash = official_query(opener, token, "GetRegionBySectLand", sect=PARCEL["section"], land=PARCEL["land"])
    if len(parcel_rows) != 1 or parcel_rows[0].get("section") != PARCEL["section"] or parcel_rows[0].get("parno") != "0055-0001":
        raise ValueError("Official cadastral anchor did not match 55-1")
    parcel_geom = lonlat(parcel_rows[0]["wktcadas"])
    parcel = {"type": "FeatureCollection", "features": [{"type": "Feature",
              "properties": {"LANDNO8": PARCEL["land"], "section": PARCEL["section"]},
              "geometry": mapping(parcel_geom)}]}
    use_rows, use_hash = official_query(opener, token, "GetUsezoneBySectLand", sect=PARCEL["section"], land=PARCEL["land"])
    if not any(row.get("zone_name") == "商業區" for row in use_rows):
        raise ValueError("Official map no longer reports commercial zone at 55-1")
    commercial_rows, commercial_hash = official_query(opener, token, "GetDistSectLandUseByAreaFilter",
        maxArea="1000000", minArea="0", dist="桃園區", sect="", uplanLanduse="商業區")
    if len(commercial_rows) != 1 or not commercial_rows[0].get("ContainWKT"):
        raise ValueError("Official map did not return the commercial distribution geometry")
    geometry = lonlat(commercial_rows[0]["ContainWKT"])
    if not geometry.covers(parcel_geom.centroid):
        raise ValueError("Official commercial distribution does not cover anchor parcel")
    parts = list(geometry.geoms) if geometry.geom_type == "MultiPolygon" else [geometry]
    zones = {"type": "FeatureCollection", "features": [{"type": "Feature",
             "properties": {"LANDUSE": "商業區", "district": "桃園區", "source_method": "official_map_distribution_query"},
             "geometry": mapping(part)} for part in parts]}
    selected = next(row for row in use_rows if row.get("zone_name") == "商業區")
    metadata = {"map_url": MAP_BASE + "Map.aspx", "district": "桃園區", "zone": "商業區",
                "anchor_section": PARCEL["section"], "anchor_land": PARCEL["land"],
                "plan_name": selected.get("urbanzonename"), "plan_reference": selected.get("urban_name"),
                "plan_pdf": selected.get("PDF"), "plan_map": selected.get("PIC"),
                "plan_publish_field": selected.get("publish"),
                "parcel_response_sha256": parcel_hash, "usezone_response_sha256": use_hash,
                "commercial_response_sha256": commercial_hash,
                "commercial_polygon_count": len(parts),
                "legal_verification": "pending_effective_plan_and_reuse_review"}
    return zones, parcel, metadata


def fetch_osm(anchor, radius_m=350):
    lat, lon = anchor.y, anchor.x
    south, north = lat - radius_m / 111000, lat + radius_m / 111000
    west, east = lon - radius_m / 101000, lon + radius_m / 101000
    query = f'[out:json][timeout:45];way["building"]({south:.7f},{west:.7f},{north:.7f},{east:.7f});out geom;'
    errors = []
    for endpoint in OVERPASS_ENDPOINTS:
        try:
            req = urllib.request.Request(endpoint, data=urllib.parse.urlencode({"data": query}).encode(), headers={
                "User-Agent": "TaoyuanCommercialRadar/0.2 (bounded public pilot)", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=65) as response:
                raw = response.read(8_000_000)
            data = json.loads(raw)
            if "elements" not in data or data.get("remark"):
                raise ValueError("OSM building query incomplete or failed")
            if len(data["elements"]) < 20:
                raise ValueError("OSM pilot response unexpectedly small")
            return data, {"endpoint": endpoint, "query": query, "response_sha256": hashlib.sha256(raw).hexdigest(),
                          "osm_timestamp": data.get("osm3s", {}).get("timestamp_osm_base"),
                          "license": "ODbL; © OpenStreetMap contributors", "prior_endpoint_errors": errors}
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            errors.append({"endpoint": endpoint, "error": str(exc)[:160]})
    raise ValueError("All OSM building endpoints failed: " + json.dumps(errors, ensure_ascii=False))


def fetch_osm_roads(anchor, radius_m=1500):
    lat, lon = anchor.y, anchor.x
    south, north = lat - radius_m / 111000, lat + radius_m / 111000
    west, east = lon - radius_m / 101000, lon + radius_m / 101000
    query = (f'[out:json][timeout:45];way["highway"~"^(residential|living_street|service|'
             f'unclassified|tertiary|secondary|primary|pedestrian)$"]'
             f'({south:.7f},{west:.7f},{north:.7f},{east:.7f});out geom;')
    errors = []
    for endpoint in OVERPASS_ENDPOINTS:
        try:
            req = urllib.request.Request(endpoint, data=urllib.parse.urlencode({"data": query}).encode(), headers={
                "User-Agent": "TaoyuanCommercialRadar/0.4 (bounded road pilot)", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=65) as response:
                raw = response.read(8_000_000)
            data = json.loads(raw)
            if "elements" not in data or data.get("remark") or len(data["elements"]) < 50:
                raise ValueError("OSM road query incomplete or unexpectedly small")
            return data, {"endpoint": endpoint, "query": query, "response_sha256": hashlib.sha256(raw).hexdigest(),
                          "osm_timestamp": data.get("osm3s", {}).get("timestamp_osm_base"),
                          "license": "ODbL; © OpenStreetMap contributors", "prior_endpoint_errors": errors}
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            errors.append({"endpoint": endpoint, "error": str(exc)[:160]})
    raise ValueError("All OSM road endpoints failed: " + json.dumps(errors, ensure_ascii=False))


def crosscheck_survey_points(plan, opener=None, token=None, query=official_query):
    if opener is None or token is None:
        opener, token = official_session()
    checks = []
    for block in plan["features"]:
        props = block["properties"]
        x, y = TO_LOCAL.transform(props["longitude"], props["latitude"])
        parcels, point_hash = query(opener, token, "GetSectLandByPoint", x=x, y=y)
        if len(parcels) != 1 or not parcels[0].get("section") or not parcels[0].get("parno"):
            raise ValueError("Survey point did not resolve to one parcel")
        zone_rows, zone_hash = query(opener, token, "GetUsezoneBySectLand",
                                     sect=parcels[0]["section"], land=parcels[0]["parno"].replace("-", ""))
        if not zone_rows or any(row.get("zone_name") != "商業區" for row in zone_rows):
            raise ValueError("Survey point is not commercial on public map")
        checks.append({"block_id": props["id"], "point_lookup_sha256": point_hash,
                       "zoning_lookup_sha256": zone_hash})
    return {"checked_block_count": len(checks), "status": "all_visit_points_commercial_on_public_map",
            "legal_verification": False, "checks": checks}


def survey_cadastral_precheck(plan, opener=None, token=None, query=official_query, limit=6):
    """Bounded per-block cadastral intersection and parcel validation; no raw parcel data published."""
    from shapely.ops import unary_union
    if opener is None or token is None:
        opener, token = official_session()
    for block in plan["features"]:
        props = block["properties"]
        core = transform(TO_LOCAL.transform, shape(block["geometry"]))
        result = {"status": "pending", "parcel_intersection_count": None,
                  "checked_parcel_count": 0, "wholly_commercial_count": 0,
                  "contained_commercial_count": 0, "approx_contained_commercial_area_m2": None,
                  "adjacent_pairs": None, "legal_verification": False,
                  "source": MAP_BASE + "Map.aspx"}
        props["cadastral_precheck"] = result
        try:
            rows, digest = query(opener, token, "getlandlistbygeometry", wkt=core.wkt)
            if not isinstance(rows, list) or not rows:
                raise ValueError("No cadastral intersection list")
            ids = set()
            for row in rows:
                section = str(row.get("SecNo", "")).strip()
                raw = str(row.get("LandNo", "")).strip()
                if row.get("DistName") != "桃園區" or not re.fullmatch(r"\d{4}", section):
                    raise ValueError("Unexpected cadastral section or district")
                parts = raw.split("-")
                if re.fullmatch(r"\d{8}", raw):
                    land = raw
                elif len(parts) == 2 and all(re.fullmatch(r"\d{1,4}", part) for part in parts):
                    land = "".join(part.zfill(4) for part in parts)
                elif re.fullmatch(r"\d{1,4}", raw):
                    land = raw.zfill(4) + "0000"
                else:
                    raise ValueError("Unexpected cadastral land number")
                ids.add((section, land))
            result["parcel_intersection_count"] = len(ids)
            result["intersection_response_sha256"] = digest
            contained = []
            for section, land in sorted(ids)[:limit]:
                zones, _ = query(opener, token, "GetUsezoneBySectLand", sect=section, land=land)
                result["checked_parcel_count"] += 1
                if not zones or any(row.get("zone_name") != "商業區" for row in zones):
                    continue
                result["wholly_commercial_count"] += 1
                parcels, _ = query(opener, token, "GetRegionBySectLand", sect=section, land=land)
                if len(parcels) != 1 or str(parcels[0].get("section")) != section or str(parcels[0].get("parno", "")).replace("-", "") != land:
                    raise ValueError("Cadastral geometry identifier mismatch")
                geom = transform(TO_LOCAL.transform, lonlat(parcels[0]["wktcadas"]))
                if core.covers(geom):
                    contained.append(geom)
            result["contained_commercial_count"] = len(contained)
            result["approx_contained_commercial_area_m2"] = round(unary_union(contained).area, 1) if contained else 0
            result["adjacent_pairs"] = sum(a.boundary.intersection(b.boundary).length > 0.5
                                           for i, a in enumerate(contained) for b in contained[i+1:])
            result["status"] = "complete_map_precheck" if len(ids) <= limit else "partial_map_precheck"
        except (ValueError, OSError, KeyError, TypeError):
            result["status"] = "pending_source_or_schema"
    return plan


def crosscheck_building_points(candidates, osm, opener=None, token=None, query=official_query):
    """Require each selected building's interior point to return commercial zoning.

    This is a second check within the public map, not legal-plan certification.
    It records no parcel identifiers in the published candidate file.
    """
    if opener is None or token is None:
        opener, token = official_session()
    elements = {e["id"]: e for e in osm.get("elements", []) if e.get("type") == "way"}
    checked = []
    zone_cache = {}
    for lead in candidates.get("targets", []):
        for building_id in lead.get("source_building_ids", []):
            element = elements.get(building_id)
            if not element:
                raise ValueError("Selected building is missing from OSM response")
            footprint = Polygon([(p["lon"], p["lat"]) for p in element.get("geometry", [])])
            if footprint.is_empty or not footprint.is_valid or footprint.area <= 0:
                raise ValueError("Selected building has invalid OSM geometry")
            point = footprint.representative_point()
            x, y = TO_LOCAL.transform(point.x, point.y)
            parcels, point_hash = query(opener, token, "GetSectLandByPoint", x=x, y=y)
            if len(parcels) != 1 or not parcels[0].get("section") or not parcels[0].get("parno"):
                raise ValueError("Official point lookup did not return one parcel")
            section = parcels[0]["section"]
            land = parcels[0]["parno"].replace("-", "")
            if (section, land) not in zone_cache:
                zone_cache[(section, land)] = query(opener, token, "GetUsezoneBySectLand", sect=section, land=land)
            zones, zone_hash = zone_cache[(section, land)]
            if not zones or any(row.get("zone_name") != "商業區" for row in zones):
                raise ValueError("Official point lookup is not wholly commercial")
            checked.append({"building_id": building_id, "point_lookup_sha256": point_hash,
                            "zoning_lookup_sha256": zone_hash})
    if not checked and candidates.get("targets"):
        raise ValueError("No selected buildings to crosscheck")
    return {"checked_building_count": len(checked),
            "status": "all_points_commercial_on_public_map" if checked else "no_selected_buildings",
            "legal_verification": False, "checks": checked}


def load_focus(path):
    scope = json.loads(Path(path).read_text(encoding="utf-8"))
    focus = scope.get("development_focus") or {}
    allowed = set(focus.get("eligible_osm_tags") or [])
    if focus.get("profile") != "townhouse_first" or focus.get("building_form_verified") is not False:
        raise ValueError("Pilot focus must remain unverified townhouse-first")
    if not allowed or not allowed <= ALLOWED_BUILDING_TAGS or "apartments" in allowed:
        raise ValueError("Pilot focus includes unsupported building tags")
    if not 1 <= focus.get("min_buildings_per_lead", 0) <= 3:
        raise ValueError("Invalid minimum building count")
    if not 1400 <= focus.get("search_radius_m", 0) <= 1500:
        raise ValueError("Search radius must cover the calibrated screenshot")
    low, high = focus.get("roof_footprint_m2_trial_range", [0, 0])
    if not 20 <= low < high <= 250 or not 1 <= focus.get("max_known_levels", 0) <= 4:
        raise ValueError("Invalid low-rise footprint rule")
    if not 1 <= focus.get("max_known_height_m", 0) <= 18:
        raise ValueError("Invalid building height rule")
    if not 0.95 <= focus.get("min_red_overlap", 0) <= 1:
        raise ValueError("Red scope overlap rule is too permissive")
    return focus


def refresh(red_scope, output, report_path, scope_config="config/pilot_scope.json"):
    status = {"checked_at": dt.datetime.now(dt.timezone.utc).isoformat(),
              "status": "failed_closed", "published_official_targets": 0}
    try:
        focus = load_focus(scope_config)
        zones, parcel, official_meta = fetch_official()
        anchor = shape(parcel["features"][0]["geometry"]).centroid
        osm, osm_meta = fetch_osm(anchor, radius_m=focus["search_radius_m"])
        red = json.loads(Path(red_scope).read_text(encoding="utf-8"))
        _, candidates = build(zones, parcel, osm, red,
                              radius_m=focus["search_radius_m"],
                              min_buildings=focus["min_buildings_per_lead"],
                              min_roof_m2=focus["roof_footprint_m2_trial_range"][0],
                              max_roof_m2=focus["roof_footprint_m2_trial_range"][1],
                              max_known_levels=focus["max_known_levels"],
                              max_known_height_m=focus["max_known_height_m"],
                              min_red_overlap=focus["min_red_overlap"],
                              allowed_building_tags=focus["eligible_osm_tags"])
        candidates["official_point_crosscheck"] = crosscheck_building_points(candidates, osm)
        roads, roads_meta = fetch_osm_roads(anchor, radius_m=focus["search_radius_m"])
        candidates["road_survey"] = build_road_survey(zones, red, osm, roads,
                                                       candidates["targets"], anchor)
        candidates["road_survey_point_crosscheck"] = crosscheck_survey_points(candidates["road_survey"])
        survey_cadastral_precheck(candidates["road_survey"])
        candidates["osm_roads_query"] = roads_meta
        # The scout engine's standalone default points at the direct ArcGIS
        # layer. This refresh used the public city map's same-host queries.
        candidates["anchor_source"] = official_meta["map_url"]
        candidates["municipal_source"] = official_meta["map_url"]
        candidates["official_query"] = official_meta
        candidates["osm_query"] = osm_meta
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        Path(output).write_text(json.dumps(candidates, ensure_ascii=False, indent=2), encoding="utf-8")
        status.update({"status": "provisional_candidates_updated", "candidate_count": candidates["candidate_count"],
                       "visit_stop_count": len(candidates["road_survey"]["features"]),
                       "official_source": official_meta["map_url"], "osm_source": osm_meta["endpoint"]})
        return status
    except Exception as exc:
        status["error"] = str(exc)[:300]
        raise
    finally:
        Path(report_path).parent.mkdir(parents=True, exist_ok=True)
        Path(report_path).write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--red-scope", default="docs/pilot_red_draft.geojson")
    p.add_argument("--scope-config", default="config/pilot_scope.json")
    p.add_argument("--output", required=True)
    p.add_argument("--report", required=True)
    args = p.parse_args()
    print(json.dumps(refresh(args.red_scope, args.output, args.report, args.scope_config), ensure_ascii=False))


if __name__ == "__main__":
    main()
