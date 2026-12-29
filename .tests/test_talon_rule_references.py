"""A .talon rule names a list as {user.x} and a capture as <user.x>.

Talon resolves <user.x> only against captures. A rule that writes <user.x> for
a name declared only with mod.list (or for the bare `number_small` capture)
makes Talon log "DFA rule missing: <user.x>" on grammar rebuilds, and the
command never matches. A Mac's talon.log showed this on Dec 22, 2026 for
obs_scene_names, herder_targets, brain_store and number_small. {user.x} for a
name declared only as a capture fails the same way.

Names this repository does not declare (cursorless-talon's, Talon's own) are
not checked: only a name declared here as the other kind is a known mistake.
"""

import ast
import os
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

CAPTURE_REF = re.compile(r"<(user\.\w+)>")
LIST_REF = re.compile(r"\{(user\.\w+)\}")


def _talon_loads(path: Path) -> bool:
    """Talon skips any file whose folder or file name holds a dot (its log says
    'skipped path due to . (dot) in the file path'), so .tests is never loaded."""
    rel = path.relative_to(REPO)
    return not any("." in part for part in (*rel.parts[:-1], rel.stem))


def _loaded_files(suffix: str):
    # os.walk does not follow symlinks, so a linked-in checkout such as
    # trillium/plugin/prose_overlay on a live Mac stays out of the scan.
    for root, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            path = Path(root) / name
            if name.endswith(suffix) and _talon_loads(path):
                yield path


def _constructed(tree: ast.Module, cls: str) -> set[str]:
    """Names bound to `cls()` at any level, e.g. {"mod"} for `mod = Module()`."""
    names = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == cls
        ):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return names


def _method_call(node, receivers: set[str], method: str):
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == method
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in receivers
    ):
        return node
    return None


def _first_str(call: ast.Call):
    if call.args and isinstance(call.args[0], ast.Constant):
        value = call.args[0].value
        return value if isinstance(value, str) else None
    return None


def declarations():
    """(lists, captures, bare_captures) declared by Python files Talon loads."""
    lists, captures, bare = set(), set(), set()
    for path in _loaded_files(".py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        mods = _constructed(tree, "Module")
        ctxs = _constructed(tree, "Context")
        for node in ast.walk(tree):
            call = _method_call(node, mods, "list")
            if call and (name := _first_str(call)):
                lists.add(f"user.{name}")
            if not isinstance(node, ast.FunctionDef):
                continue
            for deco in node.decorator_list:
                if _method_call(deco, mods, "capture"):
                    captures.add(f"user.{node.name}")
                elif call := _method_call(deco, ctxs, "capture"):
                    name = _first_str(call)
                    if name and name.startswith("user."):
                        captures.add(name)
                    elif name:
                        bare.add(name)
    return lists, captures, bare


def rule_lines(text: str):
    """(line number, rule) for each command in a .talon file's body: the
    unindented text before its first colon, after the context header."""
    lines = text.splitlines()
    start = next((i + 1 for i, line in enumerate(lines) if line.strip() == "-"), 0)
    for number, line in enumerate(lines[start:], start + 1):
        if not line or line[0].isspace() or line.startswith("#") or ":" not in line:
            continue
        yield number, line.split(":", 1)[0]


def wrong_references():
    lists, captures, bare = declarations()
    found = []
    for path in sorted(_loaded_files(".talon")):
        where = path.relative_to(REPO)
        for number, rule in rule_lines(path.read_text(encoding="utf-8")):
            for name in CAPTURE_REF.findall(rule):
                short = name.removeprefix("user.")
                if name in captures:
                    continue
                # number_small is both a user. list and Talon's bare capture;
                # the capture is the one that yields an int.
                if short in bare:
                    found.append(
                        f"{where}:{number}: <{name}> is Talon's capture, write <{short}>"
                    )
                elif name in lists:
                    found.append(
                        f"{where}:{number}: <{name}> is a list, write {{{name}}}"
                    )
            for name in LIST_REF.findall(rule):
                if name not in lists and name in captures:
                    found.append(
                        f"{where}:{number}: {{{name}}} is a capture, write <{name}>"
                    )
    return found


def test_scan_sees_the_lists_and_captures_these_rules_use():
    lists, captures, bare = declarations()
    assert "user.obs_scene_names" in lists
    assert "user.herder_targets" in lists
    assert "user.brain_store" in lists
    assert "user.text" in captures
    assert "number_small" in bare


def test_rules_name_lists_and_captures_the_way_they_are_declared():
    found = wrong_references()
    assert found == [], "\n".join(found)
