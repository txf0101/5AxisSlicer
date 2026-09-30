"""Independent physical section witnesses, not only curve-center agreement."""
from dataclasses import replace
import math

import numpy as np
import pytest

from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.simulation.curved_deposit import curved_deposit_cells
from five_axis_slicer.simulation.deposition_curve import CurveResolutionError, DepositionCurveSampler


def _sampler():
    machine = own_ac_profile()
    return DepositionCurveSampler(replace(machine, joints=tuple(replace(j,
        rotation_center_mm=(0, 0, 0), soft_limit_min=None, soft_limit_max=None)
        for j in machine.joints)), 3)


def _check_bound(cells, evaluate):
    assert cells[0].lo == 0 and cells[-1].hi == 1
    assert all(a.hi == b.lo for a, b in zip(cells[:-1], cells[1:]))
    for cell in cells:
        sweep = cell.sweep
        chord = np.array(sweep.end_mm)-np.array(sweep.start_mm)
        tangent = chord/np.linalg.norm(chord)
        normals = [np.array(sweep.start_normal), np.array(sweep.end_normal)]
        laterals = [np.cross(n, tangent)/np.linalg.norm(np.cross(n, tangent)) for n in normals]
        correction = sweep.nominal_width_adjustment()
        a = [(sweep.start_width_mm+correction-sweep.start_height_mm)/2,
             (sweep.end_width_mm+correction-sweep.end_height_mm)/2]
        r = [sweep.start_height_mm/2, sweep.end_height_mm/2]
        for t in (0, 0.2, 0.5, 0.8, 1):
            u = (1-t)*cell.lo+t*cell.hi
            center, lateral, normal, half_width, radius = evaluate(u)
            for sign, low in ((1, -math.pi/2), (-1, math.pi/2)):
                for phi in np.linspace(low, low+math.pi, 9):
                    true = center+(sign*half_width+radius*math.cos(phi))*lateral+radius*math.sin(phi)*normal
                    endpoints = [np.array(c)+(sign*a[i]+r[i]*math.cos(phi))*laterals[i]
                        +r[i]*math.sin(phi)*normals[i] for i, c in enumerate((sweep.start_mm, sweep.end_mm))]
                    approximate = (1-t)*endpoints[0]+t*endpoints[1]
                    assert np.linalg.norm(true-approximate) <= cell.geometry_error_mm+1e-9


@pytest.mark.parametrize('angle', [math.pi/2, 4*math.pi])
def test_rotary_section_bound_and_uniform_command_material(angle):
    radius, width, height = 20, 0.5, 0.2
    material = radius*angle*(width*height-(1-math.pi/4)*height*height)
    start = dict(X=radius, Y=0, Z=3+height/2, A=0, C=0)
    cells = curved_deposit_cells(_sampler(), start, {**start, 'C': angle},
                                (width, width), (height, height), material, geometry_tolerance_mm=0.005)
    assert sum(c.sweep.nominal_material_mm3 for c in cells) == pytest.approx(material, abs=1e-9)
    assert all(c.geometry_error_mm <= 0.005 for c in cells)
    def physical(u):
        lateral = np.array((math.cos(angle*u), -math.sin(angle*u), 0))
        return radius*lateral, lateral, np.array((0, 0, 1)), (width-height)/2, height/2
    _check_bound(cells, physical)


def test_variable_height_and_flow_width_are_bounded_along_translation():
    start = dict(X=0, Y=0, Z=3.1, A=0, C=0)
    end = {**start, 'X': 10, 'Z': 3.3}
    material = 8.0
    cells = curved_deposit_cells(_sampler(), start, end, (0.8, 0.8), (0.2, 0.6),
                                material, geometry_tolerance_mm=0.01)
    def physical(u):
        h = 0.2+0.4*u
        half_width = material/(2*h*10)-math.pi*h/8
        return np.array((10*u, 0, 0)), np.array((0, 1, 0)), np.array((0, 0, 1)), half_width, h/2
    _check_bound(cells, physical)


@pytest.mark.parametrize('mode', ['insufficient_material', 'no_projection', 'budget'])
def test_uncertifiable_flow_or_curve_does_not_return_a_qualified_cell(mode):
    start = dict(X=0, Y=0, Z=3.1, A=0, C=0)
    end, material = {**start, 'X': 10}, 0.001 if mode == 'insufficient_material' else 1
    if mode == 'no_projection':
        end = {**start, 'Z': 4}
    if mode == 'budget':
        start = {**start, 'X': 20}
        end = {**start, 'C': math.pi}
    with pytest.raises(CurveResolutionError, match='budget exhausted'):
        curved_deposit_cells(_sampler(), start, end, (0.5, 0.5), (0.2, 0.2), material, max_cells=4)
