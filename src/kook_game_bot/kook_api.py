from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from typing import Any

import aiohttp

from .models import PlayerProfile


LOGGER = logging.getLogger(__name__)


class KookApiError(RuntimeError):
    """Raised when the KOOK API returns an error."""


@dataclass(frozen=True, slots=True)
class KookMessageHandle:
    msg_id: str | None


class KookApiClient:
    def __init__(self, *, token: str, base_url: str, request_timeout_seconds: float) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._request_timeout_seconds = request_timeout_seconds
        self.session: aiohttp.ClientSession | None = None
        self.bot_user_id: str | None = None
        self.bot_username: str | None = None

    async def start(self) -> None:
        LOGGER.info("Initializing KOOK API client.")
        timeout = aiohttp.ClientTimeout(total=self._request_timeout_seconds)
        self.session = aiohttp.ClientSession(
            timeout=timeout,
            headers={
                "Authorization": f"Bot {self._token}",
                "Content-Type": "application/json; charset=utf-8",
            },
        )
        me = await self.get_current_user()
        self.bot_user_id = str(me.get("id"))
        self.bot_username = str(me.get("username") or me.get("nickname") or self.bot_user_id)
        LOGGER.info("Authenticated as KOOK bot %s (%s).", self.bot_username, self.bot_user_id)

    async def close(self) -> None:
        if self.session is not None:
            LOGGER.info("Closing KOOK API client.")
            await self.session.close()
            self.session = None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        if self.session is None:
            raise RuntimeError("API client is not started.")

        url = f"{self._base_url}{path}"
        async with self.session.request(method, url, params=params, json=body) as response:
            text = await response.text()
            try:
                payload = json.loads(text)
            except json.JSONDecodeError as exc:
                raise KookApiError(f"Non-JSON response from KOOK API {path}: {text[:200]}") from exc

            if response.status >= 400 or payload.get("code") not in (0, None):
                raise KookApiError(
                    f"KOOK API request failed: {path} status={response.status} "
                    f"code={payload.get('code')} message={payload.get('message')}"
                )
            return payload.get("data", {})

    @staticmethod
    def _extract_message_id(data: Any) -> str | None:
        if isinstance(data, dict):
            for key in ("msg_id", "message_id", "id"):
                value = data.get(key)
                if value:
                    return str(value)
        if isinstance(data, str):
            return data
        return None

    @staticmethod
    def _extract_items(data: Any) -> list[Any]:
        if isinstance(data, dict):
            items = data.get("items")
            if isinstance(items, list):
                return items
        if isinstance(data, list):
            return data
        return []

    async def get_gateway_url(self, compress: int = 0) -> str:
        data = await self._request("GET", "/gateway/index", params={"compress": compress})
        url = data.get("url")
        if not url:
            raise KookApiError("Gateway url missing in response.")
        return str(url)

    async def get_current_user(self) -> dict[str, Any]:
        data = await self._request("GET", "/user/me")
        if not isinstance(data, dict):
            raise KookApiError("Unexpected /user/me response.")
        return data

    async def view_user(self, guild_id: str, user_id: str) -> PlayerProfile:
        data = await self._request("GET", "/user/view", params={"guild_id": guild_id, "user_id": user_id})
        if not isinstance(data, dict):
            raise KookApiError("Unexpected /user/view response.")
        return PlayerProfile(
            user_id=str(data.get("id") or user_id),
            display_name=str(data.get("nickname") or data.get("username") or user_id),
            avatar_url=data.get("avatar"),
        )

    async def get_joined_voice_channel(self, guild_id: str, user_id: str) -> dict[str, Any] | None:
        data = await self._request(
            "GET",
            "/channel-user/get-joined-channel",
            params={"guild_id": guild_id, "user_id": user_id, "page_size": 1},
        )
        items = self._extract_items(data)
        return items[0] if items else None

    async def list_voice_channel_users(self, channel_id: str) -> list[dict[str, Any]]:
        data = await self._request("GET", "/channel/user-list", params={"channel_id": channel_id})
        items = self._extract_items(data)
        return [item for item in items if isinstance(item, dict)]

    async def send_channel_message(self, channel_id: str, content: str, msg_type: int = 1) -> KookMessageHandle:
        data = await self._request(
            "POST",
            "/message/create",
            body={"target_id": channel_id, "content": content, "type": msg_type},
        )
        return KookMessageHandle(self._extract_message_id(data))

    async def update_channel_message(self, msg_id: str, content: str, msg_type: int = 1) -> KookMessageHandle:
        data = await self._request(
            "POST",
            "/message/update",
            body={"msg_id": msg_id, "content": content, "type": msg_type},
        )
        return KookMessageHandle(self._extract_message_id(data) or msg_id)

    async def delete_channel_message(self, msg_id: str) -> None:
        await self._request(
            "POST",
            "/message/delete",
            body={"msg_id": msg_id},
        )

    async def send_direct_message(self, user_id: str, content: str, msg_type: int = 9) -> KookMessageHandle:
        data = await self._request(
            "POST",
            "/direct-message/create",
            body={"target_id": user_id, "content": content, "type": msg_type},
        )
        return KookMessageHandle(self._extract_message_id(data))

    async def safe_direct_message(self, user_id: str, content: str, msg_type: int = 9) -> None:
        try:
            await self.send_direct_message(user_id, content, msg_type=msg_type)
        except Exception:
            LOGGER.exception("Failed to send direct message to user %s", user_id)
