import warnings
import base64
import pathlib as pl
import branca.colormap as cm
import folium
import jupyter_black
import matplotlib as mplib
import matplotlib.colors as mcolors
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from folium import plugins
from folium.features import DivIcon
from folium.plugins import FloatImage, MarkerCluster, MeasureControl
from folium.utilities import Element
from pyPRMS import ParameterFile
from pyPRMS.metadata.metadata import MetaData
from rich import pretty
from rich.console import Console
from assist.common.output_visualization import (
    create_streamflow_obs_datasets, create_sum_seg_var_dataarrays,
    create_sum_var_annual_gdf)
from assist.common.assist_utilities import fetch_FMI_npoigages_info, fetch_ref_npoigages_info, fetch_non_ref_npoigages_info

from assist.common.output_plots import calculate_monthly_kge_in_poi_df
import subprocess
import os
import webbrowser

from urllib import request
from urllib.error import HTTPError
from urllib.request import urlopen

pretty.install()
con = Console()
jupyter_black.load()
warnings.filterwarnings("ignore")

crs = 4326

from shapely import count_coordinates  # shapely >= 2
from shapely import coverage_simplify

import geopandas as gpd
import requests

admin_basin_style = lambda x: {
    "fillColor": "#00000000",
    #'fill_opacity' : .8,
    "color": "black",
    "weight": 2,
}

transparent = lambda x: {
    "fillColor": "#00000000",
    "color": "#00000000",
    "weight": 4,
}

style_function_hru_map = lambda x: {
    "opacity": 1,
    "fillColor": "#00000000",  #'goldenrod',
    "color": "gray",
    "weight": 1.0,
}
highlight_function_hru_map = lambda x: {
    "opacity": 0.5,
    "color": "gray",
    "fillColor": "gray",
    "weight": 3,
}

cal_style_function = lambda feature: {
    "fillColor": (
        "gray"
        if feature["properties"]["level"] == 1
        else "yellow" if feature["properties"]["level"] == 2 else "green"
    ),
    "color": "#00000000",
    "weight": 1.5,
    # "dashArray": "5, 5",
}

hw_basin_style = lambda x: {
    "fillColor": "#00000000",
    #'fill_opacity' : .8,
    "color": "brown",
    "weight": 1.5,
    # "dashArray": "5, 5",
}

popup_hru = folium.GeoJsonPopup(
    # Show national NHM ids, not the local model indexes: nhm_id for the HRU
    # and hru_segment_nhm for the segment it flows to.
    fields=["nhm_id", "hru_segment_nhm"],
    aliases=["nhm_id", " flows to segment"],
    labels=True,
    localize=False,
    style=(
        "font-size: 16px;"
    ),  # Note that this tooltip style sets the style for all tool_tips.
    # background-color: #F0EFEF;border: 2px solid black;font-family: arial; padding: 10px; background-color: #F0EFEF;
)

tooltip_hru = folium.GeoJsonTooltip(
    fields=["nhm_id", "hru_segment_nhm"],
    aliases=["nhm_id", " flows to segment"],
    labels=True,
    localize=False,  # no thousands separators in the ids
    # style=("background-color: #F0EFEF;border: 2px solid black;font-family: arial; font-size: 16px; padding: 10px;"),# Note that this tooltip style sets the style for all tool_tips.
)

style_function_seg_map = lambda x: {
    "opacity": 1,
    "color": "#217de7",
    "weight": 2,
}

highlight_function_seg_map = lambda x: {
    "opacity": 0.5,
    "color": "black",
    "weight": 3,
}

popup_seg = folium.GeoJsonPopup(
    # Show national NHM segment ids, not the local model indexes: nhm_seg for
    # the segment and tosegment_nhm for the segment it flows to.
    fields=["nhm_seg", "tosegment_nhm", #"huc12_pp"
           ],
    aliases=["segment", "flows to segment", #"huc12_pp"
            ],
    labels=True,
    localize=False,
)

tooltip_seg = folium.GeoJsonTooltip(
    fields=["nhm_seg", "tosegment_nhm"],
    aliases=["segment", "flows to segment"],
    labels=True,
    localize=False,  # no thousands separators in the ids
)

def is_wsl():
    """
    Check if the code is running in Windows Subsystem for Linux (WSL).

    Returns
    -------
    bool
        True if running in WSL, False otherwise.
    """

    try:
        with open('/proc/version', 'r') as f:
            return 'microsoft' in f.read().lower()
    except FileNotFoundError:
        return False

def make_webbrowser_map(map_file):
    """
    Open a map file in a web browser.
    
    If running in Nebari, print the URL to open the map.
    If running in WSL, convert the path to a Windows path before opening it.
    If NHM_BATCH_MODE is set, skip opening the browser (HTML is already saved).

    Parameters
    ----------
    map_file : str or pathlib.Path
        Path to the map file to be opened.

    Returns
    -------
    None
        This function does not return anything.
    """
    if os.environ.get("NHM_BATCH_MODE"):
        return

    # create string of map file path
    map_file_str = f"{map_file}"
    
    # if running in Nebari, print url to open map, else use webbrowser to have map popup directly
    if "NEBARI_CONDA_STORE_SERVER_SERVICE_HOST" in os.environ:
        full_url = (
            f"https://nebari.chs.usgs.gov/user/{os.environ['JUPYTERHUB_USER']}/files/"
            + map_file_str
        )
    
        print(f"Open your map: {full_url}")
    # otherwise, use mapbrowser to open file
    else:
        # if working in WSL, you have to convert the path for it to work
        if is_wsl():
            # Convert to Windows path
            windows_path = (
                subprocess.check_output(["wslpath", "-w", map_file_str]).decode().strip()
            )
            map_file_str = f"file:///{windows_path}"
        else:
            # webbrowser wants a URL, not a filesystem path, and WSL above was
            # the only branch that supplied one. On macOS webbrowser hands the
            # string to AppleScript `open location`, which requires a URL:
            # given a bare POSIX path it silently opens nothing, exits 0, and
            # `MacOSXOSAScript.open` then returns True -- so every map "opened
            # successfully" while no browser ever appeared. as_uri() also
            # percent-encodes spaces and yields file:///C:/... on Windows.
            map_file_str = pl.Path(map_file).resolve().as_uri()
        if not webbrowser.open(map_file_str, new=2):
            # No browser could be launched at all (headless kernel, remote
            # JupyterHub). The html is already saved, so say where it is
            # rather than failing silently.
            print(
                "Could not open a browser automatically. The map is saved at:\n"
                f"  {map_file}"
            )


def folium_map_elements(hru_gdf, poi_df, poi_gage_id_sel):
    """
    Set approximate latitude, longitude and zoom level for subdomain is calculated for starting point of folium.map plot window.

    Parameters
    ----------
    hru_gdf : geopandas GeoDataFrame()
        HRU geopandas.GeoDataFrame() from GIS data in subdomain.
    poi_df : pandas DataFrame()
        First parameter; Pandas DataFrame() containing gages from the parameter file.
    poi_gage_id_sel : string
        Gage id of selected gage.

    Returns
    -------
    pfile_lat : float
        The mean value of HRU latitudes (hru_lat) found in the parameter file.
    pfile_lon : float
        The mean value of HRU longitude (hru_lon) found in the parameter file.
    zoom : int
        The zoom level for folium maps.
    cluster_zoom : int
        The zoom (out) level at which gage markers are clustered on the folium maps.
    """
    
    if poi_gage_id_sel:
        poi_lookup = poi_gage_id_sel
        pfile_lat = poi_df.loc[poi_df.poi_gage_id == poi_lookup, "latitude"].values[0]
        pfile_lon = poi_df.loc[poi_df.poi_gage_id == poi_lookup, "longitude"].values[0]
        zoom = 12
        cluster_zoom = 8
    else:
        pfile_lat = hru_gdf["hru_lat"].mean()
        pfile_lon = hru_gdf["hru_lon"].mean()
        zoom = 8
        cluster_zoom = 8

    return pfile_lat, pfile_lon, zoom, cluster_zoom


def folium_map_tiles():
    """
    Set up a background tiles (maps) for folium maps
    This can be tricky with syntax but if you go to this link you will find resources that have options beyond the few defualt options in
    folium leaflet, http://leaflet-extras.github.io/leaflet-providers/preview/
    These tiles will also work in the minimap, but can get glitchy if the same tile var is used in the minimap and the main map child object.

    Parameters
    ----------
    None

    Returns
    -------
    USGSHydroCached_layer : folium tile layer
        The background for the folium maps that displays all streams and waterbodies with labels.
    USGStopo_layer : folium tile layer
        The background for the folium maps that USGS topography.
    Esri_WorldImagery : folium tile layer
        The background for the folium maps that displays areal imagery.
    OpenTopoMap : folium tile layer
        The background for the folium maps that displays topography. An alternative to USGS topography.
    
    """

    USGSHydroCached_layer = folium.TileLayer(
        tiles="https://basemap.nationalmap.gov/arcgis/rest/services/USGSHydroCached/MapServer/tile/{z}/{y}/{x}",
        attr="USGSHydroCached",
        # zoom_start=zoom,
        name="USGSHydroCached",
    )

    USGStopo_layer = folium.TileLayer(
        tiles="https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{z}/{y}/{x}",
        attr="USGS_topo",
        # zoom_start=zoom,
        name="USGS Topography",
        show=False,
    )

    Esri_WorldImagery = folium.TileLayer(
        tiles="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        attr="Tiles &copy; Esri &mdash; Source: Esri, i-cubed, USDA, USGS, AEX, GeoEye, Getmapping, Aerogrid, IGN, IGP, UPR-EGP, and the GIS User Community",
        name="Esri_imagery",
        show=False,
    )

    OpenTopoMap = folium.TileLayer(
        tiles="https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png",
        attr='Map data: &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors, <a href="http://viewfinderpanoramas.org">SRTM</a> | Map style: &copy; <a href="https://opentopomap.org">OpenTopoMap</a> (<a href="https://creativecommons.org/licenses/by-sa/3.0/">CC-BY-SA</a>)',
        name="OpenTopoMap",
        show=False,
    )

    return USGSHydroCached_layer, USGStopo_layer, Esri_WorldImagery, OpenTopoMap


def create_minimap():
    """
    Set up inset map. This requires folium plugins. (from folium import plugins)

    Parameters
    ----------
    None

    Returns
    -------
    minimap : a folium map object
        A small inset map that shows regional-scale thumbnail map to help locate the NHM subdomain model.
    
    """

    # Give the minimap its own keyless basemap. OpenStreetMap's volunteer tiles
    # block automated/standalone clients (osm.wiki/Blocked), which renders fine
    # in Kiro's webview but errors in the saved standalone HTML with "App is
    # blocked — not following the tile usage policy". Esri NatGeo World Map is a
    # keyless locator with state/country boundaries baked into the tiles, matching
    # the nhf notebooks' fix.
    #
    # The MiniMap must own a standalone TileLayer that is NOT also added to the
    # main map: it syncs pan/zoom to the parent view only when it owns its tiles.
    # A bare URL string instead raises "Custom tiles must have an attribution".
    minimap = plugins.MiniMap(
        tile_layer=folium.TileLayer(
            tiles="https://server.arcgisonline.com/ArcGIS/rest/services/NatGeo_World_Map/MapServer/tile/{z}/{y}/{x}",
            attr="Esri, National Geographic",
        ),
        # attr = 'USGS_topo',
        position="topleft",
        # zoom_level_offset=- 4,
        height=200,
        width=200,
        collapsed_height=25,
        collapsed_width=25,
        zoom_level_fixed=5,
        toggle_display=True,
        # collapsed = True
    )
    return minimap


def create_hru_map(hru_gdf):
    """
    Creates a folium.map object from the hru_gdf.

    Parameters
    ----------
    hru_gdf : geopandas GeoDataFrame
        HRU geopandas.GeoDataFrame() from GIS data in subdomain.

    Returns
    -------
    hru_map : a folium map object
        HRU foium.map object created to display HRU boundaries and parameter/variable values.

    """

    hru_map = folium.GeoJson(
        hru_gdf,
        style_function=style_function_hru_map,
        highlight_function=highlight_function_hru_map,
        name="HRUs",
        # tooltip=tooltip_hru,
        popup=popup_hru,
    )
    return hru_map

def create_hru_label(hru_gdf, cluster_zoom):

    """
    Creates a folium.map object marker_cluster_label_hru to display HRU labels on the folium map.
    
    Parameters
    ----------
    hru_gdf : geopandas GeoDataFrame
        First parameter; HRU geopandas.GeoDataFrame() from GIS data in subdomain.
    cluster_zoom: int
        Second parameter; The zoom (out) level at whcih gages get clustered on the folium maps.

    Returns
    -------
    marker_cluster_label_hru: folium.map object created using MarkerCluster()

    """

    marker_cluster_label_hru = MarkerCluster(
        name="All HRU labels",
        overlay=True,
        control=True,
        show=False,  # False will not draw the child upon opening the map, but have it to draw in the Layer control.
        icon_create_function=None,
        disableClusteringAtZoom=cluster_zoom,
        z_index_offset=4005,
    )

    for idx, row in hru_gdf.iterrows():
        text = f'{row["hru_id"]}'
        label_lat = row["hru_lat"]
        label_lon = row["hru_lon"]
        marker_label = folium.map.Marker(
            [label_lat, label_lon],
            z_index_offset=4008,
            icon=DivIcon(
                icon_size=(150, 36),
                icon_anchor=(0, 0),
                html='<div style="font-family: verdona; font-size: 10pt; font-weight: bold; color: black; text-shadow: 1px 1px 2px white;">%s</div>'
                % text,
            ),
        ).add_to(marker_cluster_label_hru)
    return marker_cluster_label_hru


def create_segment_map_show(seg_gdf):
    """
    Creates a folium.map object to display segment lines and selected parameter values from the parameter file. This object is inteded to be visible.
    
    Parameters
    ----------
    seg_gdf : geopandas GeoDataFrame
        Segments geopandas.GeoDataFrame() from GIS data in subdomain.

    Returns
    -------
    seg_map_show : a folium map object
        Segments foium.map object created to display segment lines and selected parameter values.
    """
    seg_map_show = folium.GeoJson(
        seg_gdf,
        style_function=style_function_seg_map,
        highlight_function=highlight_function_seg_map,  # lambda feature: {"fillcolor": "white", "color": "white"},
        name="Segments",
        popup=popup_seg,
    )
    return seg_map_show


def create_segment_map_hide(seg_gdf):
    """
    Creates a folium.map object to display parameter values associated with segment lines in a pop-up window. This object is inteded to be invisible, only showing the pop-up values.
    
    Parameters
    ----------
    seg_gdf : geopandas GeoDataFrame
        Segments geopandas.GeoDataFrame() from GIS data in subdomain.

    Returns
    -------
    seg_map_hide : a folium map object
        Segments foium.map object created to display parameter values associated segment lines and selected parameter values.
    """
    
    seg_map_hide = folium.GeoJson(
        seg_gdf,
        style_function=style_function_seg_map,
        # highlight_function=highlight_function_seg_map,  # lambda feature: {"fillcolor": "white", "color": "white"},
        name="Segments",
        # tooltip=tooltip_seg,
        # popup=popup_seg,
    )
    return seg_map_hide


def _step_colormap_bins(edges, value_min, value_max, n_colors=8):
    """Return `n_colors + 1` strictly increasing edges for a StepColormap.

    The edges are derived from a parameter's min/mean/max, which collapse to a
    single repeated value whenever the parameter is uniform across HRUs --
    branca then raises `ValueError: bins must be monotonically increasing or
    decreasing` and the whole parameter map fails. GFv2 subdomains ship
    several uniform defaults (Umatilla River has six: potet_sublim,
    slowcoef_sq, smidx_exp, snowinfil_max, soil_rechr_max_frac, ssr2gw_exp),
    so this is routine rather than exceptional.

    A uniform parameter has nothing to grade, so the range is straddled to
    keep the colormap valid and render it as a single band.
    """
    wanted = n_colors + 1
    cleaned = [float(e) for e in edges if e is not None and np.isfinite(e)]
    if len(cleaned) == wanted and all(a < b for a, b in zip(cleaned, cleaned[1:])):
        return cleaned

    lo, hi = float(value_min), float(value_max)
    if not (np.isfinite(lo) and np.isfinite(hi)):
        lo, hi = 0.0, 1.0
    if hi <= lo:
        pad = abs(lo) * 1e-6 if lo else 1e-6
        lo, hi = lo - pad, hi + pad
    return [float(v) for v in np.linspace(lo, hi, wanted)]


def _with_locatable_gages(gages, label):
    """Drop rows with no latitude/longitude before handing them to folium.

    folium raises `ValueError: Location values cannot contain NaNs` rather than
    skipping an unplaceable marker, so one gage with missing coordinates takes
    down the whole map. GFv2 subdomains hit this routinely -- Rogue River has
    POIs with no location -- and `create_poi_paramplot_marker_cluster` and
    `create_streamflow_poi_markers` already guarded themselves this way; this
    is the same check, shared.
    """
    locatable = gages[["latitude", "longitude"]].notna().all(axis=1)
    if (~locatable).any():
        missing = gages.loc[~locatable]
        ids = (
            missing["poi_gage_id"].tolist()
            if "poi_gage_id" in missing.columns
            else [str(i) for i in missing.index]
        )
        print(
            f"Skipping {len(ids)} gage(s) without latitude/longitude on the "
            f"{label}: {', '.join(map(str, ids))}"
        )
    return gages.loc[locatable]


def create_poi_marker_cluster(
    poi_df,
    cluster_zoom,
):
    """
    Creates a folium.map marker cluster object for pois(gages) and for lables, so that these two groups can be displayed and hidden in the map from the interactive legend. These are gages found in the parameter file.
    
    Parameters
    ----------
    poi_df : pandas DataFrame()
        First parameter; Pandas DataFrame() containing gages from the parameter file.
    cluster_zoom: int
        Second parameter; The zoom (out) level at whcih gages get clustered on the folium maps.
        

    Returns
    -------
    poi_marker_cluster: a folium MarkerCluster() object
        Gages from the parameter file.
    poi_marker_cluster_label: a folium MarkerCluster() object
        Gage id as labels for gages from the parameter file.
    """

    # add POI marker cluster child items for the map
    poi_marker_cluster = MarkerCluster(
        name="Model gage",
        overlay=True,
        control=True,
        icon_create_function=None,
        disableClusteringAtZoom=cluster_zoom,
    )
    poi_marker_cluster_label = MarkerCluster(
        name="Model gage ID",
        overlay=True,
        control=True,
        show=False,  # False will not draw the child upon opening the map, but have it to draw in the Layer control.
        icon_create_function=None,
        disableClusteringAtZoom=cluster_zoom,
    )
    ##add POI markers and labels using row df.interowss loop
    poi_df = _with_locatable_gages(poi_df, "hydrofabric map")

    for idx, row in poi_df.iterrows():
        text = f'{row["poi_gage_id"]}'
        label_lat = row["latitude"]  # -0.01
        label_lon = row["longitude"]

        marker_label = folium.map.Marker(
            [label_lat, label_lon],
            icon=DivIcon(
                icon_size=(10, 10),  # (150,36),
                icon_anchor=(0, 0),
                html='<div style="font-size: 12pt; font-weight: bold">%s</div>' % text,
            ),
        ).add_to(poi_marker_cluster_label)

        # Black triangle to match the streamflow-gage icon on the other maps
        # (make_polygon_icon with num_sides=3).
        marker = folium.map.Marker(
            location=[row["latitude"], row["longitude"]],
            name=row["poi_gage_id"],
            popup=folium.Popup(
                f'<font size="3px">{row["poi_gage_id"]} ({row["poi_agency"]})<br>{row["poi_name"]}</font>',
                max_width=280,
                max_height=2000,
            ),
            icon=make_polygon_icon(
                num_sides=3, radius=6, color="black", fill_opacity=1.0
            ),
        ).add_to(poi_marker_cluster)

    return poi_marker_cluster, poi_marker_cluster_label


def create_non_poi_marker_cluster(
    poi_df,
    waterdata_gages_aoi,
    gages_df,
    cluster_zoom: pd.DataFrame,
) -> tuple[folium.plugins.MarkerCluster, folium.plugins.MarkerCluster]:

    """
    Creates a folium.map marker cluster object for pois(gages) and for gage id lables, so that these two groups can be displayed and hidden in the map from the interactive legend. These gages are gages NOT in the parameter file.
    
    Parameters
    ----------
    poi_df : pandas DataFrame()
        Pandas DataFrame() containing gages from the parameter file.
    waterdata_gages_aoi : Pandas DataFrame()
        Pandas DataFrame() containing gages from WaterDatain the subdomain.
    gages_df : pandas DataFrame() 
        Represents data pertaining to subdomain gages in parameter file, NWIS, and others. 
    cluster_zoom : int
        Second parameter; The zoom (out) level at whcih gages get clustered on the folium maps.
        
    Returns
    -------
    non_poi_marker_cluster : a folium MarkerCluster() object
        Gages in the subdomain NOT in the parameter file.
    non_poi_marker_cluster_label : a folium MarkerCluster() object
        Gage id as labels for gages in the subdomain NOT in the parameter file.
    """

    # add non-poi gages marker cluster child items for the map
    non_poi_marker_cluster = MarkerCluster(
        name="Prospective gage",
        overlay=True,
        control=True,
        icon_create_function=None,
        disableClusteringAtZoom=cluster_zoom,
    )
    non_poi_marker_cluster_label = MarkerCluster(
        name="Prospective gage ID",
        overlay=True,
        control=True,
        show=False,  # False will not draw the child upon opening the map, but have it to draw in the Layer control.
        icon_create_function=None,
        disableClusteringAtZoom=cluster_zoom,
    )

    ##add Non-poi gage markers and labels using row df.interowss loop
    gages_list = gages_df.index.to_list()
    additional_gages = list(set(gages_list) - set(poi_df.poi_gage_id))

    waterdata_gages_aoi = _with_locatable_gages(waterdata_gages_aoi, "hydrofabric map")

    for idx, row in waterdata_gages_aoi.iterrows():
        if row["poi_gage_id"] in additional_gages:

            text = f'{row["poi_gage_id"]}'
            label_lat = row["latitude"]  # -0.01
            label_lon = row["longitude"]

            marker_label = folium.map.Marker(
                [label_lat, label_lon],
                icon=DivIcon(
                    icon_size=(10, 10),  # (150,36),
                    icon_anchor=(0, 0),
                    html='<div style="font-size: 12pt; font-weight: bold">%s</div>'
                    % text,
                ),
            ).add_to(non_poi_marker_cluster_label)

            marker = folium.CircleMarker(
                location=[row["latitude"], row["longitude"]],
                name=row["poi_gage_id"],
                popup=folium.Popup(
                    f'<font size="3px">{row["poi_gage_id"]} ({row["poi_agency"]})<br>{row["poi_name"]}<br></font>',
                    max_width=280,
                    max_height=2000,
                ),
                radius=3,
                weight=2,
                color=None,
                fill=True,
                fill_color="Gray",
                fill_opacity=1.0,
            ).add_to(non_poi_marker_cluster)
        else:
            pass

    return non_poi_marker_cluster, non_poi_marker_cluster_label


def create_nhru_par_map(
    param_filename,
    hru_gdf,
    par_sel,
    mo_sel,
    mo_name,
    nhru_params,
    Folium_maps_dir,
):
    """
    Creates a folium.map object to display a selected parameter value for HRUs in the subdomain with custom value bar.

    Parameters
    ----------
    param_filename : pathlib Path class 
        Path to parameter file. 
    hru_gdf : geopandas GeoDataFrame
        HRU geopandas.GeoDataFrame() from GIS data in subdomain.
    par_sel: string
        Selected parameter to display on the map.
    mo_sel: integer
        Selected month for selected parameter to display on the map if the parameter is dimensioned by month.
    mo_name: string
        Name of selected month for selected parameter to display on the map if the parameter is dimensioned by month.
    nhru_params: list of string values
        List of selected parameters dimensioned by HRU.
    Folium_maps_dir: pathlib Path class
        Path to a folder being used as temp file storage. All files written here will be deleted. 
    

    Returns
    -------
    hru_map: a folium map object
        HRU foium.map object created to display HRU boundaries and parameter/variable values.
    val_bar_image: folium.map FloatImage() object
        Custom value bar tailored to the range of selected parameter/variable values.
    value_min: float
        Minimum value in the selected parameter/variable value range.
    value_max: float
        Maximum value in the selected parameter/variable value range.
    same_value: float, None
        Used to record if selected parameter/variable values are the same value for all HRU's (value = float) or if they are differnt values (None)
    color_bar: Boolean
        If all selected parameter/variable values are the same, no color bar is made (False).
    
    """
    
    cp_style_function = lambda feature: {
        "fillColor": linear(par_sel_color_dict[feature["id"]]),
        "color": "black",
        "weight": 0.25,
        # "dashArray": "5, 5",
        "fillOpacity": 0.3,
    }

    prms_meta = MetaData().metadata  # loads metadata functions for pyPRMS
    pdb = ParameterFile(
        param_filename, metadata=prms_meta, verbose=False
    )  # loads parmaeterfile functions for pyPRMS

    if par_sel in nhru_params:

        mo_sel = None  # set to none, this is not a monthly param
        hru_gdf_copy = hru_gdf.copy()
        hru_gdf_copy["hru_id"] = hru_gdf_copy["hru_id"].astype(str)
        hru_gdf_copy["hru_segment"] = hru_gdf_copy["hru_segment"].astype(str)

        hru_gdf_copy.set_index("hru_id", inplace=True, drop=False)

        # Round the parameter value shown in the HRU popup to 4 decimals, matching
        # the par_value rounding used for the color bins (localize=False means the
        # raw float would otherwise print with full precision).
        if par_sel in hru_gdf_copy.columns:
            hru_gdf_copy[par_sel] = np.round(hru_gdf_copy[par_sel].astype(float), 4)

        par_subset_df = hru_gdf.loc[:, ["hru_id", par_sel]]
        par_subset_df["hru_id"] = par_subset_df["hru_id"].astype(str)
        par_subset_df.rename(columns={f"{par_sel}": "par_value"}, inplace=True)
        par_subset_df["par_value"] = np.round(par_subset_df["par_value"], 4)
        par_subset_df.set_index("hru_id", inplace=True, drop=False)

        value_min = np.round(par_subset_df["par_value"].min(), 8)
        value_max = np.round(par_subset_df["par_value"].max(), 8)

        if value_min == value_max:
            same_value = value_min
            value_min = value_min - 0.001
            value_max = value_min + 0.001
            color_bar = False
        else:
            color_bar = True
            same_value = None

        par_sel_color_dict = pd.Series(
            par_subset_df.par_value.values, index=par_subset_df.hru_id
        ).to_dict()

        # Making par_bins
        sdv = par_subset_df["par_value"].std()
        mean = par_subset_df["par_value"].mean()

        par_bins = [
            value_min,
            np.round(value_min + (0.25 * (mean - value_min)), 5),
            np.round(value_min + (0.50 * (mean - value_min)), 5),
            np.round(value_min + (0.75 * (mean - value_min)), 5),
            np.round(mean, 3),
            np.round(value_max - (0.75 * (value_max - mean)), 5),
            np.round(value_max - (0.50 * (value_max - mean)), 5),
            np.round(value_max - (0.25 * (value_max - mean)), 5),
            value_max,
        ]
        # Strictly increasing edges, needed by branca's StepColormap *and*
        # matplotlib's BoundaryNorm below (`bounds = par_bins`). The min/mean/max
        # interpolation collapses whenever a parameter is uniform across HRUs,
        # or its distribution is skewed enough that rounding closes a gap --
        # gwflow_coef has 340 distinct values and still collapses.
        par_bins = _step_colormap_bins(par_bins, value_min, value_max)

        linear = cm.StepColormap(
            colors=[
                "#8B0000",
                "#AC4800",
                "#CD9100",
                "#EEDA00",
                "#DADA13",
                "#91913B",
                "#484863",
                "#00008B",
            ],
            index=_step_colormap_bins(par_bins, value_min, value_max),
            vmin=0.00,
            vmax=0.05,
            caption="Total Standard deviation at the point[mm]",
            # tick_labels= ('0.01', '0.02', '0.03', '0.04')
        )

        #################################################

        if not color_bar:
            fig = None  # fig, ax = plt.subplots(figsize=(18, 0.5))
            val_bar_image = None

        else:
            fig, ax = plt.subplots(figsize=(6, 0.75))
            fig.patch.set_linewidth(0.5)
            fig.patch.set_edgecolor("black")
            fig.subplots_adjust(bottom=0.65)

            cmap = mplib.colors.ListedColormap(
                [
                    "#8B0000",
                    "#AC4800",
                    "#CD9100",
                    "#EEDA00",
                    "#DADA13",
                    "#91913B",
                    "#484863",
                    "#00008B",
                ]
            )
            cmap.set_over("0.25")
            cmap.set_under("0.75")

            bounds = par_bins
            norm = mplib.colors.BoundaryNorm(bounds, cmap.N)

            cb2 = mplib.colorbar.ColorbarBase(
                ax,
                cmap=cmap,
                norm=norm,
                boundaries=(
                    [bounds[0] - (bounds[1] - bounds[0])]
                    + list(bounds)
                    + [bounds[-1] + (bounds[-1] - bounds[-2])]
                ),
                extend=None,
                ticks=bounds,
                spacing="uniform",
                orientation="horizontal",
                alpha=0.45,
            )
            cb2.set_label(
                f'Discrete {par_sel} intervals, {pdb.get(par_sel).meta["units"]}'
            )

            val_bar_file = pl.Path(Folium_maps_dir / "val_bar.png").resolve()
            fig.savefig(
                val_bar_file,
                format="png",
            )
            plt.close(fig)

            with open(val_bar_file, "rb") as lf:
                # open in binary mode, read bytes, encode, decode obtained bytes as utf-8 string
                b64_content = base64.b64encode(lf.read()).decode("utf-8")
                del lf

            val_bar_image = FloatImage(
                image="data:image/png;base64,{}".format(b64_content),
                bottom=1,
                left=14,
                style="position:fixed; width:6in; height:0.75in;",
            )
            del val_bar_file
            
        popup_hru = folium.GeoJsonPopup(
            fields=["nhm_id", "hru_segment_nhm", par_sel],
            aliases=["hru", " flows to segment", f"{par_sel}"],
            labels=True,
            localize=False,  # no thousands separators in the nhm_id
            style=(
                "font-size: 16px;"
            ),  # Note that this tooltip style sets the style for all tool_tips.
            # background-color: #F0EFEF;border: 2px solid black;font-family: arial; padding: 10px; background-color: #F0EFEF;
        )
        hru_map = folium.GeoJson(
            hru_gdf_copy,
            style_function=cp_style_function,  # style_function_hru_map,
            highlight_function=highlight_function_hru_map,
            name="HRUs",
            popup=popup_hru,
            z_index_offset=40002,
        )

        
    else:
        # mo_sel = '5'
        par_mo_sel = f"{par_sel}_{mo_sel}"
        value_min = hru_gdf[par_mo_sel].min()
        value_max = hru_gdf[par_mo_sel].max()

        hru_gdf_copy = hru_gdf.copy()
        hru_gdf_copy["hru_id"] = hru_gdf_copy["hru_id"].astype(str)
        hru_gdf_copy["hru_segment"] = hru_gdf_copy["hru_segment"].astype(str)

        hru_gdf_copy.set_index("hru_id", inplace=True, drop=False)

        # Round the parameter value shown in the HRU popup to 4 decimals, matching
        # the par_value rounding used for the color bins (localize=False means the
        # raw float would otherwise print with full precision).
        if par_mo_sel in hru_gdf_copy.columns:
            hru_gdf_copy[par_mo_sel] = np.round(hru_gdf_copy[par_mo_sel].astype(float), 4)

        par_subset_df = hru_gdf.loc[:, ["hru_id", par_mo_sel]]
        par_subset_df["hru_id"] = par_subset_df["hru_id"].astype(str)
        par_subset_df.rename(columns={f"{par_mo_sel}": "par_value"}, inplace=True)

        value_min = np.round(par_subset_df["par_value"].min(), 8)
        value_max = np.round(par_subset_df["par_value"].max(), 8)

        if value_min == value_max:
            same_value = value_min
            value_min = value_min - 0.001
            value_max = value_min + 0.001
            color_bar = False
        else:
            color_bar = True
            same_value = None

        par_sel_color_dict = pd.Series(
            par_subset_df.par_value.values, index=par_subset_df.hru_id
        ).to_dict()

        # Making par_bins
        sdv = par_subset_df["par_value"].std()
        mean = par_subset_df["par_value"].mean()

        par_bins = [
            value_min,
            np.round(value_min + (0.25 * (mean - value_min)), 5),
            np.round(value_min + (0.50 * (mean - value_min)), 5),
            np.round(value_min + (0.75 * (mean - value_min)), 5),
            np.round(mean, 3),
            np.round(value_max - (0.75 * (value_max - mean)), 5),
            np.round(value_max - (0.50 * (value_max - mean)), 5),
            np.round(value_max - (0.25 * (value_max - mean)), 5),
            value_max,
        ]
        # Strictly increasing edges, needed by branca's StepColormap *and*
        # matplotlib's BoundaryNorm below (`bounds = par_bins`). The min/mean/max
        # interpolation collapses whenever a parameter is uniform across HRUs,
        # or its distribution is skewed enough that rounding closes a gap --
        # gwflow_coef has 340 distinct values and still collapses.
        par_bins = _step_colormap_bins(par_bins, value_min, value_max)

        linear = cm.StepColormap(
            colors=[
                "#8B0000",
                "#AC4800",
                "#CD9100",
                "#EEDA00",
                "#DADA13",
                "#91913B",
                "#484863",
                "#00008B",
            ],
            index=_step_colormap_bins(par_bins, value_min, value_max),
            vmin=0.00,
            vmax=0.05,
            caption="Total Standard deviation at the point[mm]",
            # tick_labels= ('0.01', '0.02', '0.03', '0.04')
        )
        #################################################
        if not color_bar:
            fig = None  # fig, ax = plt.subplots(figsize=(6, 0.75))
            val_bar_image = None
        else:
            fig, ax = plt.subplots(figsize=(6, 0.75))
            fig.patch.set_linewidth(0.5)
            fig.patch.set_edgecolor("black")
            fig.subplots_adjust(
                bottom=0.65
            )  # This moves the axis of the cb closer to the top

            cmap = mplib.colors.ListedColormap(
                [
                    "#8B0000",
                    "#AC4800",
                    "#CD9100",
                    "#EEDA00",
                    "#DADA13",
                    "#91913B",
                    "#484863",
                    "#00008B",
                ]
            )
            cmap.set_over("0.25")
            cmap.set_under("0.75")

            bounds = par_bins
            norm = mplib.colors.BoundaryNorm(bounds, cmap.N)
            cb2 = mplib.colorbar.ColorbarBase(
                ax,
                cmap=cmap,
                norm=norm,
                boundaries=(
                    [bounds[0] - (bounds[1] - bounds[0])]
                    + list(bounds)
                    + [bounds[-1] + (bounds[-1] - bounds[-2])]
                ),
                extend=None,
                ticks=bounds,
                spacing="uniform",
                orientation="horizontal",
                alpha=0.45,
            )
            cb2.set_label(
                f'Discrete {par_sel} intervals, {pdb.get(par_sel).meta["units"]}'
            )  # {pdb.get(par_sel).units}

            # fig.set_facecolor("lightgray")

            val_bar_file = pl.Path(Folium_maps_dir / "val_bar.png").resolve()
            fig.savefig(val_bar_file, format="png")
            plt.close(fig)

            with open(val_bar_file, "rb") as lf:
                # open in binary mode, read bytes, encode, decode obtained bytes as utf-8 string
                b64_content = base64.b64encode(lf.read()).decode("utf-8")
                del lf

            val_bar_image = FloatImage(
                image="data:image/png;base64,{}".format(b64_content),
                bottom=1,
                left=14,
                style="position:fixed;",
            )
            del val_bar_file
        
        popup_hru = folium.GeoJsonPopup(
            fields=["nhm_id", "hru_segment_nhm", par_mo_sel],
            aliases=["hru", " flows to segment", f"{par_sel} for {mo_name}"],
            labels=True,
            localize=False,
            style=(
                "font-size: 16px;"
            ),  # Note that this tooltip style sets the style for all tool_tips.
            # background-color: #F0EFEF;border: 2px solid black;font-family: arial; padding: 10px; background-color: #F0EFEF;
        )
        hru_map = folium.GeoJson(
            hru_gdf_copy,
            style_function=cp_style_function,  # style_function_hru_map,
            highlight_function=highlight_function_hru_map,
            name="HRUs",
            popup=popup_hru,
            z_index_offset=40002,
        )
        
    return hru_map, val_bar_image, value_min, value_max, same_value, color_bar


def create_poi_paramplot_marker_cluster(
    poi_df,
    Folium_maps_dir,
    cluster_zoom,
    par_sel,
):

    """
    Creates a folium.map marker cluster object for pois(gages) and for gage id lables. Includes imbedded maps as pop-ups for the markers. Two groups can be displayed and hidden in the map from the interactive legend. These gages are in the parameter file.
    
    Parameters
    ----------
    poi_df : pandas DataFrame()
        Pandas DataFrame() containing gages from the parameter file.
    Folium_maps_dir : pathlib Path class
        Path to folder containing the html plots for all parameters listed for all HRUs in gage catchments. 
    cluster_zoom : int
        Second parameter; The zoom (out) level at whcih gages get clustered on the folium maps.
    par_sel : string
        Selected parameter to display on the map.
            
    Returns
    -------
    marker_cluster : a folium MarkerCluster() object
        Gages in the parameter file.
    marker_cluster_label_poi : a folium MarkerCluster() object
        Gage id as labels.
    """
    
    marker_cluster = MarkerCluster(
        name="All the POIs",
        overlay=True,
        control=True,
        icon_create_function=None,
        disableClusteringAtZoom=cluster_zoom,
        z_index_offset=5000,
    )
    marker_cluster_label_poi = MarkerCluster(
        name="All the POI labels",
        overlay=True,
        control=True,
        show=False,  # False will not draw the child upon opening the map, but have it to draw in the Layer control.
        icon_create_function=None,
        disableClusteringAtZoom=cluster_zoom,
        z_index_offset=4004,
    )

    # Drop gauges with no location data — folium.CircleMarker rejects NaN coords.
    # The drop logic in create_default_gages_file moves them out of default_gages.csv,
    # but poi_df from the parameter file can still contain them.
    location_complete = poi_df[["latitude", "longitude"]].notna().all(axis=1)
    if (~location_complete).any():
        dropped = poi_df.loc[~location_complete, "poi_gage_id"].tolist()
        print(
            f"Skipping {len(dropped)} gage(s) without latitude/longitude on the "
            f"parameter map: {', '.join(map(str, dropped))}"
        )
    poi_df = poi_df.loc[location_complete]

    for idx, row in poi_df.iterrows():
        poi_gage_id = row["poi_gage_id"]
        # Read ploty plot of each poi
        with open(Folium_maps_dir / f"{par_sel}_{poi_gage_id}.txt", "r") as f:
            div_txt = f.read()

        # Create html code to insert the plotly plot to the folium pop up
        html = (
            """
        <html>
        <head>
             <script src="https://cdn.plot.ly/plotly-latest.min.js"></script>
        </head>
        <body>
             <!-- Output from the Python script above: -->"""
            + div_txt
            + """</body>
        </html>"""
        )

        # Add the Plots to the popup
        iframe = folium.IFrame(
            html=html,
            width=525,
            height=325,
        )
        # popup = folium.Popup(iframe, max_width=3250,parse_html=True)

        # Black triangle to match the streamflow-gage icon on the notebook 2
        # hydrofabric map (make_polygon_icon with num_sides=3).
        marker = folium.map.Marker(
            location=[row["latitude"], row["longitude"]],
            name=row["poi_gage_id"],
            popup=folium.Popup(
                iframe,
                # max_width=500,
                # max_height=300,
                parse_html=True,
            ),
            icon=make_polygon_icon(
                num_sides=3, radius=6, color="black", fill_opacity=1.0
            ),
            z_index_offset=4006,
        ).add_to(marker_cluster)

        # marker_cluster.add_child(marker)
        text = f'{row["poi_gage_id"]}'
        label_lat = row["latitude"] - 0.01
        label_lon = row["longitude"]

        marker_label = folium.map.Marker(
            [label_lat, label_lon],
            z_index_offset=4007,
            icon=DivIcon(
                icon_size=(150, 36),
                icon_anchor=(0, 0),
                html='<div style="font-size: 12pt; font-weight: bold">%s</div>' % text,
            ),
        ).add_to(marker_cluster_label_poi)

    return marker_cluster, marker_cluster_label_poi


def create_annual_output_var_map(
    gdf_output_var_annual,
    output_var_sel,
    sel_year,
    var_units,
    Folium_maps_dir,
):

    """
    Creates a folium.map that displays the output values for a selected variable and year.
    
    Parameters
    ----------
    gdf_output_var_annual : Geopandas GeoDataFrame()
        GeoDataFrame containing annual values for the selected output variable.
    output_var_sel: string
        Selected variable to display on the map.
    sel_year: int
        Selected year to view in the map.
    var_units: string
        Units for the mapped variable.
    Folium_maps_dir: pathlib Path class
        Path to a folder being used as temp file storage. All files written here will be deleted.
    
                
    Returns
    -------
    hru_map: a folium map object
        HRU foium.map object created to display HRU boundaries and parameter/variable values.
    val_bar_image: folium.map FloatImage() object
        Custom value bar tailored to the range of selected parameter/variable values.
    value_min: float
        Minimum value in the selected parameter/variable value range.
    value_max: float
        Maximum value in the selected parameter/variable value range.
    same_value: float, None
        Used to record if selected parameter/variable values are the same value for all HRU's (value = float) or if they are differnt values (None)
    color_bar: Boolean
        If all selected parameter/variable values are the same, no color bar is made (False).
    """
    

    cp_style_function = lambda feature: {
        "fillColor": linear(var_sel_color_dict[feature["id"]]),
        "color": "black",
        "weight": 0.25,
        # "dashArray": "5, 5",
        "fillOpacity": 0.3,
    }

    hru_gdf_copy = gdf_output_var_annual.copy().reset_index(drop=True).to_crs(crs)
    hru_gdf_copy["hru_id"] = hru_gdf_copy["hru_id"].astype(str)
    hru_gdf_copy.set_index("hru_id", inplace=True, drop=False)

    # Round the displayed output value to 4 decimals, matching the var_value
    # rounding used for the color bins so the popup stays consistent with the
    # rest of the map displays. This is the column the popup shows (keyed by
    # sel_year); localize=False means the raw float would otherwise print with
    # full precision.
    if str(sel_year) in hru_gdf_copy.columns:
        hru_gdf_copy[str(sel_year)] = np.round(
            hru_gdf_copy[str(sel_year)].astype(float), 4
        )

    var_subset_df = gdf_output_var_annual.loc[:, ["hru_id", str(sel_year)]]
    var_subset_df["hru_id"] = var_subset_df["hru_id"].astype(str)
    var_subset_df.rename(columns={f"{sel_year}": "var_value"}, inplace=True)
    var_subset_df["var_value"] = np.round(var_subset_df["var_value"], 4)
    var_subset_df.set_index("hru_id", inplace=True, drop=False)

    value_min = np.round(var_subset_df["var_value"].min(), 8)
    value_max = np.round(var_subset_df["var_value"].max(), 8)

    if value_min == value_max:
        same_value = value_min
        value_min = value_min - 0.001
        value_max = value_min + 0.001
        color_bar = False
    else:
        color_bar = True
        same_value = None

    var_sel_color_dict = pd.Series(
        var_subset_df.var_value.values, index=var_subset_df.hru_id
    ).to_dict()

    # Making par_bins
    sdv = var_subset_df["var_value"].std()
    mean = var_subset_df["var_value"].mean()

    var_bins = [
        value_min,
        np.round(value_min + (0.25 * (mean - value_min)), 5),
        np.round(value_min + (0.50 * (mean - value_min)), 5),
        np.round(value_min + (0.75 * (mean - value_min)), 5),
        np.round(mean, 3),
        np.round(value_max - (0.75 * (value_max - mean)), 5),
        np.round(value_max - (0.50 * (value_max - mean)), 5),
        np.round(value_max - (0.25 * (value_max - mean)), 5),
        value_max,
    ]
    # Strictly increasing edges, needed by branca's StepColormap *and*
    # matplotlib's BoundaryNorm below (`bounds = var_bins`). The min/mean/max
    # interpolation collapses whenever a parameter is uniform across HRUs,
    # or its distribution is skewed enough that rounding closes a gap --
    # gwflow_coef has 340 distinct values and still collapses.
    var_bins = _step_colormap_bins(var_bins, value_min, value_max)

    #################################################

    if not color_bar:
        fig = None  # fig, ax = plt.subplots(figsize=(6, 0.75))
        val_bar_image = None
    else:
        fig, ax = plt.subplots(figsize=(6, 0.75))
        fig.patch.set_linewidth(0.5)
        fig.patch.set_edgecolor("black")
        fig.subplots_adjust(
            bottom=0.65
        )  # This moves the axis of the cb closer to the top

        cmap = mplib.colors.ListedColormap(
            [
                "#8B0000",
                "#AC4800",
                "#CD9100",
                "#EEDA00",
                "#DADA13",
                "#91913B",
                "#484863",
                "#00008B",
            ]
        )
        cmap.set_over("0.25")
        cmap.set_under("0.75")

        bounds = var_bins
        norm = mplib.colors.BoundaryNorm(bounds, cmap.N)

        cb2 = mplib.colorbar.ColorbarBase(
            ax,
            cmap=cmap,
            norm=norm,
            boundaries=(
                    [bounds[0] - (bounds[1] - bounds[0])]
                    + list(bounds)
                    + [bounds[-1] + (bounds[-1] - bounds[-2])]
                ),
            extend=None,
            ticks=bounds,
            spacing="uniform",
            orientation="horizontal",
            alpha=0.45,
        )
        cb2.set_label(
            f"Discrete {sel_year} {output_var_sel} intervals, {var_units}"
        )  # , {pdb.get(output_var_sel).units}')

        # fig.set_facecolor("lightgray")

        val_bar_file = pl.Path(Folium_maps_dir / "val_bar.png").resolve()
        fig.savefig(
            val_bar_file,
            format="png",
        )
        plt.close(fig)

        with open(val_bar_file, "rb") as lf:
            # open in binary mode, read bytes, encode, decode obtained bytes as utf-8 string
            b64_content = base64.b64encode(lf.read()).decode("utf-8")
            del lf

        val_bar_image = FloatImage(
            image="data:image/png;base64,{}".format(b64_content),
            bottom=1,
            left=14,
            style="position:fixed; width:6in; height:0.75in;",
        )
        del val_bar_file

    #######################################################

    linear = cm.StepColormap(
        colors=[
            "#8B0000",
            "#AC4800",
            "#CD9100",
            "#EEDA00",
            "#DADA13",
            "#91913B",
            "#484863",
            "#00008B",
        ],
        index=_step_colormap_bins(var_bins, value_min, value_max),
        vmin=0.00,
        vmax=0.05,
        caption="Total Standard deviation at the point[mm]",
        # tick_labels= ('0.01', '0.02', '0.03', '0.04')
    )
    popup_hru = folium.GeoJsonPopup(
        fields=["nhm_id", str(sel_year)],
        aliases=["nhm_id", f"{output_var_sel}, {var_units}"],
        labels=True,
        localize=False,  # no thousands separators in the nhm_id
        style=(
            "font-size: 16px;"
        ),  # Note that this tooltip style sets the style for all tool_tips.
        # background-color: #F0EFEF;border: 2px solid black;font-family: arial; padding: 10px; background-color: #F0EFEF;
    )

    hru_map = folium.GeoJson(
        hru_gdf_copy,
        style_function=cp_style_function,  # style_function_hru_map,
        highlight_function=highlight_function_hru_map,
        name="HRUs",
        popup=popup_hru,
        z_index_offset=40002,
    )

    return hru_map, val_bar_image, value_min, value_max, same_value, color_bar


def create_streamflow_poi_markers(
    poi_df,
):

    """
    Creates a folium.map marker cluster object for pois(gages) and for gage id lables. Two groups can be displayed and hidden in the map from the interactive legend. These gages are in the parameter file.
    
    Parameters
    ----------
    poi_df : pandas DataFrame()
        Pandas DataFrame() containing gages from the parameter file.
            
    Returns
    -------
    marker_cluster : a folium MarkerCluster() object
        Gages in the parameter file.
    marker_cluster_label_poi : a folium MarkerCluster() object
        Gage id as labels.
    """
    
    marker_cluster = folium.FeatureGroup(
        name="All the POIs",
        overlay=True,
        control=True,
        icon_create_function=None,
        z_index_offset=5000,
    )

    marker_cluster_label_poi = folium.FeatureGroup(
        name="All the POI labels",
        overlay=True,
        control=True,
        show=False,  # False will not draw the child upon opening the map, but have it to draw in the Layer control.
        icon_create_function=None,
        z_index_offset=4004,
    )

    # Drop gauges with no location data — folium.CircleMarker rejects NaN coords.
    location_complete = poi_df[["latitude", "longitude"]].notna().all(axis=1)
    if (~location_complete).any():
        dropped = poi_df.loc[~location_complete, "poi_gage_id"].tolist()
        print(
            f"Skipping {len(dropped)} gage(s) without latitude/longitude on the "
            f"streamflow map: {', '.join(map(str, dropped))}"
        )
    poi_df = poi_df.loc[location_complete]

    for idx, row in poi_df.iterrows():
        poi_gage_id = row["poi_gage_id"]

        # Gages used in the NHM v1.1 CONUS calibration (nhm_calib == "Y") get a
        # hollow dark circle circumscribing the triangle; other gages get just
        # the triangle. This restores the original calibration indicator.
        is_calib = str(row.get("nhm_calib", "N")) == "Y"

        # if row["nhm_calib"] == "Y":  # Do this for all the gages used in calibration
        #     if row["kge"] >= 0.7:

        #         marker = folium.CircleMarker(
        #             location=[row["latitude"], row["longitude"]],
        #             name=row["poi_gage_id"],
        #             popup=folium.Popup(
        #                 f'Gage <b>{row["poi_gage_id"]}</b>, {row["poi_name"]}<br>',
        #                 max_width=150,
        #                 max_height=70,
        #             ),
        #             radius=5,
        #             weight=2,
        #             color="Black",
        #             fill=True,
        #             fill_color="Green",
        #             fill_opacity=1.0,
        #             draggable=True,
        #             lazy=True,
        #             z_index_offset=4006,
        #         ).add_to(marker_cluster)

        #         text = f'{row["poi_gage_id"]}'
        #         label_lat = row["latitude"]  # -0.005
        #         label_lon = row["longitude"]

        #         marker_label = folium.map.Marker(
        #             [label_lat, label_lon],
        #             z_index_offset=4007,
        #             icon=DivIcon(
        #                 icon_size=(150, 36),
        #                 icon_anchor=(0, 0),
        #                 html='<div style="font-size: 12pt; font-weight: bold">%s</div>'
        #                 % text,
        #             ),
        #         ).add_to(marker_cluster_label_poi)
        #     if (row["kge"] < 0.7) & (row["kge"] >= 0.5):

        #         marker = folium.CircleMarker(
        #             location=[row["latitude"], row["longitude"]],
        #             name=row["poi_gage_id"],
        #             popup=folium.Popup(
        #                 f'Gage <b>{row["poi_gage_id"]}</b>, {row["poi_name"]}<br>',
        #                 max_width=150,
        #                 max_height=70,
        #             ),
        #             radius=5,
        #             weight=2,
        #             color="Black",
        #             fill=True,
        #             fill_color="Yellow",
        #             fill_opacity=1.0,
        #             draggable=True,
        #             lazy=True,
        #             z_index_offset=4006,
        #         ).add_to(marker_cluster)

        #         # marker_cluster.add_child(marker)
        #         text = f'{row["poi_gage_id"]}'
        #         label_lat = row["latitude"]  # -0.005
        #         label_lon = row["longitude"]

        #         marker_label = folium.map.Marker(
        #             [label_lat, label_lon],
        #             z_index_offset=4007,
        #             icon=DivIcon(
        #                 icon_size=(150, 36),
        #                 icon_anchor=(0, 0),
        #                 html='<div style="font-size: 12pt; font-weight: bold">%s</div>'
        #                 % text,
        #             ),
        #         ).add_to(marker_cluster_label_poi)
        #     if row["kge"] < 0.5:

        #         marker = folium.CircleMarker(
        #             location=[row["latitude"], row["longitude"]],
        #             name=row["poi_gage_id"],
        #             popup=folium.Popup(
        #                 f'Gage <b>{row["poi_gage_id"]}</b>, {row["poi_name"]}<br>',
        #                 max_width=150,
        #                 max_height=70,
        #             ),
        #             radius=5,
        #             weight=2,
        #             color="Black",
        #             fill=True,
        #             fill_color="Red",
        #             fill_opacity=1.0,
        #             draggable=True,
        #             lazy=True,
        #             z_index_offset=4006,
        #         ).add_to(marker_cluster)

        #         # marker_cluster.add_child(marker)
        #         text = f'{row["poi_gage_id"]}'
        #         label_lat = row["latitude"]  # -0.005
        #         label_lon = row["longitude"]

        #         marker_label = folium.map.Marker(
        #             [label_lat, label_lon],
        #             z_index_offset=4007,
        #             icon=DivIcon(
        #                 icon_size=(150, 36),
        #                 icon_anchor=(0, 0),
        #                 html='<div style="font-size: 12pt; font-weight: bold">%s</div>'
        #                 % text,
        #             ),
        #         ).add_to(marker_cluster_label_poi)
        # ################################################

        # ###########
        # if row["nhm_calib"] == "N":
        if row["kge"] >= 0.7:

            # Triangle to match the streamflow-gage icon on the other maps,
            # colored by KGE (green = good).
            marker = folium.map.Marker(
                location=[row["latitude"], row["longitude"]],
                name=row["poi_gage_id"],
                popup=folium.Popup(
                    f'Gage <b>{row["poi_gage_id"]}</b>, {row["poi_name"]}<br>',
                    max_width=150,
                    max_height=70,
                ),
                icon=make_polygon_icon(
                    num_sides=3, radius=6, color="Green", fill_opacity=1.0,
                    circumscribe=is_calib,
                ),
                z_index_offset=4006,
            ).add_to(marker_cluster)

            # marker_cluster.add_child(marker)
            text = f'{row["poi_gage_id"]}'
            label_lat = row["latitude"]  # -0.005
            label_lon = row["longitude"]

            marker_label = folium.map.Marker(
                [label_lat, label_lon],
                z_index_offset=4007,
                icon=DivIcon(
                    icon_size=(150, 36),
                    icon_anchor=(0, 0),
                    html='<div style="font-size: 12pt; font-weight: bold">%s</div>'
                    % text,
                ),
            ).add_to(marker_cluster_label_poi)
        if (row["kge"] < 0.7) & (row["kge"] >= 0.5):

            # Triangle colored by KGE (yellow = moderate).
            marker = folium.map.Marker(
                location=[row["latitude"], row["longitude"]],
                name=row["poi_gage_id"],
                popup=folium.Popup(
                    f'Gage <b>{row["poi_gage_id"]}</b>, {row["poi_name"]}<br>',
                    max_width=150,
                    max_height=70,
                ),
                icon=make_polygon_icon(
                    num_sides=3, radius=6, color="Yellow", fill_opacity=1.0,
                    circumscribe=is_calib,
                ),
                z_index_offset=4006,
            ).add_to(marker_cluster)

            # marker_cluster.add_child(marker)
            text = f'{row["poi_gage_id"]}'
            label_lat = row["latitude"]  # -0.005
            label_lon = row["longitude"]

            marker_label = folium.map.Marker(
                [label_lat, label_lon],
                z_index_offset=4007,
                icon=DivIcon(
                    icon_size=(150, 36),
                    icon_anchor=(0, 0),
                    html='<div style="font-size: 12pt; font-weight: bold">%s</div>'
                    % text,
                ),
            ).add_to(marker_cluster_label_poi)
        if row["kge"] < 0.5:

            # Triangle colored by KGE (red = poor).
            marker = folium.map.Marker(
                location=[row["latitude"], row["longitude"]],
                name=row["poi_gage_id"],
                popup=folium.Popup(
                    f'Gage <b>{row["poi_gage_id"]}</b>, {row["poi_name"]}<br>',
                    max_width=150,
                    max_height=70,
                ),
                icon=make_polygon_icon(
                    num_sides=3, radius=6, color="Red", fill_opacity=1.0,
                    circumscribe=is_calib,
                ),
                z_index_offset=4006,
            ).add_to(marker_cluster)

            # marker_cluster.add_child(marker)
            text = f'{row["poi_gage_id"]}'
            label_lat = row["latitude"]  # -0.005
            label_lon = row["longitude"]

            marker_label = folium.map.Marker(
                [label_lat, label_lon],
                z_index_offset=4007,
                icon=DivIcon(
                    icon_size=(150, 36),
                    icon_anchor=(0, 0),
                    html='<div style="font-size: 12pt; font-weight: bold">%s</div>'
                    % text,
                ),
            ).add_to(marker_cluster_label_poi)
            
            if np.isnan(row["kge"]):

                # Triangle for gages with insufficient observations (no KGE):
                # black, drawn smaller to read as "diminished".
                marker = folium.map.Marker(
                    location=[row["latitude"], row["longitude"]],
                    name=row["poi_gage_id"],
                    popup=folium.Popup(
                        f'Gage <b>{row["poi_gage_id"]}</b>, {row["poi_name"]}<br> Gage has less than 2yrs of observations.',
                        max_width=150,
                        max_height=70,
                    ),
                    icon=make_polygon_icon(
                        num_sides=3, radius=4, color="Black", fill_opacity=1.0,
                        circumscribe=is_calib,
                    ),
                    z_index_offset=4006,
                ).add_to(marker_cluster)

                # marker_cluster.add_child(marker)
                text = f'{row["poi_gage_id"]}'
                label_lat = row["latitude"]  # -0.005
                label_lon = row["longitude"]

                marker_label = folium.map.Marker(
                    [label_lat, label_lon],
                    z_index_offset=4007,
                    icon=DivIcon(
                        icon_size=(150, 36),
                        icon_anchor=(0, 0),
                        html='<div style="font-size: 12pt; font-weight: bold">%s</div>'
                        % text,
                    ),
                ).add_to(marker_cluster_label_poi)

    return marker_cluster, marker_cluster_label_poi

def make_geo_map(hru_gdf, out_sr=4326, batch_size=1000):
    """Fetch SGMC geology features within the hru_gdf bounding box,
    remove water polygons, and clip to the HRU boundary.

    Parameters
    ----------
    url : str
        ArcGIS FeatureServer URL for the SGMC geology layer.
    hru_gdf : GeoDataFrame
        HRU GeoDataFrame used for bounding box query and clipping.
    out_sr : int, optional
        Output spatial reference (default 4326).
    batch_size : int, optional
        Number of features per request batch (default 1000).

    Returns
    -------
    gdf : GeoDataFrame
        Clipped geology GeoDataFrame with water removed.
    style_function : callable
        Folium style function that colors polygons by UNIT_NAME.
    """
    # Fetch all features within the HRU bounding box
    url = (
        "https://services2.arcgis.com/FiaPA4ga0iQKduv3/ArcGIS/rest/services/"
        "State_Geologic_Map_Compilation_%E2%80%93_Geology/FeatureServer/0"
    )
    bb = hru_gdf.total_bounds.tolist()
    query_url = f"{url}/query"
    all_features = []
    offset = 0
    geometry = ",".join(map(str, bb))

    while True:
        params = {
            "where": "1=1",
            "geometry": geometry,
            "geometryType": "esriGeometryEnvelope",
            "inSR": out_sr,
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "*",
            "f": "geojson",
            "outSR": out_sr,
            "returnGeometry": "true",
            "resultOffset": offset,
            "resultRecordCount": batch_size,
        }
        resp = requests.get(query_url, params=params)
        resp.raise_for_status()
        data = resp.json()
        features = data.get("features", [])
        if not features:
            break
        all_features.extend(features)
        offset += batch_size

    # Convert to GeoDataFrame
    geo_data = {"type": "FeatureCollection", "features": all_features}
    gdf = gpd.GeoDataFrame.from_features(geo_data, crs=f"EPSG:{out_sr}")
    print(f"Loaded {len(gdf)} SGMC features")

    # Remove polygons with UNIT_NAME == "Water"
    gdf = gdf[~gdf["UNIT_NAME"].str.lower().str.strip().eq("water")].copy()
    print(f"After removing water: {len(gdf)} features")

    # Clip geology to the hru_gdf boundary
    clip_boundary = hru_gdf.dissolve().geometry.union_all()
    gdf = gpd.clip(gdf, clip_boundary)
    print(f"After clipping to HRU extent: {len(gdf)} features")

    # Build color map keyed by UNIT_NAME
    unique_units = gdf["UNIT_NAME"].unique()
    cmap = __import__("matplotlib").colormaps.get_cmap("tab20")
    unit_colors = {
        unit: mcolors.to_hex(cmap(i % 20)) for i, unit in enumerate(unique_units)
    }

    def style_function(feature):
        unit_name = feature["properties"].get("UNIT_NAME", "")
        return {
            "fillColor": unit_colors.get(unit_name, "#808080"),
            "color": "black",
            "weight": 0.3,
            "fillOpacity": 0.5,
        }

    return gdf, style_function, unit_colors


def make_geo_legend(unit_colors):
    """Create a folium HTML legend for geology UNIT_NAME colors.

    Parameters
    ----------
    unit_colors : dict
        Dictionary mapping UNIT_NAME strings to hex color strings,
        as returned by make_geo_map.

    Returns
    -------
    legend : branca.element.Element
        A legend element that can be added to a folium map with
        m.get_root().html.add_child(legend).
    """
    from branca.element import Element

    # Build legend items as static HTML
    items_html = ""
    for name, color in unit_colors.items():
        items_html += (
            f'<div style="margin: 2px 0;">'
            f'<span style="display:inline-block;width:14px;height:14px;'
            f"background-color:{color};opacity:0.6;border:1px solid black;"
            f'vertical-align:middle;margin-right:6px;"></span>'
            f'<span style="vertical-align:middle;">{name}</span>'
            f"</div>"
        )

    legend_html = (
        '<div id="geo-legend" style="'
        "position:fixed;"
        "top:330px;"
        "left:10px;"
        "z-index:1000;"
        "background-color:white;"
        "padding:10px 14px;"
        "border:2px solid grey;"
        "border-radius:5px;"
        "font-size:11px;"
        "max-height:130px;"
        "overflow-y:auto;"
        '">'
        # Start collapsed (rolled up) on render: content hidden and the arrow
        # pointing right. The click handler toggles the content and swaps the
        # arrow glyph (&#9654; right = collapsed, &#9660; down = expanded).
        "<div onclick=\"var c=document.getElementById('geo-legend-content');"
        "var a=document.getElementById('geo-legend-arrow');"
        "var hidden=c.style.display==='none';"
        "c.style.display=hidden?'block':'none';"
        "a.innerHTML=hidden?'&#9660;':'&#9654;';"
        '" style="cursor:pointer;font-weight:bold;margin-bottom:4px;">'
        '<span id="geo-legend-arrow">&#9654;</span> Geology (UNIT_NAME)</div>'
        f'<div id="geo-legend-content" style="display:none;">{items_html}</div>'
        "</div>"
    )

    return Element(legend_html)


def make_hf_map(
    *,
    root_dir,
    hru_gdf,
    HW_basins_gdf=None,
    HW_basins=None,
    poi_df,
    poi_gage_id_sel,
    seg_gdf,
    waterdata_gages_aoi,
    gages_df,
    html_maps_dir,
    Folium_maps_dir,
    param_filename,
    subdomain,
    model_dir=None,
    fabric_version="1.1",
):
    """
    Creates interactive folium.map of all hydrofabric folium.map objects.

    Parameters
    ----------
    hru_gdf : geopandas GeoDataFrame 
        HRU geodataframe from GIS data in subdomain. 
    HW_basins_gdf : geopandas GeoDataFrame
        NHM headwaters basins geopandas GeoDataFrame used to display caliration level of HRUs on map.
    HW_basins : geopandas polyline dataset
        Polyline file that was made using HW_basins_gdf.boundary
    poi_df : pandas DataFrame
        Pandas DataFrame containing gages from the parameter file.
    poi_gage_id_sel : string
        Gage id of selected gage.
    seg_gdf : geopandas GeoDataFrame
        Segments geodataframe from GIS data in subdomain and segment parameter values from parameter file.
    waterdata_gages_aoi : Pandas DataFrame
        Pandas DataFrame containing gages from WaterDatain the subdomain.
    gages_df : pandas DataFrame
        Pandas DataFrame containing gages from the default.csv or gages.csv (whichever is in use).
    html_maps_dir : pathlib Path class 
        Path where html maps are exported.
    param_filename : pathlib Path class 
        Path to parameter file. 
    subdomain : string 
        NHM subdomain name. 
            
    Returns
    -------
    map_file : folium.map of HF elements
    """

    # The active model's directory. This used to be guessed as
    # `resolved_model_dir`, which only held while models
    # lived inside the repo under a folder named exactly like the subdomain.
    # Under the workspace flow they live at
    # <workspace>/<project>/models/<name>/outputs/runtime, so the guess either
    # raised or -- when the names happened to coincide -- silently wrote
    # ref-gage metadata back into the repo. Falls back to the parameter file's
    # own folder, which is the model directory in every workflow.
    resolved_model_dir = (
        pl.Path(model_dir)
        if model_dir is not None
        else pl.Path(param_filename).parent
    )
    
    # Make dataframe of the parameter file using pyPRMS
    prms_meta = MetaData().metadata
    pdb = ParameterFile(param_filename, metadata=prms_meta, verbose=False)

    pfile_lat, pfile_lon, zoom, cluster_zoom = folium_map_elements(
        hru_gdf, poi_df, poi_gage_id_sel
    )
    USGSHydroCached_layer, USGStopo_layer, Esri_WorldImagery, OpenTopoMap = (
        folium_map_tiles()
    )
    minimap = create_minimap()

    ################################################
    crs_orig = 'EPSG:5070'
    hru_simple = hru_gdf.copy().to_crs(crs_orig)
    hru_simple["geometry"] = hru_simple.geometry.simplify(
        tolerance=100, preserve_topology=True
    )
    hru_simple = hru_simple.to_crs(crs)
    hru_map = create_hru_map(hru_simple)

    try:
        huc10_map = gpd.read_file(
            root_dir / "data_dependencies/huc10/HUC_10_boundaries.shp"
        ).to_crs(epsg=4326)
        huc10_map =huc10_map[["huc10","geometry"]]
        #huc10_map = gpd.clip(huc10_map, hru_map)
        from shapely import make_valid
        hru_simple["geometry"] = hru_simple.geometry.apply(
            lambda g: make_valid(g) if g is not None and not g.is_empty else g
        )
        hru_union = hru_simple.geometry.union_all()

        # Compute centroids and select HUC10s whose centroids fall within HRU union
        huc10_centroids = huc10_map.copy()
        huc10_centroids["geometry"] = huc10_centroids.geometry.centroid

        huc10_in_hru = huc10_map[huc10_centroids.within(hru_union)]

        if huc10_in_hru.empty:
            huc10_map_layer = None
        else:
            huc10_map_layer = folium.GeoJson(
                huc10_in_hru,
                style_function= lambda x:{
                    "opacity": 1,
                    "fillColor": "#00000000",  #'goldenrod',
                    "color": "black",
                    "weight": 2,
                    },
                name="HUC-10 basins",
                show=False,  # Off on open; toggle on from the layer control.
                # tooltip=tooltip_hru,
                popup=folium.GeoJsonPopup(
                    fields=["huc10"],
                    aliases=["HUC-10"],
                    labels=True,
                    localize=False,
                    style=(
                        "font-size: 16px;"
                    ),  # Note that this tooltip style sets the style for all tool_tips.
                    # background-color: #F0EFEF;border: 2px solid black;font-family: arial; padding: 10px; background-color: #F0EFEF;
                ),
                    )
    except Exception:
        huc10_map_layer = None
    try:
        huc12_pp_map = gpd.read_file(
        resolved_model_dir / "GIS" / "model_layers.gpkg",
        layer="huc12_pp",
    ).to_crs(epsg=4326)
    
    
        huc12_layer = folium.GeoJson(
        huc12_pp_map,
        name="HUC12 points",
        show=False,
        marker=folium.CircleMarker(radius=2, color="yellow", fill=True, fill_color = "yellow", fill_opacity=1,),
        #tooltip=folium.GeoJsonTooltip(fields=["hl_link", "segment_id"]),
        #popup=folium.GeoJsonPopup(fields=["hl_link", "segment_id"]),
    )
        huc_mapping = huc12_pp_map[["segment_id","hl_link"]].set_index("segment_id")["hl_link"]
        seg_gdf["huc12_pp"] = "none"
        seg_gdf["huc12_pp"] = seg_gdf["segment_id"].map(huc_mapping)

    except:
        pass
        
    seg_map_show = create_segment_map_show(seg_gdf)

    poi_marker_cluster, poi_marker_cluster_label = create_poi_obs_marker_cluster(
        poi_df, cluster_zoom, Folium_maps_dir
    )

    non_poi_marker_cluster, non_poi_marker_cluster_label = (
        create_non_poi_obs_marker_cluster(poi_df, waterdata_gages_aoi, gages_df, Folium_maps_dir, param_filename, cluster_zoom)
    )

    bor_marker_cluster, bor_marker_cluster_label = create_bor_obs_marker_cluster(
        gages_df, cluster_zoom, Folium_maps_dir
    )

    fmi_poi_marker_cluster, fmi_poi_marker_cluster_label = create_FMI_poi_markers(
        root_dir,
        resolved_model_dir,
        poi_df,
    )

    ref_poi_marker_cluster, ref_poi_marker_cluster_label = create_ref_gages_markers(
        root_dir,
        resolved_model_dir,
        hru_gdf,
    )

    non_ref_poi_marker_cluster, non_ref_poi_marker_cluster_label = create_non_ref_gages_markers(
        root_dir,
        resolved_model_dir,
        hru_gdf,
    )

    geo_map, geo_style, unit_colors = make_geo_map(hru_gdf)

    m2 = folium.Map()
    m2 = folium.Map(
        location=[pfile_lat, pfile_lon],
        tiles=USGSHydroCached_layer,
        zoom_start=zoom,
        width="100%",
        height="100%",
        control_scale=True,
    )

    USGStopo_layer.add_to(m2)
    OpenTopoMap.add_to(m2)
    Esri_WorldImagery.add_to(m2)

    # Add widgets
    m2.add_child(minimap)
    m2.add_child(MeasureControl(position="bottomright"))

    # Add geology layer
    folium.GeoJson(
        geo_map.to_json(),
        name="SGMC Geology",
        show=False,  # Off on open; toggle on from the layer control.
        style_function=geo_style,
        popup=folium.GeoJsonPopup(fields=["UNIT_NAME", "GENERALIZE", "AGE_MIN", "AGE_MAX"]),
    ).add_to(m2)
    
    # Add the geology legend
    legend = make_geo_legend(unit_colors)
    m2.get_root().html.add_child(legend)


    if HW_basins_gdf is not None:
        hru_cal_map = folium.GeoJson(
            HW_basins_gdf,  # hru_gdf_map,
            style_function=cal_style_function,
            # highlight_function = highlight_function_hru_map,
            name="HRU cal level",
            z_index_offset=40002,
        ).add_to(m2)

    hru_map.add_to(m2)
    if HW_basins is not None:
        hw_basins_map = folium.GeoJson(
            HW_basins, style_function=hw_basin_style, name="HW basin boundary"
        ).add_to(m2)
    if huc10_map_layer is not None:
        huc10_map_layer.add_to(m2)
    
    seg_map_show.add_to(m2)
    try:
        huc12_layer.add_to(m2)
    except:
        pass

    ref_poi_marker_cluster.add_to(m2)
    ref_poi_marker_cluster_label.add_to(m2)

    non_ref_poi_marker_cluster.add_to(m2)
    non_ref_poi_marker_cluster_label.add_to(m2)

    poi_marker_cluster.add_to(m2)
    poi_marker_cluster_label.add_to(m2)

    non_poi_marker_cluster.add_to(m2)
    non_poi_marker_cluster_label.add_to(m2)

    bor_marker_cluster.add_to(m2)
    bor_marker_cluster_label.add_to(m2)

    fmi_poi_marker_cluster.add_to(m2)
    fmi_poi_marker_cluster_label.add_to(m2)

    add_dams_layer(m2, resolved_model_dir)

    plugins.Fullscreen(position="topleft").add_to(m2)
    folium.LayerControl(collapsed=True, position="bottomright").add_to(m2)

    ##add Non-poi gage markers and labels using row df.interowss loop
    gages_list = gages_df.index.to_list()
    additional_gages = list(set(gages_list) - set(poi_df.poi_gage_id))

    explan_txt = f"HRUs: {pdb.dimensions.get('nhru').meta['size']}, segments: {pdb.dimensions.get('nsegment').meta['size']},<br>gages: {pdb.dimensions.get('npoigages').meta['size']}, Potential gages: {len(additional_gages)}"
    title_html = f"<h1 style='position:absolute;z-index:100000;font-size: 28px;left:26vw;text-shadow: 3px  3px  3px white,-3px -3px  3px white,3px -3px  3px white,-3px  3px  3px white; '><strong>The {subdomain} model: hydrofabric elements</strong><br><h1 style='position:absolute;z-index:100000;font-size: 20px;left:31vw;right:5vw; top:4vw;text-shadow: 3px  3px  3px white,-3px -3px  3px white,3px -3px  3px white,-3px  3px  3px white; '> {explan_txt}</h1>"

    #add custom legend
    # GFv2 gatekeeper: GFv2 fabrics have no headwater calibration levels, so
    # they use the v2 legend; GFv1.1 fabrics use the v1.1 legend, which shows
    # the byHRU/byHW/byHWobs cal-level polygons and the HW basin boundary.
    legend_png = (
        "nb_2_v2.png"
        if str(fabric_version).startswith("2")
        else "nb_2_v1_1.png"
    )
    legend_file = pl.Path(
        root_dir / "data_dependencies/map_custom_explanations" / legend_png
    ).resolve()
    with open(legend_file, "rb") as lf:
        # open in binary mode, read bytes, encode, decode obtained bytes as utf-8 string
        b64_content = base64.b64encode(lf.read()).decode("utf-8")
        del lf
    legend_image = FloatImage(
        image="data:image/png;base64,{}".format(b64_content),
        bottom=15,
        left=1,
        style="position:fixed; width:3.0in; height:auto;",
    )
    m2.add_child(legend_image)
    
    m2.get_root().html.add_child(Element(title_html))

    # Add drawing tools for annotation (lines, polygons, markers)
    from folium.plugins import Draw

    Draw(
        export=True,
        position="topright",
        draw_options={
            "polyline": {"shapeOptions": {"color": "red", "weight": 3}},
            "polygon": {"shapeOptions": {"color": "blue"}},
            "marker": True,
            "circlemarker": False,
            "rectangle": True,
            "circle": False,
        },
        edit_options={"edit": True, "remove": True},
    ).add_to(m2)

    map_file = f"{html_maps_dir}/hydrofabric_map.html"
    m2.save(map_file)

    make_webbrowser_map(map_file)

    return map_file


def make_par_map(
    *,
    root_dir,
    hru_gdf,
    HW_basins=None,
    poi_df,
    par_sel,
    mo_sel,
    mo_name,
    nhru_params,
    Folium_maps_dir,
    seg_gdf,
    html_maps_dir,
    param_filename,
    subdomain,
    fabric_version="1.1",
):

    """
    Creates a map that displays the selected parameter's values for HRUs in the NHM subdomain model. 

    Parameters
    ----------
    hru_gdf: geopandas GeoDataFrame 
        HRU geodataframe from GIS data in subdomain. 
    HW_basins: geopandas polyline dataset
        Polyline file that was made using HW_basins_gdf.boundary.
    poi_df : pandas DataFrame
        Pandas DataFrame containing gages from the parameter file.
    par_sel: string
         Selected parameter name.
    mo_sel: int
        Selected month
    mo_name: string
        Name of selected month
    nhru_params: list of string values
        List of selected parameters dimensioned by HRU.
    Folium_maps_dir: pathlib Path class
        Path to a folder being used as temp file storage. All files written here will be deleted.
    seg_gdf: geopandas GeoDataFrame
        Segments geodataframe from GIS data in subdomain and segment parameter values from parameter file.
    html_maps_dir: pathlib Path class 
        Path where html maps are exported.
    param_filename: pathlib Path class 
        Path to parameter file.
    subdomain : string 
        NHM subdomain name. 
            
    Returns
    -------
    map_file: folium.map
        Folium.map that displays the selected parameter's values for HRUs in the NHM subdomain model.    
    """
    
    prms_meta = MetaData().metadata
    pdb = ParameterFile(param_filename, metadata=prms_meta, verbose=False)
    m3 = folium.Map()

    pfile_lat, pfile_lon, zoom, cluster_zoom = folium_map_elements(hru_gdf, poi_df, "")
    USGSHydroCached_layer, USGStopo_layer, Esri_WorldImagery, OpenTopoMap = (
        folium_map_tiles()
    )
    minimap = create_minimap()

    m3 = folium.Map(
        location=[pfile_lat, pfile_lon],
        # width=1000, height=600,
        tiles=USGSHydroCached_layer,
        zoom_start=zoom,
        control_scale=True,
    )

    USGStopo_layer.add_to(m3)
    OpenTopoMap.add_to(m3)
    Esri_WorldImagery.add_to(m3)

    # Add widgets
    m3.add_child(minimap)
    m3.add_child(MeasureControl(position="bottomright"))

    hru_map, val_bar_image, value_min, value_max, same_value, color_bar = (
        create_nhru_par_map(
            param_filename,
            hru_gdf,
            par_sel,
            mo_sel,
            mo_name,
            nhru_params,
            Folium_maps_dir,
        )
    )
    # fig.show()
    marker_cluster_label_hru = create_hru_label(hru_gdf, cluster_zoom)
    marker_cluster, marker_cluster_label_poi = create_poi_paramplot_marker_cluster(
        poi_df,
        Folium_maps_dir,
        cluster_zoom,
        par_sel,
    )

    hru_map.add_to(m3)

    if HW_basins is not None:
        hw_basins_map = folium.GeoJson(
            HW_basins, style_function=hw_basin_style, name="HW basin boundary"
        ).add_to(m3)

    marker_cluster_label_hru.add_to(m3)

    seg_map = create_segment_map_show(seg_gdf)
    seg_map.add_to(m3)
    marker_cluster.add_to(m3)
    marker_cluster_label_poi.add_to(m3)

    plugins.Fullscreen(position="topleft").add_to(m3)
    folium.LayerControl(collapsed=True, position="bottomright", autoZIndex=True).add_to(
        m3
    )

    if not color_bar:
        scale_bar_txt = f"All {par_sel} values are {same_value} in the model domain. No value scale bar rendered."
        fig = None  # fig, ax = plt.subplots(figsize=(18, 0.5))
    else:
        scale_bar_txt = f"Values for {par_sel} range from {value_min:.2f} to {value_max:.2f} {pdb.get(par_sel).meta['units']} in the model domain."

    if mo_sel is None:
        mo_txt = " "
        map_file = f"{html_maps_dir}/{par_sel}_map.html"
    else:
        mo_txt = f"{mo_name} "
        map_file = f"{html_maps_dir}/{par_sel}_{mo_name}_map.html"

    title_html = f"<h1 style='position:absolute;z-index:100000;font-size: 28px;left:26vw;text-shadow: 3px  3px  3px white,-3px -3px  3px white,3px -3px  3px white,-3px  3px  3px white; '><strong>The {subdomain} model: {mo_txt}{par_sel}</strong><br><h1 style='position:absolute;z-index:100000;font-size: 20px;left:31vw;right:5vw; top:4vw;text-shadow: 3px  3px  3px white,-3px -3px  3px white,3px -3px  3px white,-3px  3px  3px white; '> {pdb.get(par_sel).meta['help']}. {scale_bar_txt}</h1>"

    #add custom legend
    # GFv2 gatekeeper: GFv1.1 fabrics use the v1.1 legend; GFv2 fabrics use the
    # v2 legend. The nb_5 legend is shared with the HRU-output map (make_var_map).
    legend_png = (
        "nb_5_v2.png"
        if str(fabric_version).startswith("2")
        else "nb_5_v1_1.png"
    )
    legend_file = pl.Path(
        root_dir / "data_dependencies/map_custom_explanations" / legend_png
    ).resolve()
    with open(legend_file, "rb") as lf:
        # open in binary mode, read bytes, encode, decode obtained bytes as utf-8 string
        b64_content = base64.b64encode(lf.read()).decode("utf-8")
        del lf
    legend_image = FloatImage(
        image="data:image/png;base64,{}".format(b64_content),
        bottom=15,
        left=1,
        style="position:fixed; width:2.116in; height:1in;",
    )
    m3.add_child(legend_image)
    m3.get_root().html.add_child(Element(title_html))

    if val_bar_image:
        m3.add_child(val_bar_image)

    m3.save(map_file)

    make_webbrowser_map(map_file)

    return map_file


def make_var_map(
    *,
    root_dir,
    out_dir,
    output_var_sel,
    plot_start_date,
    plot_end_date,
    water_years,
    hru_gdf,
    poi_df,
    poi_gage_id_sel,
    seg_gdf,
    html_maps_dir,
    year_list,
    sel_year,
    Folium_maps_dir,
    HW_basins=None,
    subdomain,
    fabric_version="1.1",
):

    """
    Makes folium.map of selected variable's values for HRUs in the NHM subdomain.

    Parameters
    ----------
    out_dir : pathlib Path class 
        Path where model output data are stored, e.g., model_dir / "output". 
    output_var_sel : string
        Selected variable to display on the map.
    plot_start_date : string 
        First date to plot. 
    plot_end_date : string 
        Last date to plot. 
    water_years : list 
        Water years to plot. 
    hru_gdf : geopandas GeoDataFrame 
        HRU geodataframe from GIS data in subdomain. 
    poi_df : pandas DataFrame
        Pandas DataFrame containing gages from the parameter file.
    poi_gage_id_sel : string
        Gage id of selected gage
    seg_gdf : geopandas GeoDataFrame
        Segments geodataframe from GIS data in subdomain and segment parameter values from parameter file.
    html_maps_dir : pathlib Path class 
        Path where html maps are exported.
    year_list : [int]
        List of years for annual values for the variable.
    sel_year : int
        Selected year   
    Folium_maps_dir : pathlib Path class
        Path to a folder being used as temp file storage. All files written here will be deleted.
    HW_basins : geopandas polyline dataset
        Polyline file that was made using HW_basins_gdf.boundary.
    subdomain : string 
        NHM subdomain name. 
              
    Returns
    -------
    map_file : folium.map
        Folium.map that displays the selected variable's values for HRUs in the NHM subdomain model.    
    """
    
    # Create a geoDataFrame of the output variable's annual values to map
    gdf_output_var_annual, value_min, value_max, var_units, var_desc = (
        create_sum_var_annual_gdf(
            out_dir,
            output_var_sel,
            plot_start_date,
            plot_end_date,
            water_years,
            hru_gdf,
            year_list,
        )
    )

    # Load standard map settings and elements
    pfile_lat, pfile_lon, zoom, cluster_zoom = folium_map_elements(
        hru_gdf, poi_df, poi_gage_id_sel
    )
    USGSHydroCached_layer, USGStopo_layer, Esri_WorldImagery, OpenTopoMap = (
        folium_map_tiles()
    )
    minimap = create_minimap()

    # Clear map if previously created
    m3 = folium.Map()

    # Create map
    m3 = folium.Map(
        location=[pfile_lat, pfile_lon],
        # width=1000, height=600,
        tiles=USGSHydroCached_layer,
        zoom_start=zoom,
        control_scale=True,
    )

    # Add layers to the map
    USGStopo_layer.add_to(m3)
    OpenTopoMap.add_to(m3)
    Esri_WorldImagery.add_to(m3)

    # Add widgets
    m3.add_child(minimap)
    m3.add_child(MeasureControl(position="bottomright"))

    # Add geology layer and legend, exactly as on the notebook 2 hydrofabric map.
    geo_map, geo_style, unit_colors = make_geo_map(hru_gdf)
    folium.GeoJson(
        geo_map.to_json(),
        name="SGMC Geology",
        show=False,  # Off on open; toggle on from the layer control.
        style_function=geo_style,
        popup=folium.GeoJsonPopup(fields=["UNIT_NAME", "GENERALIZE", "AGE_MIN", "AGE_MAX"]),
    ).add_to(m3)
    legend = make_geo_legend(unit_colors)
    m3.get_root().html.add_child(legend)

    # Create/Add scale bar and hru map object
    hru_map, val_bar_image, value_min, value_max, same_value, color_bar = (
        create_annual_output_var_map(
            gdf_output_var_annual,
            output_var_sel,
            sel_year,
            var_units,
            Folium_maps_dir,
        )
    )
    hru_map.add_to(m3)

    if HW_basins is not None:
        hw_basins_map = folium.GeoJson(
            HW_basins, style_function=hw_basin_style, name="HW basin boundary"
        ).add_to(m3)

    # Create/Add hru labels
    marker_cluster_label_hru = create_hru_label(hru_gdf, cluster_zoom)
    marker_cluster_label_hru.add_to(m3)

    # Create/Add segment map
    seg_map = create_segment_map_hide(seg_gdf)
    seg_map.add_to(m3)

    # Create/Add pois
    poi_marker_cluster, poi_marker_cluster_label = create_poi_marker_cluster(
        poi_df, cluster_zoom
    )
    poi_marker_cluster.add_to(m3)
    poi_marker_cluster_label.add_to(m3)

    plugins.Fullscreen(position="topleft").add_to(m3)
    folium.LayerControl(collapsed=True, position="bottomright", autoZIndex=True).add_to(
        m3
    )

    if not color_bar:
        scale_bar_txt = f"All {output_var_sel} values are {same_value} in the model domain. No value scale bar rendered."
        fig = None  # fig, ax = plt.subplots(figsize=(18, 0.5))
    else:
        scale_bar_txt = f"Values for {output_var_sel} range from {value_min} to {value_max} {var_units} in the model domain."

    title_html = f"<h1 style='position:absolute;z-index:100000;font-size: 28px;left:26vw;text-shadow: 3px  3px  3px white,-3px -3px  3px white,3px -3px  3px white,-3px  3px  3px white; '><strong>The {subdomain} model: {sel_year} {output_var_sel}</strong><br><h1 style='position:absolute;z-index:100000;font-size: 20px;left:31vw;right:5vw; top:4vw;text-shadow: 3px  3px  3px white,-3px -3px  3px white,3px -3px  3px white,-3px  3px  3px white; '> {var_desc}. {scale_bar_txt}</h1>"
    
    #add custom legend
    # GFv2 gatekeeper: GFv1.1 fabrics use the v1.1 legend; GFv2 fabrics use the
    # v2 legend. The nb_5 legend is shared with the parameter map (make_par_map).
    legend_png = (
        "nb_5_v2.png"
        if str(fabric_version).startswith("2")
        else "nb_5_v1_1.png"
    )
    legend_file = pl.Path(
        root_dir / "data_dependencies/map_custom_explanations" / legend_png
    ).resolve()
    with open(legend_file, "rb") as lf:
        # open in binary mode, read bytes, encode, decode obtained bytes as utf-8 string
        b64_content = base64.b64encode(lf.read()).decode("utf-8")
        del lf
    legend_image = FloatImage(
        image="data:image/png;base64,{}".format(b64_content),
        bottom=15,
        left=1,
        style="position:fixed; width:2.116in; height:1in;",
    )
    m3.add_child(legend_image)
    
    m3.get_root().html.add_child(Element(title_html))

    if val_bar_image:
        m3.add_child(val_bar_image)

    map_file = f"{html_maps_dir}/{output_var_sel}_{sel_year}_map.html"
    m3.save(map_file)

    make_webbrowser_map(map_file)

    return map_file


def make_streamflow_map(
    *,
    root_dir,
    out_dir,
    plot_start_date,
    plot_end_date,
    water_years,
    hru_gdf,
    poi_df,
    poi_gage_id_sel,
    seg_gdf,
    html_maps_dir,
    subdomain,
    HW_basins_gdf=None,
    HW_basins=None,
    output_netcdf_filename,
    fabric_version="1.1",
    model_dir=None,
):
    """
    Creates a map of the NHM subdomain model hydrofabric elements and displays monthly Kling-Gupta efficiency (KGE) values for parameter file gages.

    Parameters
    ----------
    out_dir : pathlib Path class 
        Path where model output data are stored, e.g., model_dir / "output".
    plot_start_date: string 
        First date to plot. 
    plot_end_date: string 
        Last date to plot.   
    water_years: list 
        Water years to plot. 
    hru_gdf: geopandas GeoDataFrame 
        HRU geodataframe from GIS data in subdomain. 
    poi_df : pandas DataFrame
        Pandas DataFrame containing gages from the parameter file.
    poi_gage_id_sel: string
        Gage id of selected gage
    seg_gdf: geopandas GeoDataFrame
        Segments geodataframe from GIS data in subdomain and segment parameter values from parameter file.
    html_maps_dir: pathlib Path class 
        Path where html maps are exported.
    subdomain: string 
        NHM subdomain name.  
    HW_basins_gdf: geopandas GeoDataFrame
        NHM headwaters basins geopandas GeoDataFrame used to display caliration level of HRUs on map.
    HW_basins: geopandas polyline dataset
        Polyline file that was made using HW_basins_gdf.boundary.
    output_netcdf_filename: pathlib Path class 
        The output netCDF filename for cachefile, e.g., model_dir / "notebook_output_files/nc_files/sf_efc.nc" 
            
    Returns
    -------
    map_file: folium.map
        Folium.map that displays monthly Kling-Gupta efficiency (KGE) values for parameter file gages.    
    """

    # for this function, output_var_sel will always be seg_outflow. Set it and forget it!
    output_var_sel = "seg_outflow"

    #### Compute KGE for all gages to color the icon on the map
    # Read in simulated flows

    var_daily, sum_var_monthly, sum_var_annual, var_units, var_desc = (
        create_sum_seg_var_dataarrays(
            out_dir,
            output_var_sel,
            plot_start_date,
            plot_end_date,
            water_years,
        )
    )

    # Read in observed flows
    # Note that the model start and stop times in the control file should be the same as the observation start and stop times.
    poi_name_df, obs, obs_efc, obs_annual = create_streamflow_obs_datasets(
        output_netcdf_filename,
        plot_start_date,
        plot_end_date,
        water_years,
    )

    # Add monthly KGE to poi_df
    poi_df = calculate_monthly_kge_in_poi_df(
        obs,
        var_daily,
        poi_df,
    )

    # Load standard map settings
    pfile_lat, pfile_lon, zoom, cluster_zoom = folium_map_elements(
        hru_gdf, poi_df, poi_gage_id_sel
    )

    USGSHydroCached_layer, USGStopo_layer, Esri_WorldImagery, OpenTopoMap = (
        folium_map_tiles()
    )

    minimap = create_minimap()

    # Clear map if previously created
    m = folium.Map()

    # Create map
    m = folium.Map(
        location=[pfile_lat, pfile_lon],
        # width=1000, height=600,
        tiles=USGSHydroCached_layer,
        zoom_start=zoom,
        control_scale=True,
    )

    # Add base map layers
    USGStopo_layer.add_to(m)
    OpenTopoMap.add_to(m)
    Esri_WorldImagery.add_to(m)

    # Add widgets
    m.add_child(minimap)
    m.add_child(MeasureControl(position="bottomright"))

    # Add geology layer and legend, exactly as on the notebook 2 hydrofabric map.
    geo_map, geo_style, unit_colors = make_geo_map(hru_gdf)
    folium.GeoJson(
        geo_map.to_json(),
        name="SGMC Geology",
        show=False,  # Off on open; toggle on from the layer control.
        style_function=geo_style,
        popup=folium.GeoJsonPopup(fields=["UNIT_NAME", "GENERALIZE", "AGE_MIN", "AGE_MAX"]),
    ).add_to(m)
    legend = make_geo_legend(unit_colors)
    m.get_root().html.add_child(legend)

    # Create and add hru calibration levels (colors)
    if HW_basins_gdf is not None:
        hru_cal_map = folium.GeoJson(
            HW_basins_gdf,  # hru_gdf_map,
            style_function=cal_style_function,
            # highlight_function = highlight_function_hru_map,
            name="HRU cal level",
            z_index_offset=40002,
        ).add_to(m)

    # Create and add hru boundaries and data. hw_id comes from the GFv1.1
    # cal-levels merge in create_hru_gdf; GFv2 fabrics have no headwaters.
    if "hw_id" in hru_gdf.columns:
        hru_gdf["hw_id_str"] = hru_gdf.hw_id.astype(str)
        hru_map = create_hru_map(hru_gdf)
        tooltip_hru = folium.GeoJsonPopup(
            fields=["hw_id_str"], aliases=["Headwater id"], labels=True
        )
        hru_map.add_child(tooltip_hru)
        hru_map.add_to(m)

    # Create and add headwater basin boundaries
    if HW_basins is not None:
        hw_basins_map = folium.GeoJson(
            HW_basins, style_function=hw_basin_style, name="HW basin boundary"
        ).add_to(m)

    # Create/Add segment map
    seg_map = create_segment_map_hide(seg_gdf)
    seg_map.add_to(m)

    # create and add POI marker clusters (marker and label)
    marker_cluster, marker_cluster_label_poi = create_streamflow_poi_markers(
        poi_df,
    )
    marker_cluster.add_to(m)
    marker_cluster_label_poi.add_to(m)

    # sf_efc.nc lives at <model_dir>/notebook_output_files/nc_files/sf_efc.nc
    add_dams_layer(m, model_dir if model_dir is not None
                   else pl.Path(output_netcdf_filename).resolve().parents[2])

    plugins.Fullscreen(position="topleft").add_to(m)
    folium.LayerControl(collapsed=True, position="bottomright", autoZIndex=True).add_to(
        m
    )

    title_html = f"<h1 style='position:absolute;z-index:100000;font-size: 28px;left:26vw;text-shadow: 3px  3px  3px white,-3px -3px  3px white,3px -3px  3px white,-3px  3px  3px white; '><strong>The {subdomain} model: streamflow evaluation, Kling-Gupta efficiency (KGE)</strong><br><h1 style='position:absolute;z-index:100000;font-size: 20px;left:31vw;right:5vw; top:4vw;text-shadow: 3px  3px  3px white,-3px -3px  3px white,3px -3px  3px white,-3px  3px  3px white; '></h1>"


    #add custom legend
    # GFv2 gatekeeper: GFv1.1 fabrics use the v1.1 legend (KGE gages,
    # calibration ring, cal levels, HW basin); GFv2 fabrics use the v2 legend
    # (KGE gages, segments, HRUs only).
    legend_png = (
        "nb_6_v2.png"
        if str(fabric_version).startswith("2")
        else "nb_6_v1_1.png"
    )
    legend_file = pl.Path(
        root_dir / "data_dependencies/map_custom_explanations" / legend_png
    ).resolve()
    with open(legend_file, "rb") as lf:
        # open in binary mode, read bytes, encode, decode obtained bytes as utf-8 string
        b64_content = base64.b64encode(lf.read()).decode("utf-8")
        del lf
    # height:auto preserves the legend's aspect ratio so every row shows,
    # whichever version is embedded (v1.1 is taller than v2).
    legend_image = FloatImage(
        image="data:image/png;base64,{}".format(b64_content),
        bottom=10,
        left=1,
        style="position:fixed; width:3.042in; height:auto;",
    )
    m.add_child(legend_image)
    
    m.get_root().html.add_child(Element(title_html))

    map_file = html_maps_dir / "streamflow_map.html"
    m.save(map_file)

    make_webbrowser_map(map_file)

    return map_file

def create_poi_obs_marker_cluster(
    poi_df,
    cluster_zoom,
    Folium_maps_dir,
):
    """
    Creates a folium.map marker cluster object for pois(gages) and for lables, so that these two groups can be displayed and hidden in the map from the interactive legend. These are gages found in the parameter file.
    
    Parameters
    ----------
    poi_df : pandas DataFrame()
        First parameter; Pandas DataFrame() containing gages from the parameter file.
    cluster_zoom: int
        Second parameter; The zoom (out) level at whcih gages get clustered on the folium maps.
        

    Returns
    -------
    poi_marker_cluster: a folium MarkerCluster() object
        Gages from the parameter file.
    poi_marker_cluster_label: a folium MarkerCluster() object
        Gage id as labels for gages from the parameter file.
    """

    # add POI marker cluster child items for the map
    poi_marker_cluster = MarkerCluster(
        name="Model gage",
        overlay=True,
        control=True,
        icon_create_function=None,
        disableClusteringAtZoom=cluster_zoom,
    )
    poi_marker_cluster_label = MarkerCluster(
        name="Model gage ID",
        overlay=True,
        control=True,
        show=False,  # False will not draw the child upon opening the map, but have it to draw in the Layer control.
        icon_create_function=None,
        disableClusteringAtZoom=cluster_zoom,
    )
    ##add POI markers and labels using row df.interowss loop
    poi_df = _with_locatable_gages(poi_df, "hydrofabric map")

    for idx, row in poi_df.iterrows():

##############        #####
        #for idx, row in poi_df.iterrows():
        poi_gage_id = row["poi_gage_id"]
        obs_plot_file = Folium_maps_dir / f"{poi_gage_id}_streamflow_obs.txt"
        # Read ploty plot of each poi — skip if file doesn't exist (e.g., batch mode)
        if not obs_plot_file.exists():
            div_txt = f"<p>No observation plot available for {poi_gage_id}</p>"
        else:
            with open(obs_plot_file, "r") as f:
                div_txt = f.read()
    
        # Create html code to insert the plotly plot to the folium pop up
        html = (
            """
        <html>
        <head>
             <script src="https://cdn.plot.ly/plotly-latest.min.js"></script>
        </head>
        <body>
             <!-- Output from the Python script above: -->"""
            + div_txt
            + """</body>
        </html>"""
        )
    
        # Add the Plots to the popup
        iframe = folium.IFrame(
            html=html,
            width=525,
            height=325,
        )
        # popup = folium.Popup(iframe, max_width=3250,parse_html=True)

# #############

        text = f'{row["poi_gage_id"]}'
        label_lat = row["latitude"]  # -0.01
        label_lon = row["longitude"]

        marker_label = folium.map.Marker(
            [label_lat, label_lon],
            icon=DivIcon(
                icon_size=(10, 10),  # (150,36),
                icon_anchor=(0, 0),
                html='<div style="font-size: 12pt; font-weight: bold">%s</div>' % text,
            ),
        ).add_to(poi_marker_cluster_label)

        # marker = folium.CircleMarker(
        #     location=[row["latitude"], row["longitude"]],
        #     name=row["poi_gage_id"],
        #     popup=folium.Popup(
        #         iframe,
        #         # max_width=500,
        #         # max_height=300,
        #         parse_html=True,
        #     ),
        #     tooltip= f'<font size="3px">{row["poi_gage_id"]} ({row["poi_agency"]}) on segment: {row["poi_gage_segment"]}<br>{row["poi_name"]}<br></font>',
        #     # popup=folium.Popup(
        #     #     f'<font size="3px">{row["poi_gage_id"]} ({row["poi_agency"]})<br>{row["poi_name"]}<br> on <b>segment </b>{row["poi_gage_segment"]}</font>',
        #     #     max_width=280,
        #     #     max_height=2000,
        #     # ),
        #     radius=4,
        #     weight=1,
        #     color="black",
        #     fill=True,
        #     fill_color="Black",
        #     fill_opacity=1.0,
        # ).add_to(poi_marker_cluster)
        marker = folium.Marker(
        location=[row["latitude"], row["longitude"]],
        icon=make_polygon_icon(num_sides=3, radius=6, color="black", fill_opacity=1.0),
        popup=folium.Popup(
            iframe,
            parse_html=True,
        ),
        tooltip=f'<font size="3px">{row["poi_gage_id"]} ({row["poi_agency"]}) on segment: {row["nhm_seg"]}<br>{row["poi_name"]}<br></font>',
    ).add_to(poi_marker_cluster)

    return poi_marker_cluster, poi_marker_cluster_label


def create_bor_obs_marker_cluster(
    gages_df,
    cluster_zoom,
    Folium_maps_dir,
):
    """
    Creates folium marker clusters for BOR Hydromet unregulated-flow (QU) gages.

    BOR-QU gages are not in the parameter file (poi_df); they live in gages_df
    with poi_agency == "BOR-QU". This layer plots them with a distinct blue
    pentagon symbol and reuses the same streamflow-observation popup produced by
    make_obs_plot_files (the "{poi_gage_id}_streamflow_obs.txt" files).

    Parameters
    ----------
    gages_df : pandas DataFrame
        Gages dataframe (indexed by poi_gage_id) that includes BOR-QU rows.
    cluster_zoom : int
        Zoom (out) level at which gages get clustered on the folium map.
    Folium_maps_dir : pathlib Path
        Directory containing the "{poi_gage_id}_streamflow_obs.txt" plot files.

    Returns
    -------
    bor_marker_cluster : folium MarkerCluster
        BOR-QU gages.
    bor_marker_cluster_label : folium MarkerCluster
        BOR-QU gage id labels.
    """

    bor_marker_cluster = MarkerCluster(
        name="BOR unregulated-flow (QU) gage",
        overlay=True,
        control=True,
        icon_create_function=None,
        disableClusteringAtZoom=cluster_zoom,
    )
    bor_marker_cluster_label = MarkerCluster(
        name="BOR-QU gage ID",
        overlay=True,
        control=True,
        show=False,
        icon_create_function=None,
        disableClusteringAtZoom=cluster_zoom,
    )

    # gages_df is normally indexed by poi_gage_id; work off a reset copy so the
    # id is available as a column and filter to BOR-QU stations only.
    bor_df = gages_df.reset_index()
    if "poi_agency" not in bor_df.columns:
        return bor_marker_cluster, bor_marker_cluster_label
    bor_df = bor_df[bor_df["poi_agency"] == "BOR-QU"]

    for _idx, row in bor_df.iterrows():
        poi_gage_id = row["poi_gage_id"]

        # Skip rows without coordinates (can't place a marker).
        if pd.isnull(row.get("latitude")) or pd.isnull(row.get("longitude")):
            continue

        obs_plot_file = Folium_maps_dir / f"{poi_gage_id}_streamflow_obs.txt"
        if not obs_plot_file.exists():
            div_txt = f"<p>No observation plot available for {poi_gage_id}</p>"
        else:
            with open(obs_plot_file, "r") as f:
                div_txt = f.read()

        html = (
            """
        <html>
        <head>
             <script src="https://cdn.plot.ly/plotly-latest.min.js"></script>
        </head>
        <body>
             <!-- Output from the Python script above: -->"""
            + div_txt
            + """</body>
        </html>"""
        )

        iframe = folium.IFrame(
            html=html,
            width=525,
            height=325,
        )

        text = f'{poi_gage_id}'
        label_lat = row["latitude"]
        label_lon = row["longitude"]

        folium.map.Marker(
            [label_lat, label_lon],
            icon=DivIcon(
                icon_size=(10, 10),
                icon_anchor=(0, 0),
                html='<div style="font-size: 12pt; font-weight: bold; color: #1f4fd8">%s</div>'
                % text,
            ),
        ).add_to(bor_marker_cluster_label)

        folium.Marker(
            location=[row["latitude"], row["longitude"]],
            icon=make_polygon_icon(
                num_sides=5, radius=6, color="#1f4fd8", fill_opacity=1.0
            ),
            popup=folium.Popup(
                iframe,
                parse_html=True,
            ),
            tooltip=(
                f'<font size="3px">{poi_gage_id} ({row["poi_agency"]})<br>'
                f'{row.get("poi_name", "")}<br>Estimated unregulated flow (QU)</font>'
            ),
        ).add_to(bor_marker_cluster)

    return bor_marker_cluster, bor_marker_cluster_label


def create_non_poi_obs_marker_cluster(
    poi_df,
    waterdata_gages_aoi,
    gages_df,
    Folium_maps_dir,
    param_filename,
    cluster_zoom: pd.DataFrame,
) -> tuple[folium.plugins.MarkerCluster, folium.plugins.MarkerCluster]:

    """
    Creates a folium.map marker cluster object for pois(gages) and for gage id lables, so that these two groups can be displayed and hidden in the map from the interactive legend. These gages are gages NOT in the parameter file.
    
    Parameters
    ----------
    poi_df : pandas DataFrame()
        Pandas DataFrame() containing gages from the parameter file.
    waterdata_gages_aoi : Pandas DataFrame()
        Pandas DataFrame() containing gages from WaterDatain the subdomain.
    gages_df : pandas DataFrame() 
        Represents data pertaining to subdomain gages in parameter file, NWIS, and others. 
    cluster_zoom : int
        Second parameter; The zoom (out) level at whcih gages get clustered on the folium maps.
        
    Returns
    -------
    non_poi_marker_cluster : a folium MarkerCluster() object
        Gages in the subdomain NOT in the parameter file.
    non_poi_marker_cluster_label : a folium MarkerCluster() object
        Gage id as labels for gages in the subdomain NOT in the parameter file.
    """

    # add non-poi gages marker cluster child items for the map
    non_poi_marker_cluster = MarkerCluster(
        name="Prospective gage",
        overlay=True,
        control=True,
        icon_create_function=None,
        disableClusteringAtZoom=cluster_zoom,
    )
    non_poi_marker_cluster_label = MarkerCluster(
        name="Prospective gage ID",
        overlay=True,
        control=True,
        show=False,  # False will not draw the child upon opening the map, but have it to draw in the Layer control.
        icon_create_function=None,
        disableClusteringAtZoom=cluster_zoom,
    )

    ##add Non-poi gage markers and labels using row df.interowss loop
    gages_list = gages_df.index.to_list()
    additional_gages = list(set(gages_list) - set(poi_df.poi_gage_id))
    gages_df.reset_index(inplace=True, drop=False)

    gages_df = _with_locatable_gages(gages_df, "hydrofabric map")

    for idx, row in gages_df.iterrows():
        if row["poi_gage_id"] in additional_gages:
#########
            poi_gage_id = row["poi_gage_id"]
            obs_plot_file = Folium_maps_dir / f"{poi_gage_id}_streamflow_obs.txt"
            # Read ploty plot of each poi
            with open(obs_plot_file, "r") as f:
                div_txt = f.read()
        
            # Create html code to insert the plotly plot to the folium pop up
            html = (
                """
            <html>
            <head>
                 <script src="https://cdn.plot.ly/plotly-latest.min.js"></script>
            </head>
            <body>
                 <!-- Output from the Python script above: -->"""
                + div_txt
                + """</body>
            </html>"""
            )
        
            # Add the Plots to the popup
            iframe = folium.IFrame(
                html=html,
                width=525,
                height=325,
            )
            # popup = folium.Popup(iframe, max_width=3250,parse_html=True)
    ######

            text = f'{row["poi_gage_id"]}'
            label_lat = row["latitude"]  # -0.01
            label_lon = row["longitude"]

            marker_label = folium.map.Marker(
                [label_lat, label_lon],
                icon=DivIcon(
                    icon_size=(10, 10),  # (150,36),
                    icon_anchor=(0, 0),
                    html='<div style="font-size: 12pt; font-weight: bold">%s</div>'
                    % text,
                ),
            ).add_to(non_poi_marker_cluster_label)

            # marker = folium.CircleMarker(
            #     location=[row["latitude"], row["longitude"]],
            #     name=row["poi_gage_id"],
            #     popup=folium.Popup(
            #     iframe,
            #     # max_width=500,
            #     # max_height=300,
            #     parse_html=True,
            #     ),
            #     # popup=folium.Popup(
            #     #     f'<font size="3px">{row["poi_gage_id"]} ({row["poi_agency"]})<br>{row["poi_name"]}<br></font>',
            #     #     max_width=280,
            #     #     max_height=2000,
            #     # ),
            #     tooltip= f'<font size="3px">{row["poi_gage_id"]} ({row["poi_agency"]}--Not in {param_filename.name})<br>{row["poi_name"]}<br></font>',
            #     radius=4,
            #     weight=1,
            #     color="gray",
            #     fill=True,
            #     fill_color="Gray",
            #     fill_opacity=1.0,
            # ).add_to(non_poi_marker_cluster)
            marker = folium.Marker(
            location=[row["latitude"], row["longitude"]],
            icon=make_polygon_icon(num_sides=3, radius=6, color="white", fill_opacity=1.0),
            popup=folium.Popup(
                iframe,
                parse_html=True,
            ),
            tooltip= f'<font size="3px">{row["poi_gage_id"]} ({row["poi_agency"]}--Not in {param_filename.name})<br>{row["poi_name"]}<br></font>',
        ).add_to(non_poi_marker_cluster)
        else:
            pass

    return non_poi_marker_cluster, non_poi_marker_cluster_label

def make_gf_map(
    *,
    root_dir,
    hru_gdf,
    # HW_basins_gdf,
    # HW_basins,
    # poi_df,
    # poi_gage_id_sel,
    seg_gdf,
    # waterdata_gages_aoi,
    # gages_df,
    # html_maps_dir,
    # Folium_maps_dir,
    # param_filename,
    subdomain,
):
    """
    Creates interactive folium.map of all hydrofabric folium.map objects.

    Parameters
    ----------
    hru_gdf : geopandas GeoDataFrame
        HRU geodataframe from GIS data in subdomain.
    HW_basins_gdf : geopandas GeoDataFrame
        NHM headwaters basins geopandas GeoDataFrame used to display caliration level of HRUs on map.
    HW_basins : geopandas polyline dataset
        Polyline file that was made using HW_basins_gdf.boundary
    poi_df : pandas DataFrame
        Pandas DataFrame containing gages from the parameter file.
    poi_gage_id_sel : string
        Gage id of selected gage.
    seg_gdf : geopandas GeoDataFrame
        Segments geodataframe from GIS data in subdomain and segment parameter values from parameter file.
    waterdata_gages_aoi : Pandas DataFrame
        Pandas DataFrame containing gages from WaterDatain the subdomain.
    gages_df : pandas DataFrame
        Pandas DataFrame containing gages from the default.csv or gages.csv (whichever is in use).
    html_maps_dir : pathlib Path class
        Path where html maps are exported.
    param_filename : pathlib Path class
        Path to parameter file.
    subdomain : string
        NHM subdomain name.

    Returns
    -------
    map_file : folium.map of HF elements
    """

    # Make dataframe of the parameter file using pyPRMS
    # prms_meta = MetaData().metadata
    # pdb = ParameterFile(param_filename, metadata=prms_meta, verbose=False)

    # pfile_lat, pfile_lon, zoom, cluster_zoom = folium_map_elements(
    #     hru_gdf, poi_df, poi_gage_id_sel
    # )
    USGSHydroCached_layer, USGStopo_layer, Esri_WorldImagery, OpenTopoMap = (
        folium_map_tiles()
    )
    minimap = create_minimap()

    ################################################

    hru_map = create_hru_map(hru_gdf)
    seg_map_show = create_segment_map_show(seg_gdf)

    # poi_marker_cluster, poi_marker_cluster_label = create_poi_obs_marker_cluster(
    #     poi_df, cluster_zoom, Folium_maps_dir
    # )

    # non_poi_marker_cluster, non_poi_marker_cluster_label = (
    #     create_non_poi_obs_marker_cluster(poi_df,
    #                                       #waterdata_gages_aoi,
    #                                       gages_df,
    #                                       #Folium_maps_dir,
    #                                       #param_filename,
    #                                       #cluster_zoom,
    #                                      )
    # )

    m2 = folium.Map()
    m2 = folium.Map(
        # location=[pfile_lat, pfile_lon],
        tiles=USGSHydroCached_layer,
        # zoom_start=zoom,
        width="100%",
        height="100%",
        control_scale=True,
    )

    USGStopo_layer.add_to(m2)
    OpenTopoMap.add_to(m2)
    Esri_WorldImagery.add_to(m2)

    # Add widgets
    m2.add_child(minimap)
    m2.add_child(MeasureControl(position="bottomright"))

    # hru_cal_map = folium.GeoJson(
    #     HW_basins_gdf,  # hru_gdf_map,
    #     style_function=cal_style_function,
    #     # highlight_function = highlight_function_hru_map,
    #     name="HRU cal level",
    #     z_index_offset=40002,
    # ).add_to(m2)

    hru_map.add_to(m2)
    # hw_basins_map = folium.GeoJson(
    #     HW_basins, style_function=hw_basin_style, name="HW basin boundary"
    # ).add_to(m2)
    seg_map_show.add_to(m2)

    # poi_marker_cluster.add_to(m2)
    # poi_marker_cluster_label.add_to(m2)

    # non_poi_marker_cluster.add_to(m2)
    # non_poi_marker_cluster_label.add_to(m2)

    plugins.Fullscreen(position="topleft").add_to(m2)
    folium.LayerControl(collapsed=True, position="bottomright").add_to(m2)

    ##add Non-poi gage markers and labels using row df.interowss loop
    # gages_list = gages_df.index.to_list()
    # additional_gages = list(set(gages_list) - set(poi_df.poi_gage_id))

    # explan_txt = f"HRUs: {pdb.dimensions.get('nhru').meta['size']}, segments: {pdb.dimensions.get('nsegment').meta['size']},<br>gages: {pdb.dimensions.get('npoigages').meta['size']}, Potential gages: {len(additional_gages)}"
    # title_html = 'f"<h1 style='position:absolute;z-index:100000;font-size: 28px;left:26vw;text-shadow: 3px  3px  3px white,-3px -3px  3px white,3px -3px  3px white,-3px  3px  3px white; '><strong>The {subdomain} model: hydrofabric elements</strong><br><h1 style='position:absolute;z-index:100000;font-size: 20px;left:31vw;right:5vw; top:4vw;text-shadow: 3px  3px  3px white,-3px -3px  3px white,3px -3px  3px white,-3px  3px  3px white; '> {explan_txt}</h1>"

    # add custom legend
    legend_file = pl.Path(
        root_dir / "data_dependencies/map_custom_explanations/nb_2.png"
    ).resolve()
    with open(legend_file, "rb") as lf:
        # open in binary mode, read bytes, encode, decode obtained bytes as utf-8 string
        b64_content = base64.b64encode(lf.read()).decode("utf-8")
        del lf
    legend_image = FloatImage(
        image="data:image/png;base64,{}".format(b64_content),
        bottom=15,
        left=1,
        style="position:fixed; width:3.042in; height:1.349in;",
    )
    m2.add_child(legend_image)

    # m2.get_root().html.add_child(Element(title_html))

    model_dir = root_dir / "nhgf_v2_fabric_modification/domain_data/NHM_OR_domain"
    map_file = f"{model_dir}/hydrofabric_map.html"
    m2.save(map_file)

    make_webbrowser_map(map_file)

    return map_file

def create_FMI_poi_markers(
    root_dir,
    model_dir,
    gages_df,
):

    """
    Creates a folium.map marker cluster object for pois(gages) and for gage id lables. Two groups can be displayed and hidden in the map from the interactive legend. These gages are in the parameter file.
    
    Parameters
    ----------
    gages_df : pandas DataFrame()
        Pandas DataFrame() containing gages from the parameter file and other gages in the domain.
            
    Returns
    -------
    marker_cluster : a folium MarkerCluster() object
        Gages in the parameter file.
    marker_cluster_label_poi : a folium MarkerCluster() object
        Gage id as labels.
    """
    # import math

    # def make_polygon_icon(num_sides=4, radius=6, color="black", fill_opacity=1.0):
    #     size = radius * 2 + 4
    #     center = size / 2
    #     points = []
    #     for i in range(num_sides):
    #         angle = (2 * math.pi * i / num_sides) - math.pi / 2
    #         x = center + radius * math.cos(angle)
    #         y = center + radius * math.sin(angle)
    #         points.append(f"{x},{y}")
    #     points_str = " ".join(points)
    #     svg = (
    #         f'<svg width="{size}" height="{size}" xmlns="http://www.w3.org/2000/svg">'
    #         f'<polygon points="{points_str}" fill="{color}" fill-opacity="{fill_opacity}" '
    #         f'stroke="black" stroke-width="1"/></svg>'
    #     )
    #     return folium.DivIcon(
    #         html=svg,
    #         icon_size=(size, size),
    #         icon_anchor=(size / 2, size / 2),
    #     )

    # FMI value -> (color, num_sides)
    fmi_style = {
        0: ("Green", 3),      # triangle
        1: ("Blue", 3),       # triangle
        2: ("Orange", 3),     # triangle
        3: ("Red", 3),        # triangle
    }

    print(model_dir)
    marker_cluster = folium.FeatureGroup(
        name="FMI gages",
        overlay=True,
        control=True,
        show=False,  # Off on open; toggle on from the layer control.
        icon_create_function=None,
        z_index_offset=5000,
    )

    marker_cluster_label_poi = folium.FeatureGroup(
        name="FMI labels",
        overlay=True,
        control=True,
        show=False,
        icon_create_function=None,
        z_index_offset=4004,
    )
   
    fmi_gages_child = fetch_FMI_npoigages_info(root_dir, model_dir, gages_df)

    fmi_gages_child = _with_locatable_gages(fmi_gages_child, "FMI map")

    for idx, row in fmi_gages_child.iterrows():
        fmi_val = row["flow_management_index"]

        if pd.isna(fmi_val):
            pass
            # color = "Black"
            # num_sides = 3
            # popup_extra = " Gage has no FMI value."
        else:
            fmi_val = int(fmi_val)
            color, num_sides = fmi_style.get(fmi_val, ("Gray", 4))
            popup_extra = ""

        marker = folium.Marker(
            location=[row["latitude"], row["longitude"]],
            icon=make_polygon_icon(num_sides=num_sides, radius=6, color=color, fill_opacity=1.0),
            popup=folium.Popup(
                f'Gage <b>{row["poi_gage_id"]}</b>, {row["poi_name"]}<br>{popup_extra}',
                max_width=150,
                max_height=70,
            ),
        ).add_to(marker_cluster)

        text = f'{row["poi_gage_id"]}'
        folium.map.Marker(
            [row["latitude"], row["longitude"]],
            z_index_offset=4007,
            icon=DivIcon(
                icon_size=(150, 36),
                icon_anchor=(0, 0),
                html='<div style="font-size: 12pt; font-weight: bold">%s</div>'
                % text,
            ),
        ).add_to(marker_cluster_label_poi)

    return marker_cluster, marker_cluster_label_poi

def create_ref_gages_markers(
    root_dir,
    model_dir,
    hru_gdf,
    ):

    """
    
    """
    
    marker_cluster = folium.FeatureGroup(
        name="reference gages",
        overlay=True,
        control=True,
        show=True,
        icon_create_function=None,
        z_index_offset=5000,
    )

    marker_cluster_label_poi = folium.FeatureGroup(
        name="reference labels",
        overlay=True,
        control=True,
        show=False,  # False will not draw the child upon opening the map, but have it to draw in the Layer control.
        icon_create_function=None,
        z_index_offset=4004,
    )
    #### Fetch the child domain gages from the source dataset
    ref_df = fetch_ref_npoigages_info(root_dir, model_dir, hru_gdf)

    
    # #### READ FMI table (.csv) for selected gages
    # ref_df_file = model_dir / "metadata"/ "ref_npoigages_info.csv"
    
    # col_names = [
    #     "poi_gage_id",
    #     "poi_agency",
    #     "poi_name",
    #     "latitude",
    #     "longitude",
    #     "drainage_area",
    #     "drainage_area_contrib",
    # ]
    # col_types = [
    #     np.str_,
    #     np.str_,
    #     np.str_,
    #     float,
    #     float,
    #     float,
    #     float,
    # ]
    # cols = dict(
    #     zip(col_names, col_types)
    # )  # Creates a dictionary of column header and datatype called below.
    
    # ref_df = pd.read_csv(
    #     ref_df_file,
    #     dtype=cols,
    #     # usecols=[
    #     #     "gageid",
    #     #     "flow_management_index",
    #     # ],
    # )
    
    
    ref_df = _with_locatable_gages(ref_df, "reference-gage layer")

    for idx, row in ref_df.iterrows():
        poi_gage_id = row["poi_gage_id"]

        marker = folium.CircleMarker(
            location=[row["latitude"], row["longitude"]],
            name=row["poi_gage_id"],
            popup=folium.Popup(
                f'Gage <b>{row["poi_gage_id"]}</b>, {row["poi_name"]}<br>',
                max_width=150,
                max_height=70,
            ),
            radius=7,
            weight=.5,
            color="Black",
            fill=True,
            fill_color="Yellow",
            fill_opacity=1.0,
            draggable=True,
            lazy=True,
            z_index_offset=4006,
        ).add_to(marker_cluster)

        # marker_cluster.add_child(marker)
        text = f'{row["poi_gage_id"]}'
        label_lat = row["latitude"]  # -0.005
        label_lon = row["longitude"]

        marker_label = folium.map.Marker(
            [label_lat, label_lon],
            z_index_offset=4007,
            icon=DivIcon(
                icon_size=(150, 36),
                icon_anchor=(0, 0),
                html='<div style="font-size: 12pt; font-weight: bold">%s</div>'
                % text,
            ),
        ).add_to(marker_cluster_label_poi)

    return marker_cluster, marker_cluster_label_poi

def create_non_ref_gages_markers(
    root_dir, 
    model_dir, 
    hru_gdf
    ):

    """
    
    """
    
    marker_cluster = folium.FeatureGroup(
        name="non-reference gages",
        overlay=True,
        control=True,
        show=True,
        icon_create_function=None,
        z_index_offset=5000,
    )

    marker_cluster_label_poi = folium.FeatureGroup(
        name="non-reference labels",
        overlay=True,
        control=True,
        show=False,  # False will not draw the child upon opening the map, but have it to draw in the Layer control.
        icon_create_function=None,
        z_index_offset=4004,
    )

    #### READ FMI table (.csv) for selected gages
    non_ref_df = fetch_non_ref_npoigages_info(root_dir, model_dir, hru_gdf)
    
    # non_ref_df_file = model_dir / "metadata" / "non_ref_npoigages_info.csv"
    
    # col_names = [
    #     "poi_gage_id",
    #     "poi_agency",
    #     "poi_name",
    #     "latitude",
    #     "longitude",
    #     "drainage_area",
    #     "drainage_area_contrib",
    # ]
    # col_types = [
    #     np.str_,
    #     np.str_,
    #     np.str_,
    #     float,
    #     float,
    #     float,
    #     float,
    # ]
    # cols = dict(
    #     zip(col_names, col_types)
    # )  # Creates a dictionary of column header and datatype called below.
    
    # non_ref_df = pd.read_csv(
    #     non_ref_df_file,
    #     dtype=cols,
    #     # usecols=[
    #     #     "gageid",
    #     #     "flow_management_index",
    #     # ],
    # )
    
    
    non_ref_df = _with_locatable_gages(non_ref_df, "non-reference-gage layer")

    for idx, row in non_ref_df.iterrows():
        poi_gage_id = row["poi_gage_id"]

        marker = folium.CircleMarker(
            location=[row["latitude"], row["longitude"]],
            name=row["poi_gage_id"],
            popup=folium.Popup(
                f'Gage <b>{row["poi_gage_id"]}</b>, {row["poi_name"]}<br>',
                max_width=150,
                max_height=70,
            ),
            radius=7,
            weight=.5,
            color="black",
            fill=True,
            fill_color="White",
            fill_opacity=1.0,
            draggable=True,
            lazy=True,
            z_index_offset=4006,
        ).add_to(marker_cluster)

        # marker_cluster.add_child(marker)
        text = f'{row["poi_gage_id"]}'
        label_lat = row["latitude"]  # -0.005
        label_lon = row["longitude"]

        marker_label = folium.map.Marker(
            [label_lat, label_lon],
            z_index_offset=4007,
            icon=DivIcon(
                icon_size=(150, 36),
                icon_anchor=(0, 0),
                html='<div style="font-size: 12pt; font-weight: bold">%s</div>'
                % text,
            ),
        ).add_to(marker_cluster_label_poi)

    return marker_cluster, marker_cluster_label_poi

def create_geology_map():
    """
    Creates a folium.map object from the U.S. Geological Survey's State Geologic Map Compilation (SGMC) geodatabase of the conterminous United States.

    Parameters
    ----------

    Returns
    -------
    geology_map : a folium map object
        geology foium.map object created to display geologic boundaries.

    """

    geo_map = folium.GeoJson(
        hru_gdf,
        style_function=style_function_hru_map,
        highlight_function=highlight_function_hru_map,
        name="HRUs",
        # tooltip=tooltip_hru,
        popup=popup_hru,
    )
    return hru_map

import math

def make_polygon_icon(num_sides, radius, color, fill_opacity, circumscribe=False):
    # circumscribe draws a hollow dark circle around the polygon. The streamflow
    # map uses it to flag gages that were part of the NHM v1.1 CONUS calibration.
    # The triangle's vertices lie exactly `radius` from the center (the
    # circumradius), so the circle touches the vertices at r = radius. A hair of
    # margin keeps the stroke from clipping through the points.
    circle_r = radius + 0.5
    # Size the canvas to the circle when present, otherwise to the polygon.
    outer = circle_r if circumscribe else radius
    size = outer * 2 + 4
    center = size / 2
    points = []
    for i in range(num_sides):
        angle = (2 * math.pi * i / num_sides) - math.pi / 2
        x = center + radius * math.cos(angle)
        y = center + radius * math.sin(angle)
        points.append(f"{x},{y}")
    points_str = " ".join(points)
    circle_svg = (
        f'<circle cx="{center}" cy="{center}" r="{circle_r}" '
        f'fill="none" stroke="#222222" stroke-width="1.5"/>'
        if circumscribe
        else ""
    )
    svg = (
        f'<svg width="{size}" height="{size}" xmlns="http://www.w3.org/2000/svg">'
        f'<polygon points="{points_str}" fill="{color}" fill-opacity="{fill_opacity}" '
        f'stroke="black" stroke-width="1"/>'
        f'{circle_svg}</svg>'
    )
    return folium.DivIcon(
        html=svg,
        icon_size=(size, size),
        icon_anchor=(size / 2, size / 2),
    )


# --------------------------------------------------------------------------- dams layer
DAM_COLORS = {"active": "#1f3a93", "removed": "#ff7f0e"}
DAMS_LAYER_NAME = "Dams"


def make_dam_icon(status, years_known=True, width=16, height=11):
    """Trapezoid marker (wider at the base). Hollow when the years are unknown."""
    color = DAM_COLORS.get(status, "#555555")
    inset = width * 0.28
    pts = f"1,{height - 1} {width - 1},{height - 1} {width - 1 - inset},1 {1 + inset},1"
    fill = color if years_known else "none"
    stroke = "black" if years_known else color
    svg = (
        f'<svg width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg">'
        f'<polygon points="{pts}" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/></svg>'
    )
    return folium.DivIcon(html=svg, icon_size=(width, height), icon_anchor=(width / 2, height / 2))


def _dam_popup_html(row):
    from html import escape

    def fmt(v, unit=""):
        if v is None or (isinstance(v, float) and np.isnan(v)) or v == "":
            return "unknown"
        if isinstance(v, (int, float, np.floating)):
            return f"{v:,.0f}{unit}"
        return escape(str(v))

    lines = [
        f"<b>{escape(str(row.get('name') or 'Unnamed dam'))}</b>",
        f"Status: {escape(str(row.get('status', '')))}",
        f"Years active: {escape(str(row.get('years_active', '')))}",
        f"River: {fmt(row.get('river'))}",
        f"Height: {fmt(row.get('height_ft'), ' ft')}",
        f"Storage: {fmt(row.get('storage_acft'), ' acre-ft')}",
        f"Purpose: {fmt(row.get('purpose'))}",
    ]
    if row.get("hazard"):
        lines.append(f"Hazard potential: {escape(str(row['hazard']))}")
    if row.get("nid_id"):
        lines.append(f"NID ID: {escape(str(row['nid_id']))}")
    src = {"NID": "National Inventory of Dams",
           "USGS_DRSD": "USGS Dam Removal Science Database",
           "AmericanRivers": "American Rivers Dam Removal Database",
           "AmericanRivers+USGS_DRSD": "American Rivers Dam Removal Database; "
                                       "USGS Dam Removal Science Database"}.get(row.get("source"), row.get("source"))
    lines.append(f"Source: {escape(str(src))}")
    url = str(row.get("url") or "")
    if url.startswith("http"):
        lines.append(f'<a href="{escape(url)}" target="_blank">More information</a>')
    return "<br>".join(lines)


_DAMS_LEGEND_HTML = """
<div id="dams-legend" style="display:none; position:fixed; bottom:30px; left:3.3in; z-index:9999;
     background:white; border:2px solid grey; border-radius:5px; padding:6px 8px;
     font-family:Arial; font-size:12px; line-height:18px;">
  <b>Dams</b><br>
  <svg width="16" height="11"><polygon points="1,10 15,10 10.5,1 5.5,1" fill="#1f3a93" stroke="black" stroke-width="1.5"/></svg>
  Active (NID)<br>
  <svg width="16" height="11"><polygon points="1,10 15,10 10.5,1 5.5,1" fill="#ff7f0e" stroke="black" stroke-width="1.5"/></svg>
  Removed<br>
  <svg width="16" height="11"><polygon points="1,10 15,10 10.5,1 5.5,1" fill="none" stroke="#1f3a93" stroke-width="1.5"/></svg>
  Year built unknown
</div>
"""


def _add_dams_legend(m):
    """Legend box, shown only while the Dams layer is switched on."""
    from branca.element import MacroElement, Template

    m.get_root().html.add_child(Element(_DAMS_LEGEND_HTML))
    toggle = MacroElement()
    toggle._template = Template(
        "{% macro script(this, kwargs) %}"
        "{{ this._parent.get_name() }}.on('overlayadd', function(e) {"
        f"  if (e.name === '{DAMS_LAYER_NAME}') document.getElementById('dams-legend').style.display = 'block';"
        "});"
        "{{ this._parent.get_name() }}.on('overlayremove', function(e) {"
        f"  if (e.name === '{DAMS_LAYER_NAME}') document.getElementById('dams-legend').style.display = 'none';"
        "});"
        "{% endmacro %}"
    )
    m.add_child(toggle)


def add_dams_layer(m, model_dir):
    """Add the toggleable Dams layer (off by default) from <model_dir>/GIS/dams.gpkg."""
    from assist.common.dams import read_dams_gpkg

    if model_dir is None:
        return None
    dams = read_dams_gpkg(model_dir)
    if dams is None:
        con.print(
            "No dams file at GIS/dams.gpkg; the map has no Dams layer. "
            "Run the dams step in notebook 1 to build it."
        )
        return None
    group = folium.FeatureGroup(name=DAMS_LAYER_NAME, show=False)
    for _, row in dams.iterrows():
        if row.geometry is None or row.geometry.is_empty:
            continue
        folium.Marker(
            location=[row.geometry.y, row.geometry.x],
            icon=make_dam_icon(row["status"], years_known=not pd.isna(row["year_built"])),
            popup=folium.Popup(_dam_popup_html(row), max_width=320),
            tooltip=str(row["name"] or "Dam"),
        ).add_to(group)
    group.add_to(m)
    _add_dams_legend(m)
    return group