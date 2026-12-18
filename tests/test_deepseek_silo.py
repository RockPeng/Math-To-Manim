"""Offline contract tests for the DeepSeek provider silo."""

from __future__ import annotations

import json

import pytest

from deepseek.client import DeepSeekClient, DeepSeekClientError, DeepSeekSettings
from deepseek.models import RunRequest
from deepseek.pipeline import BUNDLE_FILES, STAGES, DeepSeekPipeline
from deepseek.tools import VERIFY_SCENE
from deepseek.validation import validate_reverse_tree, verify_scene_report

KEY = "deepseek-test-key"
SCENE = '''from manim import *


class HopfScene(ThreeDScene):
    def construct(self):
        self.set_camera_orientation(phi=50 * DEGREES, theta=-30 * DEGREES)
        self.play(FadeIn(Text("Hopf")))
'''


def response(content: str, *, tool_calls=None, reasoning_content=None) -> dict:
    message = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    if reasoning_content is not None:
        message["reasoning_content"] = reasoning_content
    return {"choices": [{"message": message}]}


class FakeTransport:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": headers, "body": body, "timeout": timeout})
        return self.replies.pop(0)


def valid_tree() -> dict:
    return {
        "target": "The Hopf fibration maps a 3-sphere onto a 2-sphere.",
        "nodes": [
            {"id": "foundation", "name": "circles", "depth": 1, "assumed": True},
            {
                "id": "target",
                "name": "Hopf fibration",
                "depth": 0,
                "assumed": False,
            },
        ],
        "edges": [["foundation", "target"]],
        "spine": ["foundation", "target"],
    }


def test_settings_read_deepseek_environment_without_fallbacks():
    settings = DeepSeekSettings.from_env(
        {
            "DEEPSEEK_API_KEY": KEY,
            "DEEPSEEK_MODEL": "deepseek-test",
            "DEEPSEEK_BASE_URL": "https://example.test/v1/",
            "DEEPSEEK_TIMEOUT": "12",
            "OPENAI_API_KEY": "must-not-be-used",
        }
    )
    assert settings.api_key == KEY
    assert settings.key_source == "DEEPSEEK_API_KEY"
    assert settings.model == "deepseek-test"
    assert settings.base_url == "https://example.test/v1"
    assert settings.timeout == 12
    assert DeepSeekSettings.from_env({}).api_key is None


def test_settings_load_dotenv_with_process_environment_precedence(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        'DEEPSEEK_API_KEY="dotenv-key"\nDEEPSEEK_MODEL=dotenv-model\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_MODEL", raising=False)

    settings = DeepSeekSettings.from_env()
    assert settings.api_key == "dotenv-key"
    assert settings.key_source == ".env"
    assert settings.model == "dotenv-model"

    monkeypatch.setenv("DEEPSEEK_API_KEY", "process-key")
    assert DeepSeekSettings.from_env().api_key == "process-key"


def test_chat_completions_tool_loop_uses_local_handler():
    source = SCENE
    fake = FakeTransport(
        [
            response(
                "",
                reasoning_content="internal reasoning",
                tool_calls=[
                    {
                        "id": "call-1",
                        "type": "function",
                        "function": {
                            "name": "verify_scene",
                            "arguments": json.dumps({"source": source}),
                        },
                    }
                ],
            ),
            response('{"scene_name":"HopfScene","source":"verified"}'),
        ]
    )
    client = DeepSeekClient(api_key=KEY, model="deepseek-test", transport=fake)
    reply = client.complete(
        instructions="Compose a scene.",
        text="Verify this scene.",
        tools=(VERIFY_SCENE,),
    )
    assert reply.text.startswith("{")
    assert len(reply.tool_calls) == 1
    assert fake.calls[0]["url"] == "https://api.deepseek.com/chat/completions"
    assert fake.calls[0]["headers"]["Authorization"] == f"Bearer {KEY}"
    assert fake.calls[0]["body"]["tools"][0]["function"]["name"] == "verify_scene"
    assert fake.calls[1]["body"]["messages"][-1]["role"] == "tool"
    assert fake.calls[1]["body"]["messages"][-2]["reasoning_content"] == "internal reasoning"
    assert reply.exchanges[0]["request"]["body"]["messages"][0]["content"] == "Compose a scene."
    assert reply.exchanges[0]["response"]["choices"][0]["message"]["reasoning_content"] == "internal reasoning"
    assert reply.exchanges[1]["request"]["body"] == fake.calls[1]["body"]


def test_transport_errors_redact_the_api_key():
    def failing_transport(url, headers, body, timeout):
        raise DeepSeekClientError(f"request failed with credential {KEY}")

    client = DeepSeekClient(api_key=KEY, transport=failing_transport)
    with pytest.raises(DeepSeekClientError, match=r"\[redacted\]") as raised:
        client.complete(instructions="test", text="test")
    assert KEY not in str(raised.value)


def test_offline_run_writes_full_bundle_without_api_key(tmp_path):
    pipeline = DeepSeekPipeline(
        runs_dir=tmp_path,
        client=DeepSeekClient(api_key=None),
        progress=lambda _: None,
    )
    manifest = pipeline.run(RunRequest(prompt="Explain the Hopf fibration", offline=True))
    run_dir = tmp_path / manifest["run_id"]
    assert manifest["status"] == "completed"
    assert manifest["model"] == "offline"
    assert manifest["key_source"] is None
    assert manifest["artifacts"] == {name: name for name in BUNDLE_FILES}
    assert [stage.name for stage in STAGES] == [
        "intent",
        "cartographer",
        "curriculum",
        "math-director",
        "cinematographer",
        "composer",
    ]
    assert all((run_dir / name).is_file() for name in BUNDLE_FILES)
    assert validate_reverse_tree(json.loads((run_dir / "02_knowledge_map.json").read_text())) == []
    assert verify_scene_report((run_dir / "deepseek_scene.py").read_text())["passed"]
    for stage in STAGES:
        trace = json.loads((run_dir / "traces" / f"{stage.name}.json").read_text())
        assert trace["offline"] is True
        assert trace["tool_calls"] == []


def test_reverse_tree_rejects_malformed_edge_ids_without_crashing():
    payload = valid_tree()
    payload["edges"] = [[[], "target"]]
    payload["spine"] = [[]]
    failures = validate_reverse_tree(payload)
    assert any("string node ids" in failure for failure in failures)
    assert any("spine refers to an unknown node" in failure for failure in failures)


def test_live_pipeline_writes_artifacts_using_mock_transport(tmp_path):
    scene_payload = json.dumps({"scene_name": "HopfScene", "source": SCENE})
    replies = [
        response(json.dumps({"core_claim": "Hopf fibration", "audience": "learners"})),
        response(""),
        response(json.dumps(valid_tree())),
        response(json.dumps({"acts": [{"title": "Circles"}]})),
        response(json.dumps({"definitions": [], "formulas": [], "assumptions": []})),
        response(json.dumps({"shots": [{"purpose": "show fibers"}]})),
        response(scene_payload),
    ]
    fake = FakeTransport(replies)
    client = DeepSeekClient(api_key=KEY, model="deepseek-test", transport=fake)
    pipeline = DeepSeekPipeline(runs_dir=tmp_path, client=client, progress=lambda _: None)
    manifest = pipeline.run(RunRequest(prompt="Explain the Hopf fibration"))
    assert manifest["status"] == "completed"
    assert manifest["model"] == "deepseek-test"
    assert len(fake.calls) == 7
    assert manifest["attempts"][0]["mode"] == "empty-response-retry"
    cartographer_trace = json.loads(
        (tmp_path / manifest["run_id"] / "traces" / "cartographer.json").read_text()
    )
    assert cartographer_trace["retried_empty_response"] is True
    assert cartographer_trace["response"]["has_content"] is True
    intent_trace = json.loads((tmp_path / manifest["run_id"] / "traces" / "intent.json").read_text())
    assert intent_trace["exchanges"][0]["request"]["body"]["messages"][1]["content"].startswith(
        "User request:\nExplain the Hopf fibration"
    )
    assert intent_trace["exchanges"][0]["response"] == replies[0]
    assert all((tmp_path / manifest["run_id"] / name).is_file() for name in BUNDLE_FILES)


def test_first_stage_run_saves_full_request_and_response(tmp_path):
    raw_response = response(
        json.dumps(
            {
                "core_claim": "The space diagonal is sqrt(61), approximately 7.81.",
                "audience": "grade 8 learner",
                "prerequisites": ["Pythagorean theorem"],
                "scope": ["two right triangles"],
                "teaching_promise": "Build the diagonal in two steps.",
            }
        ),
        reasoning_content="Use Pythagoras twice.",
    )
    fake = FakeTransport([raw_response])
    client = DeepSeekClient(api_key=KEY, model="deepseek-test", transport=fake)
    pipeline = DeepSeekPipeline(runs_dir=tmp_path, client=client, progress=lambda _: None)
    manifest = pipeline.run_first_stage(
        RunRequest(prompt="Explain the diagonal of a 3 by 4 by 6 box with two right triangles for a grade 8 learner")
    )
    run_dir = tmp_path / manifest["run_id"]
    trace = json.loads((run_dir / "traces" / "intent.json").read_text())
    exchange = trace["exchanges"][0]
    assert manifest["status"] == "completed"
    assert manifest["stages"] == [{"stage": "intent", "artifact": "01_intent.json", "tool_calls": 0}]
    assert exchange["request"]["body"]["model"] == "deepseek-test"
    assert exchange["request"]["body"]["messages"][1]["content"].startswith("User request:")
    assert exchange["response"] == raw_response
    assert json.loads((run_dir / "01_intent.json").read_text())["audience"] == "grade 8 learner"


def test_cartographer_stage_uses_intent_artifact_and_saves_trace(tmp_path):
    intent_request = RunRequest(prompt="Explain the Hopf fibration")
    intent_payload = {"core_claim": "The Hopf fibration maps a 3-sphere onto a 2-sphere."}
    upstream_id = "intent-run"
    upstream_dir = tmp_path / upstream_id
    upstream_dir.mkdir()
    (upstream_dir / "manifest.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "prompt": intent_request.prompt,
                "stages": [{"stage": "intent", "artifact": "01_intent.json"}],
            }
        ),
        encoding="utf-8",
    )
    (upstream_dir / "01_intent.json").write_text(json.dumps(intent_payload), encoding="utf-8")
    invalid_tree = valid_tree()
    invalid_tree["edges"] = [["target", "foundation"]]
    empty_response = response("", reasoning_content="Need produce the requested graph.")
    invalid_response = response(json.dumps(invalid_tree), reasoning_content="Order the prerequisite tree.")
    raw_response = response(json.dumps(valid_tree()), reasoning_content="Correct the edge direction.")
    fake = FakeTransport([empty_response, invalid_response, raw_response])
    pipeline = DeepSeekPipeline(
        runs_dir=tmp_path,
        client=DeepSeekClient(api_key=KEY, model="deepseek-test", transport=fake),
        progress=lambda _: None,
    )

    manifest = pipeline.run_stage(intent_request, "cartographer", upstream_run_id=upstream_id)
    run_dir = tmp_path / manifest["run_id"]
    trace = json.loads((run_dir / "traces" / "cartographer.json").read_text(encoding="utf-8"))
    request_text = trace["exchanges"][0]["request"]["body"]["messages"][1]["content"]
    empty_retry_text = trace["exchanges"][1]["request"]["body"]["messages"][1]["content"]
    validation_retry_text = trace["exchanges"][2]["request"]["body"]["messages"][1]["content"]

    assert manifest["upstream_run_id"] == upstream_id
    assert manifest["stages"][0]["stage"] == "cartographer"
    assert intent_payload["core_claim"] in request_text
    assert "no visible final content" in empty_retry_text
    assert "Validation errors" in validation_retry_text
    assert trace["empty_retry_count"] == 1
    assert trace["validation_retry_count"] == 1
    assert [attempt["attempt"] for attempt in manifest["attempts"]] == [0, 1, 2]
    assert [exchange["response"] for exchange in trace["exchanges"]] == [
        empty_response,
        invalid_response,
        raw_response,
    ]
    assert validate_reverse_tree(json.loads((run_dir / "02_knowledge_map.json").read_text())) == []


def test_curriculum_stage_loads_artifacts_from_upstream_chain(tmp_path):
    prompt = "Explain the Hopf fibration"
    intent_payload = {"core_claim": "The Hopf fibration maps a 3-sphere onto a 2-sphere."}
    cartographer_payload = valid_tree()
    intent_run_id = "intent-run"
    cartographer_run_id = "cartographer-run"
    intent_dir = tmp_path / intent_run_id
    cartographer_dir = tmp_path / cartographer_run_id
    intent_dir.mkdir()
    cartographer_dir.mkdir()
    (intent_dir / "manifest.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "prompt": prompt,
                "stages": [{"stage": "intent", "artifact": "01_intent.json"}],
            }
        ),
        encoding="utf-8",
    )
    (intent_dir / "01_intent.json").write_text(json.dumps(intent_payload), encoding="utf-8")
    (cartographer_dir / "manifest.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "prompt": prompt,
                "upstream_run_id": intent_run_id,
                "stages": [{"stage": "cartographer", "artifact": "02_knowledge_map.json"}],
            }
        ),
        encoding="utf-8",
    )
    (cartographer_dir / "02_knowledge_map.json").write_text(
        json.dumps(cartographer_payload), encoding="utf-8"
    )
    raw_response = response(
        json.dumps(
            {
                "acts": [
                    {
                        "title": "Build the base diagonal",
                        "learning_goal": "Use a 3-4-5 right triangle.",
                        "prerequisite_ideas": ["Pythagorean theorem"],
                    }
                ]
            }
        ),
        reasoning_content="Order familiar ideas before the spatial diagonal.",
    )
    fake = FakeTransport([raw_response])
    pipeline = DeepSeekPipeline(
        runs_dir=tmp_path,
        client=DeepSeekClient(api_key=KEY, model="deepseek-test", transport=fake),
        progress=lambda _: None,
    )

    manifest = pipeline.run_stage(
        RunRequest(prompt=prompt),
        "curriculum",
        upstream_run_id=cartographer_run_id,
    )
    run_dir = tmp_path / manifest["run_id"]
    trace = json.loads((run_dir / "traces" / "curriculum.json").read_text(encoding="utf-8"))
    request_text = trace["exchanges"][0]["request"]["body"]["messages"][1]["content"]

    assert manifest["upstream_run_id"] == cartographer_run_id
    assert "01_intent.json" in request_text
    assert "02_knowledge_map.json" in request_text
    assert intent_payload["core_claim"] in request_text
    assert cartographer_payload["target"] in request_text
    assert trace["exchanges"][0]["response"] == raw_response
    assert json.loads((run_dir / "03_curriculum.json").read_text())["acts"][0]["title"] == (
        "Build the base diagonal"
    )


def test_math_director_stage_loads_all_three_upstream_artifacts(tmp_path):
    prompt = "Explain the Hopf fibration"
    payloads = {
        "01_intent.json": {"core_claim": "The Hopf fibration maps a 3-sphere onto a 2-sphere."},
        "02_knowledge_map.json": valid_tree(),
        "03_curriculum.json": {"acts": [{"title": "Build the prerequisites"}]},
    }
    run_ids = ["intent-run", "cartographer-run", "curriculum-run"]
    stage_names = ["intent", "cartographer", "curriculum"]
    upstream_run_id = None
    for run_id, stage_name, (artifact_name, payload) in zip(
        run_ids, stage_names, payloads.items(), strict=True
    ):
        run_dir = tmp_path / run_id
        run_dir.mkdir()
        manifest = {
            "status": "completed",
            "prompt": prompt,
            "stages": [{"stage": stage_name, "artifact": artifact_name}],
        }
        if upstream_run_id:
            manifest["upstream_run_id"] = upstream_run_id
        (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (run_dir / artifact_name).write_text(json.dumps(payload), encoding="utf-8")
        upstream_run_id = run_id

    raw_response = response(
        json.dumps(
            {
                "definitions": ["A fiber is a preimage of a point under a map."],
                "formulas": ["(z1, z2) -> z1/z2"],
                "assumptions": ["The unit 3-sphere is represented in C^2."],
                "numerical_checks": [],
            }
        ),
        reasoning_content="Check definitions and scope before directing the film.",
    )
    fake = FakeTransport([raw_response])
    pipeline = DeepSeekPipeline(
        runs_dir=tmp_path,
        client=DeepSeekClient(api_key=KEY, model="deepseek-test", transport=fake),
        progress=lambda _: None,
    )

    manifest = pipeline.run_stage(
        RunRequest(prompt=prompt),
        "math-director",
        upstream_run_id=upstream_run_id,
    )
    run_dir = tmp_path / manifest["run_id"]
    trace = json.loads((run_dir / "traces" / "math-director.json").read_text(encoding="utf-8"))
    request_text = trace["exchanges"][0]["request"]["body"]["messages"][1]["content"]

    assert manifest["upstream_run_id"] == upstream_run_id
    assert all(artifact_name in request_text for artifact_name in payloads)
    assert payloads["01_intent.json"]["core_claim"] in request_text
    assert payloads["02_knowledge_map.json"]["target"] in request_text
    assert payloads["03_curriculum.json"]["acts"][0]["title"] in request_text
    assert trace["exchanges"][0]["response"] == raw_response
    assert json.loads((run_dir / "04_math_dossier.json").read_text())["definitions"]


def test_cinematographer_stage_loads_all_four_upstream_artifacts(tmp_path):
    prompt = "Explain the diagonal of a 3 by 4 by 6 box with two right triangles"
    payloads = {
        "01_intent.json": {"core_claim": "The box's space diagonal is sqrt(61)."},
        "02_knowledge_map.json": valid_tree(),
        "03_curriculum.json": {"acts": [{"title": "Find the base diagonal"}]},
        "04_math_dossier.json": {"formulas": [{"equation": "d^2 = 3^2 + 4^2"}]},
    }
    stage_names = ["intent", "cartographer", "curriculum", "math-director"]
    upstream_run_id = None
    for index, (artifact_name, payload) in enumerate(payloads.items()):
        run_id = f"{stage_names[index]}-run"
        run_dir = tmp_path / run_id
        run_dir.mkdir()
        manifest = {
            "status": "completed",
            "prompt": prompt,
            "stages": [{"stage": stage_names[index], "artifact": artifact_name}],
        }
        if upstream_run_id:
            manifest["upstream_run_id"] = upstream_run_id
        (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (run_dir / artifact_name).write_text(json.dumps(payload), encoding="utf-8")
        upstream_run_id = run_id

    raw_response = response(
        json.dumps(
            {
                "shots": [
                    {
                        "purpose": "Show the base diagonal before the space diagonal.",
                        "objects": ["rectangular box", "3-4-5 right triangle"],
                        "labels": ["3", "4", "5"],
                        "camera_movement": "Zoom into the base, then pull back.",
                    }
                ]
            }
        ),
        reasoning_content="Keep the two right triangles visually distinct.",
    )
    fake = FakeTransport([raw_response])
    pipeline = DeepSeekPipeline(
        runs_dir=tmp_path,
        client=DeepSeekClient(api_key=KEY, model="deepseek-test", transport=fake),
        progress=lambda _: None,
    )

    manifest = pipeline.run_stage(
        RunRequest(prompt=prompt),
        "cinematographer",
        upstream_run_id=upstream_run_id,
    )
    run_dir = tmp_path / manifest["run_id"]
    trace = json.loads((run_dir / "traces" / "cinematographer.json").read_text(encoding="utf-8"))
    request_text = trace["exchanges"][0]["request"]["body"]["messages"][1]["content"]

    assert manifest["upstream_run_id"] == upstream_run_id
    assert all(artifact_name in request_text for artifact_name in payloads)
    assert payloads["01_intent.json"]["core_claim"] in request_text
    assert payloads["02_knowledge_map.json"]["target"] in request_text
    assert payloads["03_curriculum.json"]["acts"][0]["title"] in request_text
    assert payloads["04_math_dossier.json"]["formulas"][0]["equation"] in request_text
    assert trace["exchanges"][0]["response"] == raw_response
    assert json.loads((run_dir / "05_shot_list.json").read_text())["shots"][0]["purpose"].startswith(
        "Show the base diagonal"
    )


def test_composer_stage_records_tool_roundtrips_and_validates_scene(tmp_path):
    prompt = "Explain the diagonal of a 3 by 4 by 6 box with two right triangles"
    payloads = {
        "01_intent.json": {"core_claim": "The box's space diagonal is sqrt(61)."},
        "02_knowledge_map.json": valid_tree(),
        "03_curriculum.json": {"acts": [{"title": "Find the base diagonal"}]},
        "04_math_dossier.json": {"formulas": [{"equation": "d^2 = 3^2 + 4^2"}]},
        "05_shot_list.json": {"shots": [{"purpose": "Show both right triangles."}]},
    }
    stage_names = ["intent", "cartographer", "curriculum", "math-director", "cinematographer"]
    upstream_run_id = None
    for index, (artifact_name, payload) in enumerate(payloads.items()):
        run_id = f"{stage_names[index]}-run"
        run_dir = tmp_path / run_id
        run_dir.mkdir()
        manifest = {
            "status": "completed",
            "prompt": prompt,
            "stages": [{"stage": stage_names[index], "artifact": artifact_name}],
        }
        if upstream_run_id:
            manifest["upstream_run_id"] = upstream_run_id
        (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (run_dir / artifact_name).write_text(json.dumps(payload), encoding="utf-8")
        upstream_run_id = run_id

    scene_source = SCENE
    verify_call = {
        "id": "call-verify",
        "type": "function",
        "function": {
            "name": "verify_scene",
            "arguments": json.dumps({"source": scene_source}),
        },
    }
    raw_tool_response = response("", tool_calls=[verify_call])
    raw_final_response = response(
        json.dumps({"scene_name": "HopfScene", "source": scene_source}),
        reasoning_content="The scene passed static verification.",
    )
    fake = FakeTransport([raw_tool_response, raw_final_response])
    pipeline = DeepSeekPipeline(
        runs_dir=tmp_path,
        client=DeepSeekClient(api_key=KEY, model="deepseek-test", transport=fake),
        progress=lambda _: None,
    )

    manifest = pipeline.run_stage(
        RunRequest(prompt=prompt),
        "composer",
        upstream_run_id=upstream_run_id,
    )
    run_dir = tmp_path / manifest["run_id"]
    trace = json.loads((run_dir / "traces" / "composer.json").read_text(encoding="utf-8"))
    request_text = trace["exchanges"][0]["request"]["body"]["messages"][1]["content"]

    assert manifest["upstream_run_id"] == upstream_run_id
    assert all(artifact_name in request_text for artifact_name in payloads)
    assert payloads["05_shot_list.json"]["shots"][0]["purpose"] in request_text
    assert manifest["stages"][0]["tool_calls"] == 1
    assert len(trace["exchanges"]) == 2
    assert trace["exchanges"][0]["request"]["body"]["max_tokens"] == 16384
    assert trace["exchanges"][0]["request"]["body"]["thinking"] == {"type": "disabled"}
    assert trace["exchanges"][0]["response"] == raw_tool_response
    assert trace["exchanges"][1]["request"]["body"]["messages"][-1]["role"] == "tool"
    assert trace["exchanges"][1]["response"] == raw_final_response
    assert trace["tool_calls"][0]["name"] == "verify_scene"
    assert json.loads((run_dir / "validation.json").read_text())["passed"] is True
    assert (run_dir / "deepseek_scene.py").read_text(encoding="utf-8") == scene_source
