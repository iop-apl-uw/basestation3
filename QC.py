#! /usr/bin/env python
# -*- python-fmt -*-

## Copyright (c) 2023, 2024, 2025, 2026  University of Washington.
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

"""Routines for creating and managing the QC vectors."""

import collections
import pathlib
import pickle
import re
import typing

import netCDF4
import numpy as np
import numpy.typing as npt
from scipy.interpolate import interp1d

import Utils
from BaseLog import log_debug, log_error, log_info, log_warning
from TraceArray import trace_array

f_qclog = None  # File for logging QC vectors

# Ugh...ARGO stores QC variables as character string representations, rather than as integers
# We maintain all the QC vectors internally as arrays of integers (and originally wrote as such)
# Here we declare how we want to read and write QC variables to netCDF.
# Use 'i' for original integer method, else use 'Q' which is a flag to
# BaseNetCDF.create_nc_var() and MakeDiveProfiles.load_dive_profile_data() to pack and unpack strings appropriately
# God what a hack...
nc_qc_type = "Q"  # the alternative is 'i'
nc_qc_character_base = ord("0")


## For QC indications
# flags used by ARGO
QC_NO_CHANGE = 0  # no QC performed
QC_GOOD = 1  # ok
QC_PROBABLY_GOOD = 2  # ...
QC_PROBABLY_BAD = 3  # potentially correctable
QC_BAD = 4  # untrustworthy and irreperable
QC_CHANGED = 5  # explicit manual change
QC_UNSAMPLED = 6  # explicitly not sampled (vs. expected but missing)
QC_INTERPOLATED = 8  # interpolated value
QC_MISSING = 9  # value missing -- instrument timed out

only_good_qc_values = [QC_GOOD, QC_PROBABLY_GOOD, QC_CHANGED]
good_qc_values = [QC_GOOD, QC_PROBABLY_GOOD, QC_CHANGED, QC_INTERPOLATED]
bad_qc_values = [QC_BAD, QC_PROBABLY_BAD, QC_UNSAMPLED]

qc_name_d = {
    QC_NO_CHANGE: "QC_NO_CHANGE",
    QC_GOOD: "QC_GOOD",
    QC_PROBABLY_GOOD: "QC_PROBABLY_GOOD",
    QC_PROBABLY_BAD: "QC_PROBABLY_BAD",
    QC_BAD: "QC_BAD",
    QC_CHANGED: "QC_CHANGED",
    QC_UNSAMPLED: "QC_UNSAMPLED",
    QC_INTERPOLATED: "QC_INTERPOLATED",
    QC_MISSING: "QC_MISSING",
}

qc_rev_name_d = dict((v, k) for k, v in qc_name_d.items())

# Initialize QC_flag_meanings and QC_flag_values for metadata use
sorted_QC_keys = np.sort(list(qc_name_d.keys()))
# prepare as though nc_qc_type == 'Q'
QC_flag_meanings = ""
QC_flag_values = ""
prefix = ""
for key in sorted_QC_keys:
    QC_flag_meanings = QC_flag_meanings + prefix + qc_name_d[key]
    # Spec says flag_values should be a LIST of actual values with the proper type
    # But (BUG in netcdf package) if we encode flags as characters (Q) we create a list of characters
    # e.g., ['1','2',...] which is written as a string '123...' by the netcdf package...
    # So, here and below we write as a string of blank-sparated character values
    # TODO? Avoid the bug by making all qc vectors of type byte 'b'?  Then there is no
    # character encoding and the values are values up to 255.
    QC_flag_values = QC_flag_values + prefix + chr(int(key) + nc_qc_character_base)
    prefix = " "  # blank-separated meanings

# Strictly speaking this should ALWAYS be used, whatever the encoding
if nc_qc_type != "Q":  # encoding QC values as integers?
    QC_flag_values = sorted_QC_keys
    # array of (integer) values


def initialize_qc(length: int, qc_tag: int | np.integer = QC_GOOD) -> npt.NDArray:
    """Creates a QC vector of the given length.

    Args:
        length: Its length.
        qc_tag: The value everywhere.

    Returns:
        The vector.
    """
    return qc_tag * np.ones(length)


def trump_qc(qc: int) -> list[int]:
    """The existing QC values that would trump (and hence not be changed by) qc.

    Args:
        qc: The QC value being asserted.

    Returns:
        The values that win over it, plus qc itself.
    """
    # Implement QC preference rules
    # If an existing qc value is already set to a trump value, don't override it
    trump_qc_v = []  # no trump
    if qc == QC_INTERPOLATED:
        trump_qc_v = [QC_PROBABLY_BAD, QC_BAD, QC_UNSAMPLED]
    elif qc == QC_PROBABLY_BAD:
        trump_qc_v = [QC_BAD, QC_UNSAMPLED]
    elif qc in [QC_GOOD, QC_PROBABLY_GOOD, QC_BAD, QC_UNSAMPLED]:
        pass  # these QC values always override
    elif qc == QC_NO_CHANGE:
        trump_qc_v = list(qc_name_d.keys())  # all values trump NO_CHANGE
    else:
        log_error(f"No QC preference order for {qc_name_d[qc]}!")
    trump_qc_v.append(qc)  # we can skip those already set
    return trump_qc_v


def update_qc(qc: int, previous_qc: int = QC_NO_CHANGE) -> int:
    """Updates a scalar QC value, respecting the preference order.

    Args:
        qc: The new value.
        previous_qc: The current value.

    Returns:
        previous_qc if it trumps qc, else qc.
    """
    return previous_qc if previous_qc in trump_qc(qc) else qc


def assert_qc(qc: int, qc_v: npt.NDArray, indices_v: list[int] | npt.NDArray, reason: str, log_changes: bool = True) -> None:
    """Asserts qc into a QC vector at the given indices (where it isn't trumped).

    Args:
        qc: The QC value.
        qc_v: The QC vector (updated).
        indices_v: Where to update.
        reason: Why the change is made.
        log_changes: If False, skip the log_debug/log_info "Changed (n/m) ..." report (qc_v and the QC log are
            still updated) - for callers whose indices_v can be very large (e.g. a whole timeseries
            interpolated onto a different sample time), where the per-index listing is console noise rather
            than a useful audit trail.
    """
    if qc == QC_NO_CHANGE:
        return  # nothing to do...
    trump_qc_v = trump_qc(qc)
    already_set_i_v = [i for i in indices_v if qc_v[i] in trump_qc_v]
    changed_i_v = Utils.sort_i(Utils.setdiff(indices_v, already_set_i_v))
    if len(changed_i_v):
        qc_log((reason, qc, changed_i_v))
        qc_v[changed_i_v] = qc
        trace_array(
            "QC %s -> %d" % (reason, qc), np.array(changed_i_v) + 1
        )  # +1 for matlab
        if log_changes:
            # succinct_elts adds +1 for matlab to the string result
            elts = Utils.succinct_elts(changed_i_v)
            log_debug(
                "Changed (%d/%d) %s to %s because %s"
                % (len(changed_i_v), len(qc_v), elts, qc_name_d[qc], reason),
                loc="parent",
            )
            # Since we now process this history attribute to plot the affect of the
            # QC process, leave these as complete lines

            # be more succinct about QC reports; truncate string if too long
            # max_length = 50
            # if len(elts) > max_length:
            #     for i in range(max_length - 3 - 1, len(elts)):
            #         if elts[i] == " ":
            #             elts = f"{elts[0:i]} ..."
            #             break
            log_info(
                "Changed (%d/%d) %s to %s because %s"
                % (len(changed_i_v), len(qc_v), elts, qc_name_d[qc], reason),
                loc="parent",
            )
            # log_info("Changed %d of %d points to %s because %s" % (len(changed_i_v),len(qc_v),qc_name_d[qc],reason),loc='parent')


def report_qc(tag: str, qc_v: npt.NDArray) -> None:  # pylint: disable=unused-argument
    """Debugging report on the state of a QC variable (disabled).

    Args:
        tag: The variable's name.
        qc_v: Its QC vector.
    """
    return  # disable

    # DEBUGGING
    # num_points = len(qc_v)
    # qc_tags = Utils.sort_i(Utils.unique(qc_v))
    # for qc_tag in qc_tags:
    #     qc_i_v = [i for i in range(num_points) if qc_v[i] == qc_tag]
    #     log_info(
    #         "QC: %s %d/%d %s %s"
    #         % (
    #             tag,
    #             len(qc_i_v),
    #             len(qc_v),
    #             qc_name_d[qc_tag],
    #             Utils.succinct_elts(qc_i_v),
    #         ),
    #         loc="parent",
    #     )


# An important note about the programmatic use of qc values
# Essesntially there are two phases in the life of a QC tag in a vector
# The first is 'imperative' wherein the code decides something is, say, QC_BAD
# or needs to be QC_INTERPOATED.  The value is asserted and then a later bit of code
# looks at the tags and does something to the associated value (sets it to NaN or
# actually does the interpolation).
# The second is 'declarative' where a change in one variable implies a change in another.
# The classic example is interpolating temp spikes will cause a change in some temp values
# which implies a change in the corresponding derived salinity value.
# Of course, at the end, you want to declare that salinity was interpolated
# but you don't want to mark it (for) interpolation during the iperative phase.
# For this reason, use inherit_qc after all the calculations are settled down
# based on the imperative phases.
# If you don't, then you will be double interpolating in salinity!!
def inherit_qc(from_qc_v: npt.NDArray, to_qc_v: npt.NDArray, from_data_type: str, to_data_type: str) -> None:
    """Inherits QC flags from one QC vector to another, respecting the QC level priority.

    Args:
        from_qc_v: The initial QC vector.
        to_qc_v: The inheriting QC vector (updated).
        from_data_type: The initial data's type (for the reason logged).
        to_data_type: The inheriting data's type.
    """
    num_points = len(from_qc_v)
    reason = f"changed {from_data_type} implies changed {to_data_type}"
    # NOTE we inherit only non-QC_GOOD tags in this version
    different_i_v = [i for i in range(num_points) if from_qc_v[i] != QC_GOOD]
    qc_tags = Utils.sort_i(Utils.unique(from_qc_v[different_i_v]))
    for qc_tag in qc_tags:
        qc_i_v = [i for i in range(num_points) if from_qc_v[i] == qc_tag]
        assert_qc(qc_tag, to_qc_v, qc_i_v, reason)


def manual_qc(
    directives: ProfileDirectives, fn: str, assertion: str, qc: int, qc_v: npt.NDArray, data_type: str
) -> list[int] | npt.NDArray:
    """Applies any manual (directive) updates to a QC vector.

    Args:
        directives: The dive's directives.
        fn: The directive function to evaluate.
        assertion: The attribute to record the results on directives.
        qc: The QC value to test and set.
        qc_v: The QC vector (updated).
        data_type: The kind of measurement data being checked.

    Returns:
        The final locations where qc_v is qc.

    Raises:
        TypeError: fn is a predicate (skip_profile, reviewed, ...), not a directive that selects points.
    """
    o_indices_i_v = [i for i in range(len(qc_v)) if qc_v[i] == qc]
    setattr(directives, assertion, o_indices_i_v)  # set the new
    indices_i_v = directives.eval_function(
        fn
    )  # see if the scientist had any input on this matter
    if isinstance(indices_i_v, bool):
        # A predicate (skip_profile, reviewed, ...) selects no points - a caller's mistake
        raise TypeError(f"manual_qc: {fn} is a predicate, not a directive that selects points")
    # make (and report) changes
    changed_i_v = Utils.setdiff(o_indices_i_v, indices_i_v)
    if changed_i_v:
        # the scientist used no_<X> directive on some points, we reset those to QC_GOOD
        assert_qc(QC_GOOD, qc_v, changed_i_v, f"{data_type} QC reset manually")
    changed_i_v = Utils.setdiff(indices_i_v, o_indices_i_v)
    if changed_i_v:
        assert_qc(qc, qc_v, changed_i_v, f"{data_type} QC set manually")
    setattr(directives, assertion, indices_i_v)  # update the results (report)
    return indices_i_v


def find_qc(qc_v: npt.NDArray, qc_values: list[int], mask: bool = False) -> list:
    """Finds the entries of a QC vector with any of the given values.

    Args:
        qc_v: The QC vector.
        qc_values: The QC values of interest.
        mask: Return a mask (True) rather than indices (False).

    Returns:
        Their locations (or mask).
    """
    # indices = (map if mask else filter )(lambda i: qc_v[i] in qc_values, list(range(len(qc_v))))
    if mask:
        indices_v = list(map(lambda i: qc_v[i] in qc_values, list(range(len(qc_v)))))
    else:
        # In Python3 filter is a generator - this will screw up downstream consumers
        # who expect the return of this function to look like an array
        indices_v = list(filter(lambda i: qc_v[i] in qc_values, list(range(len(qc_v)))))
    return indices_v


def bad_qc(qc_v: npt.NDArray, mask: bool = False) -> list:
    """The locations (or mask) of all "bad" QC values.

    Args:
        qc_v: The QC vector.
        mask: Return a mask rather than indices.

    Returns:
        Where the "bad" values are.
    """
    return find_qc(qc_v, bad_qc_values, mask=mask)


def good_qc(qc_v: npt.NDArray, mask: bool = False) -> list:
    """The locations (or mask) of all "good" QC values.

    Args:
        qc_v: The QC vector.
        mask: Return a mask rather than indices.

    Returns:
        Where the "good" values are.
    """
    return find_qc(qc_v, good_qc_values, mask=mask)


def qc_checks_indices(qc_v: npt.NDArray, ctd_depth_m_v: npt.NDArray) -> tuple:
    """Computes the indices of good points for qc_checks() below.

    Args:
        qc_v: The QC tags of a data vector to check.
        ctd_depth_m_v: The corresponding depths.

    Returns:
        (ia_v, im_v, ic_v, ip_v, the number of good points, the depth differences) - the index arrays
        qc_checks uses.
    """
    # Restrict tests to apparently good points
    bad_i_v = bad_qc(qc_v)
    ia_v = np.array(
        Utils.setdiff(np.arange(0, len(qc_v)), bad_i_v)
    )  # indices to all non-bad points
    gp = len(ia_v)
    # for mapping over triples
    im_v = np.array(ia_v[0 : gp - 2])  # indices for gradients/spikes
    ic_v = np.array(ia_v[1 : gp - 1])
    ip_v = np.array(ia_v[2 : gp + 0])
    if gp:
        diff_depth_m_v = abs((ctd_depth_m_v[ip_v] - ctd_depth_m_v[im_v]) / 2.0)
        bad_d_i = [i for i in range(gp - 2) if diff_depth_m_v[i] == 0.0]
        diff_depth_m_v[bad_d_i] = 0.001  # avoid divide by zero below
    else:
        diff_depth_m_v = []
    return (ia_v, im_v, ic_v, ip_v, len(ic_v), diff_depth_m_v)


def qc_noise(data_v: npt.NDArray, window_size: int = 15, std_band: float = 3) -> list[int] | npt.NDArray:
    """Finds scicon CT (electronic) noise at high sample speeds.

    By detrending the signal and flagging points that are unlikely to be valid.

    Args:
        data_v: The data.
        window_size: Number of points to use during detrending; 0 disables.
        std_band: Standard deviations permitted before rejecting a point.

    Returns:
        The noise points' locations.
    """
    if window_size == 0:
        return []  # disabled, nothing bad

    if window_size > len(data_v):
        window_size = len(data_v)

    data_filtered_v = Utils.medfilt1(
        data_v, window_size
    )  # how do we compute the proper window size?
    diff_data_v = data_v - data_filtered_v  # compute detrended data
    noise_floor = std_band * np.std(diff_data_v)  # good chance of being spurious
    diff_data_v = abs(diff_data_v)
    bad_i_v = [i for i in range(len(data_v)) if diff_data_v[i] > noise_floor]
    return bad_i_v


# CONSIDER arguments temp=[],temp_qc=[],...
# you can call this with [] as values and qc pair and it will skip the associated tests. thus
# qc_checks([],[],[],[],salin_TS,QC_GOOD*ones(mp,1),ctd_depth_m) checks only salinity
# NOTE: in python, the _qc vectors are updated by side-effect so return values are not strictly needed
# CONSIDER making high-frequency noise filter available via a QC declaration? QC_temp_noise, QC_cond_noise, etc. Default is 0, no.
def qc_checks(
    temp_v: npt.NDArray | list,
    temp_qc_v: npt.NDArray | list,
    cond_v: npt.NDArray | list,
    cond_qc_v: npt.NDArray | list,
    salin_v: npt.NDArray | list,
    salin_qc_v: npt.NDArray | list,
    ctd_depth_m_v: npt.NDArray,
    calib_consts: dict[str, str | int | float],
    qc_bound_action: int,
    qc_spike_action: int,
    tag: str = "",
    perform_scicon_noise_filter: bool = False,
) -> tuple:
    """Performs standard (ARGO) quality control checks on temperature, conductivity and salinity.

    Args:
        temp_v: Temperatures (or []).
        temp_qc_v: Their initial QC tags (or []).
        cond_v: Conductivities (or []).
        cond_qc_v: Their initial QC tags (or []).
        salin_v: Salinities (or []).
        salin_qc_v: Their initial QC tags (or []).
        ctd_depth_m_v: Depth of the CT sensor [m].
        calib_consts: The calibration constants, including the QC bounds.
        qc_bound_action: The QC flag for bound violations.
        qc_spike_action: The QC flag for spike detections.
        tag: A distinguishing tag, with a trailing space if given.
        perform_scicon_noise_filter: Whether to apply the SCICON noise filter to C and T.

    Returns:
        (temp_qc_v, cond_qc_v, salin_qc_v): the modified QC tags (or []).
    """
    perform_cond_bounds_check = False  # was True
    noise_window = 0  # samples; 0 is no noise filter
    if perform_scicon_noise_filter:
        # 15 should never be needed; it's the default in MDP:sg_config_constants()
        noise_window = int(calib_consts.get("QC_high_freq_noise", 15))
    # Spread parameters that control the basic QC tests
    QC_temp_min = calib_consts["QC_temp_min"]
    QC_temp_max = calib_consts["QC_temp_max"]

    QC_temp_spike_depth = calib_consts["QC_temp_spike_depth"]
    QC_temp_spike_shallow = calib_consts["QC_temp_spike_shallow"]
    QC_temp_spike_deep = calib_consts["QC_temp_spike_deep"]

    if perform_cond_bounds_check:
        QC_cond_min = calib_consts["QC_cond_min"]  # DEAD
        QC_cond_max = calib_consts["QC_cond_max"]  # DEAD

    QC_cond_spike_depth = calib_consts["QC_cond_spike_depth"]
    QC_cond_spike_shallow = calib_consts["QC_cond_spike_shallow"]
    QC_cond_spike_deep = calib_consts["QC_cond_spike_deep"]

    QC_salin_min = calib_consts["QC_salin_min"]
    QC_salin_max = calib_consts["QC_salin_max"]

    # QC_overall_ctd_percentage = calib_consts["QC_overall_ctd_percentage"]

    num_points = len(ctd_depth_m_v)
    if num_points <= 3:
        return (temp_qc_v, cond_qc_v, salin_qc_v)  # no checks, no change

    # [] (no data) becomes an empty array; an array passes through as itself, so its QC tags are updated in place
    temp_v, temp_qc_v = np.asarray(temp_v), np.asarray(temp_qc_v)
    cond_v, cond_qc_v = np.asarray(cond_v), np.asarray(cond_qc_v)
    salin_v, salin_qc_v = np.asarray(salin_v), np.asarray(salin_qc_v)

    # Determine which checks we should perform -- who supplied data of any sort?
    do_temp_checks = len(temp_v) == num_points
    do_cond_checks = len(cond_v) == num_points
    do_salin_checks = len(salin_v) == num_points

    # Note on the spike detector;
    # We have three points, m,c,p for minus, center, and positive points
    # we want to know if the center point is a spike wrt to the linear trend between minus and positive points
    # so we estimate ((center_observed - average_between_minus_and_positive) - observed_difference_between_minus_positive)
    # thus we estimate the variance from the expected midpoint between the minus and the positive point
    # scaled by the average depth difference between the minus and positive points (see above)

    # TODO Depths (pressures) change monotonically start of dive to apogee and apogee to end of climb??
    # TODO Density inversions? (sigma0) change monotonically start of dive to apogee and apogee to end of climb??
    # TODO Impossible speed tests (w and/or u?)
    # NOTE: Carnes has a too slow speed of 5cm/s and uses averaged speed data, 3cm/s in ranges, etc. (STALLS for unpumped)
    # nails salin_qc_v
    if do_temp_checks:
        ia_v, im_v, ic_v, ip_v, ncp, diff_depth_m_v = qc_checks_indices(
            temp_qc_v, ctd_depth_m_v
        )
        if ncp:
            # Temperature bounds test (5.1.2)
            bad_i_v = [
                i for i in ia_v if (temp_v[i] < QC_temp_min or temp_v[i] > QC_temp_max)
            ]
            assert_qc(qc_bound_action, temp_qc_v, bad_i_v, f"{tag}temperature bounds")

            # TODO: regional test.  if GPS2/GPS are ok, use avg_lat/lon
            # bounding region and ranges (lat/long)
            # Our solution: The PI puts the new ranges in sg_calib_constants if in these (or other) regions
            # red_sea = [[10 -40],[20 -50],[30,-30],[10,-40]] # T = 21.7 to 40, S = 2 to 41
            # med_sea = [[30   6],[30 -40],[40,-35],[30,  6]] # T = 10.0 to 40, S = 2 to 40

            # no GDEM climatology yet (5.1.3)
            # Temperature spike test (5.1.4)
            if QC_temp_spike_depth:  # are we enabled?
                temp_spike = (
                    abs(temp_v[ic_v] - (temp_v[ip_v] + temp_v[im_v]) / 2)
                    - abs((temp_v[ip_v] - temp_v[im_v]) / 2)
                ) / diff_depth_m_v
                bads_i_v = [
                    i
                    for i in range(ncp)
                    if (ctd_depth_m_v[ic_v[i]] < QC_temp_spike_depth)
                    and (temp_spike[i] > QC_temp_spike_shallow)
                ]
                badd_i_v = [
                    i
                    for i in range(ncp)
                    if (ctd_depth_m_v[ic_v[i]] >= QC_temp_spike_depth)
                    and (temp_spike[i] > QC_temp_spike_deep)
                ]
                bad_s_i_v = Utils.union(bads_i_v, badd_i_v)
                badts_i_v = ic_v[bad_s_i_v]  # mark the middle points
                assert_qc(
                    qc_spike_action, temp_qc_v, badts_i_v, f"{tag}temperature spikes"
                )

            if noise_window:
                bad_i_v = qc_noise(temp_v[ia_v], noise_window)
                bad_i_v = ia_v[bad_i_v]
                assert_qc(
                    qc_spike_action,
                    temp_qc_v,
                    bad_i_v,
                    f"{tag}temperature noise spikes",
                )

    if do_salin_checks:
        ia_v, im_v, ic_v, ip_v, ncp, diff_depth_m_v = qc_checks_indices(
            salin_qc_v, ctd_depth_m_v
        )
        if ncp:
            # Salinity bounds test (5.1.9)
            bad_il_v = [i for i in ia_v if salin_v[i] < QC_salin_min]
            assert_qc(
                qc_bound_action, salin_qc_v, bad_il_v, f"{tag}salinity below bound"
            )
            bad_iu_v = [i for i in ia_v if salin_v[i] > QC_salin_max]
            assert_qc(
                qc_bound_action, salin_qc_v, bad_iu_v, f"{tag}salinity exceeds bound"
            )

            # the cond values fluctuate too much by temp and pressure to give a meaningful bound
            # but salinity does not.  so if salinity goes bad, if not temp it must be cond
            if do_cond_checks and not perform_cond_bounds_check:
                bad_b_i_v = Utils.union(bad_il_v, bad_iu_v)
                if do_temp_checks:
                    badt_i_v = bad_qc(temp_qc_v)
                    bad_b_i_v = Utils.setdiff(bad_b_i_v, badt_i_v)
                    # if already bad temp, skip
                assert_qc(
                    qc_bound_action,
                    cond_qc_v,
                    bad_b_i_v,
                    f"bad {tag}salinity indicates {tag}conductivity issues",
                )

    if do_cond_checks:
        ia_v, im_v, ic_v, ip_v, ncp, diff_depth_m_v = qc_checks_indices(
            cond_qc_v, ctd_depth_m_v
        )
        if ncp:
            # NOTE: ARGO has no conductivity tests
            # Conductivity bounds test
            # the cond values fluctuate too much by temp and pressure to give a meaningful bound
            if perform_cond_bounds_check:
                bad_i_v = [
                    i
                    for i in ia_v
                    if (cond_v[i] < QC_cond_min or cond_v[i] > QC_cond_max)
                ]
                assert_qc(
                    qc_bound_action, cond_qc_v, bad_i_v, f"{tag}conductivity bounds"
                )

            # Conductivity spike test (5.1.6)
            if QC_cond_spike_depth:
                cond_spike = (
                    abs(cond_v[ic_v] - (cond_v[ip_v] + cond_v[im_v]) / 2)
                    - abs((cond_v[ip_v] - cond_v[im_v]) / 2)
                ) / diff_depth_m_v
                bads_i_v = [
                    i
                    for i in range(ncp)
                    if (ctd_depth_m_v[ic_v[i]] < QC_cond_spike_depth)
                    and (cond_spike[i] > QC_cond_spike_shallow)
                ]
                badd_i_v = [
                    i
                    for i in range(ncp)
                    if (ctd_depth_m_v[ic_v[i]] >= QC_cond_spike_depth)
                    and (cond_spike[i] > QC_cond_spike_deep)
                ]
                bad_s_i_v = Utils.union(bads_i_v, badd_i_v)
                badcs_i_v = ic_v[bad_s_i_v]  # mark the middle points
                assert_qc(
                    qc_spike_action, cond_qc_v, badcs_i_v, f"{tag}conductivity spikes"
                )

            if noise_window:
                bad_i_v = qc_noise(cond_v[ia_v], noise_window)
                bad_i_v = ia_v[bad_i_v]
                assert_qc(
                    qc_spike_action,
                    cond_qc_v,
                    bad_i_v,
                    f"{tag}conductivity noise spikes",
                )

    return (temp_qc_v, cond_qc_v, salin_qc_v)


def ensure_increasing_time(time_v: npt.NDArray, time_name: str, sg_epoch_start_time_s: float) -> tuple[npt.NDArray, list[int]]:
    """Makes a time vector (elapsed or epoch) increasing, interpolating where it isn't.

    Args:
        time_v: The time vector, in epoch time.
        time_name: A description of it.
        sg_epoch_start_time_s: When the glider started taking data.

    Returns:
        (corrected_time_v, bad_time_i_v): the possibly corrected times, and where time stood still or went back.
    """
    corrected_time_v = time_v
    diff_time_v = np.diff(time_v)
    bad_time_i_v = [i for i in range(len(diff_time_v)) if diff_time_v[i] <= 0]

    if len(bad_time_i_v):
        log_error("%d bad time points in %s" % (len(bad_time_i_v), time_name))
        # Reconstitute time with small time offset
        # This is incorrect if this is from scicon and the RTC has failed
        # If this is the case the bad point is between the end of the a and the start of the b cast (apogee)
        # and the correction should be the length of apogee
        diff_time_v[bad_time_i_v] = 0.001
        corrected_time_v[1:] = time_v[1] + np.cumsum(diff_time_v)

    if len(time_v) == 0:
        log_error(f"No time points in {time_name}")
        return (corrected_time_v, bad_time_i_v)

    if len(corrected_time_v) <= 1:
        log_warning("Time vector only one point long")
        return (corrected_time_v, bad_time_i_v)

    offset_s = corrected_time_v[1] - sg_epoch_start_time_s
    # Original problem was clocks on STM32 loggers wildly incorrect due to the RTC not holding time (generally,
    # the coin cell battery had failed).  Now the glider transmists the time to the STM32 loggers, so the logger
    # it does this correction itself.
    #
    # The correction code (commented out below) fails for a logger that is only reporting the upcast
    if abs(offset_s) > 600:
        log_warning(f"{time_name} different from SG clock by {offset_s:f} seconds")
        # corrected_time_v = corrected_time_v - offset_s
    else:
        log_debug(
            "%s off from SG clock by %f seconds; continuing without correction."
            % (time_name, offset_s)
        )

    return (corrected_time_v, bad_time_i_v)


def interpolate_data_qc(
    y_v: npt.NDArray,
    x_v: npt.NDArray,
    interp_points_i_v: list[int] | npt.NDArray,
    interp_type: str,
    directives: ProfileDirectives,
    qc_v: npt.NDArray,
    qc_tag: int,
) -> tuple[npt.NDArray, npt.NDArray]:
    """Linearly interpolates y_v (with respect to x_v) at the given points, where possible.

    qc_v is updated (with qc_tag) where interpolation isn't possible.

    Args:
        y_v: The y values.
        x_v: The x values.
        interp_points_i_v: The points to interpolate.
        interp_type: The kind of data.
        directives: The dive's directives.
        qc_v: y_v's QC (updated).
        qc_tag: The QC tag where interpolation fails.

    Returns:
        (y_interp_v, qc_v): the possibly interpolated y_v, and its QC.
    """
    y_interp_v = np.array(y_v)  # initialize with a copy
    if len(interp_points_i_v):  # or len(interp_points_i_v)
        diff_interp_points_i_v = np.diff(interp_points_i_v)
        breaks_i_v = [
            i
            for i in range(len(diff_interp_points_i_v))
            if diff_interp_points_i_v[i] > 1
        ]
        breaks_i_v.append(len(interp_points_i_v) - 1)  # add the final point
        num_points = len(y_v) - 1  # for range below
        last_i = 0
        for break_i in breaks_i_v:
            pre_index = interp_points_i_v[last_i]
            post_index = interp_points_i_v[break_i]
            ip_i_v = np.arange(pre_index, post_index + 1)  # before extension to anchors
            pre_index = max(pre_index - 1, 0)
            post_index = min(post_index + 1, num_points)
            interp_i_v = np.arange(
                pre_index, post_index + 1
            )  # which points to recompute
            anchors_i_v = np.array([pre_index, post_index])
            bad_anchors_i_v = bad_qc(qc_v[anchors_i_v])
            if len(bad_anchors_i_v):
                if np.any([i for i in ip_i_v if qc_v[i] == QC_INTERPOLATED]):
                    # only suggest this if there were points that needed work (they could all be BAD)
                    reason = "bad interpolation anchors"
                    assert_qc(qc_tag, qc_v, ip_i_v, reason)
                    directives.suggest(
                        "bad_%s data_points in_between %d %d %% %s"
                        % (interp_type, pre_index, post_index, reason)
                    )
            else:
                coefficents = np.polyfit(
                    x_v[anchors_i_v], y_v[anchors_i_v], 1
                )  # linear fit amongst the anchors
                if np.any(np.isnan(coefficents)) or np.any(np.isinf(coefficents)):
                    reason = "unable to interpolate (NaN/Inf)"
                    assert_qc(qc_tag, qc_v, ip_i_v, reason)
                    directives.suggest(
                        "bad_%s data_points in_between %d %d %% %s"
                        % (interp_type, pre_index, post_index, reason)
                    )
                else:
                    y_interp_v[interp_i_v] = np.polyval(
                        coefficents, x_v[interp_i_v]
                    )  # actually interpolate
            last_i = break_i + 1
    return (y_interp_v, qc_v)


def encode_to_str(x: npt.NDArray) -> str:
    """Encodes a QC vector as a string (one character per value).

    Args:
        x: The QC vector.

    Returns:
        The string.
    """
    ret_val = ""
    for v in x:
        ret_val += chr(int(v) + nc_qc_character_base)
    return ret_val


def encode_qc(qc_v: npt.NDArray | str | int | float) -> npt.NDArray | str | int | float:
    """Encodes a QC vector (or value) for writing to netCDF, per nc_qc_type.

    Args:
        qc_v: The QC vector or value.

    Returns:
        It encoded - a string for "Q", numbers for "i".
    """
    # An array here can also be a netCDF variable
    if isinstance(qc_v, (str, int, float, np.generic)):
        type_qc = type(qc_v)
    else:
        type_qc = type(qc_v[0].item())  # the equivalent python scalar type
    if nc_qc_type == "Q":
        # A str is already encoded
        if type_qc is float or type_qc is int:
            if isinstance(qc_v, (str, int, float, np.generic)):
                qc_v = chr(int(qc_v) + nc_qc_character_base)
            else:
                qc_v = encode_to_str(qc_v)
    elif type_qc is str:  # must be 'i'; numbers are left for netcdf to coerce
        qc_v = decode_qc(qc_v)
    return qc_v


@typing.overload
def decode_qc(qc_v: npt.NDArray | netCDF4.Variable) -> npt.NDArray: ...
@typing.overload
def decode_qc(qc_v: str | int | float) -> int | float: ...
def decode_qc(qc_v: npt.NDArray | netCDF4.Variable | str | int | float) -> npt.NDArray | int | float:
    """Decodes a QC vector (or value) to numbers.

    Args:
        qc_v: The QC vector or value, encoded or not.

    Returns:
        It as numbers.
    """
    # Numbers are returned as they are; anything else is characters (from encode_qc, or a netCDF char
    # variable) to decode, whatever nc_qc_type is. An array here can also be a netCDF variable.
    if isinstance(qc_v, (int, float)):
        return qc_v
    if isinstance(qc_v, np.number):
        return float(qc_v)
    if isinstance(qc_v, str):
        return float(ord(qc_v[0])) - nc_qc_character_base
    if type(qc_v[0].item()) in (float, int):
        return qc_v if isinstance(qc_v, np.ndarray) else qc_v[:]  # a netCDF variable's values
    return np.array(list(map(ord, qc_v)), np.float64) - nc_qc_character_base


class ProfileDirectives:
    """Processing of profile directives."""

    comment = re.compile(r"%.*")  # % and anything after it, to a newline
    no_prefix = "no_"
    drv_functions = (
        "bad_temperature",
        "interp_temperature",
        "bad_conductivity",
        "interp_conductivity",
        "bad_salinity",
        "interp_salinity",
    )
    drv_predicates = (
        "skip_profile",
        # TODO consider echoing these comments in the global comment field of the nc file (after any NODC.cnf contributions)
        "comment",  # ignored but good for commenting on a dive w/o other directives present
        "reviewed",
        "interp_gc_temperatures",
        "correct_thermal_inertia_effects",
        "interp_suspect_thermal_inertia_salinities",
        "detect_conductivity_anomalies",
        "bad_gps1",
        "bad_gps2",
        "bad_gps3",
        "detect_vbd_bleed",
        "detect_slow_apogee_flow",
    )
    drv_ranges = (
        "between",
        "in_between",
        "below",
        "less_than",
        "before",
        "above",
        "greater_than",
        "after",
        "at",
    )

    drv_indicies = (
        "depth",
        "dive_depth",
        "climb_depth",
        "time",
        "data_points",
        "glider_data_points",
    )

    def __init__(
        self, mission_dir: pathlib.Path, dive_num: int | typing.Literal["*"], filename: str | pathlib.Path | None = None
    ) -> None:
        """The directives for a dive.

        Args:
            mission_dir: The mission directory (for the suggestions file).
            dive_num: The dive - only its directives are kept ("*": every dive's, for checking a file).
            filename: A directives file to read, or None.
        """
        self.dive_num = dive_num  # functions apply to this dive only
        self.functions = []  # tokenized function lines w/o comments
        self.lines = []  # the valid lines with comments for this dive
        self.comments = []  # the comments preceding an applicable function
        self.suggestions_filename = mission_dir / "sg_directives_suggestions.txt"
        # Set by MakeDiveProfiles once the dive's data is known (with depth, time, ...; directives read those
        # through eval): no points and not reviewed until then
        self.data_points: list[int] = []
        self.glider_data_points: list[int] = []
        self.depth: npt.NDArray | list = []
        self.glider_depth: npt.NDArray | list = []
        self.dive_depth: npt.NDArray | list = []
        self.climb_depth: npt.NDArray | list = []
        self.time: npt.NDArray | list = []
        self.reviewed = False
        if filename:
            self.parse_file(filename)

    def __str__(self) -> str:
        """Says how many functions it holds, for which dive.

        Returns:
            "<N edit functions for dive D>".
        """
        return "<%d edit functions for dive %d>" % (len(self.functions), self.dive_num)

    def parse(self, line: str, filename: str | pathlib.Path | None = None, linenum: int | None = None) -> list | None:
        """Tokenizes a line for the eval functions, keeping it only if it applies to this dive.

        Comments are kept as well.

        Args:
            line: The line.
            filename: Its file (for messages).
            linenum: Its line number (for messages).

        Returns:
            The tokenized function, or None if the line has none for this dive (or is malformed - logged).
        """
        # should we save comments and original line if successful?
        # accumulate comment lines before the successful lines as well?
        line = line.rstrip()
        line = line.replace("\t", " ")
        statement = line
        if self.comment.search(line):
            statement, _ = self.comment.split(line)
        if statement in ["", "\n"]:  # empty?
            return None
        values = statement.split(" ")
        values = [v for v in values if v != ""]
        dive_spec = values[0]
        try:
            if dive_spec != "*":  # applies to all dives or this dive?
                spec_strs = dive_spec.split(":", 1)
                if len(spec_strs) == 2:
                    start_num = int(spec_strs[0])
                    end_num = int(spec_strs[1])
                else:
                    start_num = int(dive_spec)
                    end_num = start_num
                if self.dive_num != "*" and (
                    self.dive_num < start_num or self.dive_num > end_num
                ):
                    self.comments = []  # reset
                    return None  # This line does not apply
        except ValueError:
            if filename and linenum is not None:
                qc_warn_str = (
                    f"Unknown dive specifier '{dive_spec}' in {filename}:{linenum}"
                )
            else:
                qc_warn_str = f"Unknown dive specifier '{dive_spec}' in '{line}'"
            log_warning(qc_warn_str, alert="BAD_DIVE_SPEC", max_count=1)

        # this function applies to all or this dive_number
        function_tag = values[1]
        f = function_tag
        l_no = len(self.no_prefix)
        if len(f) > l_no and f[0:l_no] == self.no_prefix:
            f = f[l_no:]
        if not (f in self.drv_functions or f in self.drv_predicates):
            if filename and linenum is not None:
                log_warning(
                    f"Unknown directive '{function_tag}' in {filename}:{linenum}"
                )
            else:
                log_warning(f"Unknown directive '{function_tag}' in '{line}'")

        function = [dive_spec, function_tag]
        for arg in values[2:]:
            if arg == "":
                continue
                # skip empties
            # validate non-integers?
            function.append(arg)
        if f in self.drv_functions:
            if len(function) < 3:
                if filename and linenum is not None:
                    log_warning(
                        f"function '{f}' in {filename} line {linenum} requires at least one argument"
                    )
                else:
                    log_warning(
                        f"function '{f}' in line '{line}' requires at least one argument"
                    )
                return None
            if function[2] in self.drv_indicies and len(function) < 4:
                if filename and linenum is not None:
                    log_warning(
                        f"function '{f}', index '{function[2]}' in {filename} line {linenum} requires at least one argument"
                    )
                else:
                    log_warning(
                        f"function '{f}', index '{function[2]}' in line '{line}' requires at least one argument"
                    )
                return None
        self.functions.append(function)
        self.lines.extend(self.comments)
        self.comments = []  # reset
        self.lines.append(line)
        return function

    # print all functions in a single string (for dumping to nc file)
    # just append the saved strings AND their comments?
    def dump_string(self) -> str:
        """Forms a composite string of the comments and functions for this instance.

        Returns:
            The lines, each ended with a newline.
        """
        sstring = ""
        for line in self.lines:
            sstring += line + "\n"
        return sstring

    def parse_string(self, sstring: str) -> None:
        """Parses comments and functions from a string - e.g. the output of dump_string().

        Args:
            sstring: The directives.
        """
        self.comments = []  # reset
        for line in sstring.split("\n"):
            self.parse(line)
        return None

    def parse_file(self, filename: str | pathlib.Path) -> None:
        """Parses comments and functions from a file.

        Args:
            filename: The file.
        """
        try:
            file = pathlib.Path(filename).open()
        except Exception:
            log_error(f"Unable to open {filename}")
            return None
        self.comments = []  # reset
        for line_num, line in enumerate(file.readlines()):
            self.parse(
                line, filename=filename, linenum=line_num
            )  # update functions by side-effect
        file.close()  # needed?
        return None

    def eval_function(self, function_tag: str, absent_predicate_value: bool = False) -> list[int] | bool:
        """Evaluates a function in the directives.

        Args:
            function_tag: The function, e.g. bad_salinity or skip_profile.
            absent_predicate_value: A predicate's value when the directives don't mention it.

        Returns:
            The indices it selects, or for a predicate, its value.
        """
        indices = []
        f = function_tag
        l_no = len(self.no_prefix)
        if len(f) > l_no and f[0:l_no] == self.no_prefix:
            f = f[l_no:]
        if f in self.drv_functions:
            indices = self.eval_set(f, indices)
        elif f in self.drv_predicates:
            indices = self.eval_predicate(f, absent_predicate_value)
        else:
            # this is a function called from basestation code that we can't eval
            log_error(f"Unknown directive in basestation code  '{function_tag}'")
        return indices

    def eval_arg(self, arg: str) -> float:  # pylint: disable=no-self-use
        """Evaluates a directive's argument - an attribute of this object, or a number.

        Args:
            arg: The argument.

        Returns:
            Its value (0 if it's neither).
        """
        try:
            value = eval("self." + arg)  # pylint: disable=eval-used
        except Exception:
            try:
                value = int(arg)  # try for a number
            except ValueError:
                log_warning(f"Unknown directive argument '{arg}' ignored")
                value = 0
        return value

    def eval_set(self, function_tag: str, indices: list[int] | None = None) -> list[int]:
        """Evaluates a function's ranges into a set of indices.

        Args:
            function_tag: The function.
            indices: The indices so far.

        Returns:
            The indices with the function's ranges added (or, for no_ functions, removed).
        """
        if not indices:
            indices = []
        statements = []
        no_statements = []
        no_function_tag = self.no_prefix + function_tag
        for function in self.functions:
            fn = function[1]
            if fn == function_tag:
                statements.append(function)
            elif fn == no_function_tag:
                no_statements.append(function)
        # Add these indices
        for statement in statements:
            sub_i_v = self.eval_range(statement)
            indices = Utils.sort_i(Utils.union(indices, sub_i_v))
        # Remove these indices
        for statement in no_statements:
            sub_i_v = self.eval_range(statement)
            indices = Utils.sort_i(Utils.setdiff(indices, sub_i_v))
        return indices

    def eval_range(self, statement: list) -> list[int]:
        """Evaluates one range statement (between, below, after ...) into indices.

        Args:
            statement: The tokenized statement.

        Returns:
            The indices, sorted.
        """
        args = statement[2:]
        if len(args) >= 1:
            index_name = args[0]
            try:
                values = eval("self." + index_name)  # pylint: disable=eval-used
                args = args[1:]  # strip the specifier
            except Exception:
                log_warning(
                    "Missing a location in '%s'; assuming 'data_points'"
                    % "".join(statement)
                )
                # TODO: Potential bug here - assume the data_points have been added via eval
                values = self.data_points
            l_values = len(values)
            if len(args) >= 1:
                # We have a restriction
                arg = args[0]
                if arg == "between":
                    first_v = self.eval_arg(args[1])
                    last_v = self.eval_arg(args[2])
                    if first_v < last_v:
                        indices = [
                            i
                            for i in range(l_values)
                            if values[i] >= first_v and values[i] <= last_v
                        ]
                    else:
                        indices = [
                            i
                            for i in range(l_values)
                            if values[i] >= last_v and values[i] <= first_v
                        ]
                elif arg == "in_between":
                    first_v = self.eval_arg(args[1])
                    last_v = self.eval_arg(args[2])
                    if first_v < last_v:
                        indices = [
                            i
                            for i in range(l_values)
                            if values[i] >= first_v + 1 and values[i] <= last_v - 1
                        ]
                    else:
                        indices = [
                            i
                            for i in range(l_values)
                            if values[i] >= last_v + 1 and values[i] <= first_v - 1
                        ]
                elif arg in ["below", "less_than", "before"]:
                    first_v = self.eval_arg(args[1])
                    indices = [i for i in range(l_values) if values[i] < first_v]
                elif arg in ["above", "greater_than", "after"]:
                    first_v = self.eval_arg(args[1])
                    indices = [i for i in range(l_values) if values[i] > first_v]
                else:  # must be 'at'
                    if arg == "at":  # equal
                        args = args[1:]
                    else:
                        log_warning("Missing 'at' in '%s'" % "".join(statement))
                    indices = []
                    for arg in args:
                        try:
                            # Explicitly not self.eval_arg(arg) -- we expect numbers of all kinds
                            farg = float(arg)  # this also matches integers...
                            i_v = [i for i in range(l_values) if values[i] == farg]
                            indices.extend(i_v)
                        except ValueError:
                            log_error(
                                f"{arg} not a number in '%s'" % "".join(statement)
                            )
            else:
                indices = values  # values should be indices
        else:
            indices = [0]
        return Utils.sort_i(Utils.unique(indices))

    def eval_predicate(self, function_tag: str, absent_predicate_value: bool) -> bool:
        """Whether a boolean control tag (skip_profile etc.) is set.

        Args:
            function_tag: The tag.
            absent_predicate_value: Its value when neither it nor no_<tag> is given.

        Returns:
            True if function_tag is bound, False if no_function_tag is, else absent_predicate_value.
        """
        # BUG if you have x and no_x, the final value depends on the order!
        # at the moment, specific directives from a sg_directive.txt file
        # dominate any default directive. first-come first-served.
        # This is not the same as set behavior.  and if there are two or more
        # specific statements, again, the first wins
        predicate = -1  # not assigned yet
        try:
            value = eval("self." + function_tag)  # pylint: disable=eval-used
        except Exception:
            value = absent_predicate_value  # default
        no_function_tag = self.no_prefix + function_tag
        for function in self.functions:
            fn = function[1]
            if fn == function_tag:
                if predicate == -1:
                    predicate = 1
                elif predicate == 0:
                    # DEBUG log_warning("Mixed predicate assertions for %s, assuming %d" % (function_tag,predicate))
                    pass
            elif fn == no_function_tag:
                if predicate == -1:
                    predicate = 0
                elif predicate == 1:
                    # DBEUG log_warning("Mixed predicate assertions for %s, assuming %d" % (function_tag,predicate))
                    pass
        if predicate == 1:
            return True
        elif predicate == 0:
            return False
        else:  # -1
            return value

    def suggest(self, suggestion: str) -> None:
        """Writes a suggested directive to the mission's suggestions file.

        Args:
            suggestion: The directive.
        """
        # TODO: Potential bug here - assume the reviewed have been added via eval
        if not self.reviewed:
            if self.dive_num:
                suggestion = "%d %s" % (self.dive_num, suggestion)
            log_info(f"SUGGESTION: {suggestion}", loc="parent")
            try:
                so = self.suggestions_filename.open("a")
                so.write(f"{suggestion}\n")
                so.close()
            except Exception:  # unable to open or close file?
                pass


def qc_log_start(file_name: str | pathlib.Path) -> None:
    """Starts the QC log file.

    Args:
        file_name: The file.
    """
    global f_qclog  # pylint: disable=global-statement
    f_qclog = pathlib.Path(file_name).open("wb")
    return


def qc_log_stop() -> None:
    """Stop QC logging file."""
    global f_qclog  # pylint: disable=global-statement
    if f_qclog:
        f_qclog.close()
        f_qclog = None
    return


def qc_log(value: object) -> None:
    """Adds to the QC log (if one is open).

    Args:
        value: What to record.
    """
    if f_qclog:
        log_info(value)
        pickle.dump(value, f_qclog)
    return


def smooth_legato_pressure(
    legato_pressure: npt.NDArray, legato_time: npt.NDArray, n_stddevs: float = 2.0, max_dz_dt: float = 0.5
) -> tuple[npt.NDArray, npt.NDArray]:
    """Replaces spikes in the Legato pressure signal with interpolated values.

    Some good points may be interpolated out.

    Args:
        legato_pressure: The pressure.
        legato_time: Its times.
        n_stddevs: Standard deviations from the trend that count as a spike.
        max_dz_dt: The largest believable rate of change.

    Returns:
        (pressure, interpolated points' indices - possibly empty).
    """
    # Compute dz/dt
    dzdt = np.diff(legato_pressure) / np.diff(legato_time)
    if max_dz_dt:
        dzdt_bad_pts = np.nonzero(np.abs(dzdt) > max_dz_dt)[0]
    else:
        dzdt_std_dev = np.std(dzdt)
        dzdt_bad_pts = np.nonzero(np.abs(dzdt) > dzdt_std_dev * n_stddevs)[0]

    if dzdt_bad_pts.size == 0:
        return (legato_pressure.copy(), np.array([], dtype=np.int64))

    # Mark points +-3 of the detected dz/dt spike as bad
    bad_points = []
    for pp in dzdt_bad_pts:
        for dd in range(-3, 3):
            if pp + dd >= 0 and pp + dd < len(legato_pressure):
                bad_points.append(pp + dd)
    bad_points = sorted(list(set(bad_points)))
    bad_points_reduced = list(bad_points)

    press = np.delete(legato_pressure.copy(), bad_points)
    lg_time = np.delete(legato_time.copy(), bad_points)
    f = interp1d(
        lg_time,
        press,
        bounds_error=False,
        fill_value="extrapolate",
    )

    smoothed_press = legato_pressure.copy()
    final_bad_points = []

    # Since the spikes are "big", we now filter out anything that is less then 2.0 dbar
    # difference between the interpolated value and the observed value
    for pp in bad_points:
        if np.abs(smoothed_press[pp] - f(legato_time[pp])) > 2.0:
            smoothed_press[pp] = f(legato_time[pp])
            final_bad_points.append(pp)
        else:
            # Remove the now good point, and regenerate the interp function
            # This has a small improvement in resulting interpolation
            bad_points_reduced.remove(pp)
            press = np.delete(legato_pressure.copy(), bad_points_reduced)
            lg_time = np.delete(legato_time.copy(), bad_points_reduced)
            f = interp1d(
                lg_time,
                press,
                bounds_error=False,
                fill_value="extrapolate",
            )

    return (smoothed_press, np.array(final_bad_points, dtype=np.int64))


# QC pickle and plotting support
qc_log_type = collections.namedtuple("qc_log_type", ["qc_str", "qc_type", "qc_points"])


def load_qc_pickl(qc_file: str | pathlib.Path) -> list | None:
    """Reads a QC log pickle (qc_log_start/qc_log).

    Args:
        qc_file: The pickle.

    Returns:
        Its qc_log_type entries, or None if it can't be opened.
    """
    try:
        fi = pathlib.Path(qc_file).open("rb")
    except Exception:
        return None

    ret_list = []
    while True:
        try:
            x = pickle.load(fi)
        except EOFError:
            break
        ret_list.append(qc_log_type(*x))
    return ret_list


def qc_log_list_from_history(nci: netCDF4.Dataset) -> list:
    """Rebuilds the QC log (the pickle's entries) from a netCDF file's history attribute.

    Args:
        nci: The open netCDF file.

    Returns:
        The qc_log_type entries.
    """
    ret_list = []
    if not hasattr(nci, "history"):
        return ret_list

    # Looking for lines of the form
    # 'INFO: QC.py(247): Changed (4/614) 608:611 to QC_INTERPOLATED because changed corrected temp implies changed corrected salinity',
    qc_log_pattern = r".*Changed \((?P<chg_pts>\d*?)/(?P<tot_pts>\d*?)\)(?P<pt_rng>.*?) to (?P<qc_type>.*?) because (?P<qc_reason>.*?)$"

    line_count = 0
    for ll in nci.history.splitlines():
        line_count += 1
        try:
            values = re.search(qc_log_pattern, ll)
            if values:
                v = values.groupdict()
                pts = np.array([], np.int32)
                for r in v["pt_rng"].split():
                    if r.find(":") > -1:
                        start, end = r.split(":")
                        start = int(start) - 1
                        end = int(end)
                    elif "..." in r:
                        log_warning(
                            f"Truncated history line {line_count}:({ll}) - some QC data missing"
                        )
                        continue
                    else:
                        start = int(r) - 1
                        end = start + 1
                    pts = np.append(pts, np.arange(start, end))
                qc_type = qc_rev_name_d[v["qc_type"]]
                ret_list.append(qc_log_type(v["qc_reason"], qc_type, pts))
        except Exception:
            log_error(f"Could not process history line {line_count} ({ll})", "exc")
    return ret_list


# These classification lists tailored to the ctd correction plot
# Note: these could be further reduced with more conversions to regex,
# but left this way for now for clarity
temp_qc_list = [
    "raw temperature spikes",
    "raw temperature noise spikes",
    "temperature spikes",
    "temperature noise spikes",
    "legato temp inherit non-QC_GOOD",
    "changed legato temp implies changed legato corrected temp",
]
cond_qc_list = [
    "stalls avoid thermal-inertia salinity correction",
    "conductivity spikes",
    "raw conductivity spikes",
    "conductivity noise spikes",
    "raw conductivity noise spikes",
    "slow apogee CT flow",
    "changed raw temp implies changed raw salinity",
    "changed raw cond implies changed raw salinity",
    "bad corrected temperature and conductivity suggests bad salinity",
    "during VBD bleed",
    "CT out of water",
    "TS bad extrapolation",
    "changed corrected temp implies changed corrected salinity",
    "changed corrected cond implies changed corrected salinity",
    "changed corr legato temp implies changed corr legato salinity",
    "changed corr legato temp implies changed corr legato conductivity",
    "changed legato cond implies changed legato corrected cond",
    "changed legato salinity implies changed legato corrected salinity",
    "end of climb",
    "raw salinity below bound",
    "raw salinity exceeds bound",
    "salinity below bound",
    "salinity exceeds bound",
    "bad salinity indicates conductivity issues",
    "bad raw salinity indicates raw conductivity issues",
    "stuck on the bottom",
    r"uncorrectable [-+]?(?:\d*\.*\d+)m conductivity bubble on dive",
    r"uncorrectable [-+]?(?:\d*\.*\d+)m raw conductivity bubble on dive",
    r"uncorrectable [-+]?(?:\d*\.*\d+)m conductivity bubble on climb",
    r"uncorrectable [-+]?(?:\d*\.*\d+)m raw conductivity bubble on climb",
    "raw legato salinity below bound",
    "bad raw legato salinity indicates raw legato conductivity issues",
    "conductivity anomaly",
]
skip_qc_list = [
    "changed corrected salin implies changed speed",
    "bad interpolation anchors",
    "changed corrected temp implies changed speed",
    "changed temperature implies changed aa4831 oxygen",
    "changed salinity implies changed aa4831 oxygen",
    "despiked pressure",
    "bad aa4831 oyxgen",
    "unsampled temperature",
    "unsampled conductivity",
    "unsampled optode oyxgen",
    "Legato interpolated",
    "Legato unsampled",
]


def check_in_list(qc_str: str, qc_list: list[str]) -> bool:
    """Whether a QC reason matches any pattern in a list.

    Args:
        qc_str: The reason.
        qc_list: The patterns (re.match).

    Returns:
        Whether one matches.
    """
    for skip_qc in qc_list:  # noqa: SIM110
        if re.match(skip_qc, qc_str):
            return True
    return False


def qc_list_to_points_list(qc_log_list: list, max_points: int, is_temp: bool) -> tuple[list[list[str]], set[int]]:
    """Breaks a QC log out into parallel lists of reasons per point, for plot hovertips.

    Args:
        qc_log_list: The QC log entries.
        max_points: The number of points.
        is_temp: Temperature reasons (else conductivity).

    Returns:
        (one list of reason strings per entry, the points that have any).
    """
    ret_list = []
    qc_pts = set()
    for _ in range(len(qc_log_list)):
        ret_list.append(["" for ii in range(max_points)])
    for jj, qc_log_line in enumerate(qc_log_list):
        (qc_str, qc_type, qc_points) = qc_log_line

        if check_in_list(qc_str, skip_qc_list):
            continue

        if not check_in_list(qc_str, temp_qc_list) and not check_in_list(
            qc_str, cond_qc_list
        ):
            log_warning(f"Unclassified qc_str {qc_str}")
            continue

        if is_temp and not check_in_list(qc_str, temp_qc_list):
            continue

        if not is_temp and not check_in_list(qc_str, cond_qc_list):
            continue

        for ii in qc_points:
            qc_pts.add(ii)
            qc_t = int(qc_type)
            if qc_t in qc_name_d:  # noqa: SIM401
                qc_type_name = qc_name_d[qc_t]
            else:
                qc_type_name = ""
            ret_list[jj][ii] = f"{qc_str}:{qc_type_name}<br>"

    return ret_list, qc_pts


def qc_to_str(qc_var: npt.NDArray, add_str: str | None = None) -> list[str]:
    """The QC names for a QC vector.

    Args:
        qc_var: The QC vector.
        add_str: Appended to each name, or None.

    Returns:
        One name per value.
    """
    ret_list = []
    for ii in range(qc_var.size):
        ret_list.append(f"{qc_name_d[qc_var[ii]]}{add_str if add_str else ''}")
    return ret_list
