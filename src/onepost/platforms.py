"""
Thin clients for the two chat APIs: post a message, check access, list chats

Delivery results distinguish "definitely not posted" from "unknown". Once a request
has reached the server, a timeout or 5xx may still have posted the message, so those
are never retried automatically: partners shouldn't get a security notice twice
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

import httpx

from .config import Destination
from .render import RENDERERS

MAX_ATTEMPTS = 4
MAX_RATE_LIMIT_WAIT = 90.0


class SendError(Exception):
    """
    A request failed. `uncertain` means the message may have been posted anyway
    """

    def __init__(self, message: str, uncertain: bool = False):
        super().__init__(message)
        self.uncertain = uncertain


@dataclass
class CheckResult:
    ok: bool
    detail: str
    warnings: list[str] = field(default_factory=list)


@dataclass
class Chat:
    target: str
    name: str
    kind: str


def _json(response: httpx.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _retry_after(response: httpx.Response) -> float:
    body = _json(response)
    candidates = (
        response.headers.get("retry-after"),
        (body.get("parameters") or {}).get("retry_after"),  # Telegram
    )
    for value in candidates:
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return 5.0


class Platform:
    name = ""

    def __init__(
        self,
        token: str,
        client: httpx.Client,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.token = token
        self.client = client
        self.sleep = sleep

    def render(self, markdown: str) -> str:
        return RENDERERS[self.name](markdown)

    def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        """
        Send a request, retrying only when the message cannot have been posted

        Error text is built from exception type names rather than str(exc), because
        Telegram puts the bot token in the URL and httpx messages can include the URL
        """
        for attempt in range(1, MAX_ATTEMPTS + 1):
            final = attempt == MAX_ATTEMPTS
            try:
                response = self.client.request(method, url, **kwargs)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                if final:
                    raise SendError(f"could not connect ({type(exc).__name__})") from None
                self.sleep(2**attempt)
                continue
            except httpx.HTTPError as exc:
                raise SendError(
                    f"no reply from {self.name} ({type(exc).__name__}); "
                    "the message may have been posted",
                    uncertain=True,
                ) from None

            if response.status_code == 429:
                wait = _retry_after(response)
                if final or wait > MAX_RATE_LIMIT_WAIT:
                    raise SendError(f"rate limited for {wait:.0f}s; run 'onepost resume' later")
                self.sleep(wait)
                continue
            if response.status_code >= 500:
                raise SendError(
                    f"{self.name} server error {response.status_code}; "
                    "the message may have been posted",
                    uncertain=True,
                )
            return response
        raise AssertionError("unreachable")

    def send(self, dest: Destination, text: str) -> str:
        """
        Post a message and return its ID
        """
        raise NotImplementedError

    def check(self, dest: Destination) -> CheckResult:
        raise NotImplementedError

    def discover(self) -> list[Chat]:
        raise NotImplementedError


class Telegram(Platform):
    name = "telegram"

    def _api(self, method: str, payload: dict | None = None) -> dict:
        response = self._request(
            "POST", f"https://api.telegram.org/bot{self.token}/{method}", json=payload or {}
        )
        body = _json(response)
        if not body:
            raise SendError(f"unreadable reply from Telegram (HTTP {response.status_code})", True)
        if not body.get("ok"):
            new_id = (body.get("parameters") or {}).get("migrate_to_chat_id")
            if new_id:
                raise SendError(f"group was upgraded; change its target to {new_id} in the config")
            raise SendError(f"Telegram: {body.get('description', 'unknown error')}")
        return body["result"]

    def send(self, dest: Destination, text: str) -> str:
        result = self._api(
            "sendMessage",
            {
                "chat_id": dest.target,
                "text": text,
                "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": True},
            },
        )
        return str(result["message_id"])

    def check(self, dest: Destination) -> CheckResult:
        me = self._api("getMe")
        chat = self._api("getChat", {"chat_id": dest.target})
        member = self._api("getChatMember", {"chat_id": dest.target, "user_id": me["id"]})
        title = chat.get("title") or chat.get("first_name") or chat.get("username") or "?"
        detail = f'"{title}" ({chat.get("type")}), bot is {member.get("status")}'
        warnings = []
        if chat.get("username"):
            warnings.append(
                f"has public username @{chat['username']}; expected a 1:1 private chat"
            )

        status = member.get("status")
        if chat.get("type") == "channel":
            allowed = status == "creator" or (
                status == "administrator" and member.get("can_post_messages")
            )
            if not allowed:
                return CheckResult(False, f"{detail}; needs admin with 'Post Messages'", warnings)
        elif status in ("left", "kicked") or (
            status == "restricted" and not member.get("can_send_messages")
        ):
            return CheckResult(False, f"{detail}; cannot post here", warnings)
        return CheckResult(True, detail, warnings)

    def discover(self) -> list[Chat]:
        # No offset, so updates aren't marked as read and this can safely be re-run.
        updates = self._api(
            "getUpdates",
            {"limit": 100, "allowed_updates": ["my_chat_member", "message", "channel_post"]},
        )
        chats: dict[str, Chat] = {}
        for update in updates:
            for key in ("my_chat_member", "message", "channel_post"):
                chat = (update.get(key) or {}).get("chat")
                if not chat:
                    continue
                target = str(chat["id"])
                name = chat.get("title") or chat.get("first_name") or chat.get("username") or "?"
                status = ((update.get(key) or {}).get("new_chat_member") or {}).get("status")
                if status in ("left", "kicked"):
                    chats.pop(target, None)
                else:
                    chats[target] = Chat(target, name, chat.get("type", "?"))
        return list(chats.values())


class Slack(Platform):
    name = "slack"

    _HINTS = {
        "not_in_channel": "invite the bot with /invite in that channel",
        "channel_not_found": "wrong ID, or the bot hasn't been invited to this private channel",
        "missing_scope": "add the missing scope in the Slack app settings and reinstall it",
        "invalid_auth": "check SLACK_BOT_TOKEN",
    }

    def _api(self, method: str, **body_kwargs) -> dict:
        response = self._request(
            "POST",
            f"https://slack.com/api/{method}",
            headers={"Authorization": f"Bearer {self.token}"},
            **body_kwargs,
        )
        body = _json(response)
        if not body:
            raise SendError(f"unreadable reply from Slack (HTTP {response.status_code})", True)
        if not body.get("ok"):
            code = body.get("error", "unknown_error")
            hint = self._HINTS.get(code)
            raise SendError(f"Slack: {code}" + (f" ({hint})" if hint else ""))
        return body

    def send(self, dest: Destination, text: str) -> str:
        body = self._api(
            "chat.postMessage",
            json={
                "channel": dest.target,
                "text": text,
                "unfurl_links": False,
                "unfurl_media": False,
            },
        )
        return str(body["ts"])

    def check(self, dest: Destination) -> CheckResult:
        # Slack's read methods accept form data only; JSON is for write methods.
        channel = self._api("conversations.info", data={"channel": dest.target})["channel"]
        detail = f"#{channel.get('name')}"
        if channel.get("is_ext_shared"):
            detail += " (Slack Connect)"
        if not channel.get("is_member"):
            return CheckResult(False, f"{detail}; bot is not a member, use /invite")
        return CheckResult(True, detail)

    def discover(self) -> list[Chat]:
        chats = []
        cursor = ""
        while True:
            payload = {"types": "public_channel,private_channel", "limit": 200}
            if cursor:
                payload["cursor"] = cursor
            body = self._api("users.conversations", data=payload)
            for channel in body.get("channels", []):
                kind = "private" if channel.get("is_private") else "public"
                if channel.get("is_ext_shared"):
                    kind += ", Slack Connect"
                chats.append(Chat(channel["id"], f"#{channel['name']}", kind))
            cursor = (body.get("response_metadata") or {}).get("next_cursor") or ""
            if not cursor:
                return chats


_CLASSES: dict[str, type[Platform]] = {"telegram": Telegram, "slack": Slack}
TOKEN_VARIABLES = {
    "telegram": "TELEGRAM_BOT_TOKEN",
    "slack": "SLACK_BOT_TOKEN",
}


def build_platforms(
    env: Mapping[str, str],
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Platform]:
    """
    Create a client for every platform that has a token set
    """
    client = client or httpx.Client(timeout=20.0)
    return {
        name: cls(env[TOKEN_VARIABLES[name]], client, sleep)
        for name, cls in _CLASSES.items()
        if env.get(TOKEN_VARIABLES[name])
    }
