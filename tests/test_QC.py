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

"""QC: QC tag encoding, manual QC, the ARGO checks' empty inputs and directive ranges."""

from pathlib import Path

import numpy as np
import pytest

import QC


@pytest.mark.parametrize("value", [3, 3.0])
def test_decode_qc_numbers_unchanged(value: float) -> None:
    """Numbers are already decoded."""
    assert QC.decode_qc(value) == value


def test_decode_qc_scalars() -> None:
    """A numpy number becomes a float; a character is decoded."""
    assert QC.decode_qc(np.float64(4)) == 4.0
    assert QC.decode_qc("4") == 4.0


def test_decode_qc_arrays() -> None:
    """A numeric array comes back as itself; str and bytes characters are decoded."""
    numbers = np.array([1.0, 4.0])
    assert QC.decode_qc(numbers) is numbers
    np.testing.assert_array_equal(QC.decode_qc(np.array(["1", "4"])), [1.0, 4.0])
    np.testing.assert_array_equal(
        QC.decode_qc(np.array([b"1", b"4"], dtype="S1")), [1.0, 4.0]
    )


def test_encode_qc_round_trip() -> None:
    """Encoding (nc_qc_type "Q") gives characters, which decode back; a str is left as it is."""
    assert QC.nc_qc_type == "Q"
    encoded = QC.encode_qc(np.array([1.0, 4.0, 8.0]))
    assert encoded == "148"
    assert QC.encode_qc(4) == "4"
    assert QC.encode_qc("148") == "148"
    np.testing.assert_array_equal(QC.decode_qc(np.array(list("148"))), [1.0, 4.0, 8.0])


def test_manual_qc_rejects_a_predicate(tmp_path: Path) -> None:
    """A predicate selects no points, so manual_qc says so instead of treating True/False as indices."""
    directives = QC.ProfileDirectives(tmp_path, 1)
    with pytest.raises(TypeError, match="skip_profile"):
        QC.manual_qc(
            directives,
            "skip_profile",
            "x",
            QC.QC_BAD,
            QC.initialize_qc(5),
            "temperature",
        )


def test_directive_range_before_data_points_set(tmp_path: Path) -> None:
    """A range with no location uses data_points: none until MakeDiveProfiles sets them, not AttributeError."""
    directives = QC.ProfileDirectives(tmp_path, 1)
    directives.parse_string("1 bad_temperature between 2 3")
    assert directives.eval_function("bad_temperature") == []
    directives.data_points = [1, 2, 3, 4, 5]
    assert directives.eval_function("bad_temperature") == [
        1,
        2,
    ]  # indices of the values 2 and 3


def test_suggest_until_reviewed(tmp_path: Path) -> None:
    """Suggestions are written until the dive is marked reviewed."""
    directives = QC.ProfileDirectives(tmp_path, 7)
    directives.suggest("bad_salinity data_points at 3")
    directives.reviewed = True
    directives.suggest("bad_salinity data_points at 4")
    assert (
        tmp_path / "sg_directives_suggestions.txt"
    ).read_text() == "7 bad_salinity data_points at 3\n"


def _calib_consts() -> dict[str, str | int | float]:
    return {
        "QC_temp_min": -2.5,
        "QC_temp_max": 43.0,
        "QC_temp_spike_depth": 500.0,
        "QC_temp_spike_shallow": 0.05,
        "QC_temp_spike_deep": 0.01,
        "QC_cond_spike_depth": 500.0,
        "QC_cond_spike_shallow": 0.006,
        "QC_cond_spike_deep": 0.001,
        "QC_salin_min": 19.0,
        "QC_salin_max": 45.0,
        "QC_high_freq_noise": 15,
    }


def test_qc_checks_salinity_only() -> None:
    """[] for temperature and conductivity checks salinity alone, updating its tags in place."""
    depth = np.linspace(1.0, 100.0, 10)
    salin = np.full(10, 33.0)
    salin[4] = 60.0  # out of bounds
    salin_qc = QC.initialize_qc(10, QC.QC_GOOD)
    temp_qc, cond_qc, out_qc = QC.qc_checks(
        [],
        [],
        [],
        [],
        salin,
        salin_qc,
        depth,
        _calib_consts(),
        QC.QC_BAD,
        QC.QC_NO_CHANGE,
    )
    assert out_qc is salin_qc
    assert salin_qc[4] == QC.QC_BAD
    assert len(temp_qc) == 0 and len(cond_qc) == 0


def test_qc_checks_noise_filter_window_from_calib_consts() -> None:
    """The scicon noise filter's window comes from QC_high_freq_noise (a float from sg_calib_constants)."""
    n = 40
    depth = np.linspace(1.0, 200.0, n)
    temp = np.linspace(10.0, 5.0, n)
    cond = np.linspace(4.0, 3.5, n)
    salin = np.full(n, 33.0)
    consts = _calib_consts()
    consts["QC_high_freq_noise"] = 15.0
    temp_qc, _, _ = QC.qc_checks(
        temp,
        QC.initialize_qc(n, QC.QC_GOOD),
        cond,
        QC.initialize_qc(n, QC.QC_GOOD),
        salin,
        QC.initialize_qc(n, QC.QC_GOOD),
        depth,
        consts,
        QC.QC_BAD,
        QC.QC_NO_CHANGE,
        perform_scicon_noise_filter=True,
    )
    assert np.all(temp_qc == QC.QC_GOOD)
