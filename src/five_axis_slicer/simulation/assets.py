"""STEP assembly and STL scene inputs with explicit source identity and units."""

from __future__ import annotations

import hashlib
import json
import struct
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.coordinates import Matrix4
from ..manufacturing.machine import MachineProfile
from ..step_loader import _first_ascii
from ..step_reader import read_root_shape
from .contracts import SceneAsset, SceneInstance, SimulationScene


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class StepAssemblyInspection:
    source_sha256: str
    unit: str
    selectors: tuple[str, ...]
    names: tuple[str, ...]
    warnings: tuple[str, ...]
    occurrence_matrices: tuple[Matrix4 | None, ...]


def inspect_step_assembly(path: str | Path) -> StepAssemblyInspection:
    source = Path(path).resolve(strict=True)
    if source.suffix.lower() not in {".step", ".stp"}:
        raise ValueError("STEP assembly must have .step or .stp extension")
    before = _hash_file(source)
    _, units, metadata = read_root_shape(
        source, length_unit_override=None, cancel_check=None, first_ascii=_first_ascii
    )
    if units.source_length_unit not in {"millimetre", "millimeter", "mm"}:
        raise ValueError("STEP assembly must declare millimetres for this importer")
    if not metadata:
        raise ValueError("STEP assembly contains no named XCAF instances")
    counts: Counter[str] = Counter()
    selectors: list[str] = []
    for item in metadata:
        counts[item.assembly_path] += 1
        selectors.append(f"{item.assembly_path}#{counts[item.assembly_path]}")
    if _hash_file(source) != before:
        raise RuntimeError("STEP assembly changed while importing")
    names = tuple(item.name for item in metadata)
    warnings = ("generic_xcaf_names",) if any(name.startswith("NAUO") for name in names) else ()
    return StepAssemblyInspection(
        before,
        "mm",
        tuple(selectors),
        names,
        warnings,
        tuple(item.cad_occurrence_matrix for item in metadata),
    )


def import_step_scene(
    path: str | Path, *, scene_id: str, machine_profile_id: str, root_link_id: str
) -> SimulationScene:
    """Import instances in source coordinates; link assignment remains explicit."""

    source = Path(path).resolve(strict=True)
    inspected = inspect_step_assembly(source)
    assets = (
        SceneAsset("assembly_visual", str(source), inspected.source_sha256, "step", "mm", "visual"),
        SceneAsset(
            "assembly_collision",
            str(source),
            inspected.source_sha256,
            "step",
            "mm",
            "collision",
        ),
    )
    instances = tuple(
        SceneInstance(
            instance_id=f"part_{index:04d}",
            name=name,
            role="machine",
            link_id=root_link_id,
            visual_asset_id=assets[0].asset_id,
            collision_asset_id=assets[1].asset_id,
            source_selector=selector,
            T_link_from_part=RigidTransform(
                RigidTransform.identity(root_link_id).matrix,
                source_frame=f"part_{index:04d}",
                target_frame=root_link_id,
            ),
            placement_status="baked_source",
            cad_occurrence_matrix=inspected.occurrence_matrices[index - 1],
        )
        for index, (name, selector) in enumerate(
            zip(inspected.names, inspected.selectors, strict=True), start=1
        )
    )
    return SimulationScene(scene_id, machine_profile_id, assets, instances)


def bind_instance(
    scene: SimulationScene,
    profile: MachineProfile,
    instance_id: str,
    link_id: str,
    reference_positions: Mapping[str, float],
    *,
    role: str = "machine",
    T_machine_from_source: RigidTransform | None = None,
    basis: str = "nominal_unverified",
) -> SimulationScene:
    """Bind source-baked geometry at a stated reference pose and qualification."""

    if profile.profile_id != scene.machine_profile_id:
        raise ValueError("scene and machine profile differ")
    fk = profile.forward_kinematics(reference_positions)
    if link_id not in fk:
        raise KeyError(f"unknown link: {link_id}")
    if basis not in {"nominal_unverified", "visually_set", "measured"}:
        raise ValueError("invalid binding basis")
    registration = T_machine_from_source or RigidTransform(
        RigidTransform.identity("machine").matrix,
        source_frame="assembly_source", target_frame="machine",
    )
    if scene.setup_basis != "unbound" and (
        dict(scene.reference_positions) != dict(reference_positions)
        or scene.T_machine_from_source != registration
        or scene.setup_basis != basis
    ):
        raise ValueError("scene bindings must share reference pose, registration and basis")
    bound: list[SceneInstance] = []
    found = False
    for item in scene.instances:
        if item.instance_id != instance_id:
            bound.append(item)
            continue
        found = True
        # STEP points already include their occurrence placement in the assembly.
        local = fk[link_id].inverse() @ registration
        local = RigidTransform(local.matrix, source_frame=item.instance_id, target_frame=link_id)
        bound.append(
            replace(
                item,
                role=role,
                link_id=link_id,
                T_link_from_part=local,
                placement_status={
                    "nominal_unverified": "bound_nominal",
                    "visually_set": "bound_visual",
                    "measured": "calibrated",
                }[basis],
            )
        )
    if not found:
        raise KeyError(f"unknown instance: {instance_id}")
    return replace(
        scene, instances=tuple(bound), reference_positions=dict(reference_positions),
        T_machine_from_source=registration, setup_basis=basis,
    )


def bind_instances(
    scene: SimulationScene,
    profile: MachineProfile,
    assignments: Mapping[str, tuple[str, str]],
    reference_positions: Mapping[str, float],
    *,
    T_machine_from_source: RigidTransform | None = None,
    basis: str = "nominal_unverified",
) -> SimulationScene:
    """Assign instance IDs to (link, role); repeated names are never merged."""

    if not assignments:
        raise ValueError("at least one instance assignment is required")
    result = scene
    for instance_id, (link_id, role) in assignments.items():
        result = bind_instance(
            result, profile, instance_id, link_id, reference_positions,
            role=role, T_machine_from_source=T_machine_from_source, basis=basis,
        )
    return result


def verify_scene_assets(scene: SimulationScene) -> tuple[str, ...]:
    """Return missing or changed asset identifiers before a reopened scene is used."""

    issues: list[str] = []
    for asset in scene.assets:
        path = Path(asset.path)
        if not path.is_file():
            issues.append(f"missing:{asset.asset_id}")
        elif _hash_file(path) != asset.sha256:
            issues.append(f"changed:{asset.asset_id}")
    return tuple(issues)


def save_scene(path: str | Path, scene: SimulationScene) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(destination.name + ".tmp")
    temp.write_text(json.dumps(scene.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(destination)


def load_scene(path: str | Path) -> SimulationScene:
    data: Any = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("scene JSON must be an object")
    scene = SimulationScene.from_json(data)
    issues = verify_scene_assets(scene)
    if issues:
        raise ValueError("scene assets invalid: " + ", ".join(issues))
    return scene


def inspect_stl(path: str | Path, *, source_unit: str) -> tuple[str, int]:
    """Verify STL structure and explicit unit; STL itself does not declare units."""

    source = Path(path).resolve(strict=True)
    if source.suffix.lower() != ".stl":
        raise ValueError("STL asset must have .stl extension")
    if source_unit not in {"mm", "inch"}:
        raise ValueError("STL source unit must be explicitly mm or inch")
    data = source.read_bytes()
    triangles = struct.unpack_from("<I", data, 80)[0] if len(data) >= 84 else 0
    if len(data) != 84 + triangles * 50:
        try:
            ascii_data = data.decode("ascii")
        except UnicodeDecodeError as exc:
            raise ValueError("STL is neither valid binary nor ASCII") from exc
        if not ascii_data.lstrip().startswith("solid"):
            raise ValueError("STL is neither valid binary nor ASCII")
        triangles = ascii_data.count("endfacet")
        if triangles == 0 or ascii_data.count("facet normal") != triangles:
            raise ValueError("ASCII STL facets are incomplete")
    return _hash_file(source), triangles


def import_stl_instance(
    scene: SimulationScene,
    path: str | Path,
    *,
    source_unit: str,
    instance_id: str,
    role: str,
    link_id: str,
) -> SimulationScene:
    source = Path(path).resolve(strict=True)
    digest, _ = inspect_stl(source, source_unit=source_unit)
    scale = 1.0 if source_unit == "mm" else 25.4
    visual = SceneAsset(
        f"{instance_id}_visual",
        str(source),
        digest,
        "stl",
        "mm",
        "visual",
        source_unit=source_unit,
        source_scale_to_mm=scale,
    )
    collision = SceneAsset(
        f"{instance_id}_collision",
        str(source),
        digest,
        "stl",
        "mm",
        "collision",
        source_unit=source_unit,
        source_scale_to_mm=scale,
    )
    instance = SceneInstance(
        instance_id=instance_id,
        name=source.stem,
        role=role,
        link_id=link_id,
        visual_asset_id=visual.asset_id,
        collision_asset_id=collision.asset_id,
        source_selector="whole_stl",
        T_link_from_part=RigidTransform(
            RigidTransform.identity(link_id).matrix,
            source_frame=instance_id,
            target_frame=link_id,
        ),
    )
    return replace(
        scene, assets=(*scene.assets, visual, collision), instances=(*scene.instances, instance)
    )
