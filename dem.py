"""Terrain heights for the street tiles, from the free "Terrain Tiles" on AWS (terrarium PNG, ~50 m per pixel).

Each street tile gets one {"type":"dem","id":tile,"n":21,"g":[...]}: 21 x 21 heights in decimetres on an even grid over
the tile including its borders, row by row from south-west; the first value absolute, then differences. Neighbouring
tiles share their border values, so the ground has no steps. Slightly smoothed: the source contains trees and houses.
"""
import json
import math
import os
import urllib.request
from concurrent.futures import ThreadPoolExecutor

URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
ZOOM = 11
SIZE = 256
N = 21


def pixel(lat, lon):
    """Global pixel position (x, y) at ZOOM."""
    n = SIZE * 2 ** ZOOM
    r = math.radians(lat)
    return (lon + 180) / 360 * n, (1 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2 * n


class Terrain:
    def __init__(self, cache):
        self.cache = cache
        self.images = {}
        os.makedirs(cache, exist_ok=True)

    def load(self, tiles, lat_step, lon_step):
        """Fetch every source image the street tiles need (plus one pixel around for the smoothing)."""
        need = set()
        for la, lo in tiles:
            for a in (la * lat_step, (la + 1) * lat_step):
                for o in (lo * lon_step, (lo + 1) * lon_step):
                    x, y = pixel(a, o)
                    for dx in (-3, 3):
                        for dy in (-3, 3):
                            need.add((int(x + dx) // SIZE, int(y + dy) // SIZE))
        with ThreadPoolExecutor(12) as pool:
            for key, image in pool.map(self._image, sorted(need)):
                self.images[key] = image
        return len(need)

    def _image(self, key):
        from PIL import Image
        path = os.path.join(self.cache, f"{ZOOM}-{key[0]}-{key[1]}.png")
        if not os.path.exists(path):
            for attempt in range(4):
                try:
                    with urllib.request.urlopen(URL.format(z=ZOOM, x=key[0], y=key[1]), timeout=30) as r:
                        data = r.read()
                    with open(path + ".part", "wb") as f:
                        f.write(data)
                    os.replace(path + ".part", path)
                    break
                except OSError:
                    if attempt == 3:
                        raise
        return key, Image.open(path).convert("RGB").tobytes()

    def _raw(self, x, y):
        image = self.images[(x // SIZE, y // SIZE)]
        i = ((y % SIZE) * SIZE + x % SIZE) * 3
        return image[i] * 256 + image[i + 1] + image[i + 2] / 256 - 32768

    def height(self, lat, lon):
        """Gaussian mean of the pixels around the point (about 60 m)."""
        px, py = pixel(lat, lon)
        px -= .5
        py -= .5
        cx, cy = round(px), round(py)
        wx = [math.exp(-(x - px) ** 2 / 2.4) for x in range(cx - 2, cx + 3)]
        total = weight = 0
        for y in range(cy - 2, cy + 3):
            wy = math.exp(-(y - py) ** 2 / 2.4)
            for w, x in zip(wx, range(cx - 2, cx + 3)):
                total += w * wy * self._raw(x, y)
            weight += wy
        return total / (weight * sum(wx))

    def record(self, tile, lat_step, lon_step):
        la, lo = tile
        g, last = [], 0
        for i in range(N):
            for j in range(N):
                h = round(self.height((la + i / (N - 1)) * lat_step, (lo + j / (N - 1)) * lon_step) * 10)
                g.append(h - last)
                last = h
        return json.dumps({"type": "dem", "id": la * 100000 + lo, "n": N, "g": g}, separators=(",", ":"))
