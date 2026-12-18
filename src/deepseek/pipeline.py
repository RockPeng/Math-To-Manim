"""Six-stage DeepSeek film pipeline with durable run artifacts."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from deepseek.client import DeepSeekClient, DeepSeekClientError, StageReply
from deepseek.jsonutil import extract_json_object, extract_scene_source
from deepseek.models import (
    MANIFEST_FILE,
    REPAIR_TRACE_FILE,
    REQUEST_FILE,
    SCENE_FILE,
    TRACES_DIR,
    VALIDATION_FILE,
    RunManifest,
    RunRequest,
)
from deepseek.tools import VERIFY_SCENE
from deepseek.validation import validate_reverse_tree, verify_scene_report

STAGE_FILES = (
    "01_intent.json",
    "02_knowledge_map.json",
    "03_curriculum.json",
    "04_math_dossier.json",
    "05_shot_list.json",
    "06_scene_spec.json",
)
BUNDLE_FILES = (*STAGE_FILES, SCENE_FILE, VALIDATION_FILE)


@dataclass(frozen=True)
class Stage:
    name: str
    artifact: str
    charter_file: str
    writes_scene: bool = False
    tools: tuple = ()

    def charter(self) -> str:
        path = Path(__file__).resolve().parent / "agents" / self.charter_file
        if not path.is_file():
            raise FileNotFoundError(f"missing DeepSeek stage charter: {path}")
        return path.read_text(encoding="utf-8")


STAGES = (
    Stage("intent", STAGE_FILES[0], "intent.md"),
    Stage("cartographer", STAGE_FILES[1], "cartographer.md"),
    Stage("curriculum", STAGE_FILES[2], "curriculum.md"),
    Stage("math-director", STAGE_FILES[3], "math-director.md"),
    Stage("cinematographer", STAGE_FILES[4], "cinematographer.md"),
    Stage("composer", STAGE_FILES[5], "composer.md", writes_scene=True, tools=(VERIFY_SCENE,)),
)


def default_runs_dir() -> Path:
    configured = os.getenv("M2M_RUNS_DIR")
    if configured:
        return Path(configured) / "deepseek"
    checkout = Path(__file__).resolve().parents[2]
    root = checkout if (checkout / "pyproject.toml").is_file() else Path.cwd()
    return root / "runs" / "deepseek"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _response_diagnostics(reply: StageReply) -> dict:
    choices = reply.raw.get("choices") or []
    choice = choices[0] if choices and isinstance(choices[0], dict) else {}
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    raw_usage = reply.raw.get("usage")
    usage = (
        {
            key: raw_usage[key]
            for key in ("prompt_tokens", "completion_tokens", "total_tokens")
            if isinstance(raw_usage.get(key), int)
        }
        if isinstance(raw_usage, dict)
        else {}
    )
    return {
        "finish_reason": choice.get("finish_reason"),
        "content_type": type(message.get("content")).__name__,
        "has_content": bool(reply.text.strip()),
        "has_reasoning_content": bool(message.get("reasoning_content")),
        "tool_call_count": len(reply.tool_calls),
        "usage": usage,
    }


def _run_id(prompt: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    slug = re.sub(r"[^a-z0-9]+", "-", prompt.lower()).strip("-")[:48] or "film"
    return f"{stamp}-{slug}"


def _offline_scene() -> str:
    return '''from manim import *


class DeepSeekOfflineScene(ThreeDScene):
    def construct(self):
        self.camera.background_color = "#f3ecd8"
        self.set_camera_orientation(phi=0 * DEGREES, theta=-90 * DEGREES)
        title = Text("DeepSeek offline rehearsal", color="#2b261f")
        self.play(FadeIn(title))
        self.wait(0.5)
'''


def _offline_payloads(prompt: str) -> list[dict]:
    target = f"Understand {prompt.strip().rstrip('.')}."
    nodes = [
        {"id": "foundation", "name": "basic mathematical language", "depth": 1, "assumed": True},
        {"id": "target", "name": target, "depth": 0, "assumed": False},
    ]
    return [
        {"core_claim": target, "audience": "curious learner", "offline": True},
        {
            "target": target,
            "nodes": nodes,
            "edges": [["foundation", "target"]],
            "spine": ["foundation", "target"],
            "offline": True,
        },
        {"acts": [{"title": "The idea", "goal": target}], "offline": True},
        {"definitions": [], "formulas": [], "numerical_checks": [], "offline": True},
        {"shots": [{"visual": "A labelled geometric construction", "camera": "slow orbit"}], "offline": True},
        {
            "scene_name": "DeepSeekOfflineScene",
            "source": _offline_scene(),
            "offline": True,
        },
    ]


class DeepSeekPipeline:
    def __init__(
        self,
        *,
        runs_dir: Path | None = None,
        client: DeepSeekClient | None = None,
        progress=None,
    ):
        self.runs_dir = Path(runs_dir) if runs_dir else default_runs_dir()
        self.client = client or DeepSeekClient.from_env()
        self.progress = progress or (lambda message: print(message, file=sys.stderr))

    @staticmethod
    def _write_manifest(run_dir: Path, manifest: RunManifest) -> None:
        temporary = run_dir / "manifest.tmp"
        temporary.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
        temporary.replace(run_dir / MANIFEST_FILE)

    def run(self, request: RunRequest) -> dict:
        run_id = _run_id(request.prompt)
        run_dir = self.runs_dir / run_id
        suffix = 1
        while run_dir.exists():
            suffix += 1
            run_dir = self.runs_dir / f"{run_id}-{suffix}"
        run_dir.mkdir(parents=True)
        (run_dir / TRACES_DIR).mkdir()
        manifest = RunManifest(
            run_id=run_dir.name,
            prompt=request.prompt,
            model="offline" if request.offline else self.client.model,
            key_source=None if request.offline else self.client.key_source,
            offline=request.offline,
            render_requested=request.render,
            quality=request.quality,
            created_utc=_utc_now(),
        )
        self._write_manifest(run_dir, manifest)
        (run_dir / REQUEST_FILE).write_text(request.model_dump_json(indent=2), encoding="utf-8")

        try:
            if request.offline:
                self._write_offline_bundle(run_dir, request, manifest)
                manifest.attempts.append({"attempt": 0, "mode": "offline", "status": "completed"})
            else:
                self._run_live(run_dir, request, manifest)
                manifest.attempts.append(
                    {"attempt": 0, "mode": "deepseek-chat-completions", "status": "completed"}
                )

            report = verify_scene_report((run_dir / SCENE_FILE).read_text(encoding="utf-8"))
            for attempt in range(1, request.max_repairs + 1):
                if report["passed"]:
                    break
                self._repair_scene(run_dir, request, report["errors"])
                manifest.attempts.append(
                    {"attempt": attempt, "mode": "composer-repair", "input_failures": report["errors"]}
                )
                report = verify_scene_report((run_dir / SCENE_FILE).read_text(encoding="utf-8"))
            if not report["passed"]:
                raise RuntimeError("generated scene failed validation: " + "; ".join(report["errors"]))

            video_path = self._render(run_dir, report["scene_name"], request.quality) if request.render else None
            _write_json(run_dir / VALIDATION_FILE, report)
            manifest.scene_file = SCENE_FILE
            manifest.scene_name = report["scene_name"]
            manifest.video_path = video_path
            manifest.status = "completed"
            manifest.completed_utc = _utc_now()
            manifest.artifacts = {name: name for name in BUNDLE_FILES}
            self._write_manifest(run_dir, manifest)
            return json.loads(manifest.model_dump_json())
        except Exception as exc:
            manifest.status = "failed"
            manifest.error = str(exc).replace(self.client.api_key or "\0", "[redacted]")
            manifest.completed_utc = _utc_now()
            self._write_manifest(run_dir, manifest)
            raise

    def run_first_stage(self, request: RunRequest) -> dict:
        return self.run_stage(request, "intent")

    def run_stage(self, request: RunRequest, stage_name: str, *, upstream_run_id: str | None = None) -> dict:
        stage_indices = {stage.name: index for index, stage in enumerate(STAGES)}
        if stage_name not in stage_indices:
            raise ValueError(f"unsupported standalone stage: {stage_name}")
        stage_index = stage_indices[stage_name]
        prior: dict[str, dict] = {}
        if stage_index == 0 and upstream_run_id is not None:
            raise ValueError("the intent stage does not accept an upstream run")
        if stage_index > 0:
            if not upstream_run_id:
                raise ValueError(f"stage {stage_name} requires --from-run for its upstream artifact")
            required_indices = set(range(stage_index))
            found_indices: set[int] = set()
            seen_run_ids: set[str] = set()
            current_run_id: str | None = upstream_run_id
            while current_run_id and found_indices != required_indices:
                if Path(current_run_id).name != current_run_id:
                    raise ValueError("upstream_run_id must be a single directory name")
                if current_run_id in seen_run_ids:
                    raise ValueError(f"cycle in upstream run chain at {current_run_id}")
                seen_run_ids.add(current_run_id)
                upstream_dir = self.runs_dir / current_run_id
                upstream_manifest_path = upstream_dir / MANIFEST_FILE
                if not upstream_manifest_path.is_file():
                    raise FileNotFoundError(f"unknown upstream DeepSeek run: {current_run_id}")
                upstream_manifest = json.loads(upstream_manifest_path.read_text(encoding="utf-8"))
                if not isinstance(upstream_manifest, dict):
                    raise ValueError(f"upstream manifest is not a JSON object: {current_run_id}")
                if upstream_manifest.get("status") != "completed":
                    raise ValueError(f"upstream run is not completed: {current_run_id}")
                if upstream_manifest.get("prompt") != request.prompt:
                    raise ValueError("upstream run prompt does not match this stage request")

                upstream_stages = upstream_manifest.get("stages")
                if not isinstance(upstream_stages, list):
                    raise ValueError(f"upstream manifest has no stage list: {current_run_id}")
                for item in upstream_stages:
                    if not isinstance(item, dict):
                        continue
                    artifact_index = next(
                        (
                            index
                            for index in required_indices - found_indices
                            if STAGES[index].name == item.get("stage")
                        ),
                        None,
                    )
                    if artifact_index is None:
                        continue
                    artifact_name = STAGE_FILES[artifact_index]
                    if item.get("artifact") != artifact_name:
                        raise ValueError(
                            f"upstream manifest has an unexpected artifact for {STAGES[artifact_index].name}"
                        )
                    upstream_artifact = upstream_dir / artifact_name
                    if not upstream_artifact.is_file():
                        raise FileNotFoundError(
                            f"upstream run {current_run_id} is missing {artifact_name}"
                        )
                    payload = json.loads(upstream_artifact.read_text(encoding="utf-8"))
                    if not isinstance(payload, dict) or not payload:
                        raise ValueError(f"upstream {artifact_name} is not a non-empty JSON object")
                    prior[artifact_name] = payload
                    found_indices.add(artifact_index)
                current_run_id = upstream_manifest.get("upstream_run_id")

            if found_indices != required_indices:
                missing = ", ".join(STAGES[index].name for index in sorted(required_indices - found_indices))
                raise ValueError(f"upstream run chain is missing required stage(s): {missing}")
            prior = {STAGE_FILES[index]: prior[STAGE_FILES[index]] for index in sorted(required_indices)}

        run_id = _run_id(request.prompt)
        run_dir = self.runs_dir / run_id
        suffix = 1
        while run_dir.exists():
            suffix += 1
            run_dir = self.runs_dir / f"{run_id}-{suffix}"
        run_dir.mkdir(parents=True)
        (run_dir / TRACES_DIR).mkdir()
        stage = STAGES[stage_index]
        manifest = RunManifest(
            run_id=run_dir.name,
            upstream_run_id=upstream_run_id,
            prompt=request.prompt,
            model="offline" if request.offline else self.client.model,
            key_source=None if request.offline else self.client.key_source,
            offline=request.offline,
            render_requested=False,
            quality=request.quality,
            created_utc=_utc_now(),
        )
        self._write_manifest(run_dir, manifest)
        (run_dir / REQUEST_FILE).write_text(request.model_dump_json(indent=2), encoding="utf-8")
        self.progress(f"[deepseek] starting stage {stage.name}")
        started = _utc_now()

        try:
            if request.offline:
                payload = _offline_payloads(request.prompt)[stage_index]
                exchanges = []
                tool_calls = []
                diagnostics = {"offline": True}
                validation_retry_count = 0
                empty_retry_count = 0
                request_attempt = 0
            else:
                stage_text = (
                    f"User request:\n{request.prompt}\n\n"
                    f"Your stage: {stage.name}\n"
                    "Return one JSON object matching your charter. Upstream artifacts:\n"
                    f"{json.dumps(prior, indent=2, ensure_ascii=False)}"
                )
                if stage.writes_scene:
                    stage_text += (
                        "\n\nKeep the scene and response concise. Prioritize a complete, "
                        "valid Python source file over extended analysis."
                    )
                exchanges = []
                validation_retry_count = 0
                empty_retry_count = 0
                request_attempt = 0
                failures = []
                attempt_text = stage_text
                while True:
                    reply = self.client.complete(
                        instructions=stage.charter(),
                        text=attempt_text,
                        tools=stage.tools,
                        max_tokens=16384 if stage.writes_scene else 8192,
                        thinking={"type": "disabled"} if stage.writes_scene else None,
                    )
                    exchanges.extend(reply.exchanges)
                    tool_calls = reply.tool_calls
                    diagnostics = _response_diagnostics(reply)
                    _write_json(
                        run_dir / TRACES_DIR / f"{stage.name}.json",
                        {
                            "stage": stage.name,
                            "model": manifest.model,
                            "upstream_run_id": upstream_run_id,
                            "execution": {
                                "status": "response_received",
                                "started_utc": started,
                                "completed_utc": _utc_now(),
                            },
                            "response": diagnostics,
                            "attempt": request_attempt,
                            "empty_retry_count": empty_retry_count,
                            "validation_retry_count": validation_retry_count,
                            "validation_errors": failures,
                            "exchanges": exchanges,
                        },
                    )
                    if not reply.text.strip():
                        if empty_retry_count >= 1:
                            manifest.attempts.append(
                                {
                                    "attempt": request_attempt,
                                    "mode": "empty-response-retry",
                                    "status": "failed",
                                    "response": diagnostics,
                                }
                            )
                            self._write_manifest(run_dir, manifest)
                            raise DeepSeekClientError(
                                f"stage {stage.name} returned empty content after one retry "
                                f"(response={diagnostics})"
                            )
                        manifest.attempts.append(
                            {
                                "attempt": request_attempt,
                                "mode": "empty-response-retry",
                                "status": "retrying",
                                "response": diagnostics,
                            }
                        )
                        self._write_manifest(run_dir, manifest)
                        self.progress(
                            f"[deepseek] {stage.name} returned empty content; retrying once"
                        )
                        attempt_text = (
                            stage_text
                            + "\n\nYour previous response had no visible final content. "
                            "Return the requested JSON object now."
                        )
                        empty_retry_count += 1
                        request_attempt += 1
                        continue

                    if stage.writes_scene:
                        source = extract_scene_source(reply.text, reply.tool_calls)
                        payload = extract_json_object(reply.text)
                        if not payload:
                            raise DeepSeekClientError(
                                f"stage {stage.name} returned scene source without a JSON object"
                            )
                    else:
                        payload = extract_json_object(reply.text)
                        if not payload:
                            raise DeepSeekClientError(f"stage {stage.name} returned an empty JSON object")

                    failures = validate_reverse_tree(payload) if stage.name == "cartographer" else []
                    if failures:
                        if validation_retry_count >= 1:
                            manifest.attempts.append(
                                {
                                    "attempt": request_attempt,
                                    "mode": "validation-retry",
                                    "status": "failed",
                                    "validation_errors": failures,
                                }
                            )
                            self._write_manifest(run_dir, manifest)
                            raise DeepSeekClientError(
                                "invalid knowledge map after one retry: " + "; ".join(failures)
                            )
                        manifest.attempts.append(
                            {
                                "attempt": request_attempt,
                                "mode": "deepseek-chat-completions",
                                "status": "invalid",
                                "validation_errors": failures,
                            }
                        )
                        self._write_manifest(run_dir, manifest)
                        self.progress(
                            f"[deepseek] {stage.name} validation failed; retrying once with feedback"
                        )
                        attempt_text = (
                            stage_text
                            + "\n\nYour previous response failed validation. Correct the listed issues "
                            "and return a complete JSON object.\nValidation errors:\n"
                            + json.dumps(failures, indent=2, ensure_ascii=False)
                            + "\nPrevious response:\n"
                            + json.dumps(payload, indent=2, ensure_ascii=False)
                        )
                        validation_retry_count += 1
                        request_attempt += 1
                        continue
                    break

            _write_json(run_dir / stage.artifact, payload)
            artifacts = {
                REQUEST_FILE: REQUEST_FILE,
                stage.artifact: stage.artifact,
                f"{TRACES_DIR}/{stage.name}.json": f"{TRACES_DIR}/{stage.name}.json",
            }
            if stage.writes_scene:
                if request.offline:
                    source = payload["source"]
                (run_dir / SCENE_FILE).write_text(source, encoding="utf-8")
                validation = verify_scene_report(source)
                _write_json(run_dir / VALIDATION_FILE, validation)
                if not validation["passed"]:
                    raise DeepSeekClientError(
                        "generated scene failed validation: " + "; ".join(validation["errors"])
                    )
                manifest.scene_file = SCENE_FILE
                manifest.scene_name = validation["scene_name"]
                artifacts.update(
                    {
                        SCENE_FILE: SCENE_FILE,
                        VALIDATION_FILE: VALIDATION_FILE,
                    }
                )
            _write_json(
                run_dir / TRACES_DIR / f"{stage.name}.json",
                {
                    "stage": stage.name,
                    "model": manifest.model,
                    "upstream_run_id": upstream_run_id,
                    "execution": {
                        "status": "completed",
                        "started_utc": started,
                        "completed_utc": _utc_now(),
                    },
                    "response": diagnostics,
                    "empty_retry_count": empty_retry_count,
                    "validation_retry_count": validation_retry_count,
                    "exchanges": exchanges,
                    "tool_calls": tool_calls,
                },
            )
            manifest.stages.append(
                {"stage": stage.name, "artifact": stage.artifact, "tool_calls": len(tool_calls)}
            )
            manifest.attempts.append(
                {
                    "attempt": request_attempt,
                    "mode": (
                        "offline"
                        if request.offline
                        else "retry"
                        if validation_retry_count or empty_retry_count
                        else "deepseek-chat-completions"
                    ),
                    "status": "completed",
                }
            )
            manifest.artifacts = artifacts
            manifest.status = "completed"
            manifest.completed_utc = _utc_now()
            self._write_manifest(run_dir, manifest)
            self.progress(f"[deepseek] {stage.name:16} -> {stage.artifact}")
            return json.loads(manifest.model_dump_json())
        except Exception as exc:
            manifest.status = "failed"
            manifest.error = str(exc).replace(self.client.api_key or "\0", "[redacted]")
            manifest.completed_utc = _utc_now()
            self._write_manifest(run_dir, manifest)
            raise

    def _write_offline_bundle(self, run_dir: Path, request: RunRequest, manifest: RunManifest) -> None:
        payloads = _offline_payloads(request.prompt)
        for stage, payload in zip(STAGES, payloads, strict=True):
            _write_json(run_dir / stage.artifact, payload)
            _write_json(
                run_dir / TRACES_DIR / f"{stage.name}.json",
                {"stage": stage.name, "model": "offline", "offline": True, "tool_calls": []},
            )
            manifest.stages.append({"stage": stage.name, "artifact": stage.artifact, "tool_calls": 0})
        (run_dir / SCENE_FILE).write_text(_offline_scene(), encoding="utf-8")

    def _run_live(self, run_dir: Path, request: RunRequest, manifest: RunManifest) -> None:
        prior: dict[str, dict] = {}
        for stage in STAGES:
            stage_text = (
                f"User request:\n{request.prompt}\n\n"
                f"Your stage: {stage.name}\n"
                f"Return one JSON object matching your charter. Upstream artifacts:\n"
                f"{json.dumps(prior, indent=2, ensure_ascii=False)}"
            )
            reply = self.client.complete(
                instructions=stage.charter(),
                text=stage_text,
                tools=stage.tools,
            )
            exchanges = list(reply.exchanges)
            retried_empty_response = False
            if not reply.text.strip():
                retried_empty_response = True
                diagnostics = _response_diagnostics(reply)
                self.progress(
                    f"  [deepseek] {stage.name} returned empty content; retrying once "
                    f"(finish_reason={diagnostics['finish_reason']!r})"
                )
                manifest.attempts.append(
                    {
                        "mode": "empty-response-retry",
                        "stage": stage.name,
                        "response": diagnostics,
                    }
                )
                self._write_manifest(run_dir, manifest)
                reply = self.client.complete(
                    instructions=stage.charter(),
                    text=(
                        stage_text
                        + "\n\nYour previous response had no visible final content. "
                        "Return the requested JSON object now."
                    ),
                    tools=stage.tools,
                )
                exchanges.extend(reply.exchanges)
            diagnostics = _response_diagnostics(reply)
            _write_json(
                run_dir / TRACES_DIR / f"{stage.name}.json",
                {
                    "stage": stage.name,
                    "model": self.client.model,
                    "retried_empty_response": retried_empty_response,
                    "response": diagnostics,
                    "exchanges": exchanges,
                    "tool_calls": reply.tool_calls,
                },
            )
            if not reply.text.strip():
                raise DeepSeekClientError(
                    f"stage {stage.name} returned empty final content after one retry "
                    f"(response={diagnostics})"
                )
            try:
                payload = extract_json_object(reply.text)
            except ValueError as exc:
                raise DeepSeekClientError(
                    f"stage {stage.name} did not return a JSON object "
                    f"(response={diagnostics})"
                ) from exc
            if not payload:
                raise DeepSeekClientError(f"stage {stage.name} returned an empty JSON object")
            if stage.name == "cartographer":
                failures = validate_reverse_tree(payload)
                if failures:
                    raise DeepSeekClientError("invalid knowledge map: " + "; ".join(failures))
            _write_json(run_dir / stage.artifact, payload)
            prior[stage.artifact] = payload
            if stage.writes_scene:
                source = extract_scene_source(reply.text, reply.tool_calls)
                (run_dir / SCENE_FILE).write_text(source, encoding="utf-8")
            manifest.stages.append(
                {"stage": stage.name, "artifact": stage.artifact, "tool_calls": len(reply.tool_calls)}
            )
            self._write_manifest(run_dir, manifest)
            self.progress(f"  [deepseek] {stage.name:16} -> {stage.artifact}")

    def _repair_scene(self, run_dir: Path, request: RunRequest, failures: list[str]) -> None:
        source = (run_dir / SCENE_FILE).read_text(encoding="utf-8")
        reply = self.client.complete(
            instructions=STAGES[-1].charter(),
            text=(
                f"Repair this scene for the request {request.prompt!r}. Keep its class name and "
                "return JSON containing the complete scene in a `source` field.\n"
                f"Validation failures:\n{json.dumps(failures, indent=2)}\nCurrent source:\n{source}"
            ),
            tools=STAGES[-1].tools,
        )
        repaired = extract_scene_source(reply.text, reply.tool_calls)
        (run_dir / SCENE_FILE).write_text(repaired, encoding="utf-8")
        _write_json(
            run_dir / TRACES_DIR / REPAIR_TRACE_FILE,
            {"tool_calls": reply.tool_calls, "validation_errors": failures},
        )

    @staticmethod
    def _render(run_dir: Path, scene_name: str, quality: str) -> str:
        run_path = run_dir.resolve()
        command = [
            sys.executable,
            "-m",
            "manim",
            f"-q{quality}",
            "--media_dir",
            str(run_path / "media"),
            str(run_path / SCENE_FILE),
            scene_name,
        ]
        completed = subprocess.run(command, cwd=run_path, capture_output=True, text=True, check=False)
        if completed.returncode:
            raise RuntimeError((completed.stderr or completed.stdout)[-4000:])
        videos = sorted((run_dir / "media").rglob("*.mp4"))
        if not videos:
            raise RuntimeError("Manim exited successfully but did not produce an MP4")
        return str(videos[-1])
