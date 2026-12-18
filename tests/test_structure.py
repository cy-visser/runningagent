"""Architecture and agent<->BFF contract tests.

Python import boundaries (feature independence, layers, no sibling cycles) live in `.importlinter` and are
checked by `lint-imports` below; the remaining tests cover what import-linter cannot express.
"""

from __future__ import annotations

import ast
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest
from google.adk.tools import FunctionTool

from running_coach.coach.coaching.coaching_agent import coaching_agent_tools
from running_coach.coach.coaching.model_callbacks import SKILL_FEATURES, list_loaded_skill_names
from running_coach.coach.coaching.quick_actions import (
    QUICK_ACTION_PART_PREFIX,
    QUICK_ACTION_STATE_KEY,
    QUICK_ACTIONS,
    SKILL_FREE_ACTIONS,
)
from running_coach.features.check_in_report.helpers.web_report import CHECKIN_REPORT_STATE_KEY
from running_coach.features.plan_audit.helpers.web_report import AUDIT_REPORT_STATE_KEY
from running_coach.features.trend_analysis.helpers.web_report import TREND_REPORT_STATE_KEY
from running_coach.features.workout_analysis.helpers.web_report import WORKOUT_REPORT_STATE_KEY
from running_coach.shared.session_state import SCHEDULE_DATA_STATE_KEY

PACKAGE_ROOT = pathlib.Path(__file__).resolve().parents[1]
FEATURES_DIR = PACKAGE_ROOT / "features"
COACH_DIR = PACKAGE_ROOT / "coach"
WEB_BACKEND_APP_DIR = PACKAGE_ROOT / "webapp" / "backend" / "app"
WEB_FRONTEND_SRC_DIR = PACKAGE_ROOT / "webapp" / "frontend" / "src"
INTEGRATION_SUBMODULES = {
    "config", "package_paths", "firestore", "session_service", "open_meteo", "shoe_search",
    "trainingpeaks", "credentials", "mcp_toolsets", "tp_calls",
}

REGISTERED_TOOLS = {t.name: t for t in coaching_agent_tools if isinstance(t, FunctionTool)}


def _eval_literal(py_file: pathlib.Path, var_name: str):
    """Reads a module-level literal without importing the module (the BFF needs FastAPI)."""
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == var_name for t in node.targets):
            return ast.literal_eval(node.value)
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == var_name:
            return ast.literal_eval(node.value)
    raise AssertionError(f"{var_name} not found in {py_file}")


def _lint_imports_cmd() -> list[str] | None:
    exe = pathlib.Path(sys.executable).with_name("lint-imports")
    found = str(exe) if exe.exists() else shutil.which("lint-imports")
    return [found] if found else None


# --- Python import boundaries ---------------------------------------------------------------------------------

def test_import_linter_contracts_are_kept():
    cmd = _lint_imports_cmd()
    if cmd is None:
        pytest.skip("import-linter is not installed (pip install -r requirements-dev.txt)")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(PACKAGE_ROOT.parent), os.environ.get("PYTHONPATH", "")])}
    out = subprocess.run([*cmd, str(PACKAGE_ROOT / ".importlinter")], cwd=PACKAGE_ROOT.parent, env=env,
                         capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stdout[-4000:] + out.stderr[-2000:]


def test_integrations_are_imported_as_modules_outside_integrations():
    # Module-qualified calls (`firestore.get_user_profile`) are what the test fixtures monkeypatch.
    for pf in [PACKAGE_ROOT / "agent.py", *COACH_DIR.rglob("*.py"), *FEATURES_DIR.rglob("*.py"),
               *(PACKAGE_ROOT / "shared").rglob("*.py")]:
        for node in ast.walk(ast.parse(pf.read_text(encoding="utf-8"), filename=str(pf))):
            if isinstance(node, ast.ImportFrom) and node.level and (node.module or "").split(".")[0] == "integrations":
                assert node.module in ("integrations", "integrations.trainingpeaks"), f"{pf}: from .{node.module}"
                for alias in node.names:
                    assert alias.name in INTEGRATION_SUBMODULES, f"{pf} imports non-module {alias.name}"


# --- Skills and tools -----------------------------------------------------------------------------------------

def test_skill_md_files_live_directly_in_their_feature_folder():
    skill_mds = sorted(FEATURES_DIR.glob("*/SKILL.md"))
    assert {p.parent.name for p in skill_mds} == set(SKILL_FEATURES)
    assert not list(FEATURES_DIR.glob("*/*/SKILL.md")), "SKILL.md must not be nested below features/<feature>/"
    assert list_loaded_skill_names() == {f.replace("_", "-") for f in SKILL_FEATURES}


def test_each_tool_file_defines_one_registered_function_tool():
    tool_files = sorted(FEATURES_DIR.rglob("*_tool.py")) + sorted(COACH_DIR.rglob("*_tool.py"))
    assert len(tool_files) == len(REGISTERED_TOOLS)
    for tf in tool_files:
        func_name = tf.stem[: -len("_tool")]
        tree = ast.parse(tf.read_text(encoding="utf-8"), filename=str(tf))
        assigns = [
            node.targets[0].id
            for node in tree.body
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "FunctionTool"
        ]
        assert assigns == [f"{func_name}_tool"], f"{tf} must define only {func_name}_tool"
        assert func_name in REGISTERED_TOOLS


def test_tools_named_in_skill_md_are_registered():
    tool_name_re = re.compile(
        r"\b(fetch_checkin_data|fetch_trend_data|analyze_workout|fetch_plan_audit_data|"
        r"fetch_nutrition_context|stage_workout_changes|apply_staged_changes|get_weather|lookup_shoes|"
        r"request_new_goal|fetch_plan_context|stage_training_plan|apply_training_plan)\b"
    )
    for smd in sorted(FEATURES_DIR.glob("*/SKILL.md")):
        for match in tool_name_re.findall(smd.read_text(encoding="utf-8")):
            assert match in REGISTERED_TOOLS, f"{smd} names unregistered tool {match}"


# --- Frontend boundaries (not Python, so not covered by import-linter) ----------------------------------------

def test_frontend_features_never_cross_import():
    if not (WEB_FRONTEND_SRC_DIR / "features").is_dir():
        pytest.skip("no frontend features/")
    import_re = re.compile(r"""from\s+["']([^"']+)["']""")
    src_root = WEB_FRONTEND_SRC_DIR.resolve()
    for ts_file in sorted(WEB_FRONTEND_SRC_DIR.rglob("*.ts*")):
        rel = ts_file.relative_to(WEB_FRONTEND_SRC_DIR)
        for spec in import_re.findall(ts_file.read_text(encoding="utf-8")):
            if not spec.startswith("."):
                continue
            try:
                t_rel = (ts_file.parent / spec).resolve().relative_to(src_root)
            except ValueError:
                continue
            if rel.parts[0] == "features":
                assert t_rel.parts[0] != "app", f"Frontend feature {rel} imports app/: {spec}"
                if t_rel.parts[0] == "features":
                    assert t_rel.parts[1] == rel.parts[1], f"Frontend cross-feature import in {rel}: {spec}"
            elif rel.parts[0] == "shared":
                assert t_rel.parts[0] not in ("app", "features"), f"Frontend shared {rel} imports {spec}"


# --- Agent <-> BFF contract -----------------------------------------------------------------------------------

def test_bff_forwards_exactly_the_agent_report_and_change_keys():
    events_py = WEB_BACKEND_APP_DIR / "events.py"
    assert _eval_literal(events_py, "WHITELISTED_REPORT_KEYS") == {
        CHECKIN_REPORT_STATE_KEY: "checkin",
        TREND_REPORT_STATE_KEY: "trend",
        AUDIT_REPORT_STATE_KEY: "audit",
        WORKOUT_REPORT_STATE_KEY: "workout",
    }
    assert _eval_literal(events_py, "CHANGE_EVENT_KEYS").get(SCHEDULE_DATA_STATE_KEY) == "schedule"


def test_bff_has_a_label_for_every_registered_tool():
    assert set(_eval_literal(WEB_BACKEND_APP_DIR / "events.py", "TOOL_LABELS")) == set(REGISTERED_TOOLS)


def test_bff_quick_actions_match_the_agent():
    bff = WEB_BACKEND_APP_DIR / "quick_actions.py"
    assert _eval_literal(bff, "QUICK_ACTION_STATE_KEY") == QUICK_ACTION_STATE_KEY
    assert _eval_literal(bff, "QUICK_ACTION_PART_PREFIX") == QUICK_ACTION_PART_PREFIX
    assert set(_eval_literal(bff, "QUICK_ACTION_SKILLS")) == set(QUICK_ACTIONS)
    # A quick action names a loaded skill, or a skill-free feature folder (e.g. workout-creator, plan-builder:apply).
    feature_names = {d.name.replace("_", "-") for d in FEATURES_DIR.iterdir() if d.is_dir() and not d.name.startswith("_")}
    loaded = list_loaded_skill_names()
    for key in QUICK_ACTIONS:
        skill, _, op = key.partition(":")
        assert skill in (feature_names if key in SKILL_FREE_ACTIONS else loaded), f"quick action {key} names nothing"
        assert not op or key in SKILL_FREE_ACTIONS, f"quick action {key} must be skill-free"


# --- Eval sets ------------------------------------------------------------------------------------------------

def test_evalsets_load_cleanly_and_reference_safe_registered_tools():
    import json
    from google.adk.evaluation.local_eval_sets_manager import load_eval_set_from_file

    eval_files = sorted((PACKAGE_ROOT / "evals").glob("*.evalset.json"))
    assert eval_files, "Expected at least one .evalset.json file"
    forbidden = {"apply_staged_changes", "apply_training_plan", "stage_plan_deletion"}

    for path in eval_files:
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(raw, list) and raw, f"{path.name} must be a non-empty list of eval cases"
        names = [case.get("name") for case in raw]
        assert all(isinstance(n, str) and n.strip() for n in names), f"{path.name} has empty case name"
        assert len(names) == len(set(names)), f"{path.name} has duplicate case names"
        for case in raw:
            turns = case.get("data") or []
            assert turns, f"{path.name}:{case['name']} has no turns"
            for turn in turns:
                assert str(turn.get("query") or "").strip(), f"{path.name}:{case['name']} has empty query"
                assert str(turn.get("reference") or "").strip(), f"{path.name}:{case['name']} has empty reference"
                for tool_use in turn.get("expected_tool_use") or []:
                    tname = tool_use.get("tool_name")
                    assert tname in REGISTERED_TOOLS, f"{path.name}:{case['name']} references unknown tool {tname!r}"
                    assert tname not in forbidden, f"{path.name}:{case['name']} must not invoke mutating tool {tname!r}"
        loaded = load_eval_set_from_file(str(path), path.stem)
        assert len(loaded.eval_cases) == len(raw), f"{path.name} failed ADK evalset conversion"
