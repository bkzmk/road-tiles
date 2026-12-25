# Street tiles (Bayern)

Monthly job that cuts the Geofabrik Bayern extract into small street tiles
(~2.2 × 2.2 km, Overpass-compatible JSON) and publishes them on GitHub Pages.

- Tile URL: `tiles/{floor(lat/0.02)}/{floor(lon/0.03)}.json`
- Metadata: `index.json`
- Fingerprints: `sums/{floor(lat/0.02)}.json`, per tile of that row the first 16 hex digits of the SHA-256
  over the file from `"elements":` to its end (without the build time), so unchanged tiles need no download
- Contents: drivable roads (no driveways/parking aisles) with name, ref, lanes, maxspeed, oneway,
  junction, layer, bridge/tunnel, width; traffic signals, stop/give-way signs, mini roundabouts,
  zebra crossings, bus stops; buildings, land use, trees, barriers, tram tracks, cycle paths; terrain heights (`dem.py`).

Data © OpenStreetMap contributors, available under the
[Open Database License](https://www.openstreetmap.org/copyright).

Terrain heights: [Terrain Tiles](https://github.com/tilezen/joerd/blob/master/docs/attribution.md) on AWS
(Mapzen/Tilezen and the elevation sources listed there).
