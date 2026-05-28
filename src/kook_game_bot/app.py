from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import logging
from typing import Any

from .commands import CommandParseError, parse_command
from .config import BotConfig
from .gateway import GatewayClient
from .kook_api import KookApiClient
from .service import CommandContext, GameService


LOGGER = logging.getLogger(__name__)


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


@dataclass(frozen=True, slots=True)
class MessageEnvelope:
    author_id: str
    channel_id: str
    guild_id: str
    content: str
    message_id: str
    mentions: tuple[str, ...]
    is_bot: bool


class KookSpyBotApp:
    def __init__(self, config: BotConfig) -> None:
        self._config = config
        self._api = KookApiClient(
            token=config.bot_token,
            base_url=config.api_base_url,
            request_timeout_seconds=config.request_timeout_seconds,
        )
        self._service = GameService(self._api, config)
        self._gateway = GatewayClient(self._api, compress=config.gateway_compress)

    async def run(self) -> None:
        LOGGER.info("KOOK spy bot starting.")
        await self._api.start()
        try:
            LOGGER.info("KOOK spy bot is ready and waiting for gateway events.")
            await self._gateway.run_forever(self._dispatch_event)
        finally:
            LOGGER.info("KOOK spy bot shutting down.")
            await self._service.shutdown()
            await self._gateway.close()
            await self._api.close()

    async def _dispatch_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")
        if event_type == 255:
            await self._dispatch_system_event(event)
            return

        if event.get("channel_type") != "GROUP":
            return

        envelope = self._parse_message_event(event)
        if envelope is None or envelope.is_bot:
            return

        try:
            command = parse_command(envelope.content, envelope.mentions)
        except CommandParseError as exc:
            await self._api.send_channel_message(envelope.channel_id, f"命令格式错误：{exc}", msg_type=9)
            return

        if command is None:
            return

        await self._service.handle_command(
            CommandContext(
                guild_id=envelope.guild_id,
                channel_id=envelope.channel_id,
                author_id=envelope.author_id,
                content=envelope.content,
                message_id=envelope.message_id,
            ),
            command,
        )

    def _parse_message_event(self, event: dict[str, Any]) -> MessageEnvelope | None:
        extra = event.get("extra")
        if not isinstance(extra, dict):
            return None
        author = extra.get("author")
        is_bot = bool(isinstance(author, dict) and author.get("bot"))
        guild_id = extra.get("guild_id")
        if not guild_id:
            return None
        mentions = tuple(str(user_id) for user_id in extra.get("mention", []) if user_id)
        return MessageEnvelope(
            author_id=str(event.get("author_id") or ""),
            channel_id=str(event.get("target_id") or ""),
            guild_id=str(guild_id),
            content=str(event.get("content") or ""),
            message_id=str(event.get("msg_id") or ""),
            mentions=mentions,
            is_bot=is_bot or str(event.get("author_id")) == (self._api.bot_user_id or ""),
        )

    async def _dispatch_system_event(self, event: dict[str, Any]) -> None:
        extra = event.get("extra")
        if not isinstance(extra, dict):
            return
        kind = extra.get("type")
        body = extra.get("body")
        if not isinstance(body, dict):
            return

        if kind == "message_btn_click":
            await self._service.handle_button_click(body)
            return

        if kind == "joined_channel":
            await self._service.handle_voice_join(str(body.get("user_id") or ""), str(body.get("channel_id") or ""))
            return

        if kind == "exited_channel":
            await self._service.handle_voice_exit(str(body.get("user_id") or ""), str(body.get("channel_id") or ""))
            return

        if kind == "guild_member_online":
            guild_ids = [str(guild_id) for guild_id in body.get("guilds", []) if guild_id]
            await self._service.handle_member_online_state(str(body.get("user_id") or ""), guild_ids, True)
            return

        if kind == "guild_member_offline":
            guild_ids = [str(guild_id) for guild_id in body.get("guilds", []) if guild_id]
            await self._service.handle_member_online_state(str(body.get("user_id") or ""), guild_ids, False)


async def _main_async() -> None:
    config = BotConfig.from_env()
    _configure_logging(config.log_level)
    app = KookSpyBotApp(config)
    await app.run()


def main() -> None:
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_main_async())
