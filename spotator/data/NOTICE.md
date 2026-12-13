# Data files

## Map data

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

## Country prefixes (cty.dat)

`cty.dat` is AD1C's country file from [country-files.com](https://www.country-files.com/), version `VER20260325`, copied unchanged from AetherSDR's `resources/cty.dat`. Spotator uses it only to place a cluster spot roughly, at the centre of its call's country. Its licence, from <https://www.country-files.com/copyright/>:

> Copyright © 1994-
>
> Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

The page leaves the holder's name out after the year; the files are published by Jim Reisert, AD1C. A newer file from the site can replace this one: the format is the same.

## The icon

`icon.png` is not map data: it is drawn by `tools/make_icon.py` and is covered by the project's license (GPL-3.0-or-later).
