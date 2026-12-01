"""Plan provisional road-bounded walks from OSM roads and map zoning checks.

Published polygons come only from OSM road centerlines. Municipal zoning and
the registered screenshot are used in memory as conservative screening masks;
neither is copied into the public plan or treated as a legal boundary.
"""
import hashlib
import math

from pyproj import Transformer
from shapely.geometry import LineString, Point, box, mapping, shape
from shapely.ops import polygonize, transform, unary_union
from shapely.strtree import STRtree

TO_METERS = Transformer.from_crs(4326, 3826, always_xy=True)
TO_LONLAT = Transformer.from_crs(3826, 4326, always_xy=True)
ROAD_TAGS = {"residential", "living_street", "service", "unclassified",
             "tertiary", "secondary", "primary", "pedestrian"}
MAX_STOPS = 5


def metric(geometry):
    return transform(TO_METERS.transform, geometry)


def build_road_survey(zoning, red_scope, buildings, roads, leads, anchor,
                      max_stops=MAX_STOPS):
    if not 1 <= max_stops <= 5:
        raise ValueError("Visit plan must contain at most five stops")
    anchor_m = metric(anchor)
    city_zone = unary_union([metric(shape(f["geometry"])) for f in zoning["features"]
                             if f.get("properties", {}).get("LANDUSE") == "商業區"])
    excluded_zones = unary_union([metric(shape(f["geometry"])) for f in zoning["features"]
                                  if f.get("properties", {}).get("LANDUSE") not in (None, "商業區")])
    safe_city_zone = city_zone.difference(excluded_zones).buffer(-1)
    red_mask = unary_union([metric(shape(f["geometry"])) for f in red_scope["features"]])
    if city_zone.is_empty or red_mask.is_empty:
        raise ValueError("Commercial and registered red masks are required")
    lines = []
    for way in roads.get("elements", []):
        if way.get("type") != "way" or (way.get("tags") or {}).get("highway") not in ROAD_TAGS:
            continue
        coordinates = [(p["lon"], p["lat"]) for p in way.get("geometry", [])]
        if len(coordinates) > 1:
            line = metric(LineString(coordinates))
            if line.is_valid and line.length > 1:
                lines.append(line)
    if len(lines) < 50:
        raise ValueError("OSM road network too sparse for block planning")
    # Close the line network for polygonization, but never recommend a face
    # touching this artificial query boundary.
    extent = box(anchor_m.x - 1550, anchor_m.y - 1550,
                 anchor_m.x + 1550, anchor_m.y + 1550)
    faces = list(polygonize(unary_union(lines + [extent.boundary])))
    if len(faces) < 20:
        raise ValueError("OSM road network did not form sufficient blocks")
    building_points, building_highrise = [], []
    for way in buildings.get("elements", []):
        tags = way.get("tags") or {}
        if way.get("type") != "way" or not tags.get("building"):
            continue
        try:
            outline = metric(shape({"type": "Polygon", "coordinates": [[
                [p["lon"], p["lat"]] for p in way["geometry"]]]}))
            if not outline.is_valid or outline.area <= 0:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        def exceeds_or_unknown(raw, limit):
            if not raw:
                return False
            try:
                value = float(str(raw).removesuffix("m").strip())
                return not math.isfinite(value) or value > limit
            except ValueError:
                return True  # An unreadable tag must not create a clean block.
        building_points.append(outline.representative_point())
        building_highrise.append(tags["building"] == "apartments" or
                                 exceeds_or_unknown(tags.get("building:levels"), 4) or
                                 exceeds_or_unknown(tags.get("height"), 18))
    building_tree = STRtree(building_points) if building_points else None
    lead_points = [(lead, metric(Point(lead["longitude"], lead["latitude"]))) for lead in leads]
    eligible = []
    for face in faces:
        if not 400 <= face.area <= 30000 or face.intersects(extent.boundary):
            continue
        core = face.buffer(-10)
        if core.is_empty or core.area < 50:
            continue
        commercial_share = core.intersection(city_zone).area / core.area
        red_share = core.intersection(red_mask).area / core.area
        # Publish the independent OSM inset only if it is wholly within both masks.
        # Never publish the outer road face or a piece of the municipal geometry.
        if not safe_city_zone.covers(core) or not red_mask.covers(core):
            continue
        core_point = core.representative_point()
        if core_point.is_empty:
            continue
        members = [lead for lead, point in lead_points if core.covers(point)]
        indexes = [int(i) for i in building_tree.query(face) if face.covers(building_points[int(i)])] if building_tree else []
        highrise_count = sum(building_highrise[i] for i in indexes)
        face_lonlat = transform(TO_LONLAT.transform, core)
        center_lonlat = transform(TO_LONLAT.transform, core_point)
        feature = {"type": "Feature", "geometry": mapping(face_lonlat), "properties": {
            "id": "road-" + hashlib.sha256(face.wkb).hexdigest()[:12],
            "status": "road_walk_pending_field_and_plan_review",
            "boundary_basis": "osm_road_inset_fully_screened_not_cadastral_or_legal_boundary",
            "source": "https://www.openstreetmap.org/copyright",
            "legal_zone_verified": False, "building_form_verified": False,
            "municipal_map_core_overlap": 1.0,
            "red_draft_core_overlap": 1.0,
            "screened_geometry_rule": "whole_osm_inset_inside_commercial_with_1m_margin_and_red_mask",
            "approx_road_block_area_m2": round(face.area, 1),
            "approx_commercial_core_area_m2": round(core.area, 1),
            "land_screening_basis": "road_block_and_municipal_commercial_core_not_parcel_area",
            "known_apartment_or_highrise_count": highrise_count,
            "osm_building_count": len(indexes),
            "lead_ids": sorted(lead["id"] for lead in members),
            "lead_count": len(members),
            "adjacent_group_count": sum(bool(lead.get("adjacent_group")) for lead in members),
            "screened_footprint_count": sum(lead.get("building_footprint_count", 1) for lead in members),
            "explicit_house_count": sum(lead.get("explicit_house_count", 0) for lead in members),
            "known_lowrise_count": sum(lead.get("known_lowrise_count", 0) for lead in members),
            "longitude": round(center_lonlat.x, 7), "latitude": round(center_lonlat.y, 7),
            "field_checklist": ["沿街確認透天或街屋是否連續", "確認實際出入口與臨路",
                                "核對商業區邊界及地號", "記錄是否值得二次調查"],
            "disclaimer": "OSM 道路內縮且整片通過商業區與紅區篩選的走訪草圖，非官方街廓、法定分區、地籍基地或開發認證"}}
        eligible.append((feature, core_point))
    excluded_highrise_faces = sum(item[0]["properties"]["known_apartment_or_highrise_count"] > 0
                                 for item in eligible)
    land_candidates = [item for item in eligible if item[0]["properties"]["known_apartment_or_highrise_count"] == 0]
    # Rank by zoning coverage and usable screening core; building data is supplementary.
    land_candidates.sort(key=lambda item: (-item[0]["properties"]["municipal_map_core_overlap"],
                                           -item[0]["properties"]["red_draft_core_overlap"],
                                           -item[0]["properties"]["approx_commercial_core_area_m2"],
                                           item[1].distance(anchor_m)))
    selected = []
    for item in land_candidates:
        if len(selected) >= max_stops:
            break
        if all(item[1].distance(other[1]) >= 180 for other in selected):
            selected.append(item)
    for rank, (feature, _) in enumerate(selected, 1):
        props = feature["properties"]
        props["visit_order"] = rank
        props["visit_type"] = "screened_building_lead" if props["lead_count"] else "data_gap_sample"
        props["priority_basis"] = "土地優先：商業區圖台與紅區草稿覆蓋、街廓核心面積；實際地籍與整合條件待查"
    return {"type": "FeatureCollection", "features": [feature for feature, _ in selected],
            "license": "ODbL; © OpenStreetMap contributors",
            "license_url": "https://www.openstreetmap.org/copyright",
            "diagnostic": {"road_way_count": len(lines), "road_face_count": len(faces),
                           "commercial_red_core_faces": len(eligible),
                           "evidence_faces": sum(bool(item[0]["properties"]["lead_count"]) for item in land_candidates),
                           "land_candidate_faces": len(land_candidates),
                           "excluded_highrise_faces": excluded_highrise_faces,
                           "selected_stops": len(selected),
                           "sampling_rule": "10 m road-edge inset; entire inset inside commercial mask with 1 m margin and entire red draft; no official geometry published"}}
