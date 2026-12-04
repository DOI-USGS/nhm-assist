"""Per-day streamflow data-quality flags (discharge_qual bitmask)."""
import os

import numpy as np
import pandas as pd
import pytest
import xarray as xr

import assist.common.sf_data_retrieval as sf

E, P, I, R = sf.QUAL_ESTIMATED, sf.QUAL_PROVISIONAL, sf.QUAL_ICE, sf.QUAL_REVISED


def test_bits_are_distinct_powers_of_two():
    assert sorted([E, P, I, R]) == [1, 2, 4, 8]
    assert sf.QUAL_ATTRS["flag_masks"] == [E, P, I, R]
    assert len(sf.QUAL_ATTRS["flag_meanings"].split()) == 4


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, set()),
        (["ESTIMATED"], {"ESTIMATED"}),
        (("ice", "Estimated"), {"ICE", "ESTIMATED"}),
        (np.array(["ESTIMATED"], dtype=object), {"ESTIMATED"}),
        ("ESTIMATED|ICE", {"ESTIMATED", "ICE"}),
        ("", set()),
        (float("nan"), set()),
    ],
)
def test_qualifier_tokens_handles_list_and_string_forms(value, expected):
    assert sf._qualifier_tokens(value) == expected


def test_waterdata_flags():
    qualifier = pd.Series([None, ["ESTIMATED"], ["ICE"], None, ["ESTIMATED"]], dtype=object)
    approval = pd.Series(["Approved", "Approved", "Approved", "Provisional", "Provisional"])
    flags = sf._waterdata_qual_flags(qualifier, approval)
    assert flags.dtype == np.int8
    # ICE implies estimated (ice-affected values are estimates)
    assert flags.tolist() == [0, E, E | I, P, E | P]


def test_owrd_flags():
    df = pd.DataFrame(
        {
            "estimated": [np.nan, "Estimated", np.nan, np.nan, "Estimated"],
            "revised": [np.nan, np.nan, "Revised", np.nan, np.nan],
            "published_status": ["Published", "Published", "Published", "Raw", "Provisional"],
        }
    )
    assert sf._owrd_qual_flags(df).tolist() == [0, E, R, P, E | P]


def test_owrd_flags_tolerate_missing_columns():
    df = pd.DataFrame({"published_status": ["Preliminary", "Missing"]})
    assert sf._owrd_qual_flags(df).tolist() == [P, 0]


def test_finalize_qual_var_roundtrip(tmp_path):
    idx = pd.MultiIndex.from_tuples(
        [("01014000", pd.Timestamp("2000-01-01")), ("01014000", pd.Timestamp("2000-01-02")),
         ("14131400", pd.Timestamp("2000-01-01"))],
        names=["poi_gage_id", "time"],
    )
    df = pd.DataFrame({"discharge": [1.0, 2.0, 3.0], "discharge_qual": np.array([E, E | I, 0], dtype=np.int8)},
                      index=idx)
    ds = xr.Dataset.from_dataframe(df)  # absent (gage, day) becomes NaN
    sf._finalize_qual_var(ds)
    assert ds["discharge_qual"].dtype == np.int8
    assert int(ds["discharge_qual"].sel(poi_gage_id="14131400", time="2000-01-02")) == 0
    out = tmp_path / "q.nc"
    ds.to_netcdf(out)
    with xr.open_dataset(out) as back:
        assert back["discharge_qual"].dtype == np.int8
        assert list(back["discharge_qual"].attrs["flag_masks"]) == [1, 2, 4, 8]
        assert int(back["discharge_qual"].sel(poi_gage_id="01014000", time="2000-01-02")) == E | I


@pytest.mark.skipif(os.environ.get("NHM_ASSIST_NETWORK_TESTS") != "1",
                    reason="set NHM_ASSIST_NETWORK_TESTS=1 to query the WaterData API")
def test_live_waterdata_zigzag_estimated_count():
    from dataretrieval import waterdata

    df, _ = waterdata.get_daily(monitoring_location_id=["USGS-14131400"], parameter_code="00060",
                                statistic_id="00003", time="1979-01-01/1993-12-31", skip_geometry=True)
    flags = sf._waterdata_qual_flags(df["qualifier"], df["approval_status"])
    assert int(((flags & E) > 0).sum()) == 190
