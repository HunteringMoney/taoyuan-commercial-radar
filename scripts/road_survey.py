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
        if commercial_share < 0.98 or red_share < 0.95:
            continue
        core_point = core.intersection(city_zone).intersection(red_mask).representative_point()
        if core_point.is_empty:
            continue
        members = [lead for lead, point in lead_points if face.covers(point)]
        indexes = [int(i) for i in building_tree.query(face) if face.covers(building_points[int(i)])] if building_tree else []
        highrise_count = sum(building_highrise[i] for i in indexes)
        face_lonlat = transform(TO_LONLAT.transform, face)
        center_lonlat = transform(TO_LONLAT.transform, core_point)
        feature = {"type": "Feature", "geometry": mapping(face_lonlat), "properties": {
            "id": "road-" + hashlib.sha256(face.wkb).hexdigest()[:12],
            "status": "road_walk_pending_field_and_plan_review",
            "boundary_basis": "osm_road_centerlines_not_cadastral_or_legal_boundary",
            "source": "https://www.openstreetmap.org/copyright",
            "legal_zone_verified": False, "building_form_verified": False,
            "municipal_map_core_overlap": round(commercial_share, 3),
            "red_draft_core_overlap": round(red_share, 3),
            "known_apartment_or_highrise_count": highrise_count,
            "osm_building_count": len(indexes),
            "lead_ids": sorted(lead["id"] for lead in members),
            "lead_count": len(members),
            "longitude": round(center_lonlat.x, 7), "latitude": round(center_lonlat.y, 7),
            "field_checklist": ["沿街確認透天或街屋是否連續", "確認實際出入口與臨路",
                                "核對商業區邊界及地號", "記錄是否值得二次調查"],
            "disclaimer": "OSM 道路圍出的走訪草圖，非官方街廓、法定分區、地籍基地或開發認證"}}
        eligible.append((feature, core_point))
    excluded_highrise_faces = sum(item[0]["properties"]["known_apartment_or_highrise_count"] > 0
                                 for item in eligible)
    evidence = [item for item in eligible if item[0]["properties"]["lead_count"]
                and item[0]["properties"]["known_apartment_or_highrise_count"] == 0]
    evidence.sort(key=lambda item: (-item[0]["properties"]["lead_count"],
                                    item[1].distance(anchor_m)))
    selected = evidence[:max_stops]
    # Sample data-poor commercial cores separately. No OSM building does not
    # mean no townhouse; these stops are explicitly exploratory.
    exploratory = [item for item in eligible if not item[0]["properties"]["lead_count"]
                   and item[0]["properties"]["known_apartment_or_highrise_count"] == 0
                   and 2500 <= metric(shape(item[0]["geometry"])).area <= 20000]
    exploratory.sort(key=lambda item: item[1].distance(anchor_m))
    for item in exploratory:
        if len(selected) >= max_stops:
            break
        if all(item[1].distance(other[1]) >= 180 for other in selected):
            selected.append(item)
    for rank, (feature, _) in enumerate(selected, 1):
        props = feature["properties"]
        props["visit_order"] = rank
        props["visit_type"] = "screened_building_lead" if props["lead_count"] else "data_gap_sample"
        props["priority_basis"] = ("商業區內有待查小型建物輪廓" if props["lead_count"]
                                   else "商業區道路街廓；建物資料不足，抽查補漏")
    return {"type": "FeatureCollection", "features": [feature for feature, _ in selected],
            "license": "ODbL; © OpenStreetMap contributors",
            "license_url": "https://www.openstreetmap.org/copyright",
            "diagnostic": {"road_way_count": len(lines), "road_face_count": len(faces),
                           "commercial_red_core_faces": len(eligible),
                           "evidence_faces": len(evidence),
                           "excluded_highrise_faces": excluded_highrise_faces,
                           "selected_stops": len(selected),
                           "sampling_rule": "10 m road-edge inset; >=98% municipal-map commercial and >=95% registered red draft; no official geometry published"}}
