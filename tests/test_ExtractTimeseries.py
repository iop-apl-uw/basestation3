# -*- python-fmt -*-

## Copyright (c) 2026  University of Washington.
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


"""ExtractTimeseries: extractVars on a common time base, timeSeriesToProfile, and missing sources."""

import logging
from pathlib import Path

import netCDF4
import numpy as np
import pandas as pd
import pytest
import testutils

import ExtractTimeseries
import Utils

# One dive, 0-100 s. depth is sampled every 10 s, temperature every 20 s, salinity only in dive 2.
_DEPTH_T = np.arange(5.0, 100.0, 10.0)
_DEPTH = _DEPTH_T * 2.0
_TEMP_T = np.arange(10.0, 100.0, 20.0)
_TEMP = 10.0 + _TEMP_T / 100.0
_SALIN_T = np.array([200.0, 210.0])
_SALIN = np.array([34.0, 34.1])


def _timeseries_nc(path: Path) -> Path:
    """Writes a minimal mission timeseries netCDF.

    Args:
        path: The file to write.

    Returns:
        path.
    """
    with netCDF4.Dataset(path, "w") as ds:
        for dim, n in (
            ("trajectory", 1),
            ("sg_data_point", len(_DEPTH)),
            ("ctd_data_point", len(_TEMP)),
            ("salin_data_point", len(_SALIN)),
        ):
            ds.createDimension(dim, n)
        for name, dim, values in (
            ("dive_number", "trajectory", [1]),
            ("start_time", "trajectory", [0.0]),
            ("end_time", "trajectory", [100.0]),
            ("deepest_sample_time", "trajectory", [_DEPTH_T[-1]]),
            ("time", "sg_data_point", _DEPTH_T),
            ("depth", "sg_data_point", _DEPTH),
            ("ctd_time", "ctd_data_point", _TEMP_T),
            ("temperature", "ctd_data_point", _TEMP),
            ("ctd_depth", "ctd_data_point", _TEMP_T * 2.0),
            ("salin_time", "salin_data_point", _SALIN_T),
            ("salinity", "salin_data_point", _SALIN),
            ("sg_data_point_dive_number", "sg_data_point", np.ones(len(_DEPTH))),
            ("ctd_data_point_dive_number", "ctd_data_point", np.ones(len(_TEMP))),
            ("salin_data_point_dive_number", "salin_data_point", [2, 2]),
        ):
            ds.createVariable(name, "f8", (dim,))[:] = values
    return path


def _pandas_collection() -> Utils.PandasCollection:
    """The same data as a parquet cache would hold it.

    Returns:
        A PandasCollection with one dataframe per dimension.
    """
    return Utils.PandasCollection(
        {
            "gps_info": pd.DataFrame(
                {"trajectory": [1, 1, 1], "log_gps_time": [-10.0, 0.0, 100.0]}
            ),
            "sg_data_point": pd.DataFrame(
                {"trajectory": 1, "time": _DEPTH_T, "depth": _DEPTH}
            ),
            "ctd_data_point": pd.DataFrame(
                {"trajectory": 1, "ctd_time": _TEMP_T, "temperature": _TEMP}
            ),
            "salin_data_point": pd.DataFrame(
                {"trajectory": 2, "salin_time": _SALIN_T, "salinity": _SALIN}
            ),
        }
    )


def _extract(source: str, tmp_path: Path, var_names: list[str]) -> dict | None:
    """Runs extractVars for dive 1 from a netCDF file or a parquet cache.

    Args:
        source: "netcdf" or "parquet".
        tmp_path: Where the netCDF file goes.
        var_names: The variables to extract.

    Returns:
        extractVars' message.
    """
    if source == "netcdf":
        return ExtractTimeseries.extractVars(
            _timeseries_nc(tmp_path / "ts.nc"), var_names, 1, 1
        )
    return ExtractTimeseries.extractVars(
        None, var_names, 1, 1, pd_df_c=_pandas_collection()
    )


@pytest.mark.parametrize("source", ["netcdf", "parquet"])
@pytest.mark.parametrize(
    "var_names", [["depth", "temperature"], ["temperature", "depth"]]
)
def test_best_sampled_variable_is_the_time_base(
    source: str, tmp_path: Path, var_names: list[str]
) -> None:
    """Whatever the order asked for, depth (most samples) is the base and keeps its own values."""
    message = _extract(source, tmp_path, var_names)
    assert message is not None
    assert message["epoch"] == _DEPTH_T.tolist()
    assert message["time"] == (_DEPTH_T - _DEPTH_T[0]).tolist()
    assert message["depth"] == _DEPTH.tolist()
    assert message["temperature"] == pytest.approx(
        np.interp(_DEPTH_T, _TEMP_T, _TEMP).tolist()
    )


@pytest.mark.parametrize("source", ["netcdf", "parquet"])
def test_variable_without_samples_is_left_out(
    source: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A variable with no samples in the dive range is left out with a warning, the rest returned."""
    with caplog.at_level(logging.WARNING):
        message = _extract(source, tmp_path, ["depth", "salinity"])
    assert message is not None
    assert message["depth"] == _DEPTH.tolist()
    assert "salinity" not in message
    assert "No samples in the dive range for salinity - left out" in caplog.text


@pytest.mark.parametrize("source", ["netcdf", "parquet"])
def test_no_variable_with_samples_returns_none(source: str, tmp_path: Path) -> None:
    """Nothing to build a time base from: None, not an AttributeError."""
    assert _extract(source, tmp_path, ["salinity"]) is None


@pytest.mark.parametrize("source", ["netcdf", "parquet"])
def test_unknown_variable_is_left_out(
    source: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A name the data set doesn't have is left out like one without samples (netCDF raised KeyError)."""
    with caplog.at_level(logging.WARNING):
        message = _extract(source, tmp_path, ["depth", "nosuchvar"])
    assert message is not None
    assert message["depth"] == _DEPTH.tolist()
    assert "nosuchvar" not in message
    assert "No samples in the dive range for nosuchvar - left out" in caplog.text


def _profile_collection() -> Utils.PandasCollection:
    """The parquet data with a depth for each temperature sample, as timeSeriesToProfile needs."""
    pd_df_c = _pandas_collection()
    pd_df_c.dataframes["ctd_data_point"]["ctd_depth"] = _TEMP_T * 2.0
    return pd_df_c


def test_time_series_to_profile_int_bins_unchanged() -> None:
    """Integer bins are the edges range() gave (stop exclusive, half a bin past the bottom)."""
    d, _ = ExtractTimeseries.timeSeriesToProfile(
        "temperature", 4, 1, 1, 1, 0, 100, 10, None, pd_df_c=_profile_collection()
    )
    assert d is not None
    assert d["depth"] == list(range(0, 105, 10))
    assert all(isinstance(b, int) for b in d["depth"])


def test_time_series_to_profile_float_bins() -> None:
    """A float bin size (sections.yml allows one) bins instead of raising TypeError from range()."""
    d, _ = ExtractTimeseries.timeSeriesToProfile(
        "temperature", 4, 1, 1, 1, 0.0, 100.0, 2.5, None, pd_df_c=_profile_collection()
    )
    assert d is not None
    assert d["depth"][:3] == [0.0, 2.5, 5.0]
    assert d["depth"][-1] == 100.0


@pytest.mark.parametrize("which", [1, 2, 3, 4])
def test_time_series_to_profile_netcdf_matches_parquet(
    tmp_path: Path, which: int
) -> None:
    """The netCDF file and the parquet data give the same profiles (dive times from each source)."""
    nc_d, _ = ExtractTimeseries.timeSeriesToProfile(
        "temperature", which, 1, 2, 1, 0, 200, 20, _timeseries_nc(tmp_path / "ts.nc")
    )
    pq_d, _ = ExtractTimeseries.timeSeriesToProfile(
        "temperature", which, 1, 2, 1, 0, 200, 20, None, pd_df_c=_profile_collection()
    )
    assert nc_d is not None
    assert pq_d is not None
    assert nc_d["dive"] == pq_d["dive"]
    np.testing.assert_array_equal(nc_d["temperature"], pq_d["temperature"])
    # every temperature sample is before the deepest one (95 s), so the up half (2) is all NaN
    assert np.isfinite(nc_d["temperature"]).any() == (which != 2)


def test_no_source_returns_none(caplog: pytest.LogCaptureFixture) -> None:
    """No file name and no parquet data: each entry point logs it and returns its failure value."""
    with caplog.at_level(logging.ERROR):
        assert ExtractTimeseries.timeSeriesToProfile(
            "temperature", 4, 1, 1, 1, 0, 100, 10, None
        ) == (None, None)
        assert ExtractTimeseries.getVarNames(None) == []
        assert ExtractTimeseries.extractVars(None, ["depth"], 1, 1) is None
        assert ExtractTimeseries.extractVarTimeDepth(None, "depth") is None
    assert caplog.text.count("No timeseries file or parquet data given") == 4


def test_unreadable_file_returns_none(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A file that won't open is logged, not raised."""
    missing = tmp_path / "missing.nc"
    with caplog.at_level(logging.ERROR):
        assert ExtractTimeseries.timeSeriesToProfile(
            "temperature", 4, 1, 1, 1, 0, 100, 10, missing
        ) == (None, None)
        assert ExtractTimeseries.getVarNames(missing) == []
    assert caplog.text.count(f"Unable to open {missing}") == 2


def test_parquet_needs_no_gps_times() -> None:
    """Samples are picked by dive, so parquet data without log_gps_time still gives profiles and dive plots."""
    pd_df_c = _profile_collection()
    del pd_df_c.dataframes["gps_info"]
    d, _ = ExtractTimeseries.timeSeriesToProfile("temperature", 4, 1, 1, 1, 0, 100, 10, None, pd_df_c=pd_df_c)
    assert d is not None
    assert np.isfinite(d["temperature"]).any()
    message = ExtractTimeseries.extractVars(None, ["depth"], 1, 1, pd_df_c=pd_df_c)
    assert message is not None
    assert message["depth"] == _DEPTH.tolist()


def test_parquet_without_depth_returns_none(caplog: pytest.LogCaptureFixture) -> None:
    """No depth to find each dive's deepest sample: logged and None."""
    pd_df_c = _profile_collection()
    del pd_df_c.dataframes["sg_data_point"]["depth"]
    with caplog.at_level(logging.ERROR):
        assert ExtractTimeseries.timeSeriesToProfile(
            "temperature", 4, 1, 1, 1, 0, 100, 10, None, pd_df_c=pd_df_c
        ) == (None, None)
    assert "No depth in the parquet data" in caplog.text


# Four dives, k * 1000 + 0..190 s, deepest (100 m) at 100 s. Dives 2 and 3 don't surface at their end, so they
# and dive 4 repeat dive 2's starting fix (1990), as sg156 Ellett_Array_16b's do ($N_NOSURFACE -5).
# temperature is 10 x the dive number, so a profile holding another dive's samples shows it.
_NS_T = np.arange(0.0, 200.0, 10.0)
_NS_DEPTH = 100.0 - np.abs(_NS_T - 100.0)
_NS_GPS = {1: [980.0, 990.0, 1200.0], 2: [1200.0, 1990.0, 1990.0], 3: [1990.0, 1990.0, 1990.0], 4: [1990.0, 1990.0, 4200.0]}


def _no_surface_samples() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """The four dives' samples, every dimension sampled alike.

    Returns:
        dive, time, depth and temperature for each sample.
    """
    dives = np.repeat([1, 2, 3, 4], len(_NS_T))
    return dives, np.tile(_NS_T, 4) + dives * 1000.0, np.tile(_NS_DEPTH, 4), dives * 10.0


def _no_surface_nc(path: Path, dive_numbers: bool = True) -> Path:
    """The four dives as a mission timeseries netCDF (start_time GPS2, end_time GPSE, as MakeMissionTimeSeries).

    Args:
        path: The file to write.
        dive_numbers: Whether to write the <dim>_dive_number variables (an older file doesn't have them).

    Returns:
        path.
    """
    dives, t, depth, temp = _no_surface_samples()
    with netCDF4.Dataset(path, "w") as ds:
        for dim, n in (("trajectory", 4), ("sg_data_point", len(t)), ("ctd_data_point", len(t))):
            ds.createDimension(dim, n)
        variables = [
            ("dive_number", "trajectory", [1, 2, 3, 4]),
            ("start_time", "trajectory", [_NS_GPS[k][1] for k in (1, 2, 3, 4)]),
            ("end_time", "trajectory", [_NS_GPS[k][2] for k in (1, 2, 3, 4)]),
            ("deepest_sample_time", "trajectory", [k * 1000.0 + 100.0 for k in (1, 2, 3, 4)]),
            ("time", "sg_data_point", t),
            ("depth", "sg_data_point", depth),
            ("ctd_time", "ctd_data_point", t),
            ("ctd_depth", "ctd_data_point", depth),
            ("temperature", "ctd_data_point", temp),
        ]
        if dive_numbers:
            variables += [("sg_data_point_dive_number", "sg_data_point", dives),
                          ("ctd_data_point_dive_number", "ctd_data_point", dives)]
        for name, dim, values in variables:
            ds.createVariable(name, "f8", (dim,))[:] = values
    return path


def _no_surface_collection() -> Utils.PandasCollection:
    """The four dives as parquet data.

    Returns:
        A PandasCollection with one dataframe per dimension.
    """
    dives, t, depth, temp = _no_surface_samples()
    return Utils.PandasCollection(
        {
            "gps_info": pd.DataFrame(
                {"trajectory": np.repeat([1, 2, 3, 4], 3), "log_gps_time": np.concatenate([_NS_GPS[k] for k in (1, 2, 3, 4)])}
            ),
            "sg_data_point": pd.DataFrame({"trajectory": dives, "time": t, "depth": depth}),
            "ctd_data_point": pd.DataFrame(
                {"trajectory": dives, "ctd_time": t, "ctd_depth": depth, "temperature": temp}
            ),
        }
    )


@pytest.mark.parametrize("source", ["netcdf", "parquet"])
@pytest.mark.parametrize("which", [1, 2, 3, 4])
def test_dives_that_did_not_surface(tmp_path: Path, source: str, which: int) -> None:
    """Every dive's profiles hold its own samples and only those, whatever its GPS fixes say."""
    if source == "parquet":
        d, _ = ExtractTimeseries.timeSeriesToProfile(
            "temperature", which, 1, 4, 1, 0, 100, 20, None, pd_df_c=_no_surface_collection()
        )
    else:
        d, _ = ExtractTimeseries.timeSeriesToProfile("temperature", which, 1, 4, 1, 0, 100, 20, _no_surface_nc(tmp_path / "ts.nc"))
    assert d is not None
    assert [int(p) for p in d["dive"]] == [k for k in (1, 2, 3, 4) for _ in range(2 if which == 3 else 1)]
    for i, p in enumerate(d["dive"]):
        values = d["temperature"][:, i]
        assert np.isfinite(values).any(), f"dive {p}"
        np.testing.assert_array_equal(values[np.isfinite(values)], int(p) * 10.0, err_msg=f"dive {p}")


@pytest.mark.parametrize("source", ["netcdf", "parquet"])
def test_dive_plot_of_a_dive_that_did_not_surface(tmp_path: Path, source: str) -> None:
    """extractVars on one dive without a fix of its own returns that dive's samples."""
    if source == "parquet":
        message = ExtractTimeseries.extractVars(None, ["temperature"], 3, 3, pd_df_c=_no_surface_collection())
    else:
        message = ExtractTimeseries.extractVars(_no_surface_nc(tmp_path / "ts.nc"), ["temperature"], 3, 3)
    assert message is not None
    assert message["epoch"] == (_NS_T + 3000.0).tolist()
    assert message["temperature"] == [30.0] * len(_NS_T)


def test_older_timeseries_file_uses_gps_times(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A file without <dim>_dive_number keeps the GPS windows, and says so."""
    nc = _no_surface_nc(tmp_path / "ts.nc", dive_numbers=False)
    with caplog.at_level(logging.WARNING):
        d, _ = ExtractTimeseries.timeSeriesToProfile("temperature", 4, 1, 1, 1, 0, 100, 20, nc)
        message = ExtractTimeseries.extractVars(nc, ["temperature"], 1, 1)
    assert d is not None
    np.testing.assert_array_equal(d["temperature"][np.isfinite(d["temperature"])], 10.0)
    assert message is not None
    assert message["temperature"] == [10.0] * len(_NS_T)
    assert "has no ctd_data_point_dive_number - its dives are picked by GPS times" in caplog.text


def _second_time_column() -> Utils.PandasCollection:
    """Three dives on one dimension, with a results time column (the last one) only dive 2 has."""
    n = len(_TEMP_T)
    start = np.repeat([0.0, 1000.0, 2000.0], n)
    ctd_time = np.tile(_TEMP_T, 3) + start
    dives = np.repeat([1, 2, 3], n)
    return Utils.PandasCollection(
        {
            "gps_info": pd.DataFrame(
                {
                    "trajectory": np.repeat([1, 2, 3], 3),
                    "log_gps_time": np.tile([-10.0, 0.0, 100.0], 3) + np.repeat([0.0, 1000.0, 2000.0], 3),
                }
            ),
            "ctd_data_point": pd.DataFrame(
                {
                    "trajectory": dives,
                    "time": ctd_time,
                    "depth": np.tile(_TEMP_T, 3) * 2.0,
                    "ctd_time": ctd_time,
                    "ctd_depth": np.tile(_TEMP_T, 3) * 2.0,
                    "temperature": np.tile(_TEMP, 3),
                }
            ),
            "sg_data_point": pd.DataFrame(
                {
                    "trajectory": dives,
                    "time": ctd_time,
                    "eng_head": np.tile(_TEMP_T, 3),
                    "optode_results_time": np.where(dives == 2, ctd_time, np.nan),
                }
            ),
        }
    )


def test_time_column_missing_from_some_dives_loses_nothing() -> None:
    """The time is the column every dive has, not the last one (sg156 Ellett_Array_16b lost 587 of 842 dives)."""
    pd_df_c = _second_time_column()
    assert pd_df_c.time_column(pd_df_c.dataframes["sg_data_point"]) == "time"

    x = ExtractTimeseries.extractVarTimeDepth_pd(pd_df_c, "eng_head")
    assert x is not None
    np.testing.assert_array_equal(x["time"], pd_df_c.dataframes["sg_data_point"]["time"])
    np.testing.assert_array_equal(x["depth"], np.tile(_TEMP_T, 3) * 2.0)

    message = ExtractTimeseries.extractVars(None, ["eng_head"], 1, 3, pd_df_c=pd_df_c)
    assert message is not None
    assert len(message["eng_head"]) == 3 * len(_TEMP_T)

    profile, _ = ExtractTimeseries.timeSeriesToProfile("eng_head", 4, 1, 3, 1, 0, 200, 40, None, pd_df_c=pd_df_c)
    assert profile is not None
    assert np.isfinite(profile["eng_head"]).any(axis=0).all()


def test_time_column() -> None:
    """The fullest time column, the first of equals, or None."""
    nan = np.nan
    df = pd.DataFrame({"a_time": [1.0, nan], "b_time": [1.0, 2.0], "c_time": [1.0, 2.0], "x": [0.0, 0.0]})
    assert Utils.PandasCollection.time_column(df) == "b_time"
    assert Utils.PandasCollection.time_column(df[["x"]]) is None


def test_parquet_variable_no_dive_has(caplog: pytest.LogCaptureFixture) -> None:
    """A variable in none of the parquet files: logged and None."""
    assert ExtractTimeseries.extractVarTimeDepth_pd(_pandas_collection(), "nosuchvar") is None
    assert "nosuchvar not found in the parquet data set" in caplog.text


@pytest.mark.parametrize("moved", [(360, 361), (359, 360)], ids=["one way", "and back"])
def test_variables_that_change_dimension(tmp_path: Path, moved: tuple[int, ...]) -> None:
    """A CTD that moves to another dimension, for good or not: the same samples as if it hadn't moved."""
    results = []
    for name, dives in (("moved", moved), ("not_moved", ())):
        mission_dir = tmp_path / name
        testutils.migrated_mission(mission_dir, dives)
        testutils.write_parquet(mission_dir)
        pd_df_c = Utils.read_parquet_pd(mission_dir / "parquet")
        assert pd_df_c is not None
        results.append(pd_df_c)
    got, expected = results
    assert len(got.find_all_cols("temperature")) == 2

    for var in ("temperature", "speed_gsm", "eng_head"):
        x, y = (ExtractTimeseries.extractVarTimeDepth_pd(c, var) for c in (got, expected))
        assert x is not None and y is not None
        assert np.isfinite(y[var]).any()
        for k in ("time", "depth", var):
            np.testing.assert_allclose(x[k], y[k], rtol=1e-6, err_msg=f"{var} {k}")

    m, n = (ExtractTimeseries.extractVars(None, ["temperature", "depth"], 358, 361, pd_df_c=c) for c in (got, expected))
    assert m is not None and n is not None
    assert m.keys() == n.keys()
    for k in n:
        np.testing.assert_allclose(m[k], n[k], rtol=1e-6, err_msg=k)

    m, n = (
        ExtractTimeseries.timeSeriesToProfile("temperature", 4, 358, 361, 1, 0, 990, 50, None, pd_df_c=c)[0]
        for c in (got, expected)
    )
    assert m is not None and n is not None
    assert m["dive"] == n["dive"]
    np.testing.assert_allclose(m["temperature"], n["temperature"], rtol=1e-6)

    names = [v["var"] for v in ExtractTimeseries.getVarNames(None, pd_df_c=got)]
    assert len(names) == len(set(names))
    assert set(names) == {v["var"] for v in ExtractTimeseries.getVarNames(None, pd_df_c=expected)}


def test_find_dive_rows(caplog: pytest.LogCaptureFixture) -> None:
    """Each dive's rows from the dimension it has values on; both: the one with most, and a warning."""
    nan = np.nan
    a = pd.DataFrame({"trajectory": [1, 1, 2, 2, 3, 3, 4], "x": [1.0, 1.0, nan, nan, 1.0, nan, nan]})
    b = pd.DataFrame({"trajectory": [2, 2, 3, 3, 4], "x": [2.0, 2.0, 2.0, 2.0, nan]})
    pd_df_c = Utils.PandasCollection({"a": a, "b": b, "c": pd.DataFrame({"trajectory": [1], "y": [1.0]})})
    rows = pd_df_c.find_dive_rows("x")
    assert {dim: df["trajectory"].tolist() for dim, df in rows.items()} == {"a": [1, 1], "b": [2, 2, 3, 3]}
    assert "x is on more than one of a, b in dive(s) [3]" in caplog.text

    assert pd_df_c.find_dive_rows("y")["c"] is pd_df_c.dataframes["c"]
    assert pd_df_c.find_dive_rows("z") == {}
    empty = Utils.PandasCollection({"a": a.assign(x=nan), "b": b.assign(x=nan)})
    assert list(empty.find_dive_rows("x")) == ["a"]


def test_last_dive_is_not_the_first_dimensions() -> None:
    """An instrument off in the last dives doesn't cut the range short when its dimension comes first."""
    pd_df_c = _second_time_column()
    optode = pd.DataFrame({"trajectory": [1], "optode_time": [1.0], "o2": [1.0]})
    pd_df_c = Utils.PandasCollection({"optode_data_point": optode, **pd_df_c.dataframes})
    message = ExtractTimeseries.extractVars(None, ["eng_head"], 1, 100000, pd_df_c=pd_df_c)
    assert message is not None
    assert len(message["eng_head"]) == 3 * len(_TEMP_T)


def test_parquet_without_times_or_ctd_depths(caplog: pytest.LogCaptureFixture) -> None:
    """No time column for the variable, or no CTD depths: logged and None."""
    pd_df_c = _pandas_collection()
    assert ExtractTimeseries.extractVarTimeDepth_pd(pd_df_c, "temperature") is None
    assert "Could not get ctd_time/ctd_depth" in caplog.text
    del pd_df_c.dataframes["sg_data_point"]["time"]
    assert ExtractTimeseries.extractVarTimeDepth_pd(pd_df_c, "depth") is None
    assert "No time vector found for variable depth" in caplog.text
