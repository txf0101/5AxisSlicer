"""Generated-path inverse kinematics and machine-axis trajectory contracts."""

from .singularity import (
    SingularityMitigationConfig,
    apply_singularity_mitigation,
    solve_xyzac_trajectory_with_singularity_mitigation,
    subdivide_xyzac_large_rotary_steps,
)
from .xyzac import (
    MachineAxisSample,
    MachineAxisTrajectory,
    XYZACInverseKinematicsError,
    solve_xyzac_trajectory,
)
from .rotary import solve_prescribed_rotary_trajectory

__all__ = [
    "MachineAxisSample",
    "MachineAxisTrajectory",
    "SingularityMitigationConfig",
    "XYZACInverseKinematicsError",
    "apply_singularity_mitigation",
    "solve_xyzac_trajectory",
    "solve_xyzac_trajectory_with_singularity_mitigation",
    "solve_prescribed_rotary_trajectory",
    "subdivide_xyzac_large_rotary_steps",
]
