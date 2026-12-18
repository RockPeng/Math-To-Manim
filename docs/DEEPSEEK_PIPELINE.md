# DeepSeek pipeline

`src/deepseek/` is an independent DeepSeek chat-completions silo. It does not
route through Astra or another provider. The six stages write inspectable
artifacts under `runs/deepseek/<run-id>/`; the composer can call the local
`verify_scene` tool, and the harness validates the final scene before optional
Manim rendering.

## Setup

Set `DEEPSEEK_API_KEY` in the process environment or in a gitignored `.env`
file in the current working directory. Process environment values take
precedence. Optionally configure `DEEPSEEK_MODEL`, `DEEPSEEK_BASE_URL`, and
`DEEPSEEK_TIMEOUT`. Credentials are never printed in the CLI output.

```powershell
python -m pip install -e .
math-to-manim-deepseek doctor
math-to-manim-deepseek run "Explain the geometry of the Hopf fibration" --offline
math-to-manim-deepseek run "Explain the geometry of the Hopf fibration" --stage intent
math-to-manim-deepseek run "Explain the geometry of the Hopf fibration" --stage cartographer --from-run <intent-run-id>
math-to-manim-deepseek run "Explain the geometry of the Hopf fibration" --stage curriculum --from-run <cartographer-run-id>
math-to-manim-deepseek run "Explain the geometry of the Hopf fibration" --stage math-director --from-run <curriculum-run-id>
math-to-manim-deepseek run "Explain the geometry of the Hopf fibration" --stage cinematographer --from-run <math-director-run-id>
math-to-manim-deepseek run "Explain the geometry of the Hopf fibration" --stage composer --from-run <cinematographer-run-id>
math-to-manim-deepseek run "Explain the geometry of the Hopf fibration" --render
```

`doctor --ping` performs a live connectivity request. Offline runs make no
provider calls; they exercise the artifact contract and static scene checks.
`run --stage intent` executes only the first stage and saves its JSON and
manifest. Per-stage traces contain each complete chat-completions request body
and raw JSON response, including any model reasoning fields returned by the
provider; do not share these traces if they contain sensitive prompt content.
`run --stage cartographer --from-run <intent-run-id>` executes the second stage
using the completed intent artifact from the specified run. The prompt must
match the upstream run. Empty responses and invalid knowledge maps are retained
in the trace and each receive at most one feedback retry. Later standalone
stages load their required artifacts by following the upstream-run chain.
Rendering requires Manim to be installed (`python -m pip install -e ".[render]"`).

## Configuration and evidence

- `DEEPSEEK_API_KEY`: bearer credential (required for live runs).
- `DEEPSEEK_MODEL`: model identifier (default `deepseek-flash`).
- `DEEPSEEK_BASE_URL`: API base URL (default `https://api.deepseek.com`).
- `DEEPSEEK_TIMEOUT`: request timeout in seconds (default `600`).
- `M2M_RUNS_DIR`: optional root for run data; DeepSeek writes into its
  `deepseek/` child directory.

Full runs store their request, stage JSON, scene, validation report, manifest
and per-stage traces. Static checks are not an OS sandbox; generated Manim code
should only be run in an environment you trust.
