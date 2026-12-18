"""Pure-Python checks for DeepSeek stage artifacts and generated scenes."""

from __future__ import annotations

import ast
import re

BLOCKED_IMPORTS = {"os", "subprocess", "socket", "requests", "urllib", "httpx", "shutil"}
BLOCKED_CALLS = {"eval", "exec", "compile", "open", "__import__"}


def validate_reverse_tree(payload: dict) -> list[str]:
    failures: list[str] = []
    if not isinstance(payload, dict):
        return ["knowledge map is not a JSON object"]
    target = payload.get("target")
    nodes = payload.get("nodes")
    edges = payload.get("edges")
    spine = payload.get("spine")
    if not isinstance(target, str) or not target.strip():
        failures.append("knowledge map needs a target claim")
    if not isinstance(nodes, list) or not nodes:
        return failures + ["knowledge map needs a non-empty nodes list"]

    by_id: dict[str, dict] = {}
    depth_zero: list[str] = []
    for node in nodes:
        if not isinstance(node, dict):
            failures.append("each knowledge-map node must be an object")
            continue
        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id:
            failures.append("each knowledge-map node needs an id")
            continue
        if node_id in by_id:
            failures.append(f"duplicate node id {node_id!r}")
        by_id[node_id] = node
        depth = node.get("depth")
        if not isinstance(depth, int) or isinstance(depth, bool) or depth < 0:
            failures.append(f"node {node_id!r} needs a non-negative integer depth")
        elif depth == 0:
            depth_zero.append(node_id)
        if not isinstance(node.get("assumed"), bool):
            failures.append(f"node {node_id!r} needs a boolean assumed flag")
    if len(depth_zero) != 1:
        failures.append("exactly one node must have depth 0")
    elif by_id[depth_zero[0]].get("assumed"):
        failures.append("the depth 0 target cannot be assumed")

    if not isinstance(edges, list) or not edges:
        failures.append("knowledge map needs prerequisite edges")
    else:
        for edge in edges:
            if not isinstance(edge, list) or len(edge) != 2:
                failures.append("each edge must be a [prerequisite_id, dependent_id] pair")
                continue
            source, destination = edge
            if not isinstance(source, str) or not isinstance(destination, str):
                failures.append(f"edge {edge!r} must contain string node ids")
            elif source not in by_id or destination not in by_id:
                failures.append(f"edge {edge!r} refers to an unknown node")
            elif (
                isinstance(by_id[source].get("depth"), int)
                and isinstance(by_id[destination].get("depth"), int)
                and by_id[source]["depth"] <= by_id[destination]["depth"]
            ):
                failures.append(f"edge {source!r}->{destination!r} must move toward depth 0")

    if not isinstance(spine, list) or not spine:
        failures.append("knowledge map needs a spine from foundations to target")
    elif any(not isinstance(node_id, str) or node_id not in by_id for node_id in spine):
        failures.append("spine refers to an unknown node")
    else:
        if by_id[spine[0]].get("assumed") is not True:
            failures.append("spine must start at an assumed foundation")
        if depth_zero and spine[-1] != depth_zero[0]:
            failures.append("spine must end at the depth 0 target")
        depths = [by_id[node_id].get("depth") for node_id in spine]
        if all(isinstance(depth, int) for depth in depths) and depths != sorted(depths, reverse=True):
            failures.append("spine must walk from deeper foundations toward depth 0")
    return failures


def validate_scene_source(source: str) -> tuple[list[str], str | None]:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"{SCENE_FILE}: syntax error ({exc})"], None

    failures = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in BLOCKED_IMPORTS:
                    failures.append(f"blocked import {alias.name!r}")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in BLOCKED_IMPORTS:
                failures.append(f"blocked import {node.module!r}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in BLOCKED_CALLS:
                failures.append(f"blocked call {node.func.id}()")

    if re.search(r"\bself\s*\.\s*camera\s*\.\s*animate\b", source):
        failures.append("do not animate self.camera; use move_camera or set_camera_orientation")

    scene_names = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and any(
            isinstance(base, ast.Name) and base.id.endswith("Scene") for base in node.bases
        ):
            scene_names.append(node.name)
    if len(scene_names) != 1:
        failures.append(f"expected exactly one Scene subclass, found {len(scene_names)}")
    return failures, scene_names[0] if len(scene_names) == 1 else None


def verify_scene_report(source: str) -> dict:
    failures, scene_name = validate_scene_source(source)
    try:
        compile(source, f"<{SCENE_FILE}>", "exec")
    except SyntaxError as exc:
        failures.insert(0, f"Python compilation failed ({exc})")
    return {"passed": not failures, "scene_name": scene_name, "errors": failures}


SCENE_FILE = "deepseek_scene.py"
