# Street tiles (Bayern)

Weekly job that cuts the Geofabrik Bayern extract into small street tiles
(~2.2 × 2.2 km, Overpass-compatible JSON) and publishes them on GitHub Pages.

- Tile URL: `tiles/{floor(lat/0.02)}/{floor(lon/0.03)}.json`
- Metadata: `index.json`
- Contents: drivable roads (no driveways/parking aisles) with name, ref, lanes, maxspeed, oneway,
  junction, layer, bridge/tunnel, width; traffic signals, stop/give-way signs, mini roundabouts,
  zebra crossings.

Data © OpenStreetMap contributors, available under the
[Open Database License](https://www.openstreetmap.org/copyright).
