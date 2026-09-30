"""Analytic rotary witnesses and independent matrix checks of curve bounds."""
from dataclasses import replace
import math

import numpy as np
import pytest

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.simulation.deposition_curve import (
    CurveResolutionError, DepositionCurveSampler,
)


def _zero_centers():
    machine = own_ac_profile()
    # The analytic witness permits multiple revolutions without changing production limits.
    return replace(machine, joints=tuple(replace(j, rotation_center_mm=(0, 0, 0),
                                                soft_limit_min=None, soft_limit_max=None)
                                         for j in machine.joints))


def _verify(trace, evaluator):
    assert trace.knots[0].u == 0 and trace.knots[-1].u == 1
    assert len(trace.knots) == len(trace.intervals) + 1
    for a, b, cell in zip(trace.knots[:-1], trace.knots[1:], trace.intervals, strict=True):
        assert (a.u, b.u) == (cell.lo, cell.hi)
        for t in (0, 0.17, 0.5, 0.83, 1):
            u = (1-t)*a.u+t*b.u
            center, normal = evaluator(u)
            assert np.linalg.norm(center-((1-t)*np.array(a.center_mm)+t*np.array(b.center_mm))) <= cell.center_error_mm+1e-10
            assert np.linalg.norm(normal-((1-t)*np.array(a.normal)+t*np.array(b.normal))) <= cell.normal_error+1e-10


def test_two_revolutions_cannot_hide_behind_coincident_end_and_midpoints():
    sampler = DepositionCurveSampler(_zero_centers(), 3)
    a = dict(X=20, Y=0, Z=3.2, A=0, C=0)
    b = {**a, 'C': 4*math.pi}
    trace = sampler.sample(a, b, (0.4, 0.4), normal_tolerance=0.01)
    assert len(trace.intervals) > 100
    _verify(trace, lambda u: (np.array((20*math.cos(4*math.pi*u), -20*math.sin(4*math.pi*u), 0)),
                              np.array((0, 0, 1))))
    assert any(k.center_mm[0] < -19.99 for k in trace.knots)
    with pytest.raises(CurveResolutionError, match='budget exhausted'):
        sampler.sample(a, b, (0.4, 0.4), max_intervals=1)


def test_translation_and_height_change_need_no_curvature_subdivision():
    sampler = DepositionCurveSampler(_zero_centers(), 3)
    trace = sampler.sample(dict(X=1, Y=2, Z=7), dict(X=11, Y=-4, Z=10), (0.2, 0.6))
    assert len(trace.intervals) == 1
    _verify(trace, lambda u: (np.array((1+10*u, 2-6*u, 3.9+2.8*u)), np.array((0, 0, 1))))


def test_tool_rotary_chain_keeps_its_physical_axis_offset():
    machine = _zero_centers()
    joints = tuple(replace(j, parent_link_id='tool', motion_side='tool',
                          rotation_center_mm=(2, 0, 0),
                          T_parent_from_child_zero=replace(j.T_parent_from_child_zero,
                                                           target_frame='tool'))
                   if j.joint_id == 'C' else j for j in machine.joints)
    machine = replace(machine, joints=joints, tool_link_id='c_table', workpiece_link_id='a_cradle')
    sampler = DepositionCurveSampler(machine, 3)
    trace = sampler.sample(dict(X=0, Y=0, Z=3.2, A=0, C=0),
                           dict(X=0, Y=0, Z=3.2, A=0, C=math.pi), (0.4, 0.4))
    _verify(trace, lambda u: (np.array((2-2*math.cos(math.pi*u), -2*math.sin(math.pi*u), 0)),
                              np.array((0, 0, 1))))


def test_simultaneous_translation_and_two_rotations_have_cross_terms():
    sampler = DepositionCurveSampler(_zero_centers(), 3)
    start = dict(X=11, Y=7, Z=21, A=-0.3, C=0.2)
    end = dict(X=13, Y=-5, Z=12, A=0.8, C=1.4)
    trace = sampler.sample(start, end, (0.2, 0.6), center_tolerance_mm=0.003,
                           normal_tolerance=0.001)
    def analytic(u):
        a, c = -0.3+1.1*u, 0.2+1.2*u
        x, y, z = 11+2*u, 7-12*u, 17.9-9.2*u
        ya, za = y*math.cos(a)+z*math.sin(a), -y*math.sin(a)+z*math.cos(a)
        return (np.array((x*math.cos(c)+ya*math.sin(c), -x*math.sin(c)+ya*math.cos(c), za)),
                np.array((math.sin(a)*math.sin(c), math.sin(a)*math.cos(c), math.cos(a))))
    _verify(trace, analytic)


def test_nonzero_centers_offsets_and_zero_frame_rotations():
    machine = _zero_centers()
    joints = []
    for i, j in enumerate(machine.joints):
        angle = 0.07*(i+1)
        rotation = ((math.cos(angle), -math.sin(angle), 0),
                    (math.sin(angle), math.cos(angle), 0), (0, 0, 1))
        fixed = RigidTransform.from_rotation_translation(rotation, (i, -i/2, 2),
                    source_frame=j.child_link_id, target_frame=j.parent_link_id)
        joints.append(replace(j, rotation_center_mm=(2, -3, 4), zero_offset=0.03*(i+1),
                              T_parent_from_child_zero=fixed))
    machine = replace(machine, joints=tuple(joints))
    sampler = DepositionCurveSampler(machine, 3)
    start = dict(X=11, Y=7, Z=21, A=-0.3, C=0.2)
    end = dict(X=13, Y=-5, Z=12, A=0.8, C=1.4)
    trace = sampler.sample(start, end, (0.2, 0.6), center_tolerance_mm=0.003)
    def matrices(u):
        # NumPy Rodrigues and matrix inversion, independent of MachineProfile FK.
        transforms = {machine.root_link_id: np.eye(4)}
        for j in machine.joints:
            q = start[j.joint_id]+u*(end[j.joint_id]-start[j.joint_id])+j.zero_offset
            axis, center = np.array(j.axis_direction), np.array(j.rotation_center_mm)
            move = np.eye(4)
            if j.joint_type == 'linear':
                move[:3, 3] = axis*q
            else:
                x, y, z = axis
                cross = np.array(((0, -z, y), (z, 0, -x), (-y, x, 0)))
                move[:3, :3] = np.eye(3)+math.sin(q)*cross+(1-math.cos(q))*(cross@cross)
                move[:3, 3] = center-move[:3, :3]@center
            transforms[j.child_link_id] = transforms[j.parent_link_id]@move@np.array(j.T_parent_from_child_zero.matrix)
        relative = np.linalg.inv(transforms[machine.workpiece_link_id])@transforms[machine.tool_link_id]
        p = relative@np.array((0, 0, -3-(0.2+0.4*u)/2, 1))
        return p[:3], relative[:3, 2]
    _verify(trace, matrices)


@pytest.mark.parametrize('options', [{'center_tolerance_mm': 0}, {'max_intervals': True},
                                    {'max_intervals': 0}, {'normal_tolerance': float('nan')}])
def test_invalid_resolution_rejected(options):
    with pytest.raises(ValueError):
        DepositionCurveSampler(_zero_centers(), 3).sample({}, {}, (0.2, 0.2), **options)
