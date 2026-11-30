#!/usr/bin/env python3
"""Cut an OSM extract into small street tiles for the V60 launcher.

Each tile is Overpass-compatible JSON ({"elements": [...]}, ways with "geometry" and filtered "tags",
nodes with "lat"/"lon"/"tags"), so the launcher can parse it with the same code as an Overpass answer.
Ways are written into every tile they pass through, with their full geometry.

Usage: build_tiles.py <extract.osm.pbf> <output dir>
"""
import json
import math
import os
import sys
import time
from collections import defaultdict

import osmium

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
            "overtaking", "lane_markings", "turn:lanes", "turn:lanes:forward", "turn:lanes:backward")
NODE_KINDS = {"traffic_signals", "mini_roundabout", "stop", "give_way", "crossing"}
NODE_TAGS = ("highway", "crossing", "crossing_ref", "crossing:markings")


def tile_of(lat, lon):
    return math.floor(lat / LAT_STEP), math.floor(lon / LON_STEP)


class Collector(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.tiles = defaultdict(list)
        self.ways = 0
        self.nodes = 0

    def node(self, n):
        kind = n.tags.get("highway")
        if kind not in NODE_KINDS or not n.location.valid():
            return
        if kind == "crossing":  # only zebra crossings are drawn
            if not ("zebra" in (n.tags.get("crossing_ref", ""), n.tags.get("crossing", ""))
                    or "zebra" in n.tags.get("crossing:markings", "")):
                return
        lat, lon = round(n.location.lat, 6), round(n.location.lon, 6)
        tags = {k: n.tags[k] for k in NODE_TAGS if k in n.tags}
        self.tiles[tile_of(lat, lon)].append(json.dumps(
            {"type": "node", "id": n.id, "lat": lat, "lon": lon, "tags": tags}, separators=(",", ":"), ensure_ascii=False))
        self.nodes += 1

    def way(self, w):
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


def main():
    source, out = sys.argv[1], sys.argv[2]
    started = time.time()
    c = Collector()
    c.apply_file(source, locations=True, idx="flex_mem")
    generated = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tiles_dir = os.path.join(out, "tiles")
    total = 0
    lat_range = [math.inf, -math.inf]
    lon_range = [math.inf, -math.inf]
    for (la, lo), items in c.tiles.items():
        d = os.path.join(tiles_dir, str(la))
        os.makedirs(d, exist_ok=True)
        body = '{"generated":"' + generated + '","elements":[' + ",".join(items) + "]}"
        with open(os.path.join(d, f"{lo}.json"), "w", encoding="utf-8") as f:
            f.write(body)
        total += len(body.encode("utf-8"))
        lat_range = [min(lat_range[0], la), max(lat_range[1], la)]
        lon_range = [min(lon_range[0], lo), max(lon_range[1], lo)]
    index = {"format": 1, "latStep": LAT_STEP, "lonStep": LON_STEP, "generated": generated,
             "tiles": len(c.tiles), "ways": c.ways, "nodes": c.nodes,
             "latTiles": lat_range, "lonTiles": lon_range,
             "source": os.path.basename(source),
             "attribution": "© OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright"}
    with open(os.path.join(out, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    with open(os.path.join(out, ".nojekyll"), "w") as f:
        f.write("")
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8") as f:
        f.write("<!doctype html><meta charset=utf-8><title>Road tiles</title><p>Street tiles generated from "
                "OpenStreetMap data. © OpenStreetMap contributors, "
                "<a href=https://www.openstreetmap.org/copyright>ODbL</a>. Generated " + generated + ".")
    print(f"{len(c.tiles)} tiles, {c.ways} ways, {c.nodes} nodes, {total / 1e6:.1f} MB uncompressed, "
          f"{time.time() - started:.0f} s")
    if total > 950e6:
        sys.exit("Output exceeds the GitHub Pages site limit (1 GB)")


if __name__ == "__main__":
    main()
