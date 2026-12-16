# outdo-map

Map data for the Outdo app: every walkable road and path cut into named 1 km and 1 mile sections,
plus a joined-up route network for the course builder.

- Built from OpenStreetMap by `tools/build.py`, cut into 0.1 degree tiles by `tools/tile.py`.
- Published at `https://outdofitness.github.io/outdo-map/tiles/<x>_<y>.json` (x = floor(lon * 10), y = floor(lat * 10)), with `tiles/index.json`.
- Rebuilt monthly by the "Build UK map" workflow.

Map data (c) OpenStreetMap contributors, available under the Open Database Licence (ODbL).
