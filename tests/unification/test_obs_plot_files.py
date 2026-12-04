import inspect

import numpy as np
import pandas as pd
import xarray as xr

from assist.common.assist_utilities import make_obs_plot_files


def test_signature_keeps_the_max_workers_knob():
    params = inspect.signature(make_obs_plot_files).parameters
    assert params["max_workers"].default == 8
    for required in ("start_date", "end_date", "gages_df", "xr_streamflow",
                     "Folium_maps_dir"):
        assert required in params


def _tiny_streamflow(gage_ids):
    time = pd.date_range("2020-01-01", periods=10, freq="D")
    data = np.arange(len(time) * len(gage_ids), dtype=float).reshape(
        len(time), len(gage_ids)
    )
    return xr.Dataset(
        {"discharge": (("time", "poi_gage_id"), data)},
        coords={"time": time, "poi_gage_id": list(gage_ids)},
    )


def test_writes_one_plot_file_per_gage(tmp_path):
    gage_ids = ["12345678", "87654321"]
    gages_df = pd.DataFrame(index=pd.Index(gage_ids, name="poi_gage_id"))
    make_obs_plot_files(
        start_date="01/01/2020",
        end_date="01/10/2020",
        gages_df=gages_df,
        xr_streamflow=_tiny_streamflow(gage_ids),
        Folium_maps_dir=tmp_path,
        max_workers=2,
    )
    for gage in gage_ids:
        assert (tmp_path / f"{gage}_streamflow_obs.txt").exists()


def test_existing_plot_files_are_not_regenerated(tmp_path):
    gage_ids = ["12345678"]
    marker = tmp_path / "12345678_streamflow_obs.txt"
    marker.write_text("ORIGINAL", encoding="utf-8")
    gages_df = pd.DataFrame(index=pd.Index(gage_ids, name="poi_gage_id"))
    make_obs_plot_files(
        start_date="01/01/2020",
        end_date="01/10/2020",
        gages_df=gages_df,
        xr_streamflow=_tiny_streamflow(gage_ids),
        Folium_maps_dir=tmp_path,
        max_workers=2,
    )
    assert marker.read_text(encoding="utf-8") == "ORIGINAL"


# The one deliberate departure from nhf's baseline: plotly express reads the
# global default template and walks its parent/child state while building a
# figure, which is not thread-safe. Eight concurrent px.line calls
# intermittently raise ValueError("Invalid value") out of
# apply_default_cascade, which killed a cold-start nhm notebook 1 run after
# writing only 8 of its obs-plot files. Serialising figure construction fixes
# it; the surrounding parallelism (data slicing, file writes) is untouched.
INTENDED_EDITS = [
    (
        """    from concurrent.futures import ThreadPoolExecutor, as_completed
    from tqdm.auto import tqdm
""",
        """    from concurrent.futures import ThreadPoolExecutor, as_completed
    from threading import Lock

    from tqdm.auto import tqdm

    _figure_lock = Lock()
""",
    ),
    (
        """        fig = px.line(
            ds_sub_df,
            x="time",
            y="discharge",
            markers=False,
            labels={
                "discharge": "Discharge",
                "time": "Date",
            },
        )
""",
        """        with _figure_lock:
            fig = px.line(
                ds_sub_df,
                x="time",
                y="discharge",
                markers=False,
                labels={
                    "discharge": "Discharge",
                    "time": "Date",
                },
            )
""",
    ),
    # Merged from feature/runner: gages_df is normally indexed by poi_gage_id,
    # but a reset_index upstream leaves it as a column instead -- and one gage
    # absent from xr_streamflow used to fail the whole batch rather than being
    # skipped.
    (
        """    poi_list = gages_df.index.tolist()
""",
        """    if "poi_gage_id" in gages_df.columns:
        poi_list = gages_df["poi_gage_id"].tolist()
    else:
        poi_list = gages_df.index.tolist()

    available = set(xr_streamflow.poi_gage_id.values.tolist())
    missing = [p for p in poi_list if p not in available]
    if missing:
        print(f"make_obs_plot_files: skipping {len(missing)} gage(s) not in xr_streamflow: {missing}")
    poi_list = [p for p in poi_list if p in available]
""",
    ),
    # Data-quality flags: when sf_efc.nc carries the discharge_qual bitmask,
    # estimated days (including ice-affected) are overlaid as black circles on
    # the observation line; otherwise one warning says how to re-pull the data.
    # (Applied after the lock edit above, so these match its output.)
    (
        """    _figure_lock = Lock()
""",
        """    _figure_lock = Lock()

    has_qual = "discharge_qual" in xr_streamflow.data_vars
    if has_qual:
        attrs = xr_streamflow["discharge_qual"].attrs
        masks = [int(m) for m in np.atleast_1d(attrs.get("flag_masks", [1, 2, 4, 8]))]
        meanings = str(attrs.get("flag_meanings", "estimated provisional ice_affected revised")).split()
        estimated_bit = dict(zip(meanings, masks)).get("estimated", 1)
    else:
        print(
            "make_obs_plot_files: sf_efc.nc has no data-quality flags (discharge_qual), so the "
            "gage plots show discharge only. To color observations by data quality, delete "
            "sf_efc.nc, waterdata_cache.nc and owrd_cache.nc in notebook_output_files/nc_files, "
            "and the existing *_streamflow_obs.txt plot files, then rerun this notebook."
        )
""",
    ),
    (
        """                    "time": "Date",
                },
            )
""",
        """                    "time": "Date",
                },
            )
            fig.update_traces(name="Observed", showlegend=True)

            if has_qual and "discharge_qual" in ds_sub_df:
                q = ds_sub_df["discharge_qual"].fillna(0).astype(int)
                sel = ((q & estimated_bit) > 0) & ds_sub_df["discharge"].notna()
                if sel.any():
                    fig.add_scatter(
                        x=ds_sub_df.loc[sel, "time"],
                        y=ds_sub_df.loc[sel, "discharge"],
                        mode="markers",
                        marker=dict(color="black", size=3, symbol="circle"),
                        name=f"Estimated ({int(sel.sum())} d)",
                    )
""",
    ),
    (
        """            showlegend=True,
            font=dict(family="Arial", size=10, color="#7f7f7f"),
""",
        """            showlegend=True,
            legend=dict(orientation="h", yanchor="top", y=-0.3, x=0, font=dict(size=9)),
            margin=dict(l=50, r=10, t=40, b=80),
            font=dict(family="Arial", size=10, color="#7f7f7f"),
""",
    ),
]


def test_copy_is_nhf_baseline_plus_only_the_thread_safety_fix():
    """Guard against a transcription slip during the verbatim copy, allowing
    only the substitutions in INTENDED_EDITS."""
    import ast

    from tests.unification.harness import BASELINE_REV, load_module_from_git

    nhf = load_module_from_git(
        BASELINE_REV,
        "src/assist/nhf/nhm_assist_utilities_v2.py",
        "baseline_nhf_for_obs_plots",
    )
    expected_source = inspect.getsource(nhf.make_obs_plot_files)
    for old_text, new_text in INTENDED_EDITS:
        assert old_text in expected_source, (
            f"nhf's baseline no longer contains {old_text[:60]!r}, so this "
            "intended-edit entry is stale and the test needs updating"
        )
        expected_source = expected_source.replace(old_text, new_text)

    mine = ast.dump(ast.parse(inspect.getsource(make_obs_plot_files)))
    theirs = ast.dump(ast.parse(expected_source))
    assert mine == theirs


def test_figure_construction_is_serialised():
    """The reason for the edit above: concurrent px.line is not thread-safe."""
    source = inspect.getsource(make_obs_plot_files)
    assert "_figure_lock = Lock()" in source
    assert "with _figure_lock:" in source
    lock_at = source.index("with _figure_lock:")
    px_at = source.index("px.line(")
    assert lock_at < px_at, "the lock must cover the px.line call"
