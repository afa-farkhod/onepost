"""
Deliver a post to a list of destinations, recording progress after every message

Each send creates a "run": a JSON file holding the post text and each destination's
status. That record is what lets a partly failed send be finished later without
posting twice to anyone who already received it
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from .config import Config, Destination
from .platforms import Platform, SendError
from .render import CHUNK_LIMITS, split_markdown

PENDING, SENT, FAILED, UNCERTAIN = "pending", "sent", "failed", "uncertain"

# Telegram and Slack both allow about one message per second in a single chat.
SAME_CHAT_DELAY = 1.1
BETWEEN_CHATS_DELAY = 0.05


def post_hash(markdown: str) -> str:
    return hashlib.sha256(markdown.strip().encode("utf-8")).hexdigest()


def new_run(markdown: str, source: str, targets: list[Destination]) -> dict:
    now = datetime.now(timezone.utc)
    slug = re.sub(r"[^a-z0-9]+", "-", Path(source).stem.lower()).strip("-") or "post"
    return {
        "run_id": f"{now:%Y%m%d-%H%M%S}-{slug}",
        "created_at": now.isoformat(timespec="seconds"),
        "source": source,
        "post_sha256": post_hash(markdown),
        "post": markdown,
        "targets": {
            d.id: {
                "platform": d.platform,
                "status": PENDING,
                "chunks_total": len(split_markdown(markdown, CHUNK_LIMITS[d.platform])),
                "chunks_sent": 0,
                "message_ids": [],
                "error": None,
            }
            for d in targets
        },
    }


def run_path(runs_dir: Path, run_id: str) -> Path:
    return runs_dir / f"{run_id}.json"


def save_run(runs_dir: Path, run: dict) -> None:
    """
    Replace the run file atomically, readable only by the owner (it may be embargoed)
    """
    runs_dir.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=runs_dir, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(run, file, indent=2, ensure_ascii=False)
        os.replace(temp, run_path(runs_dir, run["run_id"]))
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def load_run(runs_dir: Path, run_id: str) -> dict | None:
    path = run_path(runs_dir, run_id)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def list_runs(runs_dir: Path) -> list[dict]:
    """
    All runs, newest first
    """
    paths = sorted(runs_dir.glob("*.json"), reverse=True) if runs_dir.exists() else []
    return [json.loads(p.read_text(encoding="utf-8")) for p in paths]


def already_received(runs_dir: Path, markdown: str, targets: list[Destination]) -> dict[str, str]:
    """
    Destinations that have (or may have) received this exact post, mapped to the run
    """
    digest = post_hash(markdown)
    wanted = {d.id for d in targets}
    found: dict[str, str] = {}
    for run in list_runs(runs_dir):
        if run["post_sha256"] != digest:
            continue
        for dest_id, state in run["targets"].items():
            started = state["status"] in (SENT, UNCERTAIN) or state["chunks_sent"] > 0
            if dest_id in wanted and started:
                found.setdefault(dest_id, run["run_id"])
    return found


def deliver(
    run: dict,
    config: Config,
    platforms: dict[str, Platform],
    runs_dir: Path,
    include_uncertain: bool = False,
    on_result: Callable[[str, dict], None] = lambda _id, _state: None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """
    Send to every destination still owed the post. Progress is saved as it goes
    """
    retryable = {PENDING, FAILED} | ({UNCERTAIN} if include_uncertain else set())
    save_run(runs_dir, run)

    for dest_id, state in run["targets"].items():
        if state["status"] not in retryable:
            continue
        dest = config.destination(dest_id)
        platform = platforms.get(state["platform"])
        if dest is None or platform is None:
            reason = "no longer in the config" if dest is None else "platform token is not set"
            state.update(status=FAILED, error=reason)
        else:
            _deliver_one(run, dest, platform, state, runs_dir, sleep)
        save_run(runs_dir, run)
        on_result(dest_id, state)
        sleep(BETWEEN_CHATS_DELAY)


def _deliver_one(
    run: dict,
    dest: Destination,
    platform: Platform,
    state: dict,
    runs_dir: Path,
    sleep: Callable[[float], None],
) -> None:
    chunks = split_markdown(run["post"], CHUNK_LIMITS[dest.platform])
    state["error"] = None
    # A resume starts at the first part not yet sent, never from the beginning.
    for index in range(state["chunks_sent"], len(chunks)):
        if index > 0:
            sleep(SAME_CHAT_DELAY)
        try:
            message_id = platform.send(dest, platform.render(chunks[index]))
        except SendError as exc:
            state.update(status=UNCERTAIN if exc.uncertain else FAILED, error=str(exc))
            return
        state["message_ids"].append(message_id)
        state["chunks_sent"] = index + 1
        save_run(runs_dir, run)
    state["status"] = SENT


def tally(run: dict) -> dict[str, int]:
    counts = {PENDING: 0, SENT: 0, FAILED: 0, UNCERTAIN: 0}
    for state in run["targets"].values():
        counts[state["status"]] += 1
    return counts
