"""
Command line interface.
See docs/GUIDE.md for how to use it
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
import time
import webbrowser
from collections.abc import Mapping
from pathlib import Path

import httpx
from dotenv import load_dotenv

from . import runner
from .config import Config, ConfigError, Destination, load_config, resolve_targets
from .platforms import TOKEN_VARIABLES, Platform, SendError, build_platforms
from .render import CHUNK_LIMITS, RENDERERS, split_markdown

EXIT_OK, EXIT_INCOMPLETE, EXIT_USAGE = 0, 1, 2


def _names(value: str) -> list[str]:
    return [name.strip() for name in value.split(",") if name.strip()]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="onepost", description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=Path("config.yaml"), help="config file")
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"), help="send history folder")
    commands = parser.add_subparsers(dest="command", required=True)

    send = commands.add_parser("send", help="send a post (asks for confirmation first)")
    send.add_argument("post", type=Path, help="Markdown file containing the post")
    send.add_argument("--type", help="post type from the config, e.g. upgrade")
    send.add_argument(
        "--to",
        type=_names,
        help="groups or destination ids, comma separated; 'all' for every destination",
    )
    send.add_argument("--exclude", type=_names, help="groups or destination ids to leave out")
    send.add_argument("--dry-run", action="store_true", help="show the result; send nothing")
    send.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    send.add_argument(
        "--allow-duplicate", action="store_true", help="send even if already sent to a target"
    )

    resume = commands.add_parser("resume", help="finish a send that didn't fully complete")
    resume.add_argument("run_id")
    resume.add_argument(
        "--include-uncertain",
        action="store_true",
        help="also resend where the outcome was unknown (may post twice)",
    )
    resume.add_argument("--yes", action="store_true", help="skip the confirmation prompt")

    status = commands.add_parser("status", help="show recent sends, or one in detail")
    status.add_argument("run_id", nargs="?")

    commands.add_parser("check", help="check tokens and access to every destination")

    targets = commands.add_parser("targets", help="list destinations, optionally for one type")
    targets.add_argument("--type", help="only show who this post type reaches")

    ui = commands.add_parser("ui", help="open the browser UI (local only)")
    ui.add_argument("--port", type=int, default=8501, help="port on this computer")

    discover = commands.add_parser("discover", help="list chats a bot can see, to find their IDs")
    discover.add_argument("platform", choices=sorted(TOKEN_VARIABLES))
    return parser


def _print_targets(targets: list[Destination]) -> None:
    width = max(len(d.id) for d in targets)
    for dest in targets:
        print(f"  {dest.id:<{width}}  {dest.platform}")


def _missing_tokens(platform_names: set[str], env: Mapping[str, str]) -> list[str]:
    return sorted(TOKEN_VARIABLES[p] for p in platform_names if not env.get(TOKEN_VARIABLES[p]))


def _confirm(prompt: str) -> bool:
    try:
        return input(f"{prompt} Type 'yes' to continue: ").strip().lower() == "yes"
    except EOFError:
        return False


def _print_preview(markdown: str, targets: list[Destination]) -> None:
    for name in sorted({d.platform for d in targets}):
        chunks = split_markdown(markdown, CHUNK_LIMITS[name])
        suffix = "s" if len(chunks) > 1 else ""
        print(f"\n--- {name} ({len(chunks)} message{suffix}) ---")
        print("\n~~~ next message ~~~\n".join(RENDERERS[name](c) for c in chunks))


def _on_result(dest_id: str, state: dict) -> None:
    marks = {runner.SENT: "ok", runner.FAILED: "FAILED", runner.UNCERTAIN: "UNKNOWN"}
    line = f"  {marks.get(state['status'], state['status']):<7} {dest_id}"
    if state["error"]:
        line += f": {state['error']}"
    print(line, flush=True)


def _finish(run: dict) -> int:
    counts = runner.tally(run)
    print(
        f"\n{counts[runner.SENT]} sent, {counts[runner.FAILED]} failed, "
        f"{counts[runner.UNCERTAIN]} unknown, {counts[runner.PENDING]} not attempted."
    )
    run_id = run["run_id"]
    if counts[runner.FAILED] or counts[runner.PENDING]:
        print(f"Fix the cause, then finish with: onepost resume {run_id}")
    if counts[runner.UNCERTAIN]:
        print(
            "For 'unknown' destinations, look in the channel. If the post is missing, run: "
            f"onepost resume {run_id} --include-uncertain"
        )
    done = counts[runner.SENT] == len(run["targets"])
    return EXIT_OK if done else EXIT_INCOMPLETE


def _deliver(run: dict, config: Config, platforms: dict[str, Platform], args) -> int:
    include_uncertain = getattr(args, "include_uncertain", False)
    try:
        runner.deliver(
            run,
            config,
            platforms,
            args.runs_dir,
            include_uncertain=include_uncertain,
            on_result=_on_result,
        )
    except KeyboardInterrupt:
        # Any destination interrupted mid-post keeps its saved position, so resume
        # continues from the first unsent part.
        print("\nStopped.")
        runner.save_run(args.runs_dir, run)
    return _finish(run)


def _cmd_send(args, env: Mapping[str, str]) -> int:
    config = load_config(args.config)
    targets = resolve_targets(config, args.type, args.to, args.exclude)
    if not args.post.exists():
        raise ConfigError(f"Post file not found: {args.post}")
    markdown = args.post.read_text(encoding="utf-8")
    if not markdown.strip():
        raise ConfigError(f"Post file is empty: {args.post}")

    print(f"Post: {args.post}\nDestinations ({len(targets)}):")
    _print_targets(targets)

    if args.dry_run:
        _print_preview(markdown, targets)
        print("\nDry run: nothing was sent.")
        return EXIT_OK

    # Stop before anything goes out, rather than half-sending and failing a platform.
    missing = _missing_tokens({d.platform for d in targets}, env)
    if missing:
        raise ConfigError(f"Missing tokens, nothing was sent: {missing}")

    repeats = runner.already_received(args.runs_dir, markdown, targets)
    if repeats and not args.allow_duplicate:
        print("\nThis exact post already went to:")
        for dest_id, run_id in repeats.items():
            print(f"  {dest_id} (run {run_id})")
        print(
            "Nothing was sent. To finish an earlier send use 'onepost resume <run>'; "
            "to send again anyway use --allow-duplicate."
        )
        return EXIT_USAGE

    if not args.yes and not _confirm(f"\nSend to these {len(targets)} destinations?"):
        print("Cancelled: nothing was sent.")
        return EXIT_USAGE

    run = runner.new_run(markdown, str(args.post), targets)
    print(f"\nRun {run['run_id']}")
    return _deliver(run, config, build_platforms(env), args)


def _cmd_resume(args, env: Mapping[str, str]) -> int:
    config = load_config(args.config)
    run = runner.load_run(args.runs_dir, args.run_id)
    if run is None:
        raise ConfigError(f"No such run: {args.run_id}")

    statuses = {runner.PENDING, runner.FAILED}
    if args.include_uncertain:
        statuses.add(runner.UNCERTAIN)
    remaining = [i for i, s in run["targets"].items() if s["status"] in statuses]
    if not remaining:
        print("Nothing to resend.")
        return _finish(run)

    print("Will send to:")
    for dest_id in remaining:
        print(f"  {dest_id}")
    platform_names = {run["targets"][i]["platform"] for i in remaining}
    missing = _missing_tokens(platform_names, env)
    if missing:
        raise ConfigError(f"Missing tokens, nothing was sent: {missing}")
    if not args.yes and not _confirm(f"\nResume for {len(remaining)} destinations?"):
        print("Cancelled: nothing was sent.")
        return EXIT_USAGE
    return _deliver(run, config, build_platforms(env), args)


def _cmd_status(args) -> int:
    if args.run_id is None:
        runs = runner.list_runs(args.runs_dir)[:20]
        if not runs:
            print("No sends yet.")
        for run in runs:
            counts = runner.tally(run)
            print(
                f"{run['run_id']}  sent {counts[runner.SENT]}/{len(run['targets'])}"
                f"  failed {counts[runner.FAILED]}  unknown {counts[runner.UNCERTAIN]}"
            )
        return EXIT_OK

    run = runner.load_run(args.runs_dir, args.run_id)
    if run is None:
        raise ConfigError(f"No such run: {args.run_id}")
    print(f"Run {run['run_id']} from {run['source']}, created {run['created_at']}")
    for dest_id, state in run["targets"].items():
        line = f"  {state['status']:<9} {dest_id}"
        if state["chunks_total"] > 1:
            line += f" ({state['chunks_sent']}/{state['chunks_total']} messages)"
        if state["error"]:
            line += f": {state['error']}"
        print(line)
    return EXIT_OK


def _cmd_check(args, env: Mapping[str, str]) -> int:
    config = load_config(args.config)
    print(f"Config OK: {len(config.destinations)} destinations.")
    platforms = build_platforms(env)
    healthy = True
    for dest in config.destinations:
        platform = platforms.get(dest.platform)
        if platform is None:
            print(f"  FAIL  {dest.id}: {TOKEN_VARIABLES[dest.platform]} is not set")
            healthy = False
            continue
        try:
            result = platform.check(dest)
        except SendError as exc:
            print(f"  FAIL  {dest.id}: {exc}")
            healthy = False
            continue
        print(f"  {'ok' if result.ok else 'FAIL':<4}  {dest.id}: {result.detail}")
        healthy = healthy and result.ok
        for warning in result.warnings:
            print(f"        warning: {warning}")
    print("All destinations reachable." if healthy else "Some destinations need attention.")
    return EXIT_OK if healthy else EXIT_INCOMPLETE


def _cmd_targets(args) -> int:
    config = load_config(args.config)
    if args.type:
        _print_targets(resolve_targets(config, args.type))
        return EXIT_OK
    if not config.destinations:
        print("No destinations configured.")
        return EXIT_OK
    _print_targets(list(config.destinations))
    print("\nPost types:")
    for post_type in config.post_types.values():
        print(f"  {post_type.name}: {', '.join(post_type.groups)}")
    return EXIT_OK


def _cmd_discover(args, env: Mapping[str, str]) -> int:
    missing = _missing_tokens({args.platform}, env)
    if missing:
        raise ConfigError(f"Missing token: {missing[0]}")
    chats = build_platforms(env)[args.platform].discover()
    if not chats:
        print("No chats found.")
        if args.platform == "telegram":
            print(
                "Telegram only reports recent activity (up to 24 hours). Re-add the bot to "
                "the chat, or post a message there, then try again."
            )
        return EXIT_OK
    width = max(len(c.target) for c in chats)
    for chat in chats:
        print(f"{chat.target:<{width}}  {chat.name}  [{chat.kind}]")
    return EXIT_OK


def _cmd_ui(args) -> int:
    if importlib.util.find_spec("streamlit") is None:
        raise ConfigError("The UI needs Streamlit. Install it with: pip install -e '.[ui]'")
    command = [
        sys.executable, "-m", "streamlit", "run", str(Path(__file__).with_name("web.py")),
        # Only reachable from this computer: anyone who can open the page can send.
        "--server.address", "127.0.0.1",
        "--server.port", str(args.port),
        # Headless skips Streamlit's first-run email prompt, which otherwise waits
        # silently in the terminal and the page never loads. We open the browser below.
        "--server.headless", "true",
        "--browser.gatherUsageStats", "false",
        "--", "--config", str(args.config), "--runs-dir", str(args.runs_dir),
    ]  # fmt: skip
    url = f"http://localhost:{args.port}"
    server = subprocess.Popen(command)
    try:
        if _wait_until_up(url, server):
            print(f"\nonepost UI is running at {url} (press Ctrl+C here to stop)", flush=True)
            webbrowser.open(url)
        else:
            print(f"The UI didn't start; see the messages above. Is port {args.port} in use?")
        return server.wait()
    except KeyboardInterrupt:
        server.terminate()
        server.wait()
        return EXIT_OK


def _wait_until_up(url: str, server: subprocess.Popen, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and server.poll() is None:
        try:
            if httpx.get(f"{url}/_stcore/health", timeout=1.0).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    return False


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    load_dotenv(Path.cwd() / ".env")
    env = os.environ
    try:
        if args.command == "send":
            return _cmd_send(args, env)
        if args.command == "resume":
            return _cmd_resume(args, env)
        if args.command == "status":
            return _cmd_status(args)
        if args.command == "check":
            return _cmd_check(args, env)
        if args.command == "targets":
            return _cmd_targets(args)
        if args.command == "ui":
            return _cmd_ui(args)
        return _cmd_discover(args, env)
    except (ConfigError, SendError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
