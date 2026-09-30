"""Projection-speed enclosure checked against independent physical derivatives."""
from dataclasses import replace
import math

import numpy as np
import pytest

from five_axis_slicer.simulation.deposition_curve import DepositionCurveSampler
from test_simulation_deposition_curve import _zero_centers


def test_fixed_nonzero_rotary_pose_has_constant_projection_with_changing_height():
    sampler = DepositionCurveSampler(_zero_centers(), 3)
    start = dict(X=1, Y=2, Z=7, A=0.6, C=-0.7)
    end = dict(X=11, Y=-4, Z=10, A=0.6, C=-0.7)
    curve = sampler.certify_interval(start, end, (0.2, 0.6), 0.17, 0.83)
    cell = curve.intervals[0]
    # A rigid workpiece rotation preserves the projected length of (10,-6,3).
    # The height change is normal to the section and contributes no projection.
    expected = math.hypot(10, 6)
    assert cell.projection_speed_bounds_mm[0] <= expected <= cell.projection_speed_bounds_mm[1]
    assert cell.projection_speed_bounds_mm[1]-cell.projection_speed_bounds_mm[0] < 1e-8
    assert cell.center_error_mm == cell.normal_error == 0
    assert cell.lateral_error_bound == 1e-10


def test_small_nonzero_rotation_retains_curvature_bound():
    sampler = DepositionCurveSampler(_zero_centers(), 3)
    start = dict(X=20, Y=0, Z=3.1, A=0, C=0)
    end = {**start, 'C': 1e-8}
    cell = sampler.certify_interval(start, end, (0.2, 0.2), 0, 1).intervals[0]
    assert cell.center_error_mm > 0


def test_circle_projection_speed_enclosure_converges_quadratically():
    sampler = DepositionCurveSampler(_zero_centers(), 3)
    start = dict(X=20, Y=0, Z=3.1, A=0, C=0)
    end = {**start, 'C': math.pi/2}
    previous = None
    for width in (0.125, 0.0625, 0.03125):
        cell = sampler.certify_interval(start, end, (0.2, 0.2), 0.5-width/2, 0.5+width/2).intervals[0]
        low, high = cell.projection_speed_bounds_mm
        assert low <= 10*math.pi <= high
        span = high-low
        if previous is not None:
            assert span < previous*0.3
        previous = span


def test_mixed_linear_and_two_rotary_axes_projection_speed_bound():
    sampler = DepositionCurveSampler(_zero_centers(), 3)
    start = dict(X=11, Y=7, Z=21, A=-0.3, C=0.2)
    end = dict(X=13, Y=-5, Z=12, A=0.8, C=1.4)
    def physical(u):
        a, c = -0.3+1.1*u, 0.2+1.2*u
        x, y, z = 11+2*u, 7-12*u, 17.9-9.2*u
        ya, za = y*math.cos(a)+z*math.sin(a), -y*math.sin(a)+z*math.cos(a)
        dya = -12*math.cos(a)-9.2*math.sin(a)+1.1*za
        dza = 12*math.sin(a)-9.2*math.cos(a)-1.1*ya
        derivative = np.array((2*math.cos(c)+dya*math.sin(c)+1.2*(-x*math.sin(c)+ya*math.cos(c)),
            -2*math.sin(c)+dya*math.cos(c)-1.2*(x*math.cos(c)+ya*math.sin(c)), dza))
        normal = np.array((math.sin(a)*math.sin(c), math.sin(a)*math.cos(c), math.cos(a)))
        cross = np.cross(normal, derivative)
        speed = float(np.linalg.norm(cross))
        return speed, cross/speed
    for lo in np.linspace(0, 0.98, 20):
        hi = float(lo)+0.02
        curve = sampler.certify_interval(start, end, (0.2, 0.6), float(lo), hi)
        cell = curve.intervals[0]
        bounds = cell.projection_speed_bounds_mm
        assert bounds is not None
        assert cell.lateral_error_bound is not None
        chord = np.array(curve.knots[1].center_mm)-np.array(curve.knots[0].center_mm)
        lateral = [np.cross(k.normal, chord)/np.linalg.norm(np.cross(k.normal, chord)) for k in curve.knots]
        for u in np.linspace(lo, hi, 11):
            speed, actual = physical(u)
            assert bounds[0] <= speed <= bounds[1]
            t = (u-lo)/(hi-lo)
            assert np.linalg.norm(actual-((1-t)*lateral[0]+t*lateral[1])) <= cell.lateral_error_bound


def test_import_tolerance_does_not_qualify_nonunit_axis_derivative_bounds():
    machine = _zero_centers()
    machine = replace(machine, joints=tuple(replace(j, axis_direction=(0, 0, 1+5e-8))
        if j.joint_id == 'C' else j for j in machine.joints))
    machine.validate()
    with pytest.raises(ValueError, match='unit joint axes'):
        DepositionCurveSampler(machine, 3)
