# Dams layer for the hydrofabric and streamflow maps

Status: draft for review (2026-12-04). Not implemented.

## Goal

Give users a dams dataset for their model domain and show it as a toggleable
layer on the notebook 2 (hydrofabric elements) and notebook 6 (streamflow
output) maps. Each dam shows its location, name, years active and whether it is
active or removed.

## Decisions

| Topic | Decision |
|---|---|
| Where it is built | A new retrieval step, run once per domain and cached, like the streamflow caches. |
| Where it is shown | A toggleable "Dams" layer on the notebook 2 and notebook 6 maps. |
| Existing dams | National Inventory of Dams (NID), USACE public FeatureServer. |
| Removed dams | American Rivers Dam Removal Database (Figshare article 5234068, doi 10.6084/m9.figshare.5234068; ~2,300 U.S. removals) as the list, with detail filled from the USGS Dam Removal Science Database (doi 10.5066/P9IGEC9G; ~200 removals with monitoring studies) where they link by `AR_ID`. Unlinked USGS records are kept. Added 2026-12-04 after the USGS-only version proved too sparse. |
| Size filter | NID inclusion criteria (see below). |
| Symbol | Trapezoid marker. Dark blue = active, orange = removed. Hollow outline when years are unknown. |
| Reservoir polygons | Out of scope for now. |
| Linking dams to segments and gages | Out of scope for now (later: list upstream dams in gage popups). |

## Data sources

### NID (existing dams)

FeatureServer layer:
`https://geospatial.sec.usace.army.mil/dls/rest/services/NID/National_Inventory_of_Dams_Public_Service/FeatureServer/0`

- Point layer in NAD83 (EPSG 4269). Query by envelope; `maxRecordCount` is
  2000, so page with `resultOffset`.
- Fields used: `NIDID`, `NAME`, `OTHER_NAMES`, `FORMER_NAMES`, `LATITUDE`,
  `LONGITUDE`, `RIVER_OR_STREAM`, `YEAR_COMPLETED`, `YEARS_MODIFIED`,
  `NID_HEIGHT`, `DAM_HEIGHT`, `NID_STORAGE`, `NORMAL_STORAGE`, `MAX_STORAGE`,
  `DRAINAGE_AREA`, `PRIMARY_PURPOSE`, `PURPOSES`, `PRIMARY_OWNER_TYPE`,
  `HAZARD_POTENTIAL`, `OPERATIONAL_STATUS`, `OPERATIONAL_STATUS_DATE`,
  `WEBSITE_URL`, `DATA_UPDATED`.
- NID has an `OPERATIONAL_STATUS` field. Its values still need to be listed
  (to verify: whether it marks removed or breached dams, and how often it is
  filled). If it marks removals, those dams are also "removed".

### USGS Dam Removal Science Database (removed dams)

- doi 10.5066/P9IGEC9G; shown in the DRIP dashboard.
- To verify before building: the download format and URL, coordinate fields,
  the removal-year field and whether a year built or NID ID is included.
- Download the national file once into `data_dependencies/` (or a user cache)
  and clip it to the domain, not per-domain web requests.

## Size filter: NID inclusion criteria

Keep a dam if any of these is true:

1. `HAZARD_POTENTIAL` is High or Significant; or
2. `NID_HEIGHT` >= 25 ft and `NID_STORAGE` > 15 acre-ft; or
3. `NID_STORAGE` >= 50 acre-ft and `NID_HEIGHT` > 6 ft.

These are NID's criteria for which dams it lists. Applying them explicitly
drops entries that do not meet them (some states report smaller dams). Removed
dams are not filtered (the removal database has no consistent height or
storage), but the count dropped and kept is printed for both sources.

## Merge and status

- Status `active`: in NID and not marked removed by `OPERATIONAL_STATUS`.
- Status `removed`: in the USGS removal database, or marked removed in NID.
- Duplicates (a removed dam that is also still in NID): match on NID ID if the
  removal database has one, else on location within 100 m and a similar name.
  The removed record wins; print the pairs.
- Years active:
  - active: `YEAR_COMPLETED`–present
  - removed: year built (if known)–year removed
  - unknown years are shown as "unknown", and the marker is hollow.

## Output

`<model>/GIS/dams.gpkg`, layer `dams`, EPSG 4326, clipped to the HRUs (a small
buffer so dams on the domain outlet are kept). Columns:

`dam_id`, `source` (NID or USGS_DRSD), `name`, `river`, `status`,
`year_built`, `year_removed`, `height_ft`, `storage_acft`, `purpose`,
`hazard`, `nid_id`, `url`.

The cache is reused if it exists; delete it to re-download. Notebook 1's
clean-start step will not delete it, since it is in `GIS/`, not
`notebook_output_files/` (to confirm that this is wanted).

## Map layer (notebooks 2 and 6)

- A Folium `FeatureGroup` named "Dams", off by default, in the layer control.
- Marker: `DivIcon` with an inline SVG trapezoid (wider at the base), about
  14 x 10 px, with a dark outline so it reads on both basemaps.
- Popup: name, status, years, river, height, storage, purpose, hazard, NID ID
  and source, with the NID web link when present.
- A legend entry for the two colors and the hollow marker.
- Shared code in `map_template.py` so both notebooks draw the same layer.

## Where the code goes

- `src/assist/common/dams.py` (new): `fetch_nid_dams(bbox)`,
  `load_removed_dams(bbox)`, `build_dams_gdf(hru_gdf, ...)`,
  `apply_nid_criteria(df)`.
- `src/assist/common/map_template.py`: `add_dams_layer(map, dams_gdf)`.
- Notebook 1 (or a new cell at the end of it): build and cache
  `dams.gpkg`. Notebooks 2 and 6: add the layer if the file exists, else
  print how to build it.

## Tests

- NID criteria: table-driven cases on each branch of the filter.
- Status and year formatting for active, removed and unknown cases.
- Duplicate matching on ID and on distance and name.
- A map test that the layer and legend appear in the rendered HTML.
- An opt-in network test (`NHM_ASSIST_NETWORK_TESTS`) that queries NID for a
  small bounding box.

## Open questions

1. NID `OPERATIONAL_STATUS` values and coverage.
2. USGS removal database format, fields and whether it has NID IDs.
3. Whether `dams.gpkg` belongs in `GIS/` (kept across notebook 1 reruns) or in
   `notebook_output_files/` (rebuilt each run).
4. Off by default or on by default in notebook 6.
