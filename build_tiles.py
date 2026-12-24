#!/usr/bin/env python3
"""Cut an OSM extract into small street tiles for the V60 launcher.

Each tile is Overpass-compatible JSON ({"elements": [...]}, ways with "geometry" and filtered "tags",
nodes with "lat"/"lon"/"tags"), so the launcher can parse it with the same code as an Overpass answer.
Ways are written into every tile they pass through, with their full geometry.

Ground areas (forest, water, meadow, farmland, built-up land) are written as compact pieces clipped to the
tile: {"type":"area","id":osm id,"k":kind,"g":[lat,lon,dlat,dlon,...]} in 1e-5 degrees, first point absolute,
then deltas. Buildings of a tile are one {"type":"bldgs","id":tile,"g":[n,h,x,y,dx,dy,...,n,h,...]}: per building
the point count n, height h in metres, first point relative to the previous building's first point (the first one
to the tile's south-west corner), then deltas; all in 1e-5 degrees, x = lat, y = lon. Rivers, streams and tree rows
are {"type":"line","id":..,"k":"R"|"S"|"T","w":width,"g":[..]}, single trees one {"type":"trees","id":tile,"g":[..]}, street lamps
likewise {"type":"lamps",..}; roadside barriers are lines with k N (noise barrier), G (guard rail), M (wall), H (hedge)
and w = height; tram tracks k Y (w = gauge) and cycle paths k C (w = width) carry "p":6, their g is in 1e-6 degrees;
{"type":"dem",..} holds the terrain heights, see dem.py
per tile. None of them carry "geometry", so launchers older than the ground colouring skip them unread.

Usage: build_tiles.py <extract.osm.pbf> <output dir>
"""
import hashlib
import json
import math
import os
import sys
import time
from collections import defaultdict

from dem import Terrain


LAT_STEP = 0.02   # ~2.2 km
LON_STEP = 0.03   # ~2.2 km at 48° N
HIGHWAYS = {"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential",
            "living_street", "service", "motorway_link", "trunk_link", "primary_link", "secondary_link",
            "tertiary_link"}
SKIP_SERVICE = {"driveway", "parking_aisle", "drive-through", "emergency_access", "alley"}
WAY_TAGS = ("highway", "name", "ref", "junction", "oneway", "lanes", "lanes:forward", "lanes:backward",
            "maxspeed", "maxspeed:forward", "maxspeed:backward", "maxspeed:conditional",
            "maxspeed:forward:conditional", "maxspeed:backward:conditional", "maxspeed:type",
            "zone:maxspeed", "source:maxspeed", "width", "layer", "bridge", "tunnel", "service",
            "overtaking", "lane_markings", "turn:lanes", "turn:lanes:forward", "turn:lanes:backward",
            "placement", "placement:start", "placement:end",
            "priority_road", "cutting", "embankment",
            "sidewalk", "sidewalk:both", "sidewalk:left", "sidewalk:right",
            "shoulder", "shoulder:both", "shoulder:left", "shoulder:right",
            "cycleway", "cycleway:both", "cycleway:left", "cycleway:right",
            "cycleway:lane", "cycleway:both:lane", "cycleway:left:lane", "cycleway:right:lane")
NODE_KINDS = {"traffic_signals", "mini_roundabout", "stop", "give_way", "crossing", "bus_stop"}
NODE_TAGS = ("barrier", "highway", "crossing", "crossing_ref", "crossing:markings", "railway", "traffic_sign", "place", "name")
PLACES = {"city", "town", "village", "suburb", "hamlet"}


def tile_of(lat, lon):
    return math.floor(lat / LAT_STEP), math.floor(lon / LON_STEP)


# ------------------------------------------------------------------ ground areas
# F forest, W water, G grass/meadow/park, A farmland, B built-up land, H hole (inner ring: plain ground again)
AREA_TAGS = (
    ("landuse", {"forest": "F", "reservoir": "W", "basin": "W",
                 "meadow": "G", "grass": "G", "village_green": "G", "recreation_ground": "G", "cemetery": "G",
                 "allotments": "G", "orchard": "G", "plant_nursery": "G",
                 "farmland": "A",
                 "residential": "B", "commercial": "B", "retail": "B", "industrial": "B", "garages": "B",
                 "railway": "B", "construction": "B", "brownfield": "B"}),
    ("natural", {"wood": "F", "water": "W", "grassland": "G", "heath": "G", "scrub": "G", "wetland": "G"}),
    ("waterway", {"riverbank": "W"}),
    ("leisure", {"park": "G", "garden": "G", "pitch": "G", "golf_course": "G", "playground": "G"}),
)
SIMPLIFY_M = 4.0      # Douglas-Peucker tolerance
MIN_AREA_M2 = 400.0   # smaller pieces are not visible from the chase camera
EDGE = 0.00001        # tiles overlap by ~1 m so neighbouring pieces leave no hairline gap
M_PER_DEG = 111320.0


def area_kind(tags):
    for key, kinds in AREA_TAGS:
        kind = kinds.get(tags.get(key, ""))
        if kind:
            return kind
    return None


def _simplify(pts, tol, kx):
    """Douglas-Peucker on (lat, lon) with metre scaling; keeps the first and last point."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        ay, ax = pts[a][0] * M_PER_DEG, pts[a][1] * kx
        by, bx = pts[b][0] * M_PER_DEG, pts[b][1] * kx
        dx, dy = bx - ax, by - ay
        dd = dx * dx + dy * dy
        best, at = -1.0, -1
        for i in range(a + 1, b):
            py, px = pts[i][0] * M_PER_DEG, pts[i][1] * kx
            if dd == 0:
                d = math.hypot(px - ax, py - ay)
            else:
                t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / dd))
                d = math.hypot(px - ax - t * dx, py - ay - t * dy)
            if d > best:
                best, at = d, i
        if best > tol:
            keep[at] = True
            stack.append((a, at))
            stack.append((at, b))
    return [p for p, k in zip(pts, keep) if k]


def _clip(poly, lat0, lon0, lat1, lon1):
    """Sutherland-Hodgman against the tile rectangle."""
    def cut(points, inside, cross):
        out = []
        for i, cur in enumerate(points):
            prev = points[i - 1]
            if inside(cur):
                if not inside(prev):
                    out.append(cross(prev, cur))
                out.append(cur)
            elif inside(prev):
                out.append(cross(prev, cur))
        return out

    def at_lat(v):
        return lambda p, q: (v, p[1] + (q[1] - p[1]) * (v - p[0]) / (q[0] - p[0]))

    def at_lon(v):
        return lambda p, q: (p[0] + (q[0] - p[0]) * (v - p[1]) / (q[1] - p[1]), v)

    for inside, cross in ((lambda p: p[0] >= lat0, at_lat(lat0)), (lambda p: p[0] <= lat1, at_lat(lat1)),
                          (lambda p: p[1] >= lon0, at_lon(lon0)), (lambda p: p[1] <= lon1, at_lon(lon1))):
        poly = cut(poly, inside, cross)
        if len(poly) < 3:
            return []
    return poly


def _area_m2(poly, kx):
    s = 0.0
    for i in range(len(poly)):
        (a0, b0), (a1, b1) = poly[i - 1], poly[i]
        s += (b0 * kx) * (a1 * M_PER_DEG) - (b1 * kx) * (a0 * M_PER_DEG)
    return abs(s) / 2


def _encode(points):
    """[(lat, lon), ...] -> [lat, lon, dlat, dlon, ...] in 1e-5 degrees, repeated points dropped."""
    g, last = [], None
    for lat, lon in points:
        q = (round(lat * 1e5), round(lon * 1e5))
        if q == last:
            continue
        g.extend(q if last is None else (q[0] - last[0], q[1] - last[1]))
        last = q
    return g


BUILDING_SIMPLIFY_M = 1.0
BUILDING_MIN_M2 = 25.0
LOW_BUILDINGS = {"garage", "garages", "shed", "carport", "hut", "roof", "kiosk", "cabin", "greenhouse", "container"}
TALL_BUILDINGS = {"apartments": 13, "office": 14, "hospital": 16, "hotel": 15, "church": 16, "cathedral": 25,
                  "industrial": 9, "warehouse": 9, "retail": 7, "commercial": 10, "school": 11, "university": 13,
                  "farm_auxiliary": 7, "barn": 7, "stable": 6}


def building_height(tags):
    """Metres: OSM height, else levels x 3 m (+ roof), else a typical height for the building type."""
    try:
        return max(2, min(150, round(float(tags.get("height", "").replace("m", "").strip()))))
    except ValueError:
        pass
    try:
        return max(2, min(150, round(float(tags.get("building:levels", "")) * 3 + 1.5)))
    except ValueError:
        pass
    kind = tags.get("building", "yes")
    return 3 if kind in LOW_BUILDINGS else TALL_BUILDINGS.get(kind, 7)


WATERWAYS = {"river": ("R", 12), "canal": ("R", 8), "stream": ("S", 2.5), "ditch": ("S", 1.2)}
# roadside barriers: kind letter, default height in metres, minimum length (garden fences are left out)
BARRIERS = {"noise_barrier": ("N", 3.5, 0), "guard_rail": ("G", 0.8, 0), "wall": ("M", 1.8, 20), "hedge": ("H", 1.5, 20)}


def line_record(osm_id, tags, points):
    """River/stream/tree row/roadside barrier as a "line" element, or None (w: width, for barriers height)."""
    if tags.get("natural") == "tree_row":
        kind, width = "T", 0
    elif tags.get("barrier") in BARRIERS:
        kind, width, min_len = BARRIERS[tags["barrier"]]
        try:
            width = max(.5, min(8, float(tags.get("height", "").replace("m", "").strip())))
        except ValueError:
            pass
        kx = M_PER_DEG * math.cos(math.radians(points[0][0])) if points else 0
        length = sum(math.hypot((b[0] - a[0]) * M_PER_DEG, (b[1] - a[1]) * kx) for a, b in zip(points, points[1:]))
        if length < max(min_len, 4):
            return None
    elif tags.get("waterway") in WATERWAYS and tags.get("tunnel") not in ("culvert", "yes"):
        kind, width = WATERWAYS[tags["waterway"]]
        try:
            width = max(1, min(80, float(tags.get("width", "").replace("m", "").strip())))
        except ValueError:
            pass
    else:
        return None
    if len(points) < 2:
        return None
    kx = M_PER_DEG * math.cos(math.radians(points[0][0]))
    g = _encode(_simplify(points, 2.0, kx))
    if len(g) < 4:
        return None
    return json.dumps({"type": "line", "id": osm_id, "k": kind, "w": round(width, 1), "g": g}, separators=(",", ":"))


def _number(text, low, high, default):
    try:
        return max(low, min(high, float(text.replace("m", "").strip())))
    except ValueError:
        return default


def is_cycle_path(tags):
    kind = tags.get("highway")
    return kind == "cycleway" or kind in ("path", "footway") and tags.get("bicycle") == "designated"


def track_record(osm_id, tags, points):
    """Tram track or cycle path at street level as a fine "line" element (1e-6 degrees), or None."""
    if any(tags.get(k, "no") != "no" for k in ("bridge", "tunnel", "indoor", "covered")) or tags.get("layer", "0") != "0":
        return None  # drawn on the ground, so nothing that passes above or below the streets
    if tags.get("railway") in ("tram", "light_rail"):
        if tags.get("service") in ("yard", "siding"):
            return None
        kind, width = "Y", _number(tags.get("gauge", "").split(";")[0], 600, 1700, 1435) / 1000
    elif is_cycle_path(tags):
        kind, width = "C", _number(tags.get("width", ""), 1, 5, 2.5 if tags.get("highway") != "cycleway" else 2)
    else:
        return None
    if len(points) < 2:
        return None
    kx = M_PER_DEG * math.cos(math.radians(points[0][0]))
    g, last = [], None
    for lat, lon in _simplify(points, .15 if kind == "Y" else .4, kx):
        q = (round(lat * 1e6), round(lon * 1e6))
        if q != last:
            g.extend(q if last is None else (q[0] - last[0], q[1] - last[1]))
            last = q
    if len(g) < 4:
        return None
    return json.dumps({"type": "line", "id": osm_id, "k": kind, "w": round(width, 3), "p": 6, "g": g}, separators=(",", ":"))


def area_pieces(osm_id, kind, ring, height=None):
    """Yield ((tile lat, tile lon), json) for one closed ring [(lat, lon), ...], simplified and clipped per tile."""
    if len(ring) < 4:
        return
    if ring[0] == ring[-1]:
        ring = ring[:-1]
    kx = M_PER_DEG * math.cos(math.radians(ring[0][0]))
    building = kind == "K"
    if _area_m2(ring, kx) < (BUILDING_MIN_M2 if building else MIN_AREA_M2):
        return
    # simplify as two open halves so the closing point is kept
    tol = BUILDING_SIMPLIFY_M if building else SIMPLIFY_M
    half = len(ring) // 2
    ring = _simplify(ring[:half + 1], tol, kx)[:-1] + _simplify(ring[half:] + [ring[0]], tol, kx)[:-1]
    if len(ring) < 3:
        return
    lats = [p[0] for p in ring]
    lons = [p[1] for p in ring]
    t0, t1 = tile_of(min(lats), min(lons)), tile_of(max(lats), max(lons))
    for la in range(t0[0], t1[0] + 1):
        for lo in range(t0[1], t1[1] + 1):
            piece = _clip(ring, la * LAT_STEP - EDGE, lo * LON_STEP - EDGE,
                          (la + 1) * LAT_STEP + EDGE, (lo + 1) * LON_STEP + EDGE)
            if len(piece) < 3 or _area_m2(piece, kx) < (BUILDING_MIN_M2 if building else MIN_AREA_M2):
                continue
            g = _encode(piece)
            if len(g) >= 6:
                record = {"type": "area", "id": osm_id, "k": kind, "g": g}
                if height is not None:
                    record["h"] = height
                yield (la, lo), json.dumps(record, separators=(",", ":"))


def building_pieces(ring, height):
    """Yield (tile, [(lat, lon), ...]) for one building outline, simplified 1 m and clipped per tile."""
    for tile, text in area_pieces(0, "K", ring):
        g = json.loads(text)["g"]
        pts, la, lo = [], 0, 0
        for i in range(0, len(g), 2):
            la += g[i]; lo += g[i + 1]; pts.append((la, lo))
        yield tile, pts


def buildings_record(tile, pieces):
    """pieces: [(height, [(lat_e5, lon_e5), ...]), ...] -> one compact element per tile."""
    g = []
    px, py = round(tile[0] * LAT_STEP * 1e5), round(tile[1] * LON_STEP * 1e5)
    for height, pts in sorted(pieces, key=lambda p: p[1][0]):
        g += [len(pts), height, pts[0][0] - px, pts[0][1] - py]
        px, py = pts[0]
        for (a0, b0), (a1, b1) in zip(pts, pts[1:]):
            g += [a1 - a0, b1 - b0]
    return json.dumps({"type": "bldgs", "id": tile[0] * 100000 + tile[1], "g": g}, separators=(",", ":"))


def trees_record(tile, points, kind="trees"):
    """All single trees (or street lamps: kind "lamps") of a tile as one element."""
    return json.dumps({"type": kind, "id": tile[0] * 100000 + tile[1], "g": _encode(sorted(points))},
                      separators=(",", ":"))


class Collector:
    """Set up as an osmium.SimpleHandler subclass in main() (osmium is only needed for the weekly build)."""
    def __init__(self):
        super().__init__()
        self.tiles = defaultdict(list)
        self.areas = defaultdict(list)
        self.lines = defaultdict(list)
        self.buildings = defaultdict(list)
        self.building_count = 0
        self.trees = defaultdict(list)
        self.lamps = defaultdict(list)
        self.ways = 0
        self.nodes = 0
        self.area_count = 0

    def area(self, a):
        if "building" in a.tags and a.tags.get("building") != "no":
            height = building_height(a.tags)
            for outer in a.outer_rings():
                for tile, pts in building_pieces([(n.lat, n.lon) for n in outer if n.location.valid()], height):
                    self.buildings[tile].append((height, pts))
                    self.building_count += 1
            return
        kind = area_kind(a.tags)
        if not kind:
            return
        osm_id = a.orig_id()
        for outer in a.outer_rings():
            rings = [(kind, [(n.lat, n.lon) for n in outer if n.location.valid()])]
            for inner in a.inner_rings(outer):
                rings.append(("H", [(n.lat, n.lon) for n in inner if n.location.valid()]))
            for k, ring in rings:
                for tile, text in area_pieces(osm_id, k, ring):
                    self.areas[tile].append(text)
                    self.area_count += 1

    def node(self, n):
        if not n.location.valid():
            return
        if n.tags.get("natural") == "tree":
            lat, lon = n.location.lat, n.location.lon
            self.trees[tile_of(lat, lon)].append((lat, lon))
            return
        if n.tags.get("highway") == "street_lamp":
            lat, lon = n.location.lat, n.location.lon
            self.lamps[tile_of(lat, lon)].append((lat, lon))
            return
        kind = n.tags.get("highway")
        sign = n.tags.get("traffic_sign", "")
        extra = (n.tags.get("railway") == "level_crossing"                       # Bahnuebergang
                 or "city_limit" in sign or "DE:310" in sign or "DE:311" in sign  # Ortstafel
                 or (n.tags.get("place") in PLACES and "name" in n.tags)          # Ortsname
                 or n.tags.get("barrier") in ("bollard", "traffic_cone")          # Poller, Leitkegel
                 or kind == "traffic_cone")
        if kind not in NODE_KINDS and not extra:
            return
        if kind == "crossing" and not extra:  # only zebra crossings are drawn
            if not ("zebra" in (n.tags.get("crossing_ref", ""), n.tags.get("crossing", ""))
                    or "zebra" in n.tags.get("crossing:markings", "")):
                return
        lat, lon = round(n.location.lat, 6), round(n.location.lon, 6)
        tags = {k: n.tags[k] for k in NODE_TAGS if k in n.tags}
        self.tiles[tile_of(lat, lon)].append(json.dumps(
            {"type": "node", "id": n.id, "lat": lat, "lon": lon, "tags": tags}, separators=(",", ":"), ensure_ascii=False))
        self.nodes += 1

    def way(self, w):
        if "waterway" in w.tags or w.tags.get("natural") == "tree_row" or w.tags.get("barrier") in BARRIERS:
            try:
                points = [(n.location.lat, n.location.lon) for n in w.nodes]
            except Exception:
                return
            text = line_record(w.id, w.tags, points)
            if text:
                for t in {tile_of(lat, lon) for lat, lon in points}:
                    self.lines[t].append(text)
            return
        if w.tags.get("railway") in ("tram", "light_rail") or is_cycle_path(w.tags):
            points = [(n.location.lat, n.location.lon) for n in w.nodes if n.location.valid()]
            text = track_record(w.id, w.tags, points)
            if text:
                for t in {tile_of(lat, lon) for lat, lon in points}:
                    self.lines[t].append(text)
            if w.tags.get("highway") not in HIGHWAYS:
                return
        kind = w.tags.get("highway")
        if kind not in HIGHWAYS:
            return
        if kind == "service" and w.tags.get("service") in SKIP_SERVICE:
            return
        if w.tags.get("area") == "yes" or w.tags.get("access") in ("private", "no"):
            return
        points = []
        for node in w.nodes:
            if not node.location.valid():
                return
            points.append((round(node.location.lat, 6), round(node.location.lon, 6)))
        if len(points) < 2:
            return
        covered = set()
        for (a_lat, a_lon), (b_lat, b_lon) in zip(points, points[1:]):
            # sample long segments so a way crossing a tile without a node inside still lands in it
            steps = max(1, int(max(abs(b_lat - a_lat) / LAT_STEP, abs(b_lon - a_lon) / LON_STEP) * 4) + 1)
            for i in range(steps + 1):
                f = i / steps
                covered.add(tile_of(a_lat + (b_lat - a_lat) * f, a_lon + (b_lon - a_lon) * f))
        tags = {k: w.tags[k] for k in WAY_TAGS if k in w.tags}
        text = json.dumps({"type": "way", "id": w.id, "tags": tags,
                           "geometry": [{"lat": a, "lon": b} for a, b in points]},
                          separators=(",", ":"), ensure_ascii=False)
        for t in covered:
            self.tiles[t].append(text)
        self.ways += 1


def content_sum(elements):
    """Fingerprint of a tile without its build time; the launcher computes the same over its stored file."""
    return hashlib.sha256(elements.encode("utf-8")).hexdigest()[:16]


def main():
    import osmium
    source, out = sys.argv[1], sys.argv[2]
    started = time.time()
    handler = type("Handler", (Collector, osmium.SimpleHandler), {})
    c = handler()
    c.apply_file(source, locations=True, idx="flex_mem")
    for tile, items in c.areas.items():
        c.tiles[tile].extend(items)
    for tile, items in c.lines.items():
        c.tiles[tile].extend(items)
    for tile, pieces in c.buildings.items():
        c.tiles[tile].append(buildings_record(tile, pieces))
    for tile, points in c.trees.items():
        c.tiles[tile].append(trees_record(tile, points))
    for tile, points in c.lamps.items():
        c.tiles[tile].append(trees_record(tile, points, "lamps"))
    terrain = Terrain(os.path.join(out, "..", "dem-cache"))
    print(f"terrain: {terrain.load(c.tiles, LAT_STEP, LON_STEP)} source images")
    for tile in list(c.tiles):
        c.tiles[tile].append(terrain.record(tile, LAT_STEP, LON_STEP))
    generated = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tiles_dir = os.path.join(out, "tiles")
    total = 0
    sums = defaultdict(dict)
    lat_range = [math.inf, -math.inf]
    lon_range = [math.inf, -math.inf]
    for (la, lo), items in c.tiles.items():
        d = os.path.join(tiles_dir, str(la))
        os.makedirs(d, exist_ok=True)
        elements = '"elements":[' + ",".join(items) + "]}"
        sums[la][str(lo)] = content_sum(elements)
        body = '{"generated":"' + generated + '",' + elements
        with open(os.path.join(d, f"{lo}.json"), "w", encoding="utf-8") as f:
            f.write(body)
        total += len(body.encode("utf-8"))
        lat_range = [min(lat_range[0], la), max(lat_range[1], la)]
        lon_range = [min(lon_range[0], lo), max(lon_range[1], lo)]
    # One small list per tile row: the launcher reloads only tiles whose content really changed.
    sums_dir = os.path.join(out, "sums")
    os.makedirs(sums_dir, exist_ok=True)
    for la, row in sums.items():
        with open(os.path.join(sums_dir, f"{la}.json"), "w", encoding="utf-8") as f:
            json.dump({"generated": generated, "sums": dict(sorted(row.items()))}, f, separators=(",", ":"))
    index = {"format": 1, "latStep": LAT_STEP, "lonStep": LON_STEP, "generated": generated,
             "tiles": len(c.tiles), "ways": c.ways, "nodes": c.nodes, "areas": c.area_count, "buildings": c.building_count,
             "latTiles": lat_range, "lonTiles": lon_range,
             "source": os.path.basename(source),
             "attribution": "© OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright; terrain: "
                            "Terrain Tiles (AWS), https://github.com/tilezen/joerd/blob/master/docs/attribution.md"}
    with open(os.path.join(out, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    with open(os.path.join(out, ".nojekyll"), "w") as f:
        f.write("")
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8") as f:
        f.write("<!doctype html><meta charset=utf-8><title>Road tiles</title><p>Street tiles generated from "
                "OpenStreetMap data. © OpenStreetMap contributors, "
                "<a href=https://www.openstreetmap.org/copyright>ODbL</a>. Terrain: "
                "<a href=https://github.com/tilezen/joerd/blob/master/docs/attribution.md>Terrain Tiles</a>. Generated " + generated + ".")
    print(f"{len(c.tiles)} tiles, {c.ways} ways, {c.nodes} nodes, {c.area_count} area pieces, {total / 1e6:.1f} MB uncompressed, "
          f"{time.time() - started:.0f} s")
    if total > 950e6:
        sys.exit("Output exceeds the GitHub Pages site limit (1 GB)")


if __name__ == "__main__":
    main()
