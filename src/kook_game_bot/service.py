from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import logging
import secrets
from typing import Any

from .cards import build_board_card, build_vote_card, build_vote_result_card
from .commands import (
    ClearCommand,
    EndCommand,
    FakeCommand,
    HelpCommand,
    InitCommand,
    MuteCommand,
    ParsedCommand,
    RoomCommand,
    StartCommand,
    SwapCommand,
    TeamCommand,
)
from .config import BotConfig
from .crypto import RoleCipher
from .kook_api import KookApiClient
from .models import PlayerProfile, Room, RoomRuleError, RoomState, TeamSide, VoteSummary, utc_now


LOGGER = logging.getLogger(__name__)
FAKE_USER_PREFIX = "fake-player"


@dataclass(frozen=True, slots=True)
class CommandContext:
    guild_id: str
    channel_id: str
    author_id: str
    content: str
    message_id: str


class GameService:
    def __init__(self, api: KookApiClient, config: BotConfig) -> None:
        self._api = api
        self._config = config
        self._cipher = RoleCipher(config.game_secret)
        self._rooms: dict[str, Room] = {}
        self._active_text_channels: dict[str, str] = {}
        self._active_voice_channels: dict[str, str] = {}
        self._message_index: dict[str, str] = {}
        self._user_cache: dict[tuple[str, str], PlayerProfile] = {}
        self._registry_lock = asyncio.Lock()

    async def shutdown(self) -> None:
        for room in list(self._rooms.values()):
            await self._cancel_room_tasks(room)

    def _cache_profile(self, guild_id: str, profile: PlayerProfile) -> PlayerProfile:
        self._user_cache[(guild_id, profile.user_id)] = profile
        return profile

    async def _get_profile(self, guild_id: str, user_id: str) -> PlayerProfile:
        cached = self._user_cache.get((guild_id, user_id))
        if cached is not None:
            return cached
        profile = await self._api.view_user(guild_id, user_id)
        return self._cache_profile(guild_id, profile)

    def _register_room(self, room: Room) -> None:
        self._rooms[room.room_id] = room
        self._active_text_channels[room.text_channel_id] = room.room_id
        self._active_voice_channels[room.voice_channel_id] = room.room_id
        if room.board_message_id:
            self._message_index[room.board_message_id] = room.room_id
        if room.vote_message_id:
            self._message_index[room.vote_message_id] = room.room_id

    def _deactivate_room(self, room: Room) -> None:
        if self._active_text_channels.get(room.text_channel_id) == room.room_id:
            self._active_text_channels.pop(room.text_channel_id, None)
        if self._active_voice_channels.get(room.voice_channel_id) == room.room_id:
            self._active_voice_channels.pop(room.voice_channel_id, None)

    def _purge_room_indexes(self, room: Room) -> None:
        if room.board_message_id:
            self._message_index.pop(room.board_message_id, None)
        if room.vote_message_id:
            self._message_index.pop(room.vote_message_id, None)

    def _remember_message(self, room_id: str, message_id: str | None) -> None:
        if message_id:
            self._message_index[message_id] = room_id

    def _forget_message(self, message_id: str | None) -> None:
        if message_id:
            self._message_index.pop(message_id, None)

    def _room_for_channel(self, channel_id: str) -> Room | None:
        room_id = self._active_text_channels.get(channel_id)
        return self._rooms.get(room_id) if room_id else None

    def _room_for_voice_channel(self, channel_id: str) -> Room | None:
        room_id = self._active_voice_channels.get(channel_id)
        return self._rooms.get(room_id) if room_id else None

    def _room_by_id(self, room_id: str) -> Room | None:
        return self._rooms.get(room_id)

    def _is_admin(self, room: Room | None, user_id: str) -> bool:
        return user_id in self._config.admin_user_ids or (room is not None and room.created_by == user_id)

    async def _send_channel_notice(self, channel_id: str, text: str) -> None:
        await self._api.send_channel_message(channel_id, text, msg_type=9)

    async def _send_user_notice(self, user_id: str, text: str) -> None:
        await self._api.safe_direct_message(user_id, text, msg_type=9)

    async def _cancel_task(self, task: asyncio.Task[None] | None) -> None:
        if task is None or task.done() or task is asyncio.current_task():
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _cancel_room_tasks(self, room: Room) -> None:
        vote_task = room.vote_task
        countdown_task = room.vote_countdown_task
        room.vote_task = None
        room.vote_countdown_task = None
        await self._cancel_task(vote_task)
        await self._cancel_task(countdown_task)
    async def _delete_message_quietly(self, message_id: str | None, *, room_id: str, label: str) -> None:
        if not message_id:
            return
        self._forget_message(message_id)
        try:
            await self._api.delete_channel_message(message_id)
        except Exception:
            LOGGER.exception("Failed to delete %s message for room %s.", label, room_id)

    async def _replace_channel_card(self, room: Room, *, current_message_id: str | None, content: str, label: str) -> str | None:
        previous_message_id = current_message_id
        message = await self._api.send_channel_message(room.text_channel_id, content, msg_type=10)
        self._remember_message(room.room_id, message.msg_id)
        if previous_message_id and previous_message_id != message.msg_id:
            await self._delete_message_quietly(previous_message_id, room_id=room.room_id, label=label)
        return message.msg_id

    async def _clear_room(self, room: Room) -> None:
        async with self._registry_lock:
            await self._cancel_room_tasks(room)
            self._deactivate_room(room)
            self._purge_room_indexes(room)
            self._rooms.pop(room.room_id, None)

    def _next_fake_index(self, room: Room) -> int:
        max_index = 0
        prefix = f"{FAKE_USER_PREFIX}:{room.room_id}:"
        for user_id in room.players:
            if not user_id.startswith(prefix):
                continue
            try:
                max_index = max(max_index, int(user_id.rsplit(":", 1)[-1]))
            except ValueError:
                continue
        return max_index + 1

    def _build_fake_profile(self, room: Room, index: int) -> PlayerProfile:
        return PlayerProfile(
            user_id=f"{FAKE_USER_PREFIX}:{room.room_id}:{index}",
            display_name=f"测试假人{index:02d}",
            is_fake=True,
        )

    def _room_overview_text(self, room: Room, title: str) -> str:
        return (
            f"{title}\n"
            f"房间号: `{room.room_id}`\n"
            f"模式: `{room.team_size}V{room.team_size}`\n"
            f"状态: `{room.state.label}`\n"
            f"语音频道: `{room.voice_channel_name}`\n"
            f"左方人数: `{room.team_count(TeamSide.LEFT)}/{room.team_size}`\n"
            f"右方人数: `{room.team_count(TeamSide.RIGHT)}/{room.team_size}`"
        )

    def _help_text(self) -> str:
        return (
            "### 指令速查\n"
            "`/help` 显示这份说明\n"
            "`/init 5V5` 创建房间并绑定当前语音频道\n"
            "`/room` 刷新看板并打印房间摘要\n"
            "`/clear` 清空当前房间，允许重新 `/init`\n"
            "`/start` 开始游戏\n"
            "`/end` 进入投票阶段\n"
            "`/team @User left|right` 强制分组\n"
            "`/swap @User` 或 `/swap @User1 @User2` 调整阵营\n"
            "`/mute @User [on|off]` 切换禁言标记\n"
            "`/fake add 2 left` 添加测试假人\n"
            "`/fake fill` 补满测试假人\n"
            "`/fake vote [left|right]` 让假人自动投票\n"
            "`/fake clear` 清空测试假人"
        )

    async def _refresh_board(self, room: Room, *, force_new: bool = False) -> None:
        content = build_board_card(room, self._cipher)
        if room.board_message_id and not force_new:
            try:
                await self._api.update_channel_message(room.board_message_id, content, msg_type=10)
                return
            except Exception:
                LOGGER.exception("Failed to update board message for room %s; sending a replacement board.", room.room_id)
        room.board_message_id = await self._replace_channel_card(
            room,
            current_message_id=room.board_message_id,
            content=content,
            label="board",
        )

    async def _refresh_vote_card(self, room: Room, *, force_new: bool = False) -> None:
        content = build_vote_card(room)
        if room.vote_message_id and not force_new:
            try:
                await self._api.update_channel_message(room.vote_message_id, content, msg_type=10)
                return
            except Exception:
                LOGGER.exception("Failed to update vote card for room %s; sending a replacement vote card.", room.room_id)
        room.vote_message_id = await self._replace_channel_card(
            room,
            current_message_id=room.vote_message_id,
            content=content,
            label="vote",
        )

    async def _publish_vote_result(self, room: Room, summary: VoteSummary) -> None:
        content = build_vote_result_card(room, summary, utc_now())
        room.vote_message_id = await self._replace_channel_card(
            room,
            current_message_id=room.vote_message_id,
            content=content,
            label="vote result",
        )

    async def handle_command(self, ctx: CommandContext, command: ParsedCommand) -> None:
        try:
            if isinstance(command, HelpCommand):
                if self._config.admin_user_ids and ctx.author_id not in self._config.admin_user_ids:
                    await self._send_channel_notice(ctx.channel_id, "只有主控管理员才能执行这个命令。")
                    return
                await self._send_channel_notice(ctx.channel_id, self._help_text())
                return

            if isinstance(command, InitCommand):
                if self._config.admin_user_ids and ctx.author_id not in self._config.admin_user_ids:
                    await self._send_channel_notice(ctx.channel_id, "只有配置到管理员列表中的用户才能创建对局。")
                    return
                await self._handle_init(ctx, command)
                return

            room = self._room_for_channel(ctx.channel_id)
            if room is None:
                await self._send_channel_notice(ctx.channel_id, "当前频道没有活跃对局，请先使用 `/init 5V5`。")
                return

            if not self._is_admin(room, ctx.author_id):
                await self._send_channel_notice(ctx.channel_id, "只有主控管理员才能执行这个命令。")
                return

            if isinstance(command, RoomCommand):
                await self._handle_room(room, ctx)
            elif isinstance(command, TeamCommand):
                await self._handle_team(room, ctx, command)
            elif isinstance(command, SwapCommand):
                await self._handle_swap(room, ctx, command)
            elif isinstance(command, MuteCommand):
                await self._handle_mute(room, ctx, command)
            elif isinstance(command, FakeCommand):
                await self._handle_fake(room, ctx, command)
            elif isinstance(command, ClearCommand):
                await self._handle_clear(room, ctx)
            elif isinstance(command, StartCommand):
                await self._handle_start(room, ctx)
            elif isinstance(command, EndCommand):
                await self._handle_end(room, ctx)
        except RoomRuleError as exc:
            await self._send_channel_notice(ctx.channel_id, f"操作失败：{exc}")

    async def _handle_init(self, ctx: CommandContext, command: InitCommand) -> None:
        async with self._registry_lock:
            existing = self._room_for_channel(ctx.channel_id)
            if existing is not None:
                raise RoomRuleError("当前频道已经有一局进行中，请先完成或使用 /clear 清理。")

            voice_channel = await self._api.get_joined_voice_channel(ctx.guild_id, ctx.author_id)
            if voice_channel is None:
                raise RoomRuleError("主控需要先进入目标语音频道，再执行 /init。")

            voice_channel_id = str(voice_channel["id"])
            active_voice_room = self._room_for_voice_channel(voice_channel_id)
            if active_voice_room is not None:
                raise RoomRuleError("该语音频道已经绑定到另一局活跃对局。")

            room = Room(
                room_id=secrets.token_hex(4),
                guild_id=ctx.guild_id,
                text_channel_id=ctx.channel_id,
                voice_channel_id=voice_channel_id,
                voice_channel_name=str(voice_channel.get("name") or voice_channel_id),
                created_by=ctx.author_id,
                team_size=command.team_size,
            )
            self._register_room(room)

        async with room.lock:
            await self._refresh_board(room)

        await self._send_channel_notice(
            ctx.channel_id,
            self._room_overview_text(room, "对局已创建。当前人数未满时不能 `/start`。"),
        )

    async def _handle_room(self, room: Room, ctx: CommandContext) -> None:
        async with room.lock:
            await self._refresh_board(room, force_new=True)
        await self._send_channel_notice(ctx.channel_id, self._room_overview_text(room, "当前房间信息"))

    async def _handle_clear(self, room: Room, ctx: CommandContext) -> None:
        room_id = room.room_id
        await self._clear_room(room)
        await self._send_channel_notice(ctx.channel_id, f"房间 `{room_id}` 的数据已清空。现在可以重新执行 `/init`。")

    async def _handle_fake(self, room: Room, ctx: CommandContext, command: FakeCommand) -> None:
        should_finish = False
        async with room.lock:
            if command.action in {"clear", "fill", "add"} and room.state is not RoomState.SELECTING:
                raise RoomRuleError("只有组队阶段才能增删测试假人。")
            if command.action == "vote" and room.state is not RoomState.VOTING:
                raise RoomRuleError("只有投票阶段才能使用 /fake vote。")

            if command.action == "clear":
                fake_ids = [user_id for user_id, player in room.players.items() if player.profile.is_fake]
                for user_id in fake_ids:
                    room.remove_player(user_id)
                await self._refresh_board(room)
                notice = f"已清空 {len(fake_ids)} 个测试假人。"
            elif command.action == "fill":
                next_index = self._next_fake_index(room)
                added = 0
                for side in TeamSide:
                    while room.team_count(side) < room.team_size:
                        room.upsert_player(self._build_fake_profile(room, next_index), side)
                        next_index += 1
                        added += 1
                await self._refresh_board(room)
                notice = f"已自动补满测试假人，共新增 {added} 人。"
            elif command.action == "add":
                if command.side is None or command.count <= 0:
                    raise RoomRuleError("fake add 需要有效的人数和阵营。")
                next_index = self._next_fake_index(room)
                added = 0
                for _ in range(command.count):
                    if room.team_count(command.side) >= room.team_size:
                        break
                    room.upsert_player(self._build_fake_profile(room, next_index), command.side)
                    next_index += 1
                    added += 1
                if added == 0:
                    raise RoomRuleError(f"{command.side.short_label}已经满员，无法继续添加假人。")
                await self._refresh_board(room)
                notice = f"已向{command.side.short_label}加入 {added} 个测试假人。"
            elif command.action == "vote":
                sides = [command.side] if command.side is not None else [TeamSide.LEFT, TeamSide.RIGHT]
                voted = 0
                for side in sides:
                    active_team_ids = [
                        user_id
                        for user_id in room.team_ids(side)
                        if room.players[user_id].active_for_vote
                    ]
                    if len(active_team_ids) < 2:
                        continue
                    primary_target = active_team_ids[0]
                    secondary_target = active_team_ids[1]
                    for voter_id in active_team_ids:
                        player = room.players.get(voter_id)
                        if player is None or not player.profile.is_fake:
                            continue
                        if not player.active_for_vote or voter_id in room.votes:
                            continue

                        target_id = primary_target if voter_id != primary_target else secondary_target
                        room.record_vote(voter_id, target_id)
                        voted += 1

                await self._refresh_board(room)
                await self._refresh_vote_card(room)
                should_finish = room.all_active_voters_voted()
                notice = f"已为 {voted} 个假人自动投票。"
            else:
                raise RoomRuleError("未知的 fake 指令。")

        await self._send_channel_notice(ctx.channel_id, self._room_overview_text(room, notice))
        if should_finish:
            await self.finalize_vote(room.room_id, reason="所有有效玩家已完成投票")

    async def _ensure_player_is_in_room_voice(self, room: Room, user_id: str) -> None:
        joined = await self._api.get_joined_voice_channel(room.guild_id, user_id)
        if joined is None or str(joined.get("id")) != room.voice_channel_id:
            raise RoomRuleError("目标玩家当前不在本局绑定的语音频道里。")

    async def _handle_team(self, room: Room, ctx: CommandContext, command: TeamCommand) -> None:
        await self._ensure_player_is_in_room_voice(room, command.user_id)
        profile = await self._get_profile(room.guild_id, command.user_id)
        async with room.lock:
            room.upsert_player(profile, command.side)
            await self._refresh_board(room)
        await self._send_channel_notice(ctx.channel_id, f"已将 `{profile.display_name}` 安排到{command.side.short_label}。")

    async def _handle_swap(self, room: Room, ctx: CommandContext, command: SwapCommand) -> None:
        async with room.lock:
            if command.user_id not in room.players:
                raise RoomRuleError("要交换的第一名玩家不在当前房间中。")
            if command.other_user_id is not None and command.other_user_id not in room.players:
                raise RoomRuleError("要交换的第二名玩家不在当前房间中。")
            room.swap_players(command.user_id, command.other_user_id)
            await self._refresh_board(room)
        await self._send_channel_notice(ctx.channel_id, "阵营交换已完成。")

    async def _handle_mute(self, room: Room, ctx: CommandContext, command: MuteCommand) -> None:
        profile = await self._get_profile(room.guild_id, command.user_id)
        async with room.lock:
            if command.user_id not in room.players:
                raise RoomRuleError("目标玩家不在当前对局中。")
            muted = room.set_muted(command.user_id, command.value)
            await self._refresh_board(room)
        state_text = "已禁言" if muted else "已解除禁言"
        await self._send_channel_notice(ctx.channel_id, f"{state_text}: `{profile.display_name}`。")
        await self._send_user_notice(
            command.user_id,
            f"你在 KOOK 内鬼局房间 `{room.room_id}` 中被管理员设置为：**{'禁言' if muted else '解除禁言'}**。\n"
            "当前实现为游戏内软禁言标记，用于主持和看板同步。",
        )

    async def _handle_start(self, room: Room, ctx: CommandContext) -> None:
        async with room.lock:
            room.assign_roles(self._cipher)
            await self._refresh_board(room)

            dm_jobs: list[tuple[str, str]] = []
            for side in TeamSide:
                for user_id in room.team_ids(side):
                    role = room.role_of(user_id, self._cipher)
                    profile = room.players[user_id].profile
                    if profile.is_fake:
                        continue
                    text = (
                        f"### 内鬼局开始\n"
                        f"房间号: `{room.room_id}`\n"
                        f"你的阵营: **{side.label}**\n"
                        f"你的身份: **{role.label}**\n"
                        "请勿将此消息泄露给其他玩家。"
                    )
                    dm_jobs.append((profile.user_id, text))

        await asyncio.gather(*(self._api.safe_direct_message(user_id, text, msg_type=9) for user_id, text in dm_jobs))
        await self._send_channel_notice(ctx.channel_id, "身份已私发，游戏开始。")

    async def _handle_end(self, room: Room, ctx: CommandContext) -> None:
        async with room.lock:
            room.start_voting(self._config.vote_duration_seconds)
            await self._refresh_board(room)
            await self._refresh_vote_card(room)
            room.vote_task = asyncio.create_task(self._vote_timeout(room.room_id))
            room.vote_countdown_task = asyncio.create_task(self._vote_countdown_loop(room.room_id))
        await self._send_channel_notice(
            ctx.channel_id,
            f"投票已开始，倒计时 {self._config.vote_duration_seconds} 秒。你现在可以通过看板看到实时计时器。",
        )

    async def _vote_timeout(self, room_id: str) -> None:
        room = self._room_by_id(room_id)
        if room is None:
            return
        try:
            await asyncio.sleep(self._config.vote_duration_seconds)
            await self.finalize_vote(room_id, reason="倒计时结束")
        except asyncio.CancelledError:
            raise

    async def _vote_countdown_loop(self, room_id: str) -> None:
        try:
            while True:
                room = self._room_by_id(room_id)
                if room is None:
                    return
                async with room.lock:
                    if room.state is not RoomState.VOTING:
                        return
                    await self._refresh_board(room)
                    await self._refresh_vote_card(room)
                    if room.vote_remaining_seconds(now=utc_now()) <= 0:
                        return
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            raise

    async def finalize_vote(self, room_id: str, reason: str) -> None:
        room = self._room_by_id(room_id)
        if room is None:
            return

        async with room.lock:
            if room.state is not RoomState.VOTING:
                return
            summary = room.finalize_voting(self._cipher, reason)
            vote_task = room.vote_task
            countdown_task = room.vote_countdown_task
            room.vote_task = None
            room.vote_countdown_task = None
            await self._publish_vote_result(room, summary)
            room.prepare_next_round()
            await self._refresh_board(room)

        await self._cancel_task(vote_task)
        await self._cancel_task(countdown_task)
        await self._send_channel_notice(room.text_channel_id, "本轮投票已结算。房间保持开启，你可以继续调整队伍，或直接开始下一局。")

    async def handle_button_click(self, body: dict[str, Any]) -> None:
        value = str(body.get("value") or "")
        user_id = str(body.get("user_id") or "")
        if not value or not user_id:
            return

        try:
            action, payload = value.split(":", 1)
        except ValueError:
            return

        try:
            if action == "join":
                side_name, room_id = payload.split(":", 1)
                room = self._room_by_id(room_id)
                if room is None:
                    await self._send_user_notice(user_id, "这个房间已经失效。")
                    return
                side = TeamSide(side_name)
                await self._handle_join_button(room, user_id, side)
                return

            if action == "switch":
                room = self._room_by_id(payload)
                if room is None:
                    await self._send_user_notice(user_id, "这个房间已经失效。")
                    return
                await self._handle_switch_button(room, user_id)
                return

            if action == "leave":
                room = self._room_by_id(payload)
                if room is None:
                    await self._send_user_notice(user_id, "这个房间已经失效。")
                    return
                await self._handle_leave_button(room, user_id)
                return

            if action == "vote":
                room_id, target_id = payload.split(":", 1)
                room = self._room_by_id(room_id)
                if room is None:
                    await self._send_user_notice(user_id, "这个房间已经失效。")
                    return
                await self._handle_vote_button(room, user_id, target_id)
        except (RoomRuleError, ValueError) as exc:
            await self._send_user_notice(user_id, f"操作失败：{exc}")

    async def _handle_join_button(self, room: Room, user_id: str, side: TeamSide) -> None:
        await self._ensure_player_is_in_room_voice(room, user_id)
        profile = await self._get_profile(room.guild_id, user_id)
        async with room.lock:
            room.upsert_player(profile, side)
            await self._refresh_board(room)

    async def _handle_switch_button(self, room: Room, user_id: str) -> None:
        async with room.lock:
            room.swap_players(user_id)
            await self._refresh_board(room)

    async def _handle_leave_button(self, room: Room, user_id: str) -> None:
        async with room.lock:
            if room.state is not RoomState.SELECTING:
                raise RoomRuleError("只有组队阶段才能离开房间。")
            if user_id not in room.players:
                raise RoomRuleError("你当前不在这个房间中。")
            room.remove_player(user_id)
            await self._refresh_board(room)

    async def _handle_vote_button(self, room: Room, voter_id: str, target_id: str) -> None:
        should_finish = False
        async with room.lock:
            room.record_vote(voter_id, target_id)
            await self._refresh_board(room)
            await self._refresh_vote_card(room)
            should_finish = room.all_active_voters_voted()
        if should_finish:
            await self.finalize_vote(room.room_id, reason="所有有效玩家已完成投票")

    async def handle_voice_join(self, user_id: str, channel_id: str) -> None:
        room = self._room_for_voice_channel(channel_id)
        if room is None:
            return
        async with room.lock:
            if user_id in room.players:
                room.set_in_voice(user_id, True)
                room.set_online(user_id, True)
                await self._refresh_board(room)

    async def handle_voice_exit(self, user_id: str, channel_id: str) -> None:
        room = self._room_for_voice_channel(channel_id)
        if room is None:
            return
        async with room.lock:
            if user_id not in room.players:
                return
            if room.state is RoomState.SELECTING:
                room.remove_player(user_id)
            else:
                room.set_in_voice(user_id, False)
            await self._refresh_board(room)

    async def handle_member_online_state(self, user_id: str, guild_ids: list[str], online: bool) -> None:
        relevant_rooms = [
            room
            for room in self._rooms.values()
            if room.state is not RoomState.FINISHED and room.guild_id in guild_ids and user_id in room.players
        ]
        for room in relevant_rooms:
            async with room.lock:
                room.set_online(user_id, online)
                await self._refresh_board(room)
