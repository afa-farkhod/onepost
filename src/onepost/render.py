"""
Split a Markdown post to fit a platform's limit, and convert it to that platform's format

Posts are written once in ordinary Markdown. Telegram needs HTML and Slack needs
its own "mrkdwn" dialect. Splitting happens
before conversion so a message is never cut through the middle of generated markup
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from dataclasses import dataclass

_INLINE = re.compile(
    r"`(?P<code>[^`\n]+)`"
    r"|\[(?P<label>[^\]\n]+)\]\((?P<url>https?://[^\s)]+)\)"
    r"|\*\*(?P<bold>.+?)\*\*"
    r"|__(?P<bold2>.+?)__"
    r"|(?<![\w*])\*(?!\s)(?P<em>[^*\n]+?)(?<!\s)\*(?![\w*])"
    r"|(?<![\w_])_(?!\s)(?P<em2>[^_\n]+?)(?<!\s)_(?![\w_])"
)
_HEADING = re.compile(r"#{1,6}\s+(.*)")
_BULLET = re.compile(r"(\s*)[-*]\s+(.*)")
_QUOTE = re.compile(r">\s?(.*)")


def _is_fence(line: str) -> bool:
    return line.lstrip().startswith("```")


def _blocks(text: str) -> list[str]:
    """
    Split into paragraphs, keeping each fenced code block whole (and always closed)
    """
    blocks: list[str] = []
    current: list[str] = []
    in_fence = False
    for line in text.strip().splitlines():
        if _is_fence(line):
            if not in_fence and current:
                blocks.append("\n".join(current))
                current = []
            current.append(line)
            if in_fence:
                blocks.append("\n".join(current))
                current = []
            in_fence = not in_fence
        elif in_fence or line.strip():
            current.append(line)
        elif current:
            blocks.append("\n".join(current))
            current = []
    if in_fence:
        current.append("```")
    if current:
        blocks.append("\n".join(current))
    return blocks


def _cut_line(line: str, limit: int) -> list[str]:
    """
    Break one over-long line, at a space where there is one
    """
    parts = []
    while len(line) > limit:
        cut = line.rfind(" ", 1, limit + 1)
        if cut == -1:
            cut = limit
        parts.append(line[:cut].rstrip())
        line = line[cut:].lstrip()
    if line:
        parts.append(line)
    return parts


def _pack(pieces: list[str], limit: int, separator: str) -> list[str]:
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        candidate = f"{current}{separator}{piece}" if current else piece
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = piece
    if current:
        chunks.append(current)
    return chunks


def _split_block(block: str, limit: int) -> list[str]:
    lines = block.splitlines()
    if not _is_fence(lines[0]):
        pieces = [part for line in lines for part in _cut_line(line, limit)]
        return _pack(pieces, limit, "\n")

    # A long code block continues in the next message: close the fence and reopen it.
    opener, closer = lines[0], "```"
    room = limit - len(opener) - len(closer) - 2
    pieces = [part for line in lines[1:-1] for part in (_cut_line(line, room) or [""])]
    return [f"{opener}\n{body}\n{closer}" for body in _pack(pieces, room, "\n")]


def split_markdown(text: str, limit: int) -> list[str]:
    """
    Split a post into chunks of at most `limit` characters, preferring paragraph breaks
    """
    pieces: list[str] = []
    for block in _blocks(text):
        pieces.extend([block] if len(block) <= limit else _split_block(block, limit))
    return _pack(pieces, limit, "\n\n")


@dataclass(frozen=True)
class _Style:
    escape: Callable[[str], str]
    code: Callable[[str], str]
    link: Callable[[str, str], str]
    bold: Callable[[str], str]
    italic: Callable[[str], str]
    pre: Callable[[str, str], str]
    quote: Callable[[list[str]], str]


def _inline(text: str, style: _Style) -> str:
    out: list[str] = []
    position = 0
    for match in _INLINE.finditer(text):
        out.append(style.escape(text[position : match.start()]))
        position = match.end()
        groups = match.groupdict()
        if groups["code"] is not None:
            out.append(style.code(style.escape(groups["code"])))
        elif groups["url"] is not None:
            out.append(style.link(_inline(groups["label"], style), groups["url"]))
        elif groups["bold"] is not None or groups["bold2"] is not None:
            out.append(style.bold(_inline(groups["bold"] or groups["bold2"], style)))
        else:
            out.append(style.italic(_inline(groups["em"] or groups["em2"], style)))
    out.append(style.escape(text[position:]))
    return "".join(out)


def _convert(markdown: str, style: _Style) -> str:
    out: list[str] = []
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if _is_fence(line):
            language = line.strip().removeprefix("```").strip()
            body: list[str] = []
            i += 1
            while i < len(lines) and not _is_fence(lines[i]):
                body.append(lines[i])
                i += 1
            out.append(style.pre(style.escape("\n".join(body)), language))
        elif _QUOTE.fullmatch(line):
            quoted: list[str] = []
            while i < len(lines) and (match := _QUOTE.fullmatch(lines[i])):
                quoted.append(_inline(match[1], style))
                i += 1
            out.append(style.quote(quoted))
            continue
        elif match := _HEADING.fullmatch(line):
            # Platforms without headings get bold. Markers inside the heading are
            # removed so "## **Title**" doesn't turn into nested bold.
            out.append(style.bold(_inline(match[1].replace("**", ""), style)))
        elif match := _BULLET.fullmatch(line):
            out.append(f"{match[1]}• {_inline(match[2], style)}")
        else:
            out.append(_inline(line, style))
        i += 1
    return "\n".join(out)


def _escape_slack(text: str) -> str:
    # These three characters are the only ones Slack requires escaped. Escaping
    # "<" is also what stops a post from triggering <!channel> pings.
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _telegram_pre(body: str, language: str) -> str:
    if language:
        return f'<pre><code class="language-{html.escape(language)}">{body}</code></pre>'
    return f"<pre>{body}</pre>"


_TELEGRAM = _Style(
    escape=lambda t: html.escape(t, quote=False),
    code=lambda t: f"<code>{t}</code>",
    link=lambda label, url: f'<a href="{html.escape(url)}">{label}</a>',
    bold=lambda t: f"<b>{t}</b>",
    italic=lambda t: f"<i>{t}</i>",
    pre=_telegram_pre,
    quote=lambda lines: "<blockquote>" + "\n".join(lines) + "</blockquote>",
)

_SLACK = _Style(
    escape=_escape_slack,
    code=lambda t: f"`{t}`",
    link=lambda label, url: f"<{_escape_slack(url)}|{label}>",
    bold=lambda t: f"*{t}*",
    italic=lambda t: f"_{t}_",
    pre=lambda body, _language: f"```\n{body}\n```",
    quote=lambda lines: "\n".join(f"&gt; {line}" for line in lines),
)

def to_telegram(markdown: str) -> str:
    return _convert(markdown, _TELEGRAM)

def to_slack(markdown: str) -> str:
    return _convert(markdown, _SLACK)

RENDERERS: dict[str, Callable[[str], str]] = {
    "telegram": to_telegram,
    "slack": to_slack,
}

# Measured on the Markdown source, slightly under each platform's real limit:
# Telegram 4096 after parsing; Slack recommends 4000.
CHUNK_LIMITS = {"telegram": 4000, "slack": 3900}
