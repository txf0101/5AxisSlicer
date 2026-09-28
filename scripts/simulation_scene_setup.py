"""Build a qualified reference scene and record reversible single-axis trial poses.

Example: set PYTHONPATH=src, then run this script with --step, --config,
--scene-output and --trial-output. Angles in the config are radians.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from five_axis_slicer.manufacturing.machine import GENERIC_XYZAC_REFERENCE
from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.simulation.assets import (
    bind_instances,
    import_step_scene,
    load_scene,
    save_scene,
)
from five_axis_slicer.simulation.kinematics import evaluate_scene_pose, trial_jog


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--step", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--scene-output", type=Path, required=True)
    parser.add_argument("--trial-output", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    profiles = {item.profile_id: item for item in (own_ac_profile(), GENERIC_XYZAC_REFERENCE)}
    profile = profiles[config["profile_id"]]
    scene = import_step_scene(
        args.step, scene_id=config["scene_id"],
        machine_profile_id=profile.profile_id, root_link_id=profile.root_link_id,
    )
    reference = {key: float(value) for key, value in config["reference_positions"].items()}
    assignments = {
        item["instance_id"]: (item["link_id"], item["role"])
        for item in config["bindings"]
    }
    if len(assignments) != len(config["bindings"]):
        raise ValueError("duplicate instance binding")
    scene = bind_instances(
        scene, profile, assignments, reference, basis="nominal_unverified"
    )
    save_scene(args.scene_output, scene)
    reopened = load_scene(args.scene_output)
    if reopened.fingerprint != scene.fingerprint:
        raise RuntimeError("saved scene changed on reload")

    selected = tuple(assignments)
    home = evaluate_scene_pose(reopened, profile, reference)
    trials: list[dict[str, object]] = []
    for joint_id, magnitude in config["trial_jogs"].items():
        for direction in (-1, 1):
            delta = direction * float(magnitude)
            pose = trial_jog(reopened, profile, reference, joint_id, delta)
            trials.append({
                "joint_id": joint_id,
                "delta_internal_mm_or_rad": delta,
                "joint_positions": dict(pose.joint_positions),
                "part_origins_machine_mm": {
                    instance_id: list(pose.instance_transforms[instance_id].transform_point((0, 0, 0)))
                    for instance_id in selected
                },
                "part_transforms_machine": {
                    instance_id: pose.instance_transforms[instance_id].to_json()
                    for instance_id in selected
                },
                "tcp_machine_mm": (
                    list(pose.tcp_transform.transform_point((0, 0, 0)))
                    if pose.tcp_transform is not None else None
                ),
            })
    output = {
        "scene_sha256": reopened.fingerprint,
        "profile_id": profile.profile_id,
        "reference_only": profile.reference_only,
        "setup_basis": reopened.setup_basis,
        "tcp_basis": reopened.tcp_basis,
        "registration_basis": "identity_unverified",
        "total_instances": len(reopened.instances),
        "bound_instances": len(selected),
        "unbound_instances": len(reopened.instances) - len(selected),
        "bound_selectors": {
            item.instance_id: item.source_selector
            for item in reopened.instances if item.instance_id in assignments
        },
        "home_part_origins_machine_mm": {
            instance_id: list(home.instance_transforms[instance_id].transform_point((0, 0, 0)))
            for instance_id in selected
        },
        "trials": trials,
        "qualification": "reference_geometry_only; no real-machine calibration or collision result",
    }
    args.trial_output.parent.mkdir(parents=True, exist_ok=True)
    args.trial_output.write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({key: output[key] for key in (
        "scene_sha256", "total_instances", "bound_instances", "unbound_instances"
    )}, ensure_ascii=False))


if __name__ == "__main__":
    main()
