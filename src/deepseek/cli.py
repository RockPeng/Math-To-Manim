"""CLI for the independent DeepSeek Math-To-Manim pipeline."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from deepseek import __version__
from deepseek.client import DeepSeekClient, DeepSeekSettings
from deepseek.models import MANIFEST_FILE, RunRequest
from deepseek.pipeline import DeepSeekPipeline, default_runs_dir


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="math-to-manim-deepseek")
    parser.add_argument("--version", action="version", version=f"math-to-manim-deepseek {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="Plan and create a DeepSeek Manim scene")
    run.add_argument("prompt")
    run.add_argument("--offline", action="store_true", help="Write a deterministic rehearsal without API calls")
    run.add_argument("--render", action="store_true", help="Render the validated scene with Manim")
    run.add_argument(
        "--stage",
        choices=[
            "intent",
            "cartographer",
            "curriculum",
            "math-director",
            "cinematographer",
            "composer",
        ],
        help="Run only the selected pipeline stage",
    )
    run.add_argument("--from-run", help="Use a completed run as upstream input for a later stage")
    run.add_argument("-q", "--quality", default="l", choices=["l", "m", "h", "p", "k"])
    run.add_argument("--max-repairs", type=int, default=2, choices=range(6))

    doctor = commands.add_parser("doctor", help="Check DeepSeek configuration")
    doctor.add_argument("--ping", action="store_true", help="Make a live request to verify the API key")

    runs = commands.add_parser("runs", help="List saved DeepSeek runs")
    runs.add_argument("--limit", type=int, default=20)
    status = commands.add_parser("status", help="Show a saved run manifest")
    status.add_argument("run_id")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "doctor":
        settings = DeepSeekSettings.from_env()
        print(f"endpoint: {settings.base_url}/chat/completions")
        print(f"model: {settings.model}")
        print(f"API key: {'set' if settings.api_key else 'missing (set DEEPSEEK_API_KEY)'}")
        if args.ping:
            ok, detail = DeepSeekClient.from_env().ping()
            print(detail)
            return 0 if ok else 1
        return 0 if settings.api_key else 1

    pipeline = DeepSeekPipeline()
    if args.command == "run":
        request = RunRequest(
            prompt=args.prompt,
            offline=args.offline,
            render=args.render,
            quality=args.quality,
            max_repairs=args.max_repairs,
        )
        if args.stage:
            if args.render:
                raise ValueError("--render is only supported when running the full pipeline")
            if args.stage != "intent" and not args.from_run:
                raise ValueError(f"--stage {args.stage} requires --from-run")
            if args.stage == "intent" and args.from_run:
                raise ValueError("--from-run is only supported with a later stage")
            result = pipeline.run_stage(request, args.stage, upstream_run_id=args.from_run)
        else:
            result = pipeline.run(request)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    if args.command == "runs":
        for path in sorted(pipeline.runs_dir.glob(f"*/{MANIFEST_FILE}"), reverse=True)[: max(1, args.limit)]:
            manifest = json.loads(path.read_text(encoding="utf-8"))
            print(f"{manifest['run_id']}\t{manifest['status']}\t{manifest['prompt']}")
        return 0

    if Path(args.run_id).name != args.run_id:
        raise ValueError("run_id must be a single directory name")
    manifest_path = pipeline.runs_dir / args.run_id / MANIFEST_FILE
    if not manifest_path.is_file():
        raise FileNotFoundError(f"unknown DeepSeek run: {args.run_id}")
    print(manifest_path.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
