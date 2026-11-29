"""
Browser UI for onepost, for people who don't use the terminal

Start it with `onepost ui`. It runs locally and only listens on this computer.
It uses the same config, tokens, safeguards and send history (`runs/`) as the CLI
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

from onepost import platforms, runner
from onepost.config import ALL, Config, ConfigError, Destination, load_config, resolve_targets
from onepost.render import CHUNK_LIMITS, RENDERERS, split_markdown

STATUS_ICONS = {
    runner.SENT: "✅ sent",
    runner.FAILED: "❌ failed",
    runner.UNCERTAIN: "⚠️ unknown",
    runner.PENDING: "⏳ not attempted",
}


def _paths() -> tuple[Path, Path]:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    args, _ = parser.parse_known_args(sys.argv[1:])
    return args.config, args.runs_dir


def _missing_tokens(platform_names: set[str]) -> list[str]:
    variables = platforms.TOKEN_VARIABLES
    return sorted(variables[p] for p in platform_names if not os.environ.get(variables[p]))


def _status_rows(run: dict) -> list[dict]:
    return [
        {
            "Channel": dest_id,
            "Platform": state["platform"],
            "Status": STATUS_ICONS.get(state["status"], state["status"]),
            "Error": state["error"] or "",
        }
        for dest_id, state in run["targets"].items()
    ]


def _summary(run: dict) -> None:
    counts = runner.tally(run)
    message = (
        f"{counts[runner.SENT]} sent, {counts[runner.FAILED]} failed, "
        f"{counts[runner.UNCERTAIN]} unknown, {counts[runner.PENDING]} not attempted."
    )
    if counts[runner.SENT] == len(run["targets"]):
        st.success(message)
        return
    st.warning(message)
    if counts[runner.FAILED] or counts[runner.PENDING]:
        st.info("Fix the cause, then use **Resend to failed channels** in the History tab.")
    if counts[runner.UNCERTAIN]:
        st.info(
            "For ⚠️ unknown channels, look in the channel first. If the post is missing, "
            "resend from the History tab with **also resend unknown** ticked."
        )


def _deliver(run: dict, config: Config, runs_dir: Path, include_uncertain: bool = False) -> None:
    table = st.empty()
    table.dataframe(_status_rows(run), hide_index=True, width="stretch")

    def on_result(_dest_id: str, _state: dict) -> None:
        table.dataframe(_status_rows(run), hide_index=True, width="stretch")

    with st.spinner("Sending…"):
        runner.deliver(
            run,
            config,
            platforms.build_platforms(os.environ),
            runs_dir,
            include_uncertain=include_uncertain,
            on_result=on_result,
        )
    _summary(run)


def _preview(markdown: str, targets: list[Destination]) -> None:
    names = sorted({d.platform for d in targets})
    for column, name in zip(st.columns(len(names)), names):
        chunks = split_markdown(markdown, CHUNK_LIMITS[name])
        rendered = [RENDERERS[name](chunk) for chunk in chunks]
        with column:
            suffix = "s" if len(chunks) > 1 else ""
            st.markdown(f"**{name.title()}** ({len(chunks)} message{suffix})")
            for text in rendered:
                if name == "telegram":
                    # Telegram receives this HTML, so show it the way Telegram draws it.
                    st.html(
                        '<div style="white-space:pre-wrap;border:1px solid #8884;'
                        f'border-radius:8px;padding:10px">{text}</div>'
                    )
                else:
                    st.code(text, language=None, wrap_lines=True)


def _send_tab(config: Config, runs_dir: Path) -> None:
    st.subheader("1. Write the post")
    upload = st.file_uploader("Load a Markdown file (optional)", type=["md", "txt"])
    if upload is not None and st.session_state.get("loaded_file") != upload.file_id:
        st.session_state.post_text = upload.getvalue().decode("utf-8")
        st.session_state.post_name = Path(upload.name).stem
        st.session_state.loaded_file = upload.file_id
    markdown = st.text_area(
        "Post (Markdown: **bold**, `code`, [links](https://…), - lists, # headings)",
        key="post_text",
        height=260,
    )
    name = st.text_input("Short name for the history, e.g. v25-upgrade", key="post_name")

    st.subheader("2. Choose recipients")
    groups = sorted(config.groups)
    ids = [d.id for d in config.destinations]
    choices = [ALL, *groups, *ids]
    type_names = ["(none)", *config.post_types]
    post_type = st.selectbox("Post type", type_names, help="Each type maps to groups in config.yaml")
    left, right = st.columns(2)
    to = left.multiselect("Also send to", choices, help=f"'{ALL}' means every channel")
    exclude = right.multiselect("Leave out", [*groups, *ids])

    chosen_type = None if post_type == "(none)" else post_type
    if chosen_type is None and not to:
        st.info("Pick a post type, or channels under **Also send to**.")
        return
    try:
        targets = resolve_targets(config, chosen_type, to, exclude)
    except ConfigError as exc:
        st.error(str(exc))
        return
    st.dataframe(
        [{"Channel": d.id, "Platform": d.platform, "Groups": ", ".join(d.groups)} for d in targets],
        hide_index=True,
        width="stretch",
    )
    st.caption(f"{len(targets)} channels will receive this post.")

    if not markdown.strip():
        st.info("Write the post above to see a preview.")
        return

    st.subheader("3. Preview")
    _preview(markdown, targets)

    st.subheader("4. Send")
    missing = _missing_tokens({d.platform for d in targets})
    if missing:
        st.error(f"Missing tokens in .env, so nothing can be sent: {', '.join(missing)}")
        return

    allow_duplicate = False
    repeats = runner.already_received(runs_dir, markdown, targets)
    if repeats:
        st.warning(
            "This exact post already went to: "
            + ", ".join(f"{d} (run {r})" for d, r in repeats.items())
            + ". To finish an earlier send, use the History tab instead."
        )
        allow_duplicate = st.checkbox("Send again to them anyway")

    confirmed = st.checkbox(f"I checked the {len(targets)} channels and the preview")
    clicked = st.button(
        f"Send to {len(targets)} channels",
        type="primary",
        disabled=not confirmed or bool(repeats and not allow_duplicate),
    )
    if clicked:
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "post"
        run = runner.new_run(markdown, f"{slug}.md", targets)
        st.write(f"Run `{run['run_id']}`")
        _deliver(run, config, runs_dir)


def _history_tab(config: Config, runs_dir: Path) -> None:
    runs = runner.list_runs(runs_dir)[:50]
    if not runs:
        st.info("No sends yet.")
        return

    def label(run: dict) -> str:
        counts = runner.tally(run)
        return f"{run['run_id']}  ·  sent {counts[runner.SENT]}/{len(run['targets'])}"

    run_ids = [r["run_id"] for r in runs]
    run_id = st.selectbox("Send", run_ids, format_func=lambda i: label(runs[run_ids.index(i)]))
    run = runner.load_run(runs_dir, run_id)
    st.caption(f"From {run['source']}, created {run['created_at']}")
    st.dataframe(_status_rows(run), hide_index=True, width="stretch")
    with st.expander("Post text"):
        st.code(run["post"], language="markdown", wrap_lines=True)

    include_uncertain = st.checkbox(
        "Also resend ⚠️ unknown channels (only after checking the post is missing there)"
    )
    statuses = {runner.PENDING, runner.FAILED} | ({runner.UNCERTAIN} if include_uncertain else set())
    remaining = [i for i, s in run["targets"].items() if s["status"] in statuses]
    if not remaining:
        st.success("Nothing to resend.")
        return
    st.write("Will resend to: " + ", ".join(remaining))
    missing = _missing_tokens({run["targets"][i]["platform"] for i in remaining})
    if missing:
        st.error(f"Missing tokens in .env: {', '.join(missing)}")
        return
    if st.button(f"Resend to {len(remaining)} channels", type="primary"):
        _deliver(run, config, runs_dir, include_uncertain=include_uncertain)


def _check_tab(config: Config) -> None:
    st.write("Tests that each channel is reachable. Posts nothing.")
    if not st.button("Check all channels"):
        return
    built = platforms.build_platforms(os.environ)
    rows = []
    with st.spinner("Checking…"):
        for dest in config.destinations:
            platform = built.get(dest.platform)
            if platform is None:
                ok, detail = False, f"{platforms.TOKEN_VARIABLES[dest.platform]} is not set"
                warnings: list[str] = []
            else:
                try:
                    result = platform.check(dest)
                    ok, detail, warnings = result.ok, result.detail, result.warnings
                except platforms.SendError as exc:
                    ok, detail, warnings = False, str(exc), []
            rows.append(
                {
                    "Channel": dest.id,
                    "OK": "✅" if ok else "❌",
                    "Detail": detail,
                    "Warnings": "; ".join(warnings),
                }
            )
    st.dataframe(rows, hide_index=True, width="stretch")


def main() -> None:
    st.set_page_config(page_title="onepost", page_icon="📣", layout="wide")
    load_dotenv(Path.cwd() / ".env")
    config_path, runs_dir = _paths()
    st.title("📣 onepost")
    st.caption("Send one announcement to all 1:1 partner channels on Telegram and Slack.")
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        st.error(f"Config problem: {exc}")
        st.stop()

    send, history, check = st.tabs(["Send", "History", "Check channels"])
    with send:
        _send_tab(config, runs_dir)
    with history:
        _history_tab(config, runs_dir)
    with check:
        _check_tab(config)


main()
