"""Local tools available to the DeepSeek scene composer."""

from __future__ import annotations

from deepseek.client import FunctionTool
from deepseek.models import SCENE_FILE
from deepseek.validation import verify_scene_report


def verify_scene(*, source: str = "", **_unused) -> dict:
    if not source.strip():
        return {"passed": False, "scene_name": None, "errors": ["source was empty"]}
    return verify_scene_report(source)


VERIFY_SCENE = FunctionTool(
    name="verify_scene",
    description="Compile and statically validate a complete Manim CE scene.",
    parameters={
        "type": "object",
        "properties": {
            "source": {"type": "string", "description": f"Complete source for {SCENE_FILE}"}
        },
        "required": ["source"],
    },
    handler=verify_scene,
)
