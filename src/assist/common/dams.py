"""Dams in a model domain: NID (existing) + American Rivers and USGS (removed).

Removed dams come from the American Rivers Dam Removal Database (national list),
with detail filled from the USGS Dam Removal Science Database where the two link
by AR_ID; USGS records not in American Rivers are kept.

Builds ``<model_dir>/GIS/dams.gpkg`` (layer ``dams``) once and reuses it. Delete the
file to rebuild. See docs/design/specs/2026-12-04-dams-layer-design.md.
"""
from __future__ import annotations

import io
import pathlib as pl

import geopandas as gpd
import numpy as np
import pandas as pd
import requests

NID_QUERY_URL = (
    "https://geospatial.sec.usace.army.mil/dls/rest/services/NID/"
    "National_Inventory_of_Dams_Public_Service/FeatureServer/0/query"
)
NID_FIELDS = [
    "NIDID", "NAME", "OTHER_NAMES", "RIVER_OR_STREAM", "YEAR_COMPLETED", "NID_HEIGHT",
    "NID_STORAGE", "PRIMARY_PURPOSE", "HAZARD_POTENTIAL", "OPERATIONAL_STATUS",
    "WEBSITE_URL",
]
NID_PAGE = 2000  # FeatureServer maxRecordCount

DRSD_URL = (
    "https://www.sciencebase.gov/catalog/file/get/5ace95e3e4b0e2c2dd1a688f?f="
    "__disk__a5%2F71%2Fc5%2Fa571c5b8d3065855b1e15eab59ae3a78a8596300"
)
DRSD_FILENAME = "USGS_Dam_Removal_Database_v4.csv"
DRSD_CITATION = (
    "Duda, J.J., and others, 2018, USGS Dam Removal Science Database (ver. 4.0, "
    "June 2021): U.S. Geological Survey data release, https://doi.org/10.5066/P9IGEC9G."
)

AR_FIGSHARE_ARTICLE = 5234068  # American Rivers Dam Removal Database (latest version)
AR_FIGSHARE_API = f"https://api.figshare.com/v2/articles/{AR_FIGSHARE_ARTICLE}"
AR_CITATION = (
    "American Rivers, {year}, Raw Dataset: {name}: Figshare, "
    "https://doi.org/10.6084/m9.figshare.5234068."
)

M_TO_FT = 3.28084
M3_TO_ACFT = 1 / 1233.48184
DUPLICATE_DISTANCE_M = 100.0
CLIP_BUFFER_M = 500.0

DAM_COLUMNS = [
    "dam_id", "source", "name", "river", "status", "year_built", "year_removed",
    "years_active", "height_ft", "storage_acft", "purpose", "hazard", "nid_id", "url",
    "geometry",
]


# --------------------------------------------------------------------------- filters
def meets_nid_criteria(df: pd.DataFrame) -> pd.Series:
    """NID inclusion criteria: High/Significant hazard, or >=25 ft and >15 acre-ft,
    or >=50 acre-ft and >6 ft."""
    h = pd.to_numeric(df.get("NID_HEIGHT"), errors="coerce")
    s = pd.to_numeric(df.get("NID_STORAGE"), errors="coerce")
    hazard = df.get("HAZARD_POTENTIAL", pd.Series("", index=df.index)).fillna("").astype(str)
    hz = hazard.str.strip().str.lower().isin(["high", "significant"])
    return (hz | ((h >= 25) & (s > 15)) | ((s >= 50) & (h > 6))).fillna(False)


def years_active(year_built, year_removed) -> str:
    built = "unknown" if pd.isna(year_built) else str(int(year_built))
    if pd.isna(year_removed):
        return f"{built}\u2013present"
    return f"{built}\u2013{int(year_removed)}"


# --------------------------------------------------------------------------- NID
def fetch_nid_dams(bbox, session: requests.Session | None = None, timeout: int = 120) -> pd.DataFrame:
    """All NID records in a WGS84 bbox (min_lon, min_lat, max_lon, max_lat)."""
    s = session or requests.Session()
    params = {
        "where": "1=1",
        "geometry": ",".join(str(v) for v in bbox),
        "geometryType": "esriGeometryEnvelope",
        "inSR": 4326,
        "outSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": ",".join(NID_FIELDS),
        "returnGeometry": "true",
        "orderByFields": "OBJECTID",
        "resultRecordCount": NID_PAGE,
        "f": "json",
    }
    rows, offset = [], 0
    while True:
        r = s.get(NID_QUERY_URL, params={**params, "resultOffset": offset}, timeout=timeout)
        r.raise_for_status()
        js = r.json()
        if "error" in js:
            raise RuntimeError(f"NID query failed: {js['error']}")
        feats = js.get("features", [])
        for f in feats:
            g = f.get("geometry") or {}
            rows.append({**f["attributes"], "lon": g.get("x"), "lat": g.get("y")})
        if len(feats) < NID_PAGE and not js.get("exceededTransferLimit"):
            break
        offset += len(feats)
    return pd.DataFrame(rows, columns=NID_FIELDS + ["lon", "lat"])


def _nid_to_dams(nid: pd.DataFrame) -> gpd.GeoDataFrame:
    d = nid.dropna(subset=["lon", "lat"])
    out = pd.DataFrame({
        "dam_id": "NID-" + d["NIDID"].astype(str),
        "source": "NID",
        "name": d["NAME"].fillna("").astype(str).str.strip(),
        "river": d["RIVER_OR_STREAM"].fillna("").astype(str).str.strip(),
        "status": "active",
        "year_built": pd.to_numeric(d["YEAR_COMPLETED"], errors="coerce").where(lambda v: v > 0),
        "year_removed": np.nan,
        "height_ft": pd.to_numeric(d["NID_HEIGHT"], errors="coerce"),
        "storage_acft": pd.to_numeric(d["NID_STORAGE"], errors="coerce"),
        "purpose": d["PRIMARY_PURPOSE"].fillna("").astype(str),
        "hazard": d["HAZARD_POTENTIAL"].fillna("").astype(str),
        "nid_id": d["NIDID"].astype(str),
        "url": d["WEBSITE_URL"].fillna("").astype(str),
    })
    return gpd.GeoDataFrame(out, geometry=gpd.points_from_xy(d["lon"], d["lat"]), crs=4326)


# --------------------------------------------------------------------------- USGS removals
def load_usgs_removed_dams(cache_dir: pl.Path, session: requests.Session | None = None) -> pd.DataFrame:
    """National USGS Dam Removal Science Database flat file, downloaded once to cache_dir.

    The file has one row per citation; this returns one row per dam.
    """
    cache_dir = pl.Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / DRSD_FILENAME
    if not path.exists():
        s = session or requests.Session()
        r = s.get(DRSD_URL, timeout=300)
        r.raise_for_status()
        path.write_bytes(r.content)
    raw = path.read_bytes()
    try:
        df = pd.read_csv(io.BytesIO(raw), low_memory=False)
    except UnicodeDecodeError:
        df = pd.read_csv(io.BytesIO(raw), low_memory=False, encoding="latin-1")
    return df.drop_duplicates(subset=["DamAccessionNumber"]).reset_index(drop=True)


def _drsd_to_dams(drsd: pd.DataFrame) -> gpd.GeoDataFrame:
    d = drsd.copy()
    d["lat"] = pd.to_numeric(d["DamLatitude"], errors="coerce")
    d["lon"] = pd.to_numeric(d["DamLongitude"], errors="coerce")
    d = d.dropna(subset=["lat", "lon"])
    removed = pd.to_numeric(d["DamYearRemovalFinished"], errors="coerce")
    removed = removed.fillna(pd.to_numeric(d["DamYearRemovalBegan"], errors="coerce"))
    nid = d["DamNIDID"].fillna("").astype(str).str.strip()
    out = pd.DataFrame({
        "dam_id": "DRSD-" + d["DamAccessionNumber"].astype(str),
        "source": "USGS_DRSD",
        "name": d["DamName"].fillna("").astype(str).str.strip(),
        "river": d["DamRiverName"].fillna("").astype(str).str.strip(),
        "status": "removed",
        "year_built": pd.to_numeric(d["DamYearBuiltOriginalStructure"], errors="coerce"),
        "year_removed": removed,
        "height_ft": pd.to_numeric(d["DamHeight_m"], errors="coerce") * M_TO_FT,
        "storage_acft": pd.to_numeric(d["DamReservoirVolume_m3"], errors="coerce") * M3_TO_ACFT,
        "purpose": d["DamFunction"].fillna("").astype(str),
        "hazard": "",
        "nid_id": nid.where(nid.str.len() > 0, ""),
        "url": d["DamWebsite1"].fillna("").astype(str),
    })
    return gpd.GeoDataFrame(out, geometry=gpd.points_from_xy(d["lon"], d["lat"]), crs=4326)


# --------------------------------------------------------------------------- American Rivers
def load_american_rivers(cache_dir: pl.Path, session: requests.Session | None = None,
                         print_func=print) -> pd.DataFrame:
    """National American Rivers Dam Removal Database, downloaded once to cache_dir.

    The newest CSV in the Figshare article is used; once a copy is cached it is reused
    (delete it from cache_dir to pick up a newer release).
    """
    cache_dir = pl.Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = sorted(cache_dir.glob("ARDamRemovalList*.csv"))
    if cached:
        path = cached[-1]
    else:
        s = session or requests.Session()
        meta = s.get(AR_FIGSHARE_API, timeout=60)
        meta.raise_for_status()
        files = [f for f in meta.json().get("files", []) if f["name"].lower().endswith(".csv")]
        if not files:
            raise RuntimeError("American Rivers Figshare article has no CSV file.")
        f = files[0]
        r = s.get(f["download_url"], timeout=300)
        r.raise_for_status()
        path = cache_dir / f["name"]
        path.write_bytes(r.content)
        print_func(f"Downloaded {f['name']} (American Rivers Dam Removal Database).")
    raw = path.read_bytes()
    try:
        df = pd.read_csv(io.BytesIO(raw), low_memory=False, dtype={"AR_ID": str, "NID_ID": str})
    except UnicodeDecodeError:
        df = pd.read_csv(io.BytesIO(raw), low_memory=False, dtype={"AR_ID": str, "NID_ID": str},
                         encoding="latin-1")
    df.attrs["source_file"] = path.name
    return df


def _ar_to_dams(ar: pd.DataFrame) -> gpd.GeoDataFrame:
    d = ar.copy()
    d["lat"] = pd.to_numeric(d["Latitude"], errors="coerce")
    d["lon"] = pd.to_numeric(d["Longitude"], errors="coerce")
    d = d.dropna(subset=["lat", "lon"])
    nid = d["NID_ID"].fillna("").astype(str).str.strip()
    out = pd.DataFrame({
        "dam_id": "AR-" + d["AR_ID"].astype(str),
        "source": "AmericanRivers",
        "name": d["Dam_Name"].fillna("").astype(str).str.strip(),
        "river": d["River"].fillna("").astype(str).str.strip(),
        "status": "removed",
        "year_built": pd.to_numeric(d["Year_Built"], errors="coerce"),
        "year_removed": pd.to_numeric(d["Year_Removed"], errors="coerce"),
        "height_ft": pd.to_numeric(d["Dam_Height_ft"], errors="coerce"),
        "storage_acft": np.nan,
        "purpose": d["Original_Use"].fillna("").astype(str),
        "hazard": "",
        "nid_id": nid,
        "url": "",
        "ar_id": d["AR_ID"].astype(str),
    })
    return gpd.GeoDataFrame(out, geometry=gpd.points_from_xy(d["lon"], d["lat"]), crs=4326)


def combine_removed(ar: gpd.GeoDataFrame, drsd: gpd.GeoDataFrame, drsd_ar_ids: pd.Series,
                    print_func=print) -> gpd.GeoDataFrame:
    """American Rivers is the removal list; USGS science-database dams link to it by AR_ID.

    A USGS record with a matching AR_ID fills gaps in the American Rivers record and is
    dropped; USGS records without a match are kept.
    """
    drsd = drsd.reset_index(drop=True).copy()
    ids = drsd_ar_ids.reset_index(drop=True).fillna("").astype(str).str.strip()
    ar = ar.reset_index(drop=True).copy()
    pos = {a: i for i, a in enumerate(ar["ar_id"])}
    matched = []
    for j, a in enumerate(ids):
        i = pos.get(a) if a else None
        if i is None:
            continue
        matched.append(j)
        for col in ("year_built", "year_removed", "height_ft", "storage_acft"):
            if pd.isna(ar.at[i, col]) and not pd.isna(drsd.at[j, col]):
                ar.at[i, col] = drsd.at[j, col]
        if not ar.at[i, "nid_id"] and drsd.at[j, "nid_id"]:
            ar.at[i, "nid_id"] = drsd.at[j, "nid_id"]
        if not ar.at[i, "url"] and drsd.at[j, "url"]:
            ar.at[i, "url"] = drsd.at[j, "url"]
        ar.at[i, "source"] = "AmericanRivers+USGS_DRSD"
    rest = drsd.drop(index=matched)
    if len(rest):
        print_func(f"Dams: {len(rest)} USGS removal record(s) not in American Rivers were added.")
    merged = pd.concat([ar.drop(columns=["ar_id"]), rest], ignore_index=True)
    return gpd.GeoDataFrame(merged, geometry="geometry", crs=4326)


# --------------------------------------------------------------------------- merge
def merge_active_and_removed(active: gpd.GeoDataFrame, removed: gpd.GeoDataFrame,
                             print_func=print) -> gpd.GeoDataFrame:
    """Drop NID records that are the same dam as a removal record (removed wins).

    Match on NID ID first, then on distance <= DUPLICATE_DISTANCE_M.
    """
    if removed.empty or active.empty:
        merged = pd.concat([active, removed], ignore_index=True)
        return gpd.GeoDataFrame(merged, geometry="geometry", crs=4326)
    drop, pairs = set(), []
    by_id = active.reset_index(drop=True)
    id_index = {nid: i for i, nid in enumerate(by_id["nid_id"])}
    removed = removed.reset_index(drop=True).copy()
    a_m = by_id.to_crs(5070)
    r_m = removed.to_crs(5070)
    for j, row in removed.iterrows():
        i = id_index.get(row["nid_id"]) if row["nid_id"] else None
        if i is None:
            dist = a_m.distance(r_m.geometry.iloc[j])
            if len(dist) and dist.min() <= DUPLICATE_DISTANCE_M:
                i = int(dist.idxmin())
        if i is not None and i not in drop:
            drop.add(i)
            pairs.append((by_id.at[i, "dam_id"], row["dam_id"]))
            for col in ("year_built", "height_ft", "storage_acft"):
                if pd.isna(removed.at[j, col]) and not pd.isna(by_id.at[i, col]):
                    removed.at[j, col] = by_id.at[i, col]
    if pairs:
        print_func(f"Dams: {len(pairs)} NID record(s) matched to USGS removal records "
                   f"(kept as removed): {pairs}")
    merged = pd.concat([by_id.drop(index=list(drop)), removed], ignore_index=True)
    return gpd.GeoDataFrame(merged, geometry="geometry", crs=4326)


def build_dams_gdf(*, hru_gdf: gpd.GeoDataFrame, cache_dir: pl.Path,
                   session: requests.Session | None = None, print_func=print) -> gpd.GeoDataFrame:
    """Dams within the HRUs (plus a small buffer), NID-criteria filtered, with status."""
    domain = gpd.GeoDataFrame(geometry=[hru_gdf.to_crs(5070).geometry.union_all().buffer(CLIP_BUFFER_M)],
                              crs=5070)
    bbox = tuple(domain.to_crs(4326).total_bounds)

    nid = fetch_nid_dams(bbox, session=session)
    keep = meets_nid_criteria(nid)
    print_func(f"Dams: NID returned {len(nid)} record(s) in the domain box; "
               f"{int(keep.sum())} meet the NID inclusion criteria.")
    active = _nid_to_dams(nid[keep])

    lon0, lat0, lon1, lat1 = bbox
    ar_raw = load_american_rivers(cache_dir, session=session, print_func=print_func)
    ar = _ar_to_dams(ar_raw).cx[lon0:lon1, lat0:lat1]
    n_noloc = int(pd.to_numeric(ar_raw["Latitude"], errors="coerce").isna().sum())
    drsd_raw = load_usgs_removed_dams(cache_dir, session=session)
    drsd = _drsd_to_dams(drsd_raw)
    # _drsd_to_dams keeps drsd_raw's index, so AR_IDs line up by label.
    drsd_ids = drsd_raw["AR_ID"] if "AR_ID" in drsd_raw else pd.Series("", index=drsd_raw.index)
    in_box = drsd.cx[lon0:lon1, lat0:lat1].index
    removed = combine_removed(ar, drsd.loc[in_box], drsd_ids.loc[in_box], print_func=print_func)
    print_func(f"Dams: American Rivers lists {len(ar_raw)} removals nationally "
               f"({n_noloc} without coordinates cannot be mapped).")

    dams = merge_active_and_removed(active, removed, print_func=print_func)
    dams = gpd.clip(dams.to_crs(5070), domain).to_crs(4326)
    dams["years_active"] = [years_active(b, r) for b, r in zip(dams["year_built"], dams["year_removed"])]
    n_rem = int((dams["status"] == "removed").sum())
    print_func(f"Dams: {len(dams) - n_rem} active and {n_rem} removed dam(s) in the domain.")
    return dams[DAM_COLUMNS].reset_index(drop=True)


def create_dams_gpkg(*, root_dir, model_dir, hru_gdf, print_func=print) -> pl.Path:
    """Build <model_dir>/GIS/dams.gpkg once. Existing files are reused, never rebuilt."""
    out = pl.Path(model_dir) / "GIS" / "dams.gpkg"
    if out.exists():
        print_func(f"Using existing dams file {out}. To rebuild it, delete that file "
                   f"in the GIS folder and rerun this cell.")
        return out
    dams = build_dams_gdf(hru_gdf=hru_gdf,
                          cache_dir=pl.Path(root_dir) / "data_dependencies" / "dams",
                          print_func=print_func)
    out.parent.mkdir(parents=True, exist_ok=True)
    dams.to_file(out, layer="dams", driver="GPKG")
    print_func(f"Wrote {len(dams)} dam(s) to {out}. Removed dams are from the American Rivers "
               f"Dam Removal Database (cite: https://doi.org/10.6084/m9.figshare.5234068), with "
               f"extra detail from the USGS Dam Removal Science Database.")
    return out


def read_dams_gpkg(model_dir) -> gpd.GeoDataFrame | None:
    path = pl.Path(model_dir) / "GIS" / "dams.gpkg"
    if not path.exists():
        return None
    return gpd.read_file(path, layer="dams").to_crs(4326)
