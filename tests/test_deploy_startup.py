"""Deploy contract: container registers firestore:// sessions, loads running_coach, and matches runtime Python."""

import ast
import io
import pathlib
import re
import subprocess
import sys
import tokenize

PACKAGE_ROOT = pathlib.Path(__file__).resolve().parents[1]

_CHECK = (
    "import sys\n"
    "from google.adk.cli.service_registry import get_service_registry, load_services_module\n"
    "from google.adk.cli.utils.agent_loader import AgentLoader\n"
    "load_services_module(sys.argv[1])\n"
    "app = AgentLoader(sys.argv[1]).load_agent('running_coach')\n"
    "print('firestore' in get_service_registry()._session_factories and app is not None)\n"
)

_PY312_PLUS_ATTRS = frozenset({
    ("typing", "override"),
    ("typing", "TypeAliasType"),
    ("typing", "TypeIs"),
    ("typing", "ReadOnly"),
    ("typing", "NoDefault"),
    ("itertools", "batched"),
    ("math", "sumprod"),
    ("math", "fma"),
    ("copy", "replace"),
    ("warnings", "deprecated"),
    ("calendar", "Month"),
    ("calendar", "Day"),
})


def _dockerfile_python_target(dockerfile: pathlib.Path) -> tuple[int, int]:
    matches = re.findall(r"^FROM\s+python:(\d+)\.(\d+)", dockerfile.read_text(encoding="utf-8"), re.MULTILINE)
    assert matches, f"No FROM python:<major>.<minor> found in {dockerfile}"
    major, minor = matches[-1]  # final stage is the runtime image
    return int(major), int(minor)


def _check_python_target_compat(src: str, filename: str, target: tuple[int, int]) -> list[str]:
    """Validates `src` against `target` (major, minor), including pre-PEP-701 f-string rules when < (3, 12)."""
    try:
        tree = ast.parse(src, filename=filename, feature_version=target)
    except SyntaxError as exc:
        return [f"{filename}:{exc.lineno}: SyntaxError for Python {target[0]}.{target[1]}: {exc.msg}"]

    if target >= (3, 12):
        return []

    issues: list[str] = []

    def walk(node: ast.AST, active_quotes: list[str]) -> None:
        if hasattr(ast, "TypeAlias") and isinstance(node, ast.TypeAlias):
            issues.append(f"{filename}:{node.lineno}: PEP 695 'type' statement requires Python 3.12+")
        if getattr(node, "type_params", None):
            issues.append(f"{filename}:{node.lineno}: PEP 695 generic type parameters require Python 3.12+")
        if isinstance(node, ast.JoinedStr):
            seg = ast.get_source_segment(src, node) or ""
            idx = 0
            while idx < len(seg) and seg[idx] in "fFrRuUbB":
                idx += 1
            quote = seg[idx : idx + 3] if seg[idx : idx + 3] in ('"""', "'''") else seg[idx : idx + 1]
            enclosing = [*active_quotes, *([quote] if quote else [])]
            for val in node.values:
                if isinstance(val, ast.FormattedValue):
                    fseg = ast.get_source_segment(src, val) or ""
                    vseg = ast.get_source_segment(src, val.value) or ""
                    for q in enclosing:
                        if q and q in vseg:
                            issues.append(
                                f"{filename}:{val.lineno}: PEP 701 quote reuse ({q!r}) in f-string requires Python 3.12+"
                            )
                    if "\\" in fseg:
                        issues.append(f"{filename}:{val.lineno}: backslash in f-string expression requires Python 3.12+")
                    if "#" in fseg:
                        try:
                            for tok in tokenize.generate_tokens(io.StringIO(vseg).readline):
                                if tok.type == tokenize.COMMENT:
                                    issues.append(
                                        f"{filename}:{val.lineno}: '#' comment in f-string requires Python 3.12+"
                                    )
                        except tokenize.TokenError:
                            pass
                    if quote in ("'", '"') and "\n" in fseg:
                        issues.append(
                            f"{filename}:{val.lineno}: newline in single-quoted f-string requires Python 3.12+"
                        )
                    walk(val.value, enclosing)
                    if val.format_spec:
                        walk(val.format_spec, enclosing)
            return
        for child in ast.iter_child_nodes(node):
            walk(child, active_quotes)

    walk(tree, [])

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                if (node.module, alias.name) in _PY312_PLUS_ATTRS:
                    issues.append(
                        f"{filename}:{node.lineno}: {node.module}.{alias.name} requires Python 3.12+"
                    )
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if (node.value.id, node.attr) in _PY312_PLUS_ATTRS:
                issues.append(f"{filename}:{node.lineno}: {node.value.id}.{node.attr} requires Python 3.12+")

    return issues


def _iter_shipped_agent_py_files() -> list[pathlib.Path]:
    files = [
        PACKAGE_ROOT / "__init__.py",
        PACKAGE_ROOT / "agent.py",
        PACKAGE_ROOT / "agents_dir_services.py",
    ]
    for sub in ("coach", "features", "shared", "integrations"):
        files.extend(sorted((PACKAGE_ROOT / sub).rglob("*.py")))
    return files


def test_container_agents_dir_registers_firestore_sessions_at_startup(tmp_path):
    # The Dockerfile installs the ADK services.py next to the agent package (adk api_server /app/agents).
    dockerfile = (PACKAGE_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^COPY .*agents_dir_services\.py /app/agents/services\.py$", dockerfile, re.MULTILINE)
    assert "/app/agents" in dockerfile.split("CMD", 1)[1]
    # The session service does not auto-create unknown session ids; the server does (same behaviour as before).
    assert "--auto_create_session" in dockerfile.split("CMD", 1)[1]

    # Validate every shipped Python file against its container image's Python version (catches PEP 701 f-string
    # quote reuse on Python 3.11 even when local tests run on Python 3.13/3.14).
    pep701_sample = """x = f"{f'{first['reps']}x' if first['reps'] > 1 else ''}"\n"""
    assert _check_python_target_compat(pep701_sample, "sample.py", (3, 11))
    assert not _check_python_target_compat(pep701_sample, "sample.py", (3, 12))
    assert _check_python_target_compat('x = f"{\'a\\\\nb\'}"\n', "sample.py", (3, 11))
    assert _check_python_target_compat("from itertools import batched\n", "sample.py", (3, 11))

    agent_target = _dockerfile_python_target(PACKAGE_ROOT / "Dockerfile")
    agent_issues = [
        issue
        for py in _iter_shipped_agent_py_files()
        for issue in _check_python_target_compat(py.read_text(encoding="utf-8"), str(py.relative_to(PACKAGE_ROOT)), agent_target)
    ]
    assert not agent_issues, "\n".join(agent_issues)

    web_target = _dockerfile_python_target(PACKAGE_ROOT / "webapp" / "Dockerfile")
    web_issues = [
        issue
        for py in sorted((PACKAGE_ROOT / "webapp" / "backend" / "app").rglob("*.py"))
        for issue in _check_python_target_compat(py.read_text(encoding="utf-8"), str(py.relative_to(PACKAGE_ROOT)), web_target)
    ]
    assert not web_issues, "\n".join(web_issues)

    # Same layout as the container, in a fresh interpreter (verifying both firestore:// registration and AgentLoader).
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "running_coach").symlink_to(PACKAGE_ROOT, target_is_directory=True)
    (agents / "services.py").write_text((PACKAGE_ROOT / "agents_dir_services.py").read_text(encoding="utf-8"))
    out = subprocess.run([sys.executable, "-c", _CHECK, str(agents)], cwd=tmp_path, capture_output=True,
                         text=True, timeout=120)
    assert out.stdout.strip().splitlines()[-1] == "True", out.stderr[-2000:]
