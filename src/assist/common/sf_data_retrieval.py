from __future__ import annotations


import pathlib as pl
import warnings
from io import StringIO
from urllib import request
from urllib.error import HTTPError
from urllib.request import urlopen, Request
import geopandas as gpd
import netCDF4
import numpy as np
import pandas as pd
import pathlib as pl

import pywatershed as pws
import xarray as xr
from rich.console import Console
from dataretrieval import waterdata
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import time

from shapely import make_valid

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Iterable, List, Tuple


def _safe_clip_mask(hru_gdf):
    """Return hru_gdf with geometries repaired via make_valid.

    geopandas.clip() internally unions the mask geometry; that union raises
    GEOSException when any source polygon is invalid (self-intersecting,
    NaN coords, unclosed ring, etc.). Repair upstream so .clip() can't trip.
    """
    return _repair_geometry(hru_gdf)


def _repair_geometry(gdf):
    """Return a copy of `gdf` with invalid geometries repaired via make_valid."""
    safe = gdf.copy()
    safe["geometry"] = safe.geometry.apply(
        lambda g: make_valid(g) if g is not None and not g.is_empty else g
    )
    return safe


def _safe_clip(target, mask):
    """Clip `target` by `mask` with BOTH sides repaired first.

    `_safe_clip_mask` alone is not enough. geopandas.clip() unions the mask and
    then intersects that union against the *target's* raw geometry, so an
    invalid polygon on either side raises
    `GEOSException: TopologyException: side location conflict`.

    This bit in practice: `data_dependencies/HUC2/HUC2.shp` ships 3 invalid
    polygons of 22, including HUC2 01 and 02 (self-intersections near
    -72.016, 41.315). Any subdomain overlapping those regions -- the v1.1
    byHWobs New England and Maine subdomains -- failed notebook 1 here, while
    domains elsewhere passed no matter how many invalid rings their own nhru
    layer carried.
    """
    return _repair_geometry(target).clip(_repair_geometry(mask))

from rich import pretty
from rich.progress import Progress
from assist.common.efc import efc
from assist.common.assist_utilities import fetch_waterdata_gage_info



con = Console()
pretty.install()
warnings.filterwarnings("ignore")

import os

# Silence dataretrieval's per-page "Retrieving: daily · 1 page · 50,000 rows"
# stderr line. The batch-level rich Progress bar in create_waterdata_sf_df
# already surfaces download progress, and writes to stderr from worker threads
# collide with rich.pretty.install() in Jupyter — the patched FileProxy reroutes
# each write through Console.print → publish_display_data → stderr.flush, which
# is the same patched stderr, causing unbounded recursion.
os.environ.setdefault("API_USGS_PROGRESS", "0")


def _ensure_usgs_pat_stripped():
    # dataretrieval uses API_USGS_PAT env var for Water Data APIs auth
    if "API_USGS_PAT" in os.environ and os.environ["API_USGS_PAT"] is not None:
        os.environ["API_USGS_PAT"] = os.environ["API_USGS_PAT"].strip()


# Per-day data-quality bitmask, carried as the int8 variable `discharge_qual` from
# each agency retrieval into sf_efc.nc. 0 means no flag (or the agency reports none).
# Downstream steps (e.g. PEST notebook 01) decide what to exclude.
QUAL_ESTIMATED = 1
QUAL_PROVISIONAL = 2
QUAL_ICE = 4
QUAL_REVISED = 8
QUAL_ATTRS = {
    "long_name": "Daily discharge data-quality flags (bitmask)",
    "flag_masks": [QUAL_ESTIMATED, QUAL_PROVISIONAL, QUAL_ICE, QUAL_REVISED],
    "flag_meanings": "estimated provisional ice_affected revised",
    "comment": (
        "USGS: qualifier ESTIMATED/ICE, approval_status Provisional. "
        "OWRD: estimated, revised, published_status Provisional/Preliminary/Raw. "
        "Ice-affected days also carry the estimated bit. 0 = no flag or not reported (ECY, BOR)."
    ),
}


def _qualifier_tokens(value) -> set:
    """Normalize a WaterData qualifier (list, tuple, array, str or None) to upper-case tokens."""
    if value is None:
        return set()
    if isinstance(value, str):
        items = value.replace("|", ",").split(",")
    else:
        try:
            items = list(value)
        except TypeError:
            items = [value]
    return {str(v).strip().upper() for v in items if v is not None and str(v).strip() and str(v) != "nan"}


def _waterdata_qual_flags(qualifier: pd.Series, approval_status: pd.Series) -> np.ndarray:
    """Bitmask from WaterData `qualifier` (list per day) and `approval_status`."""
    tokens = qualifier.map(_qualifier_tokens)
    flags = np.zeros(len(qualifier), dtype=np.int8)
    ice = tokens.map(lambda t: "ICE" in t).to_numpy(bool)
    est = tokens.map(lambda t: "ESTIMATED" in t).to_numpy(bool) | ice
    prov = approval_status.fillna("").astype(str).str.strip().str.lower().eq("provisional").to_numpy(bool)
    flags[est] |= QUAL_ESTIMATED
    flags[prov] |= QUAL_PROVISIONAL
    flags[ice] |= QUAL_ICE
    return flags


def _owrd_qual_flags(df: pd.DataFrame) -> np.ndarray:
    """Bitmask from OWRD `estimated`, `revised` and `published_status` columns."""
    n = len(df)
    col = lambda c: df[c].fillna("").astype(str).str.strip().str.lower() if c in df else pd.Series([""] * n, index=df.index)
    flags = np.zeros(n, dtype=np.int8)
    flags[col("estimated").eq("estimated").to_numpy(bool)] |= QUAL_ESTIMATED
    flags[col("published_status").isin(["provisional", "preliminary", "raw"]).to_numpy(bool)] |= QUAL_PROVISIONAL
    flags[col("revised").eq("revised").to_numpy(bool)] |= QUAL_REVISED
    return flags


def _finalize_qual_var(ds: xr.Dataset) -> None:
    """Make `discharge_qual` int8 with 0 for absent days, and set its attrs/encoding."""
    if "discharge_qual" not in ds:
        return
    ds["discharge_qual"] = ds["discharge_qual"].fillna(0).astype(np.int8)
    ds["discharge_qual"].attrs = dict(QUAL_ATTRS)
    ds["discharge_qual"].encoding = {"dtype": "i1", "_FillValue": None}


def _warn_if_cache_lacks_qual(df: pd.DataFrame, cache_file) -> None:
    if "discharge_qual" not in df.columns:
        con.print(
            f"[yellow]{cache_file.name} predates data-quality flags; its days are treated as "
            f"unflagged. Delete it to re-download with flags.[/yellow]"
        )


def owrd_scraper(station_nbr, start_date, end_date):
    """
    Acquires daily streamflow data from Oregon Water Resources Department (OWRD).

    Parameters
    ----------
    station_nbr : str
        Gage identification number.        
    start_date : str
        First date of timeseries data ("%m/%d/%Y").       
    end_date : str
        Last date of timeseries data ("%m/%d/%Y").

    Returns
    -------
    df: pandas DataFrame
        Dataframe containing OWRD mean daily streamflow data for the specified gage and date range.
    
    """
    
    # f string the parameters into the url address
    url = f"https://apps.wrd.state.or.us/apps/sw/hydro_near_real_time/hydro_download.aspx?station_nbr={station_nbr}&start_date={start_date}&end_date={end_date}&dataset=MDF&format=html"

    # open and decode the url
    resource = request.urlopen(url)
    content = resource.read().decode(resource.headers.get_content_charset())

    # Ugly parsing between pre tags
    # initializing substrings
    sub1 = "<pre>"
    sub2 = "</pre>"

    # getting index of substrings
    idx1 = content.index(sub1)
    idx2 = content.index(sub2)

    res = ""
    # getting elements in between
    for idx in range(idx1 + len(sub1), idx2):
        res = res + content[idx]

    # make and return the pandas df

    # NOTE:
    # Read in the csv file taking care to set the data types exactly. This is important for stability and functionality.
    # This should be done everytime the databases are read into this and future notebooks!

    # published_status / estimated / revised are kept for the data-quality flags
    # (see _owrd_qual_flags); download_date is dropped in create_OR_sf_df.
    col_names = [
        "station_nbr",
        "record_date",
        "mean_daily_flow_cfs",
        "published_status",
        "estimated",
        "revised",
        "download_date",
    ]
    col_types = [
        np.str_,
        np.str_,
        float,
        np.str_,
        np.str_,
        np.str_,
        np.str_,
    ]
    cols = dict(
        zip(col_names, col_types)
    )  # Creates a dictionary of column header and datatype called below.

    df = pd.read_csv(StringIO(res), sep="\t", header=0, dtype=cols)

    return df


def create_OR_sf_df(*,root_dir, control_file_name, model_dir, output_netcdf_filename, hru_gdf, gages_df):
    """
    Determines whether the subdomain intersects OR and proceeds to call owrd_scraper to generate owrd_df. 
    Exports OR streamflow data as cached netCDF file for faster dataframe access.

    Parameters
    ----------
    control : pywatershed Control object
        An instance of Control object, loaded from a control file with pywatershed.        
    model_dir : pathlib Path class
        Path object to the subdomain directory.        
    output_netcdf_filename : pathlib Path class
        output netCDF filename for cachefile, e.g., model_dir / "notebook_output_files/nc_files/sf_efc.nc"        
    hru_gdf : geopandas GeoDataFrame
        HRU geodataframe from GIS data in subdomain.        
    gages_df : pandas DataFrame
        Represents data pertaining to subdomain gages in parameter file, WaterData, and others.
        
    Returns
    -------
    owrd_df : pandas DataFrame
        Dataframe containing OWRD mean daily streamflow data for the specified gage and date range.
    
    """
    control = pws.Control.load_prms(
        model_dir / control_file_name, warn_unused_options=False
    )

    start_date = pd.to_datetime(str(control.start_time)).strftime("%m/%d/%Y")
    end_date = pd.to_datetime(str(control.end_time)).strftime("%m/%d/%Y")
    owrd_cache_file = (
        model_dir / "notebook_output_files" / "nc_files" / "owrd_cache.nc"
    )  # (eventually comment out)

    owrd_regions = ["16", "17", "18"]

    """
    Projections are ascribed geometry from the HRUs geodatabase (GIS).
    The NHM uses the NAD 1983 USGS Contiguous USA Albers projection EPSG# 102039.
    The geometry units of this projection are not useful for many notebook packages.
    The geodatabases are reprojected to World Geodetic System 1984.

    Options:
        crs = 3857, WGS 84 / Pseudo-Mercator - Spherical Mercator, Google Maps, OpenStreetMap, Bing, ArcGIS, ESRI.
        *crs = 4326, WGS 84 - WGS84 - World Geodetic System 1984, used in GPS
    """
    crs = 4326

    # Make a list if the HUC2 region(s) the subdomain intersects for WaterData queries.
    huc2_gdf = gpd.read_file(root_dir/"data_dependencies/HUC2/HUC2.shp").to_crs(crs)
    model_domain_regions = list((_safe_clip(huc2_gdf, hru_gdf).loc[:]["huc2"]).values)

    if any(item in owrd_regions for item in model_domain_regions):
        owrd_domain_txt = "The model domain intersects the Oregon state boundary. "
        if output_netcdf_filename.exists():
            owrd_domain_txt += "All available streamflow observations for gages in the gages file were previously retrieved from OWRD database and included in the sf_efc.nc file. [bold]To update OWRD data, delete sf_efc.nc and owrd_cache.nc[/bold] and rerun 1_Create_Streamflow_Observations.ipynb."
            owrd_df = pd.DataFrame()
        elif owrd_cache_file.exists():
            with xr.open_dataset(owrd_cache_file) as owrd_ds:
                owrd_df = owrd_ds.to_dataframe()
            print("Cached copy of OWRD data exists. To re-download the data, remove the cache file.")
            _warn_if_cache_lacks_qual(owrd_df, owrd_cache_file)
        else:
            print("Retrieving all available streamflow observations from OWRD database for gages in the gages file.")
            owrd_df_list = []
            failed_gages = []

            with Progress() as progress:
                task = progress.add_task("[cyan]Downloading OWRD data...", total=len(gages_df.index))

                def fetch_owrd(ii):
                    try:
                        return ii, owrd_scraper(ii, start_date, end_date)
                    except Exception as e:
                        return ii, None

                with ThreadPoolExecutor(max_workers=10) as executor:
                    futures = {executor.submit(fetch_owrd, ii): ii for ii in gages_df.index}
                    for future in as_completed(futures):
                        ii, result = future.result()
                        if result is not None and not result.empty:
                            owrd_df_list.append(result)
                        else:
                            failed_gages.append(ii)
                        progress.update(task, advance=1)

            if owrd_df_list:
                owrd_df = pd.concat(owrd_df_list)

                # Rename and format
                field_map = {
                    "station_nbr": "poi_gage_id",
                    "record_date": "time",
                    "mean_daily_flow_cfs": "discharge",
                    "station_name": "poi_name",
                }
                owrd_df.rename(columns=field_map, inplace=True)
                dtype_map = {"poi_gage_id": str, "time": "datetime64[ns]"}
                owrd_df = owrd_df.astype(dtype_map)
                owrd_df["discharge_qual"] = _owrd_qual_flags(owrd_df)
                drop_cols = ["download_date", "estimated", "revised", "published_status"]
                owrd_df.drop(columns=[col for col in drop_cols if col in owrd_df.columns], inplace=True)
                owrd_df["agency_id"] = "OWRD"
                owrd_df.set_index(["poi_gage_id", "time"], inplace=True)

                # Write to NetCDF
                owrd_ds = xr.Dataset.from_dataframe(owrd_df)
                _finalize_qual_var(owrd_ds)
                owrd_ds["discharge"].attrs = {"units": "ft3 s-1", "long_name": "discharge"}
                owrd_ds["poi_gage_id"].attrs = {"role": "timeseries_id", "long_name": "Point-of-Interest ID", "_Encoding": "ascii"}
                owrd_ds["agency_id"].attrs = {"_Encoding": "ascii"}
                owrd_ds["poi_gage_id"].encoding.update({"dtype": "S15", "char_dim_name": "poiid_nchars"})
                owrd_ds["time"].encoding.update({
                    "_FillValue": None,
                    "standard_name": "time",
                    "calendar": "standard",
                    "units": "days since 1940-01-01 00:00:00",
                })
                owrd_ds["agency_id"].encoding.update({"dtype": "S5", "char_dim_name": "agency_nchars"})
                var_encoding = dict(_FillValue=netCDF4.default_fillvals.get("f4"))
                for cvar in owrd_ds.data_vars:
                    if cvar not in ("agency_id", "discharge_qual"):
                        owrd_ds[cvar].encoding.update(var_encoding)
                owrd_ds.attrs = {"Description": "Streamflow data for PRMS", "FeatureType": "timeSeries"}

                print(f"OWRD daily streamflow observations retrieved for {len(owrd_df.index)}, writing data to {owrd_cache_file}.")
                owrd_ds.to_netcdf(owrd_cache_file)

                if failed_gages:
                    print(f"{len(failed_gages)} gages failed to retrieve data from OWRD: {failed_gages}")
                owrd_domain_txt += " All available streamflow observations for gages in the gages file were retrieved from OWRD database."
            else:
                owrd_domain_txt += " No available streamflow observations for gages in the gages file exist in the OWRD database."
                owrd_df = pd.DataFrame()
    else:
        owrd_domain_txt = "; the model domain is outside the Oregon state boundary."
        owrd_df = pd.DataFrame()

    con.print(owrd_domain_txt)
    return owrd_df



def ecy_scrape(station, ecy_years, ecy_start_date, ecy_end_date):
    """
    Acquires daily streamflow data from Washington Department of Ecology (ECY).
    Downloads a zip file containing annual DSG_DV.txt files for the station,
    extracts and parses each year's file, then cleans up the zip.

    Parameters
    ----------
    station : str
        Gage identification for ECY gage.        
    ecy_years : int range
        Range of years to acquire ECY data (comes from control file).        
    ecy_start_date : str
        First date of timeseries data ("%Y-%m-%d")        
    ecy_end_date :
        Last date of timeseries data ("%Y-%m-%d")
        
    Returns
    -------
    temp_df : pandas DataFrame or None
        Dataframe containing ECY mean daily streamflow data, or None if no data.
    
    """
    import zipfile
    import tempfile
    import os

    # Download the zip file containing all years of DSG data
    url = (
        f"https://apps.ecology.wa.gov/ContinuousFlowAndWQ/StationDetails/ExportData"
        f"?stationCD={station}&isAllYears=true&isAllParams=false"
        f"&startYear=0&endYear=0&paramArray=_DSG&SplitWaterYears=false"
    )
    print(f"Downloading ECY data for station {station}...")
    print(f"  {url}")

    try:
        req = Request(url, headers={'User-Agent': 'Mozilla/5.0 (nhm-assist)'})
        with urlopen(req) as response:
            zip_data = response.read()
    except HTTPError as e:
        print(f"  Failed to download zip for {station}: {e}")
        return None
    except Exception as e:
        print(f"  Error downloading zip for {station}: {e}")
        return None

    # Write zip to a temp file and extract
    ecy_df_list = []
    with tempfile.TemporaryDirectory() as tmp_dir:
        zip_path = os.path.join(tmp_dir, f"{station}_DSG.zip")
        with open(zip_path, 'wb') as f:
            f.write(zip_data)

        try:
            with zipfile.ZipFile(zip_path, 'r') as zf:
                # List files in the zip matching the DSG_DV pattern
                dv_files = [
                    name for name in zf.namelist()
                    if '_DSG_DV.txt' in name or '_DSG_DV.TXT' in name
                ]
                print(f"  Found {len(dv_files)} annual DSG_DV files in zip")

                for dv_file in dv_files:
                    # Extract year from filename (e.g., "32B100_2002_DSG_DV.txt")
                    try:
                        parts = os.path.basename(dv_file).split('_')
                        file_year = int(parts[1])
                    except (IndexError, ValueError):
                        continue

                    # Skip years outside the requested range
                    if file_year not in ecy_years:
                        continue

                    try:
                        with zf.open(dv_file) as txt_file:
                            lines = txt_file.read().decode('utf-8', errors='ignore').splitlines()

                        # Find the header line containing "DATE"
                        dateline = None
                        for number, line in enumerate(lines):
                            if "DATE" in line:
                                dateline = number
                                break

                        if dateline is None:
                            print(f"    No DATE header found in {dv_file}")
                            continue

                        # Read header columns and all data using pd.read_fwf
                        # This handles the variable-width columns properly
                        from io import StringIO
                        file_content = "\n".join(lines[dateline:])
                        df = pd.read_fwf(StringIO(file_content))

                        # Normalize column names to lowercase for matching
                        df.columns = [c.strip().upper() for c in df.columns]

                        # Keep only DATE and DISCHARGE columns (drop everything else)
                        # Look for columns containing these keywords
                        date_col = None
                        discharge_col = None
                        for col in df.columns:
                            if "DATE" in col:
                                date_col = col
                            elif "DISCHARGE" in col or "VALUE" in col or "DSG" in col:
                                discharge_col = col

                        # If no discharge column found by name, take the second column
                        if date_col is None:
                            date_col = df.columns[0]
                        if discharge_col is None and len(df.columns) >= 2:
                            discharge_col = df.columns[1]

                        if date_col is None or discharge_col is None:
                            print(f"    Could not identify date/discharge columns in {dv_file} for station {station}. "
                                  f"Available columns: {df.columns.tolist()}")
                            continue

                        df = df[[date_col, discharge_col]].copy()
                        df.columns = ["time", "discharge"]

                        df["time"] = pd.to_datetime(df["time"], errors="coerce")
                        df = df.dropna(subset=["time"])
                        df["poi_gage_id"] = station
                        df["discharge"] = pd.to_numeric(df["discharge"], errors="coerce")

                        # Specify data types
                        dtype_map = {"poi_gage_id": str, "time": "datetime64[ns]"}
                        df = df.astype(dtype_map)

                        df.set_index(["poi_gage_id", "time"], inplace=True)

                        # Filter to date range
                        idx = pd.IndexSlice
                        df = df.loc[idx[:, ecy_start_date:ecy_end_date], :]
                        df["agency_id"] = "ECY"

                        if len(df) > 0:
                            ecy_df_list.append(df)
                            print(f"    {dv_file}: {len(df)} records")

                    except Exception as ex:
                        print(f"    Error parsing {dv_file}: {ex}")
                        continue

        except zipfile.BadZipFile:
            print(f"  Downloaded file for {station} is not a valid zip")
            return None

    if ecy_df_list:
        temp_df = pd.concat(ecy_df_list)
        print(f"  Total: {len(temp_df)} records for {station}")
        return temp_df
    else:
        print(f"  No data for station {station} in date range.")
        return None


def create_ecy_sf_df(*, root_dir, control_file_name, model_dir, output_netcdf_filename, hru_gdf, gages_df):
    """
    Determines whether the subdomain intersects WA and proceeds to call ecy_scrape to generate ecy_df. 
    Exports WA streamflow data as cached netCDF file for faster dataframe access.

    Parameters
    ----------
    control : pywatershed Control object
        An instance of Control object, loaded from a control file with pywatershed.        
    model_dir : pathlib Path class
        Path object to the subdomain directory.        
    output_netcdf_filename : pathlib Path class
        output netCDF filename for cachefile, e.g., model_dir / "notebook_output_files/nc_files/sf_efc.nc"        
    hru_gdf : geopandas GeoDataFrame
        HRU geodataframe from GIS data in subdomain.        
    gages_df : pandas DataFrame
        Represents data pertaining to subdomain gages in parameter file, WaterData, and others.

    Returns
    -------
    ecy_df : pandas DataFrame
        Dataframe containing ECY mean daily streamflow data for the specified gage and date range.
        
    """
    control = pws.Control.load_prms(
        model_dir / control_file_name, warn_unused_options=False
    )
    ecy_regions = ["17"]

    """
    Projections are ascribed geometry from the HRUs geodatabase (GIS).
    The NHM uses the NAD 1983 USGS Contiguous USA Albers projection EPSG# 102039.
    The geometry units of this projection are not useful for many notebook packages.
    The geodatabases are reprojected to World Geodetic System 1984.

    Options:
        crs = 3857, WGS 84 / Pseudo-Mercator - Spherical Mercator, Google Maps, OpenStreetMap, Bing, ArcGIS, ESRI.
        *crs = 4326, WGS 84 - WGS84 - World Geodetic System 1984, used in GPS
    """
    crs = 4326

    # Make a list if the HUC2 region(s) the subdomain intersects for WaterData queries.
    huc2_gdf = gpd.read_file(root_dir/"data_dependencies/HUC2/HUC2.shp").to_crs(crs)
    model_domain_regions = list((_safe_clip(huc2_gdf, hru_gdf).loc[:]["huc2"]).values)
    ecy_df = pd.DataFrame()

    if any(item in ecy_regions for item in model_domain_regions):
        ecy_domain_txt = "The model domain intersects the Washington state boundary."
        if output_netcdf_filename.exists():
            ecy_domain_txt += " All available streamflow observations for gages in the gages file were previously retrieved from ECY database and included in the sf_efc.nc file. [bold]To update ECY data, delete sf_efc.nc and ecy_cache.nc [/bold]and rerun 1_Create_Streamflow_Observations.ipynb."
            pass
        else:
            """Check the gages_df for ECY gages."""
            ecy_gages = []
            gage_list = gages_df.index.to_list()
            for i in gage_list:
                # if len(i) == 6 and i.matches("^[A-Z]{1}\\d{3}")
                if (
                    len(i) == 6
                    and i[0:2].isdigit()
                    and i[2].isalpha()
                    and i[4:6].isdigit()
                ):
                    ecy_gages.append(i)
                else:
                    pass

            if ecy_gages:
                con.print(
                    f"{ecy_domain_txt} Retrieving all available streamflow observations from ECY database for ECY gages in the gages file."
                )
                #ecy_df = pd.DataFrame()
                ecy_df_list = []
                ecy_cache_file = (
                    model_dir / "notebook_output_files" / "nc_files" / "ecy_cache.nc"
                )  # This too will go away eventually and so will the if loop below

                if ecy_cache_file.exists():
                    with xr.open_dataset(ecy_cache_file) as ecy_ds:
                        ecy_df = ecy_ds.to_dataframe()
                    print(
                        "Cached copy of ECY data exists. To re-download the data, remove the cache file."
                    )
                    del ecy_ds
                else:
                    # Get start and end dates for ecy_scraper:
                    ecy_start_date = pd.to_datetime(str(control.start_time)).strftime(
                        "%Y-%m-%d"
                    )
                    ecy_end_date = pd.to_datetime(str(control.end_time)).strftime(
                        "%Y-%m-%d"
                    )

                    # Get WY range in years (add 1 year to date range because ecy is water year, add another year because range is not inclusive)
                    ecy_years = range(
                        pd.to_datetime(str(control.start_time)).year,
                        pd.to_datetime(str(control.end_time)).year + 2,
                    )

                    # 2) Go get the data
                    for ecy_gage_id in ecy_gages:
                        try:
                            ecy_df_list.append(
                                ecy_scrape(
                                    ecy_gage_id, ecy_years, ecy_start_date, ecy_end_date
                                )
                            )

                        except UnboundLocalError:
                            print(f"No data for {ecy_gage_id}")
                            pass

                    ecy_df = pd.concat(
                        ecy_df_list
                    )  # Converts the list of ecy gage df's to a single df

                    # set the multiIndex
                    # ecy_df.set_index(['poi_gage_id', 'time'], inplace=True)

                    ecy_df = ecy_df[
                        ~ecy_df.index.duplicated(keep="first")
                    ]  # overlap in ecy records for 10-1, drop duplicates for xarray

                    # Add new fields
                    ecy_df["agency_id"] = (
                        "ECY"  # Creates tags for all ECY daily streamflow data
                    )

                    # Write ecy_df as netcdf (.nc) file
                    ecy_ds = xr.Dataset.from_dataframe(ecy_df)

                    # Set attributes for the variables
                    ecy_ds["discharge"].attrs = {
                        "units": "ft3 s-1",
                        "long_name": "discharge",
                    }
                    ecy_ds["poi_gage_id"].attrs = {
                        "role": "timeseries_id",
                        "long_name": "Point-of-Interest ID",
                        "_Encoding": "ascii",
                    }
                    ecy_ds["agency_id"].attrs = {"_Encoding": "ascii"}

                    # Set encoding
                    # See 'String Encoding' section at https://crusaderky-xarray.readthedocs.io/en/latest/io.html
                    ecy_ds["poi_gage_id"].encoding.update(
                        {"dtype": "S15", "char_dim_name": "poiid_nchars"}
                    )

                    ecy_ds["time"].encoding.update(
                        {
                            "_FillValue": None,
                            "standard_name": "time",
                            "calendar": "standard",
                            "units": "days since 1940-01-01 00:00:00",
                        }
                    )

                    ecy_ds["agency_id"].encoding.update(
                        {"dtype": "S5", "char_dim_name": "agency_nchars"}
                    )

                    # Add fill values to the data variables
                    var_encoding = dict(_FillValue=netCDF4.default_fillvals.get("f4"))

                    for cvar in ecy_ds.data_vars:
                        if cvar not in ["agency_id"]:
                            ecy_ds[cvar].encoding.update(var_encoding)

                    # add global attribute metadata
                    ecy_ds.attrs = {
                        "Description": "Streamflow data for PRMS",
                        "FeatureType": "timeSeries",
                    }

                    # Write the dataset to a netcdf file
                    ecy_ds.to_netcdf(ecy_cache_file)
            else:
                ecy_domain_txt += " No gages in the gages file are ECY managed gages."
                #ecy_df = pd.DataFrame()
    else:
        ecy_domain_txt = "The model domain is outside the Washinton state boundary."
        #ecy_df = pd.DataFrame()
        #ecy_df = pd.DataFrame()
    con.print(ecy_domain_txt)
    return ecy_df

def _chunked(seq: List[str], n: int) -> Iterable[List[str]]:
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


def _as_monitoring_location_ids(site_ids: Iterable) -> List[str]:
    """
    Convert site numbers like '01646500' (or int 1646500) into Water Data API IDs like 'USGS-01646500'.
    The waterdata module examples use monitoring_location_id values like 'USGS-01646500'.
    """
    out = []
    for s in site_ids:
        if pd.isna(s):
            continue
        s = str(s).strip()
        if s.startswith("USGS-"):
            out.append(s)
            continue
        # If numeric and <= 8 chars, pad to preserve leading zeros (common if read as int)
        if s.isdigit() and len(s) <= 8:
            s = s.zfill(8)
        out.append(f"USGS-{s}")
    return out


WATERDATA_RETRY_MAX = 3
WATERDATA_RETRY_BASE_SECONDS = 1.0
WATERDATA_BATCH_STAGGER_SECONDS = 0.25
_WATERDATA_RETRYABLE_STATUSES = {429, 502, 503, 504}


try:
    # dataretrieval exposes ChunkInterrupted for resumable mid-stream failures
    # on large multi-site WaterData queries (.call.resume() picks up surviving chunks).
    from dataretrieval.waterdata.chunking import ChunkInterrupted
except Exception:  # pragma: no cover - older dataretrieval without chunking
    ChunkInterrupted = None  # type: ignore[assignment,misc]


def _should_retry_waterdata(exc: Exception) -> bool:
    """Return True for transient API errors worth retrying."""
    if ChunkInterrupted is not None and isinstance(exc, ChunkInterrupted):
        return True
    if isinstance(exc, requests.exceptions.HTTPError):
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return status in _WATERDATA_RETRYABLE_STATUSES
    if isinstance(exc, (requests.exceptions.ConnectionError, requests.exceptions.Timeout)):
        return True
    # Heuristic fallback for wrapped errors that lose the original type.
    msg = str(exc)
    return any(code in msg for code in ("429", "502", "503", "504"))


@dataclass
class WaterDataBatchResult:
    df: pd.DataFrame
    missing_ids: List[str]
    error: str | None = None


def fetch_daily_discharge_batch(
    monitoring_location_ids: List[str],
    *,
    start_date: str,
    end_date: str,
    parameter_code: str = "00060",
    statistic_id: str = "00003",
    skip_geometry: bool = True,
    limit: int = 50000,
    max_retries: int = WATERDATA_RETRY_MAX,
    retry_base_seconds: float = WATERDATA_RETRY_BASE_SECONDS,
) -> WaterDataBatchResult:
    """
    Pull daily mean discharge for a batch of sites using the modern Water Data APIs.
    - get_daily supports multiple monitoring_location_id values per call.
    - Responses may be paged; dataretrieval stitches pages together; limit controls page size.
    - Retries up to max_retries on HTTP 429/502/503/504 + connection/timeout
      errors with exponential backoff; non-transient errors return immediately.
    - For dataretrieval ChunkInterrupted / ServiceInterrupted (mid-stream failure
      on a large multi-site request), resumes from `.call.resume()` so completed
      sub-requests are not re-issued.
    """
    time_range = f"{start_date}/{end_date}"
    last_error_msg: str | None = None
    resumable_call = None  # set by ChunkInterrupted; resumed on next attempt

    for attempt in range(max_retries + 1):
        try:
            if resumable_call is not None:
                df, md = resumable_call.resume()
            else:
                df, md = waterdata.get_daily(
                    monitoring_location_id=monitoring_location_ids,
                    parameter_code=parameter_code,
                    statistic_id=statistic_id,
                    time=time_range,
                    skip_geometry=skip_geometry,
                    limit=limit,
                )

            if df is None or len(df) == 0:
                return WaterDataBatchResult(df=pd.DataFrame(), missing_ids=list(monitoring_location_ids))

            found = set(df["monitoring_location_id"].astype(str).unique())
            missing = [mid for mid in monitoring_location_ids if mid not in found]
            return WaterDataBatchResult(df=df, missing_ids=missing)

        except Exception as e:
            last_error_msg = str(e)
            if ChunkInterrupted is not None and isinstance(e, ChunkInterrupted):
                resumable_call = getattr(e, "call", None)
                wait = getattr(e, "retry_after", None)
                if wait is None:
                    wait = retry_base_seconds * (2 ** attempt)
            else:
                wait = retry_base_seconds * (2 ** attempt)
            if attempt >= max_retries or not _should_retry_waterdata(e):
                return WaterDataBatchResult(
                    df=pd.DataFrame(),
                    missing_ids=list(monitoring_location_ids),
                    error=last_error_msg,
                )
            time.sleep(wait)

    return WaterDataBatchResult(
        df=pd.DataFrame(),
        missing_ids=list(monitoring_location_ids),
        error=last_error_msg,
    )
import pathlib as pl
import xarray as xr
import netCDF4
import pandas as pd
import numpy as np


def create_waterdata_sf_df(
    *,
    root_dir,
    control_file_name,
    model_dir,
    output_netcdf_filename,
    hru_gdf,
    poi_df,
    waterdata_gage_nobs_min,
    seg_gdf,
    batch_size: int = 75,
    max_workers: int = 4,
):
    """
    Create a dataframe for Water Data API gages in the model domain

    Parameters
    ----------
    root_dir: pathlib Path class
        Path object to the nhm-assist root directory.
    control_file_name: pathlib Path class
        Path object to the control file.        
    model_dir: pathlib Path class
        Path object to the subdomain directory.        
    output_netcdf_filename: pathlib Path class
        Output netCDF filename for cachefile, e.g., model_dir / "notebook_output_files/nc_files/sf_efc.nc"        
    hru_gdf: geopandas GeoDataFrame
        HRU geopandas.GeoDataFrame() from GIS data in subdomain.        
    poi_df: pandas DataFrame
        Dataframe containing gages.        
    waterdata_gage_nobs_min: int
        Minimum number of days for Water Data API gage to be considered as potential poi.
    seg_gdf: geopandas GeoDataFrame
        Segments geopandas.GeoDataFrame() from GIS data in subdomain.
    batch_size: int
        Number of monitoring locations to request per batch.
    max_workers: int
        Maximum number of worker threads used for batched requests.
        
    Returns
    -------
    waterdata_df: pandas DataFrame
        Dataframe of Water Data API gages.
        
    """
    _ensure_usgs_pat_stripped()

    waterdata_cache_file = (
        model_dir / "notebook_output_files" / "nc_files" / "waterdata_cache.nc"
    )
    control = pws.Control.load_prms(
        pl.Path(model_dir / control_file_name), warn_unused_options=False
    )
    waterdata_gages_file = model_dir / "metadata/WaterDataGages.csv"

    waterdata_gage_info_aoi = fetch_waterdata_gage_info(
        root_dir=root_dir,
        model_dir=model_dir,
        control_file_name=control_file_name,
        waterdata_gage_nobs_min=waterdata_gage_nobs_min,
        hru_gdf=hru_gdf,
        seg_gdf=seg_gdf,
        poi_df=poi_df,
    )

    if waterdata_cache_file.exists():
        with xr.open_dataset(waterdata_cache_file) as waterdata_ds:
            waterdata_df = waterdata_ds.to_dataframe()
            print(
                "Cached copy of streamflow data exists. "
                "To re-download, remove the cache file."
            )
            del waterdata_ds
        _warn_if_cache_lacks_qual(waterdata_df, waterdata_cache_file)
        return waterdata_df

    waterdata_start = pd.to_datetime(str(control.start_time)).strftime("%Y-%m-%d")
    waterdata_end = pd.to_datetime(str(control.end_time)).strftime("%Y-%m-%d")

    # Build Water Data API monitoring_location_ids
    site_ids = waterdata_gage_info_aoi["poi_gage_id"].tolist()
    monitoring_ids = _as_monitoring_location_ids(site_ids)

    # Download in batches
    all_parts = []
    err_batches = []
    missing_ids_all = []

    with Progress() as progress:
        task = progress.add_task(
            "[red]Downloading (Water Data API)...", total=len(monitoring_ids)
        )

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {}
            for batch_index, batch in enumerate(_chunked(monitoring_ids, batch_size)):
                if batch_index > 0:
                    # Stagger submissions so the WaterData edge does not see
                    # a max_workers-wide burst of large multi-site queries.
                    time.sleep(WATERDATA_BATCH_STAGGER_SECONDS)
                fut = executor.submit(
                    fetch_daily_discharge_batch,
                    batch,
                    start_date=waterdata_start,
                    end_date=waterdata_end,
                    parameter_code="00060",
                    statistic_id="00003",
                    skip_geometry=True,
                    limit=50000,
                )
                future_map[fut] = len(batch)

            for fut in as_completed(future_map):
                batch_len = future_map[fut]
                res = fut.result()
                progress.update(task, advance=batch_len)

                if res.error is not None:
                    err_batches.append(res.error)
                    missing_ids_all.extend(res.missing_ids)
                    continue

                if len(res.missing_ids) > 0:
                    missing_ids_all.extend(res.missing_ids)

                if res.df is not None and len(res.df) > 0:
                    all_parts.append(res.df)

    if not all_parts:
        raise RuntimeError(
            "No daily discharge data returned from Water Data API for any requested sites "
            f"({len(monitoring_ids)} sites). First error: "
            f"{err_batches[0] if err_batches else 'None'}"
        )

    waterdata_raw_df = pd.concat(all_parts, ignore_index=True)

    # Normalize to expected schema
    waterdata_raw_df["poi_gage_id"] = (
        waterdata_raw_df["monitoring_location_id"]
        .astype(str)
        .str.split("-", n=1)
        .str[-1]
    )
    waterdata_raw_df["time"] = pd.to_datetime(
        waterdata_raw_df["time"], utc=True
    ).dt.tz_localize(None)
    waterdata_raw_df["discharge"] = pd.to_numeric(
        waterdata_raw_df["value"], errors="coerce"
    )
    waterdata_raw_df["agency_id"] = "USGS"
    waterdata_raw_df["discharge_qual"] = _waterdata_qual_flags(
        waterdata_raw_df["qualifier"] if "qualifier" in waterdata_raw_df else pd.Series([None] * len(waterdata_raw_df)),
        waterdata_raw_df["approval_status"] if "approval_status" in waterdata_raw_df else pd.Series([""] * len(waterdata_raw_df)),
    )

    # De-dupe in case multiple rows exist per site/time
    waterdata_raw_df = (
        waterdata_raw_df.sort_values(
            ["poi_gage_id", "time", "discharge"], ascending=[True, True, False]
        ).drop_duplicates(subset=["poi_gage_id", "time"], keep="first")
    )

    keep_always = set(poi_df["poi_gage_id"].astype(str).unique().tolist())
    obs_counts = waterdata_raw_df.groupby("poi_gage_id")["discharge"].apply(
        lambda s: s.notna().sum()
    )
    too_few = obs_counts[
        (obs_counts < waterdata_gage_nobs_min)
        & (~obs_counts.index.isin(keep_always))
    ].index.tolist()

    if too_few:
        con.print(
            f"{len(too_few)} gages had fewer obs than waterdata_gage_nobs_min "
            f"and will be omitted unless they appear in the parameter file.\n{too_few}"
        )
        waterdata_raw_df = waterdata_raw_df[
            ~waterdata_raw_df["poi_gage_id"].isin(too_few)
        ]

    # Report missing sites (not found / no data in range)
    if missing_ids_all:
        missing_site_nos = [m.split("-", 1)[-1] for m in sorted(set(missing_ids_all))]
        con.print(
            f"{len(set(missing_site_nos))} gages returned no rows from "
            f"Water Data API: {missing_site_nos}"
        )

    # Final index + xarray write
    waterdata_df = waterdata_raw_df[
        ["poi_gage_id", "time", "discharge", "agency_id", "discharge_qual"]
    ].copy()
    waterdata_df.set_index(["poi_gage_id", "time"], inplace=True)

    waterdata_ds = xr.Dataset.from_dataframe(waterdata_df)
    _finalize_qual_var(waterdata_ds)

    # attrs/encodings
    waterdata_ds["discharge"].attrs = {"units": "ft3 s-1", "long_name": "discharge"}
    waterdata_ds["poi_gage_id"].attrs = {
        "role": "timeseries_id",
        "long_name": "Point-of-Interest ID",
        "_Encoding": "ascii",
    }
    waterdata_ds["agency_id"].attrs = {"_Encoding": "ascii"}

    waterdata_ds["poi_gage_id"].encoding.update(
        {"dtype": "S15", "char_dim_name": "poiid_nchars"}
    )
    waterdata_ds["time"].encoding.update(
        {
            "_FillValue": None,
            "standard_name": "time",
            "calendar": "standard",
            "units": "days since 1940-01-01 00:00:00",
        }
    )
    waterdata_ds["agency_id"].encoding.update(
        {"dtype": "S5", "char_dim_name": "agency_nchars"}
    )

    var_encoding = dict(_FillValue=netCDF4.default_fillvals.get("f4"))
    for cvar in waterdata_ds.data_vars:
        if cvar not in ["agency_id", "discharge_qual"]:
            waterdata_ds[cvar].encoding.update(var_encoding)

    waterdata_ds.attrs = {
        "Description": "Streamflow data for PRMS",
        "FeatureType": "timeSeries",
    }

    con.print(
        f"Water Data API daily streamflow retrieved, writing data to "
        f"{waterdata_cache_file}."
    )
    waterdata_ds.to_netcdf(waterdata_cache_file)

    # Write gage list CSV (exclude too_few)
    out_gage_info = waterdata_gage_info_aoi[
        ~waterdata_gage_info_aoi["poi_gage_id"].astype(str).isin(too_few)
    ]
    waterdata_gages_file.parent.mkdir(parents=True, exist_ok=True)
    out_gage_info.to_csv(waterdata_gages_file, index=False)

    return waterdata_df


def create_sf_efc_df(
    *,
    output_netcdf_filename,
    owrd_df,
    ecy_df,
    waterdata_df,
    gages_df,
    bor_df=None,
):
    """
    Combines daily streamflow dataframes from various database retrievals, currently WaterData, OWRD, ECY,
    and optionally BOR Hydromet QU into one xarray dataset.

    Note: all WaterData data is mirrored the OWRD database without any primary source tag/flag, so
    this section will also determine the original source agency of each daily observation, OWRD vs. WaterData.
    ECY does not republish WaterData data as not USGS gages are in the ECY database.

    The function will will also add to the xarray station information from the gages.csv file.
    The function will also add efc flow classifications to each daily streamflow (Ref from Parker).

    Finally the function will write the xarray to a netcdf file, sf_efc.nc meant to replace the sf.nc file provided
    with the subabsin model.

    Parameters
    ----------        
    output_netcdf_filename : pathlib Path class
        output netCDF filename for cachefile, e.g., model_dir / "notebook_output_files/nc_files/sf_efc.nc"        
    owrd_df : pandas DataFrame
        Dataframe containing OWRD mean daily streamflow data for the specified gage and date range.        
    ecy_df : pandas DataFrame
        Dataframe containing ECY mean daily streamflow data for the specified gage and date range.        
    waterdata_df : pandas DataFrame
        Dataframe of WaterData gages.
    gages_df : pandas DataFrame
        Represents data pertaining to subdomain gages in parameter file, WaterData, and others.
    
    Returns
    -------
    xr_streamflow: xarray dataset
        Dataset containing streamflow data for all gages, including those from agencies outside USGS if applicable.
        
    """

    if output_netcdf_filename.exists():
        with xr.open_dataset(output_netcdf_filename) as sf:
            xr_streamflow = sf
            del sf
        con.print(
            "All available streamflow observations were previously retrieved and included in the sf_efc.nc file. [bold]To update delete sf_efc.nc[/bold] and rerun 1_Create_Streamflow_Observations.ipynb."
        )
    else:
        streamflow_df = waterdata_df.copy()  # Sets streamflow file to default, waterdata_df

        if (
            not owrd_df.empty
        ):  # If there is an owrd_df, it will be combined with streamflow_df and rewrite the streamflow_df
            # Merge WaterData and OWRD
            streamflow_df = pd.concat([streamflow_df, owrd_df])  # Join the two datasets
            # Drop duplicated indexes, keeping the first occurence (USGS occurs first)
            # try following this thing: https://saturncloud.io/blog/how-to-drop-duplicated-index-in-a-pandas-dataframe-a-complete-guide/#:~:text=Pandas%20provides%20the%20drop_duplicates(),names%20to%20the%20subset%20parameter.
            streamflow_df = streamflow_df[~streamflow_df.index.duplicated(keep="first")]
        else:
            pass

        if (
            not ecy_df.empty
        ):  # If there is an ecy_df, it will be combined with streamflow_df and rewrite the streamflow_df
            streamflow_df = pd.concat([streamflow_df, ecy_df])
            streamflow_df = streamflow_df[~streamflow_df.index.duplicated(keep="last")]
        else:
            pass

        if bor_df is not None and not bor_df.empty:
            streamflow_df = pd.concat([streamflow_df, bor_df])
            streamflow_df = streamflow_df[~streamflow_df.index.duplicated(keep="last")]

        # Data-quality bitmask: sources without flags (ECY, BOR, pre-flag caches) -> 0.
        if "discharge_qual" not in streamflow_df.columns:
            streamflow_df["discharge_qual"] = 0
        streamflow_df["discharge_qual"] = streamflow_df["discharge_qual"].fillna(0).astype(np.int8)

        # Ensure gages_df is indexed by poi_gage_id to match streamflow_df
        gages_for_xr = gages_df.copy()
        if "poi_gage_id" in gages_for_xr.columns:
            gages_for_xr = gages_for_xr.drop_duplicates(subset="poi_gage_id", keep="first")
            gages_for_xr = gages_for_xr.set_index("poi_gage_id")
            
        xr_station_info = xr.Dataset.from_dataframe(
            gages_for_xr
        )  # gages_df is the new source of gage metadata
        xr_streamflow_only = xr.Dataset.from_dataframe(streamflow_df)
        xr_streamflow = xr.merge(
            [xr_streamflow_only, xr_station_info], combine_attrs="drop_conflicts"
        )
        # test_poi = xr_streamflow.poi_gage_id.values[2]

        # xr_streamflow.agency_id.sel(poi_gage_id=test_poi).to_dataframe().agency_id.unique()
        xr_streamflow = xr_streamflow.sortby(
            "time", ascending=True
        )  # bug fix for xarray

        """
        Set attributes for the variables
        """
        xr_streamflow["discharge"].attrs = {
            "units": "ft3 s-1",
            "long_name": "discharge",
        }
        xr_streamflow["drainage_area"].attrs = {
            "units": "mi2",
            "long_name": "Drainage Area",
        }
        xr_streamflow["drainage_area_contrib"].attrs = {
            "units": "mi2",
            "long_name": "Effective drainage area",
        }
        xr_streamflow["latitude"].attrs = {
            "units": "degrees_north",
            "long_name": "Latitude",
        }
        xr_streamflow["longitude"].attrs = {
            "units": "degrees_east",
            "long_name": "Longitude",
        }
        xr_streamflow["poi_gage_id"].attrs = {
            "role": "timeseries_id",
            "long_name": "Point-of-Interest ID",
            "_Encoding": "ascii",
        }
        xr_streamflow["poi_name"].attrs = {
            "long_name": "Name of POI station",
            "_Encoding": "ascii",
        }
        xr_streamflow["time"].attrs = {"standard_name": "time"}
        xr_streamflow["poi_agency"].attrs = {"_Encoding": "ascii"}
        xr_streamflow["agency_id"].attrs = {"_Encoding": "ascii"}

        # Set encoding
        # See 'String Encoding' section at https://crusaderky-xarray.readthedocs.io/en/latest/io.html
        xr_streamflow["poi_gage_id"].encoding.update(
            {"dtype": "S15", "char_dim_name": "poiid_nchars"}
        )

        xr_streamflow["time"].encoding.update(
            {
                "_FillValue": None,
                "calendar": "standard",
                "units": "days since 1940-01-01 00:00:00",
            }
        )

        xr_streamflow["latitude"].encoding.update({"_FillValue": None})
        xr_streamflow["longitude"].encoding.update({"_FillValue": None})

        xr_streamflow["agency_id"].encoding.update(
            {"dtype": "S5", "char_dim_name": "agency_nchars"}
        )

        xr_streamflow["poi_name"].encoding.update(
            {"dtype": "S50", "char_dim_name": "poiname_nchars"}
        )

        xr_streamflow["poi_agency"].encoding.update(
            {"dtype": "S5", "char_dim_name": "mro_nchars", "_FillValue": ""}
        )
        _finalize_qual_var(xr_streamflow)
        # Add fill values to the data variables
        var_encoding = dict(_FillValue=netCDF4.default_fillvals.get("f4"))

        for cvar in xr_streamflow.data_vars:
            if xr_streamflow[cvar].dtype != object and cvar not in [
                "latitude",
                "longitude",
                "discharge_qual",
            ]:
                xr_streamflow[cvar].encoding.update(var_encoding)

        # add global attribute metadata
        xr_streamflow.attrs = {
            "Description": "Streamflow data for PRMS",
            "FeatureType": "timeSeries",
        }

        """
        Assign EFC values to the Xarray dataset
        """
        """
        Attributes for the EFC-related variables
        """
        attributes = {
            "efc": {
                "dtype": np.int32,
                "attrs": {
                    "long_name": "Extreme flood classification",
                    "_FillValue": -1,
                    "valid_range": [1, 5],
                    "flag_values": [1, 2, 3, 4, 5],
                    "flag_meanings": "large_flood small_flood high_flow_pulse low_flow extreme_low_flow",
                },
            },
            "ri": {
                "dtype": np.float32,
                "attrs": {
                    "long_name": "Recurrence interval",
                    "_FillValue": 9.96921e36,
                    "units": "year",
                },
            },
            "high_low": {
                "dtype": np.int32,
                "attrs": {
                    "long_name": "Discharge classification",
                    "_FillValue": -1,
                    "valid_range": [1, 3],
                    "flag_values": [1, 2, 3],
                    "flag_meanings": "low_flow ascending_limb descending_limb",
                },
            },
        }

        """
        """

        var_enc = {}
        for var, info in attributes.items():
            # Add the variable
            xr_streamflow[var] = xr.zeros_like(
                xr_streamflow["discharge"], dtype=info["dtype"]
            )

            var_enc[var] = {"zlib": True, "complevel": 2}

            # Take care of the attributes
            del xr_streamflow[var].attrs["units"]

            for kk, vv in info["attrs"].items():
                if kk == "_FillValue":
                    var_enc[var][kk] = vv
                else:
                    xr_streamflow[var].attrs[kk] = vv
        """
        Prepare efc variables
        """
        flow_col = "discharge"

        for pp in xr_streamflow.poi_gage_id.data:
            try:
                df = efc(
                    xr_streamflow.discharge.sel(poi_gage_id=pp).to_dataframe(),
                    flow_col=flow_col,
                )

                # Add EFC values to the xarray dataset for the poi
                xr_streamflow["efc"].sel(poi_gage_id=pp).data[:] = df.efc.values
                xr_streamflow["high_low"].sel(poi_gage_id=pp).data[:] = df.high_low.values
                xr_streamflow["ri"].sel(poi_gage_id=pp).data[:] = df.ri.values
            except TypeError:
                pass

        """
        """
        xr_streamflow.to_netcdf(output_netcdf_filename)

    return xr_streamflow
