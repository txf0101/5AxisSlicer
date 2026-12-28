"""Human-friendly UX helpers: workbench recommendation, mismatch detection, and guided stepper.
人性化交互模块：模型自动体检与工作台推荐、选错提醒、人话报错引导与分步向导条。
"""

from .collapsible import CollapsibleSection
from .craft_presets import (
    BUILTIN_CRAFT_PRESETS,
    DEFAULT_CRAFT_PARAMS,
    delete_user_craft_preset,
    load_craft_state,
    load_last_process_settings,
    save_last_craft_state,
    save_user_craft_preset,
)
from .curve_picker import CurveGeometryPickerWidget, detect_curve_geometry
from .glossary import TERM_GLOSSARY, install_glossary_tooltips, lookup_glossary_tooltip
from .hardware_prefs import (
    HardwareSelectionPrefs,
    hardware_prefs_path,
    load_hardware_selection,
    save_hardware_selection,
)
from .hub_blades_picker import HubBladesPickerWidget, detect_hub_and_blades_payload
from .planar_picker import PlanarGeometryPickerWidget, detect_planar_geometry
from .recommender import (
    IssueGuidance,
    WorkbenchMismatchNotice,
    WorkbenchRecommendation,
    check_workbench_mismatch,
    recommend_workbench_for_mesh,
    recommend_workbench_for_step,
    translate_issue_to_guidance,
)
from .rotary_picker import RotaryGeometryPickerWidget, detect_rotary_geometry
from .session_state import WorkbenchSessionState, get_session_state
from .setup_dialog import (
    POPUP_RESOURCE_NODES,
    QuickResourceSetupDialog,
    open_resource_setup_dialog,
)
from .step_pages import ModelImportLandingPage, ProcessSettingsDialog
from .stepper_widget import StepSnapshot, WorkflowStepperBar, attach_workflow_stepper
from .tube_picker import TubeGeometryPickerWidget, detect_tube_geometry

__all__ = [
    "BUILTIN_CRAFT_PRESETS",
    "CollapsibleSection",
    "CurveGeometryPickerWidget",
    "DEFAULT_CRAFT_PARAMS",
    "HardwareSelectionPrefs",
    "HubBladesPickerWidget",
    "IssueGuidance",
    "ModelImportLandingPage",
    "POPUP_RESOURCE_NODES",
    "PlanarGeometryPickerWidget",
    "ProcessSettingsDialog",
    "QuickResourceSetupDialog",
    "RotaryGeometryPickerWidget",
    "StepSnapshot",
    "TERM_GLOSSARY",
    "TubeGeometryPickerWidget",
    "WorkbenchMismatchNotice",
    "WorkbenchRecommendation",
    "WorkbenchSessionState",
    "WorkflowStepperBar",
    "attach_workflow_stepper",
    "check_workbench_mismatch",
    "delete_user_craft_preset",
    "detect_curve_geometry",
    "detect_hub_and_blades_payload",
    "detect_planar_geometry",
    "detect_rotary_geometry",
    "detect_tube_geometry",
    "get_session_state",
    "hardware_prefs_path",
    "install_glossary_tooltips",
    "load_craft_state",
    "load_hardware_selection",
    "load_last_process_settings",
    "lookup_glossary_tooltip",
    "open_resource_setup_dialog",
    "recommend_workbench_for_mesh",
    "recommend_workbench_for_step",
    "save_hardware_selection",
    "save_last_craft_state",
    "save_user_craft_preset",
    "translate_issue_to_guidance",
]
