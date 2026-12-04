"""Dams layer: NID criteria, status/years, duplicate matching, map rendering."""
import os

import folium
import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point, box

from assist.common import dams


@pytest.mark.parametrize(
    "hazard, height, storage, keep",
    [
        ("High", 3, 1, True),          # hazard alone qualifies
        ("Significant", None, None, True),
        ("Low", 25, 16, True),         # >= 25 ft and > 15 acre-ft
        ("Low", 25, 15, False),        # storage must exceed 15
        ("Low", 7, 50, True),          # >= 50 acre-ft and > 6 ft
        ("Low", 6, 500, False),        # height must exceed 6
        ("Low", 24, 49, False),
        (None, None, None, False),
    ],
)
def test_nid_criteria(hazard, height, storage, keep):
    df = pd.DataFrame({"HAZARD_POTENTIAL": [hazard], "NID_HEIGHT": [height], "NID_STORAGE": [storage]})
    assert bool(dams.meets_nid_criteria(df).iloc[0]) is keep


@pytest.mark.parametrize(
    "built, removed, text",
    [(1950, np.nan, "1950\u2013present"), (np.nan, np.nan, "unknown\u2013present"),
     (1912, 2011, "1912\u20132011"), (np.nan, 2005, "unknown\u20132005")],
)
def test_years_active(built, removed, text):
    assert dams.years_active(built, removed) == text


def _dam(dam_id, x, y, status, nid_id="", year_built=np.nan, height=np.nan):
    return {"dam_id": dam_id, "source": "NID" if status == "active" else "USGS_DRSD", "name": dam_id,
            "river": "", "status": status, "year_built": year_built,
            "year_removed": np.nan if status == "active" else 2010, "height_ft": height,
            "storage_acft": np.nan, "purpose": "", "hazard": "", "nid_id": nid_id, "url": "",
            "geometry": Point(x, y)}


def test_merge_matches_on_nid_id_and_distance():
    active = gpd.GeoDataFrame([
        _dam("NID-OR001", -122.0, 44.0, "active", nid_id="OR001", year_built=1920, height=30),
        _dam("NID-OR002", -122.5, 44.5, "active", nid_id="OR002"),
        _dam("NID-OR003", -123.0, 45.0, "active", nid_id="OR003"),
    ], crs=4326)
    removed = gpd.GeoDataFrame([
        _dam("DRSD-1", -121.9, 43.9, "removed", nid_id="OR001"),          # same NID ID, far away
        _dam("DRSD-2", -122.5003, 44.5003, "removed"),                     # ~40 m from OR002
        _dam("DRSD-3", -110.0, 40.0, "removed"),                           # no match
    ], crs=4326)
    msgs = []
    out = dams.merge_active_and_removed(active, removed, print_func=msgs.append)
    assert sorted(out["dam_id"]) == ["DRSD-1", "DRSD-2", "DRSD-3", "NID-OR003"]
    r1 = out.set_index("dam_id").loc["DRSD-1"]
    assert r1["year_built"] == 1920 and r1["height_ft"] == 30   # filled from the NID record
    assert "2 NID record(s) matched" in msgs[0]


def test_combine_removed_links_usgs_to_american_rivers_by_ar_id():
    ar = gpd.GeoDataFrame([
        {**_dam("AR-OR-001", -122.0, 44.0, "removed", nid_id=""), "source": "AmericanRivers",
         "ar_id": "OR-001"},
        {**_dam("AR-OR-002", -122.2, 44.2, "removed"), "source": "AmericanRivers", "ar_id": "OR-002"},
    ], crs=4326)
    ar.loc[0, "year_built"] = np.nan
    drsd = gpd.GeoDataFrame([
        {**_dam("DRSD-7", -122.0, 44.0, "removed", nid_id="OR00999", year_built=1913, height=40)},
        _dam("DRSD-8", -121.0, 43.0, "removed"),
    ], crs=4326)
    msgs = []
    out = dams.combine_removed(ar, drsd, pd.Series(["OR-001", ""]), print_func=msgs.append)
    assert sorted(out["dam_id"]) == ["AR-OR-001", "AR-OR-002", "DRSD-8"]
    r = out.set_index("dam_id").loc["AR-OR-001"]
    assert r["source"] == "AmericanRivers+USGS_DRSD"
    assert r["year_built"] == 1913 and r["height_ft"] == 40 and r["nid_id"] == "OR00999"
    assert "ar_id" not in out.columns
    assert "1 USGS removal record(s)" in msgs[0]


def test_create_dams_gpkg_reuses_existing_file(tmp_path):
    gis = tmp_path / "GIS"
    gis.mkdir()
    (gis / "dams.gpkg").write_bytes(b"placeholder")
    msgs = []
    out = dams.create_dams_gpkg(root_dir=tmp_path, model_dir=tmp_path, hru_gdf=None, print_func=msgs.append)
    assert out == gis / "dams.gpkg"
    assert "delete that file" in msgs[0]
    assert (gis / "dams.gpkg").read_bytes() == b"placeholder"


def test_dams_layer_renders_off_with_legend(tmp_path):
    from assist.common.map_template import DAMS_LAYER_NAME, add_dams_layer

    gis = tmp_path / "GIS"
    gis.mkdir()
    d = gpd.GeoDataFrame([
        {**_dam("NID-OR001", -122.0, 44.0, "active", nid_id="OR001", year_built=1950),
         "years_active": "1950\u2013present"},
        {**_dam("DRSD-9", -122.1, 44.1, "removed"), "years_active": "unknown\u20132010"},
    ], crs=4326)
    d[dams.DAM_COLUMNS].to_file(gis / "dams.gpkg", layer="dams", driver="GPKG")

    m = folium.Map(location=[44, -122], zoom_start=8)
    group = add_dams_layer(m, tmp_path)
    folium.LayerControl().add_to(m)
    html = m.get_root().render()
    assert group is not None and group.show is False
    assert DAMS_LAYER_NAME in html
    assert "dams-legend" in html and "overlayadd" in html
    markers = [c for c in group._children.values() if isinstance(c, folium.Marker)]
    assert len(markers) == 2
    assert "#ff7f0e" in html and "#1f3a93" in html


def test_dams_layer_missing_file_is_skipped(tmp_path):
    from assist.common.map_template import add_dams_layer

    m = folium.Map()
    assert add_dams_layer(m, tmp_path) is None


@pytest.mark.skipif(os.environ.get("NHM_ASSIST_NETWORK_TESTS") != "1",
                    reason="set NHM_ASSIST_NETWORK_TESTS=1 to query NID and ScienceBase")
def test_live_build_small_domain(tmp_path):
    hru = gpd.GeoDataFrame(geometry=[box(-122.6, 44.0, -122.0, 44.4)], crs=4326)
    out = dams.build_dams_gdf(hru_gdf=hru, cache_dir=tmp_path, print_func=lambda *_: None)
    assert list(out.columns) == dams.DAM_COLUMNS
    assert (out["status"] == "active").sum() > 0
    print(out["source"].value_counts().to_dict())
