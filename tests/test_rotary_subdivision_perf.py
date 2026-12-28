"""Correctness and O(N) performance tests for rotary jump subdivision."""

from __future__ import annotations

import re
import time

import pytest

from five_axis_slicer.simulation.path_advisor import apply_rotary_jump_subdivision

_E_RE = re.compile(r"E([+-]?\d+(?:\.\d+)?)")
_Z_RE = re.compile(r"Z([+-]?\d+(?:\.\d+)?)")


def test_subdivide_sparse_modal_z_f_packed_tokens_and_e_conservation() -> None:
    gcode = "\n".join(
        [
            "G21",
            "G90",
            "M83",
            "G1 X0.0 Y0.0 Z2.0 A0.0 B0.0 C0.0 F1500.0",
            "G1 X10.0 Y0.0 C30.0 E0.900000 F1500.0 ; jump with comment",
            "G1 X10Y20C60 E0.600000",
            "G1 X20.0 Y20.0 Z5.0 C60.0 E0.200000",
        ]
    )
    repaired, n_sub = apply_rotary_jump_subdivision(gcode, max_rotary_step_deg=10.0)
    assert n_sub == 2

    lines = repaired.splitlines()
    comment_lines = [ln for ln in lines if "jump with comment" in ln]
    assert len(comment_lines) == 1
    assert "C10.0000" in comment_lines[0]
    assert "F1500.0" in comment_lines[0]

    # Sum of extruded E across subdivided moves matches original 0.9 + 0.6 + 0.2 = 1.7.
    e_total = sum(float(m.group(1)) for ln in lines if (m := _E_RE.search(ln)) is not None)
    assert e_total == pytest.approx(1.7, abs=1e-5)

    # First subdivided move after X10Y20C60 preserves modal X/Y/Z and splits C=30->60 into 3 steps.
    packed_sub = [ln for ln in lines if "C40.0000" in ln or "C50.0000" in ln or "C60.0000" in ln]
    assert any("C40.0000" in ln and "Y6.6667" in ln for ln in packed_sub)
    assert any("C50.0000" in ln and "Y13.3333" in ln for ln in packed_sub)
    assert all((zm := _Z_RE.search(ln)) is None or float(zm.group(1)) == 5.0 for ln in packed_sub)
    # Non-jumped final move preserves Z5.0 and F1500 modal state without false subdivision.
    assert any("Z5.0" in ln and "E0.200000" in ln for ln in lines)


def test_subdivide_large_sparse_modal_file_runs_linear_time() -> None:
    # 100,000 lines where F appears only on line 1 and every 50th line has a 30-degree C jump.
    rows = ["M83", "G1 X0.0 Y0.0 Z0.2 A0.0 B0.0 C0.0 F1800.0"]
    c_val = 0.0
    for i in range(1, 100_000):
        if i % 50 == 0:
            c_val += 30.0
            rows.append(f"G1 X{i * 0.01:.2f} Y0.0 C{c_val:.1f} E0.030000")
        else:
            rows.append(f"G1 X{i * 0.01:.2f} Y0.0 E0.010000")
    gcode = "\n".join(rows)
    expected_jumps = sum(1 for i in range(1, 100_000) if i % 50 == 0)

    t0 = time.perf_counter()
    repaired, n_sub = apply_rotary_jump_subdivision(gcode, max_rotary_step_deg=10.0)
    elapsed = time.perf_counter() - t0

    assert n_sub == expected_jumps
    assert elapsed < 3.0, f"Expected linear-time < 3.0s, took {elapsed:.2f}s"
    assert len(repaired) > len(gcode)
