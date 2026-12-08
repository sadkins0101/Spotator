# Map data

The `*.json.gz` files in this folder come from [Natural Earth](https://www.naturalearthdata.com/), which is in the **public domain**: "No permission is needed to use Natural Earth. Crediting the authors is unnecessary."
- **Version:** tag `v5.1.2` of [nvkelso/natural-earth-vector](https://github.com/nvkelso/natural-earth-vector), the `geojson/` folder.
- **Built by:** `tools/build_mapdata.py`. It checks each download against the SHA-256 recorded in the script.

| File | Source | Kind |
|---|---|---|
| `coastline.json.gz` | https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/ne_50m_coastline.geojson | lines |
| `lakes.json.gz` | https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/ne_50m_lakes.geojson | lake outlines (rings) |
| `borders.json.gz` | https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/ne_50m_admin_0_boundary_lines_land.geojson | lines |
| `states.json.gz` | https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/ne_50m_admin_1_states_provinces_lines.geojson | lines |
| `places.json.gz` | https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/ne_10m_populated_places_simple.geojson | labels: `name`, `latitude`, `longitude`, `scalerank` |
| `countries.json.gz` | https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/ne_50m_admin_0_countries.geojson | labels: `NAME`, `LABEL_Y`, `LABEL_X`, `LABELRANK` |

## What the conversion changed

- **Rounding:** coordinates are rounded to 3 decimals (about 100 m), and repeated points are dropped.
- **No simplification:** nothing was simplified, since the total is about 0.7 MB.
- **Polygons:** lake polygons are split into their rings.
- **Places come from the 10m file:** the 50m places file is too sparse at the Local and State zoom levels; the 10m file adds smaller towns.
- **State and province lines:** the 50m states layer has lines for 9 countries only (Russia, the United States, China, India, Brazil, Indonesia, Canada, South Africa and Australia). Other countries show their national borders only.

## The icon

`icon.png` is not map data: it is drawn by `tools/make_icon.py` and is covered by the project's license (GPL-3.0-or-later).
