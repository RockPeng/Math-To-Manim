"""Extract structured JSON and Manim source from chat completions."""

from __future__ import annotations

import json
import re

from deepseek.models import SCENE_FILE


def extract_json_object(text: str) -> dict:
    if not text or not text.strip():
        raise ValueError("empty model reply; expected a JSON object")
    start = text.find("{")
    if start < 0:
        raise ValueError("model reply did not contain a JSON object")
    depth = 0
    quoted = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                payload = json.loads(text[start : index + 1])
                if isinstance(payload, dict):
                    return payload
                raise ValueError("model reply JSON was not an object")
    raise ValueError("model reply contained an unterminated JSON object")


def extract_scene_source(text: str, tool_calls: list[dict] | None = None) -> str:
    candidates: list[str] = []
    try:
        payload = extract_json_object(text)
    except (ValueError, json.JSONDecodeError):
        payload = {}
    for key in ("source", "scene_source", SCENE_FILE):
        source = payload.get(key)
        if isinstance(source, str) and "Scene" in source and "class " in source:
            candidates.append(source)

    for match in re.findall(r"```(?:python|py)\s*\n(.*?)```", text, re.DOTALL | re.IGNORECASE):
        if "Scene" in match and "class " in match:
            candidates.append(match)

    for call in tool_calls or []:
        arguments = call.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                continue
        if isinstance(arguments, dict):
            source = arguments.get("source")
            if isinstance(source, str) and "Scene" in source and "class " in source:
                candidates.append(source)

    if not candidates:
        raise ValueError(f"composer did not return {SCENE_FILE} source")
    source = candidates[-1].strip()
    return source + ("" if source.endswith("\n") else "\n")
