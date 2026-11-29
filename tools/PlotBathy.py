#! /usr/bin/env python
# -*- python-fmt -*-
## Copyright (c) 2023, 2024, 2026  University of Washington.
##
## Redistribution and use in source and binary forms, with or without
## modification, are permitted provided that the following conditions are met:
##
## 1. Redistributions of source code must retain the above copyright notice, this
##    list of conditions and the following disclaimer.
##
## 2. Redistributions in binary form must reproduce the above copyright notice,
##    this list of conditions and the following disclaimer in the documentation
##    and/or other materials provided with the distribution.
##
## 3. Neither the name of the University of Washington nor the names of its
##    contributors may be used to endorse or promote products derived from this
##    software without specific prior written permission.
##
## THIS SOFTWARE IS PROVIDED BY THE UNIVERSITY OF WASHINGTON AND CONTRIBUTORS “AS
## IS” AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
## IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
## DISCLAIMED. IN NO EVENT SHALL THE UNIVERSITY OF WASHINGTON OR CONTRIBUTORS BE
## LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
## CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE
## GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION)
## HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT
## LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT
## OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

"""Plots Seaglider bathymaps as transparent PNGs, with a KML file that overlays them (bathymap.kml)."""

import collections
import pathlib
import pdb
import sys
import traceback

import matplotlib
import matplotlib.pyplot as plt
import numpy as np
import plotly
import scanf
import xarray as xr

sys.path.append(str(pathlib.Path(__file__).resolve().parent.parent))

import BaseOpts
from BaseLog import (
    BaseLogger,
    log_error,
    log_info,
)

bathy_t = collections.namedtuple("bathy_t", ("filename", "bathyname", "da"))

# Constants
METERS_PER_DEG = 111120.0

# Options
f_plot = False
f_kml = True
DEBUG_PDB = False


def cmocean_to_plotly(cmap: matplotlib.colors.Colormap, pl_entries: int) -> list[list]:
    """Converts a cmocean (matplotlib) colormap to a plotly colorscale.

    Args:
        cmap: The colormap.
        pl_entries: The number of colorscale entries.

    Returns:
        The plotly colorscale ([position, "rgb(r, g, b)"] pairs).
    """
    h = 1.0 / (pl_entries - 1)
    pl_colorscale = []

    for k in range(pl_entries):
        # Plain int, not np.uint8: NumPy 2.0's NEP 51 changed scalar repr
        # to include the type name (str(np.uint8(68)) -> "np.uint8(68)"),
        # which breaks the "rgb"+str((...)) formatting below.
        C = list(map(int, np.array(cmap(k * h)[:3]) * 255))
        pl_colorscale.append([k * h, "rgb" + str((C[0], C[1], C[2]))])

    return pl_colorscale


def read_bathy(path_to_bathy_map: pathlib.Path) -> xr.DataArray | None:
    """Reads a Seaglider bathymap.

    Args:
        path_to_bathy_map: The bathymap file.

    Returns:
        The depths, with lat/lon coordinates, or None if the file couldn't be read.
    """
    try:
        with path_to_bathy_map.open("r") as fi:
            row_dim, col_dim, lon_origin, lat_origin, delta = scanf.scanf(
                "%d %d %f %f %f",
                fi.readline(),
            )
            bathy_data = np.vstack(
                [
                    np.array(fi.readline().split(), dtype=np.float32)
                    for _ in range(row_dim)
                ]
            )

        lats = np.zeros(row_dim, np.float32)
        for jj in range(row_dim):
            lats[jj] = lat_origin + ((jj * delta) + delta / 2) / METERS_PER_DEG
        lons = np.zeros(col_dim, np.float32)
        for ii in range(col_dim):
            lons[ii] = lon_origin + ((ii * delta) + delta / 2) / (
                METERS_PER_DEG * np.cos(np.radians(lat_origin))
            )
        da = xr.DataArray(
            bathy_data.transpose(),
            dims=("lon", "lat"),
            coords={
                "lon": lons,
                "lat": lats,
            },
        )
        return da

    except Exception:
        if DEBUG_PDB:
            _, _, tb = sys.exc_info()
            traceback.print_exc()
            pdb.post_mortem(tb)
        else:
            log_error(f"Could not open {path_to_bathy_map}", "exc")
            return None


def main(cmdline_args: list[str] = sys.argv[1:]) -> int:
    """Plots each bathymap as <bathymap>.png and writes bathymap.kml next to the first.

    Args:
        cmdline_args: The command line arguments.

    Returns:
        0.
    """
    base_opts = BaseOpts.BaseOptions(
        "Plot Seaglider Bathy maps",
        cmdline_args=cmdline_args,
        additional_arguments={
            "bathy_files": BaseOpts.options_t(
                [],
                {
                    "PlotBathy",
                },
                ("bathy_files",),
                BaseOpts.FullPathlib,
                {
                    "help": "List of bathy files",
                    "nargs": "+",
                    "action": BaseOpts.FullPathlibAction,
                },
            ),
        },
    )

    BaseLogger(base_opts)

    cmap = plt.cm.jet_r  # define the colormap
    cmap = plt.cm.Greys_r
    # extract all colors from the map
    cmaplist = [cmap(i) for i in range(cmap.N)]

    # create the new map
    cmap = matplotlib.colors.LinearSegmentedColormap.from_list(
        "Custom cmap", cmaplist, cmap.N
    )

    # define the bins and normalize
    bounds = np.linspace(-1000, 0, 11)
    norm = matplotlib.colors.BoundaryNorm(bounds, cmap.N, clip=True)

    bathy_data = []
    for bf in base_opts.bathy_files:
        log_info(f"Processing {bf}")
        bd = read_bathy(bf)
        if bd is not None:
            data = bd.data
            data[data > 1000] = 1000
            # Note: The following does its best to remove the border around the
            # figure and all axis/ticks/text, but there remains a strip around the edges
            fig = plt.figure(figsize=None)
            ax = plt.axes((0, 0, 1, 1), frameon=False)
            ax.get_xaxis().set_visible(False)
            ax.get_yaxis().set_visible(False)
            plt.autoscale(tight=True)
            plt.imshow(
                # np.rot90(-data), cmap="gray", vmin=-1000, vmax=0, alpha=0.5, clip=True
                np.rot90(-data),
                cmap=cmap,
                norm=norm,
                # vmin=-1000,
                # vmax=0,
                alpha=0.5,
                # clip=True,
            )
            # bathymap.001 -> bathymap.001.png (with_suffix gave every map the same bathymap.png)
            output_file = bf.with_name(f"{bf.name}.png")
            bathymap_short_name = bf.name
            plt.savefig(output_file, bbox_inches="tight", transparent=True)
            bathy_data.append(bathy_t(output_file, bathymap_short_name, bd))

    if f_kml:
        bathy_dir = base_opts.bathy_files[0].parent
        bathy_kml = bathy_dir / "bathymap.kml"
        with bathy_kml.open("w") as fo:
            fo.write('<?xml version="1.0" encoding="UTF-8"?>\n')
            fo.write(
                '<kml xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:gml="http://www.opengis.net/gml" xmlns:xfdu="urn:ccsds:schema:xfdu:1" xmlns:gx="http://www.google.com/kml/ext/2.2">\n'
            )
            fo.write("<name>Bathymaps</name>\n")
            fo.write("<Document>\n")
            for bathy_img, bathy_short_name, da in bathy_data:
                fo.write("    <GroundOverlay>\n")
                fo.write(f"    <name>{bathy_short_name}</name>\n")
                fo.write("      <Icon>\n")
                fo.write(f"        <href>{bathy_img.name}</href>\n")
                fo.write("      </Icon>\n")
                fo.write("      <LatLonBox>\n")
                fo.write(f"          <north>{float(max(da.lat))}</north>\n")
                fo.write(f"          <south>{float(min(da.lat))}</south>\n")
                fo.write(f"          <east>{float(max(da.lon))}</east>\n")
                fo.write(f"          <west>{float(min(da.lon))}</west>\n")
                fo.write("          <rotation>0</rotation>\n")
                fo.write("      </LatLonBox>\n")
                fo.write("    </GroundOverlay>\n")
            fo.write("</Document>\n")
            fo.write("</kml>")

    if f_plot:
        fig = plotly.graph_objects.Figure()
        for bd in bathy_data:
            z_min = 0
            z_max = min(1000.0, np.max(bd.da.data))
            fig.add_trace(
                {
                    "type": "contour",
                    "x": bd.da.lon,
                    "y": bd.da.lat,
                    "z": np.transpose(bd.da.data),
                    # "colorscale": cmocean_to_plotly(cmocean.cm.deep, 256),
                    "colorscale": "Greys",
                    # "hovertemplate": hovertemplate,
                    "zmax": z_max,
                    "zmin": z_min,
                    "contours_coloring": "heatmap",
                    "connectgaps": False,
                    "contours": {
                        "coloring": "heatmap",
                        "showlabels": True,
                        "labelfont": {
                            "family": "Raleway",
                            "size": 12,
                            "color": "white",
                        },
                        # "colorbar": {
                        #     "title": {
                        #         "text": units,
                        #         "side": "top",
                        #  },
                    },
                }
            )
        fig.show()
    return 0


if __name__ == "__main__":
    try:
        main()
    except Exception:
        if DEBUG_PDB:
            _, __, tb = sys.exc_info()
            traceback.print_exc()
            pdb.post_mortem(tb)
        else:
            log_error("Untrapped error", "exc")
