"""On-disk contracts for the DeepSeek film pipeline."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

SCENE_FILE = "deepseek_scene.py"
VALIDATION_FILE = "validation.json"
MANIFEST_FILE = "manifest.json"
REQUEST_FILE = "request.json"
TRACES_DIR = "traces"
REPAIR_TRACE_FILE = "repair.json"

Quality = Literal["l", "m", "h", "p", "k"]


class RunRequest(BaseModel):
    prompt: str = Field(min_length=3, max_length=12_000)
    render: bool = False
    quality: Quality = "l"
    max_repairs: int = Field(default=2, ge=0, le=5)
    offline: bool = False


class RunManifest(BaseModel):
    schema_version: int = 1
    run_id: str
    upstream_run_id: str | None = None
    prompt: str
    model: str
    backend: Literal["deepseek-chat"] = "deepseek-chat"
    key_source: str | None = None
    offline: bool
    render_requested: bool
    quality: str
    status: Literal["running", "completed", "failed"] = "running"
    created_utc: str
    completed_utc: str | None = None
    stages: list[dict] = Field(default_factory=list)
    attempts: list[dict] = Field(default_factory=list)
    scene_file: str | None = None
    scene_name: str | None = None
    video_path: str | None = None
    artifacts: dict[str, str] = Field(default_factory=dict)
    error: str | None = None
