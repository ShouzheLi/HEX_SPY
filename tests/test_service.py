import asyncio

from kook_game_bot.config import BotConfig
from kook_game_bot.kook_api import KookMessageHandle
from kook_game_bot.service import CommandContext, GameService
from kook_game_bot.commands import ClearCommand, FakeCommand, HelpCommand, InitCommand, RoomCommand, StartCommand, EndCommand
from kook_game_bot.models import RoomState, TeamSide


class DummyApi:
    def __init__(self) -> None:
        self.sent_messages: list[tuple[str, str, int]] = []
        self.deleted_messages: list[str] = []
        self.next_msg_id = 1

    async def send_channel_message(self, channel_id: str, content: str, msg_type: int = 1) -> KookMessageHandle:
        self.sent_messages.append((channel_id, content, msg_type))
        message = KookMessageHandle(f"msg-{self.next_msg_id}")
        self.next_msg_id += 1
        return message

    async def update_channel_message(self, msg_id: str, content: str, msg_type: int = 1) -> KookMessageHandle:
        self.sent_messages.append((msg_id, content, msg_type))
        return KookMessageHandle(msg_id)

    async def delete_channel_message(self, msg_id: str) -> None:
        self.deleted_messages.append(msg_id)

    async def safe_direct_message(self, user_id: str, content: str, msg_type: int = 9) -> None:
        return None

    async def get_joined_voice_channel(self, guild_id: str, user_id: str) -> dict[str, str] | None:
        return {"id": "voice-1", "name": "Voice 1"}

    async def view_user(self, guild_id: str, user_id: str) -> None:
        raise AssertionError("view_user should not be called in this test")

    async def list_voice_channel_users(self, channel_id: str) -> list[dict]:
        raise AssertionError("list_voice_channel_users should not be called during /init anymore")


def _make_service(api: DummyApi, admin_user_ids: frozenset[str] = frozenset()) -> GameService:
    config = BotConfig(
        bot_token="token",
        game_secret="secret",
        admin_user_ids=admin_user_ids,
    )
    return GameService(api, config)


def _make_ctx() -> CommandContext:
    return CommandContext(
        guild_id="guild-1",
        channel_id="text-1",
        author_id="admin-1",
        content="/init 2V2",
        message_id="message-1",
    )


def _make_player_ctx() -> CommandContext:
    return CommandContext(
        guild_id="guild-1",
        channel_id="text-1",
        author_id="player-2",
        content="/room",
        message_id="message-2",
    )


def test_init_creates_room_without_full_voice_population() -> None:
    async def main() -> None:
        api = DummyApi()
        service = _make_service(api)

        await service.handle_command(_make_ctx(), InitCommand(team_size=2))

        room = service._room_for_channel("text-1")
        assert room is not None
        assert room.team_size == 2
        assert room.voice_channel_id == "voice-1"

    asyncio.run(main())


def test_non_admin_cannot_refresh_room_board() -> None:
    async def main() -> None:
        api = DummyApi()
        service = _make_service(api)
        await service.handle_command(_make_ctx(), InitCommand(team_size=2))
        room = service._room_for_channel("text-1")
        assert room is not None
        initial_board_message_id = room.board_message_id

        await service.handle_command(_make_player_ctx(), RoomCommand())
        assert room.board_message_id == initial_board_message_id
        assert api.deleted_messages == []

    asyncio.run(main())


def test_fake_fill_and_room_command_refresh_board() -> None:
    async def main() -> None:
        api = DummyApi()
        service = _make_service(api)
        await service.handle_command(_make_ctx(), InitCommand(team_size=2))
        await service.handle_command(_make_ctx(), FakeCommand(action="add", count=2, side=TeamSide.LEFT))
        await service.handle_command(_make_ctx(), FakeCommand(action="fill"))
        room = service._room_for_channel("text-1")
        assert room is not None
        initial_board_message_id = room.board_message_id
        await service.handle_command(_make_ctx(), RoomCommand())
        assert room.team_count(TeamSide.LEFT) == 2
        assert room.team_count(TeamSide.RIGHT) == 2
        assert any(player.profile.is_fake for player in room.players.values())
        assert room.board_message_id is not None
        assert room.board_message_id != initial_board_message_id
        assert initial_board_message_id in api.deleted_messages
        text_messages = [content for _, content, msg_type in api.sent_messages if msg_type == 9]
        assert any("房间号" in content and "Voice 1" in content for content in text_messages)

    asyncio.run(main())


def test_clear_command_removes_active_room() -> None:
    async def main() -> None:
        api = DummyApi()
        service = _make_service(api)
        await service.handle_command(_make_ctx(), InitCommand(team_size=2))
        room = service._room_for_channel("text-1")
        assert room is not None

        await service.handle_command(_make_ctx(), ClearCommand())

        assert service._room_for_channel("text-1") is None
        assert room.room_id not in service._rooms

    asyncio.run(main())


def test_help_command_is_available_without_room() -> None:
    async def main() -> None:
        api = DummyApi()
        service = _make_service(api)

        await service.handle_command(_make_ctx(), HelpCommand())

        text_messages = [content for _, content, msg_type in api.sent_messages if msg_type == 9]
        assert any("/help" in content and "/fake vote" in content for content in text_messages)

    asyncio.run(main())


def test_non_admin_cannot_use_help_when_admin_list_is_configured() -> None:
    async def main() -> None:
        api = DummyApi()
        service = _make_service(api, admin_user_ids=frozenset({"admin-1"}))
        player_ctx = CommandContext(
            guild_id="guild-1",
            channel_id="text-1",
            author_id="player-2",
            content="/help",
            message_id="message-3",
        )

        await service.handle_command(player_ctx, HelpCommand())

        text_messages = [content for _, content, msg_type in api.sent_messages if msg_type == 9]
        assert any("主控管理员" in content for content in text_messages)

    asyncio.run(main())


def test_fake_vote_can_finish_all_fake_room() -> None:
    async def main() -> None:
        api = DummyApi()
        service = _make_service(api)

        await service.handle_command(_make_ctx(), InitCommand(team_size=2))
        room = service._room_for_channel("text-1")
        assert room is not None
        await service.handle_command(_make_ctx(), FakeCommand(action="fill"))
        await service.handle_command(_make_ctx(), StartCommand())
        await service.handle_command(_make_ctx(), EndCommand())
        initial_vote_message_id = room.vote_message_id
        await service.handle_command(_make_ctx(), FakeCommand(action="vote"))

        assert service._room_for_channel("text-1") is room
        assert room.state is RoomState.SELECTING
        assert room.last_vote_summary is not None
        assert room.vote_message_id is not None
        assert room.vote_message_id != initial_vote_message_id
        assert initial_vote_message_id in api.deleted_messages

    asyncio.run(main())
