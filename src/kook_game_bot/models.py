from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
import asyncio
import math
import secrets
from typing import Iterable


UTC = timezone.utc


def utc_now() -> datetime:
    return datetime.now(tz=UTC)


class RoomRuleError(ValueError):
    """Raised when a room rule is violated."""


class TeamSide(str, Enum):
    LEFT = "left"
    RIGHT = "right"

    @property
    def label(self) -> str:
        return "左方阵营" if self is TeamSide.LEFT else "右方阵营"

    @property
    def short_label(self) -> str:
        return "左方" if self is TeamSide.LEFT else "右方"

    @property
    def theme(self) -> str:
        return "danger" if self is TeamSide.LEFT else "primary"

    def opposite(self) -> "TeamSide":
        return TeamSide.RIGHT if self is TeamSide.LEFT else TeamSide.LEFT


class RoomState(str, Enum):
    SELECTING = "selecting"
    RUNNING = "running"
    VOTING = "voting"
    FINISHED = "finished"

    @property
    def label(self) -> str:
        return {
            RoomState.SELECTING: "组队中",
            RoomState.RUNNING: "游戏中",
            RoomState.VOTING: "投票中",
            RoomState.FINISHED: "已结算",
        }[self]


class IdentityRole(str, Enum):
    MEMBER = "member"
    SPY = "spy"

    @property
    def label(self) -> str:
        return "普通成员" if self is IdentityRole.MEMBER else "内鬼"


@dataclass(slots=True)
class PlayerProfile:
    user_id: str
    display_name: str
    avatar_url: str | None = None
    is_fake: bool = False


@dataclass(slots=True)
class PlayerState:
    profile: PlayerProfile
    muted: bool = False
    online: bool = True
    in_voice: bool = True
    sealed_identity: str | None = None

    def status_labels(self) -> list[str]:
        labels: list[str] = []
        if self.profile.is_fake:
            labels.append("假人")
        if self.muted:
            labels.append("禁言")
        if not self.in_voice:
            labels.append("离开语音")
        if not self.online:
            labels.append("离线")
        return labels

    @property
    def active_for_vote(self) -> bool:
        return self.online and self.in_voice


@dataclass(slots=True)
class TeamVoteResult:
    side: TeamSide
    spy_user_id: str
    votes: dict[str, int]
    vote_records: dict[str, str]
    winners: list[str]
    voted_out_user_id: str | None
    correct_hit: bool


@dataclass(slots=True)
class VoteSummary:
    reason: str
    left: TeamVoteResult
    right: TeamVoteResult


@dataclass(slots=True)
class Room:
    room_id: str
    guild_id: str
    text_channel_id: str
    voice_channel_id: str
    voice_channel_name: str
    created_by: str
    team_size: int
    state: RoomState = RoomState.SELECTING
    board_message_id: str | None = None
    vote_message_id: str | None = None
    left_team: list[str] = field(default_factory=list)
    right_team: list[str] = field(default_factory=list)
    players: dict[str, PlayerState] = field(default_factory=dict)
    votes: dict[str, str] = field(default_factory=dict)
    vote_started_at: datetime | None = None
    vote_deadline: datetime | None = None
    last_vote_summary: VoteSummary | None = None
    vote_task: asyncio.Task[None] | None = field(default=None, repr=False)
    vote_countdown_task: asyncio.Task[None] | None = field(default=None, repr=False)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def team_ids(self, side: TeamSide) -> list[str]:
        return self.left_team if side is TeamSide.LEFT else self.right_team

    def team_count(self, side: TeamSide) -> int:
        return len(self.team_ids(side))

    def player_ids(self) -> list[str]:
        return [*self.left_team, *self.right_team]

    def has_player(self, user_id: str) -> bool:
        return user_id in self.players

    def side_of(self, user_id: str) -> TeamSide | None:
        if user_id in self.left_team:
            return TeamSide.LEFT
        if user_id in self.right_team:
            return TeamSide.RIGHT
        return None

    def player(self, user_id: str) -> PlayerState:
        try:
            return self.players[user_id]
        except KeyError as exc:
            raise RoomRuleError("玩家不在当前房间中。") from exc

    def update_profile(self, profile: PlayerProfile) -> None:
        existing = self.players.get(profile.user_id)
        if existing:
            existing.profile = profile

    def upsert_player(self, profile: PlayerProfile, side: TeamSide) -> None:
        if self.state is not RoomState.SELECTING:
            raise RoomRuleError("当前不在组队阶段，无法调整阵营。")

        current_side = self.side_of(profile.user_id)
        if current_side is side:
            raise RoomRuleError(f"{profile.display_name} 已经在{side.short_label}。")

        target_team = self.team_ids(side)
        if current_side is None and len(target_team) >= self.team_size:
            raise RoomRuleError(f"{side.short_label}人数已满。")
        if current_side is not None and len(target_team) >= self.team_size:
            raise RoomRuleError(f"无法移动，{side.short_label}人数已满。")

        if current_side is not None:
            self.team_ids(current_side).remove(profile.user_id)

        target_team.append(profile.user_id)
        player = self.players.get(profile.user_id)
        if player is None:
            self.players[profile.user_id] = PlayerState(profile=profile)
        else:
            player.profile = profile
            player.in_voice = True
            player.online = True

    def remove_player(self, user_id: str) -> None:
        side = self.side_of(user_id)
        if side is None:
            return
        self.team_ids(side).remove(user_id)
        self.players.pop(user_id, None)
        self.votes.pop(user_id, None)

    def swap_players(self, primary_user_id: str, other_user_id: str | None = None) -> None:
        if self.state is not RoomState.SELECTING:
            raise RoomRuleError("当前不在组队阶段，无法交换阵营。")

        primary_side = self.side_of(primary_user_id)
        if primary_side is None:
            raise RoomRuleError("指定的玩家不在当前房间中。")

        if other_user_id is None:
            target_side = primary_side.opposite()
            if len(self.team_ids(target_side)) >= self.team_size:
                raise RoomRuleError("目标阵营已满，请指定第二名玩家进行互换。")
            self.team_ids(primary_side).remove(primary_user_id)
            self.team_ids(target_side).append(primary_user_id)
            return

        other_side = self.side_of(other_user_id)
        if other_side is None:
            raise RoomRuleError("第二名玩家不在当前房间中。")
        if other_side is primary_side:
            raise RoomRuleError("两名玩家当前在同一阵营，无法互换。")

        first_team = self.team_ids(primary_side)
        second_team = self.team_ids(other_side)
        first_index = first_team.index(primary_user_id)
        second_index = second_team.index(other_user_id)
        first_team[first_index] = other_user_id
        second_team[second_index] = primary_user_id

    def set_muted(self, user_id: str, value: bool | None = None) -> bool:
        player = self.player(user_id)
        player.muted = (not player.muted) if value is None else value
        return player.muted

    def set_online(self, user_id: str, online: bool) -> None:
        if user_id in self.players:
            self.players[user_id].online = online

    def set_in_voice(self, user_id: str, in_voice: bool) -> None:
        if user_id in self.players:
            self.players[user_id].in_voice = in_voice

    def all_teams_full(self) -> bool:
        return len(self.left_team) == self.team_size and len(self.right_team) == self.team_size

    def active_voter_ids(self, side: TeamSide) -> list[str]:
        return [user_id for user_id in self.team_ids(side) if self.players[user_id].active_for_vote]

    def vote_progress(self, side: TeamSide) -> tuple[int, int]:
        eligible = self.active_voter_ids(side)
        voted = [user_id for user_id in eligible if user_id in self.votes]
        return len(voted), len(eligible)

    def assign_roles(self, cipher: "RoleCipher") -> None:
        if self.state is not RoomState.SELECTING:
            raise RoomRuleError("当前状态不能开始游戏。")
        if not self.all_teams_full():
            raise RoomRuleError("双方人数未满，无法开始。")

        left_spy = secrets.choice(self.left_team)
        right_spy = secrets.choice(self.right_team)
        for user_id in self.left_team:
            role = IdentityRole.SPY if user_id == left_spy else IdentityRole.MEMBER
            self.players[user_id].sealed_identity = cipher.seal(self.room_id, user_id, TeamSide.LEFT, role)
        for user_id in self.right_team:
            role = IdentityRole.SPY if user_id == right_spy else IdentityRole.MEMBER
            self.players[user_id].sealed_identity = cipher.seal(self.room_id, user_id, TeamSide.RIGHT, role)

        self.state = RoomState.RUNNING
        self.vote_message_id = None
        self.votes.clear()
        self.vote_started_at = None
        self.vote_deadline = None
        self.last_vote_summary = None

    def role_of(self, user_id: str, cipher: "RoleCipher") -> IdentityRole:
        token = self.player(user_id).sealed_identity
        if not token:
            raise RoomRuleError("当前玩家尚未分配身份。")
        assignment = cipher.reveal(token)
        return assignment.role

    def spy_user_id(self, side: TeamSide, cipher: "RoleCipher") -> str:
        for user_id in self.team_ids(side):
            if self.role_of(user_id, cipher) is IdentityRole.SPY:
                return user_id
        raise RoomRuleError("未找到对应阵营的内鬼。")

    def start_voting(self, duration_seconds: int) -> None:
        if self.state is not RoomState.RUNNING:
            raise RoomRuleError("当前状态不能进入投票。")
        self.state = RoomState.VOTING
        self.votes.clear()
        self.vote_started_at = utc_now()
        self.vote_deadline = self.vote_started_at + timedelta(seconds=duration_seconds)

    def vote_total_seconds(self) -> int:
        if self.vote_started_at is None or self.vote_deadline is None:
            return 0
        return max(0, int((self.vote_deadline - self.vote_started_at).total_seconds()))

    def vote_remaining_seconds(self, now: datetime | None = None) -> int:
        if self.vote_deadline is None:
            return 0
        current = utc_now() if now is None else now
        return max(0, math.ceil((self.vote_deadline - current).total_seconds()))

    def vote_elapsed_ratio(self, now: datetime | None = None) -> float:
        total = self.vote_total_seconds()
        if total <= 0:
            return 0.0
        remaining = self.vote_remaining_seconds(now=now)
        elapsed = total - remaining
        return max(0.0, min(1.0, elapsed / total))

    def validate_vote(self, voter_id: str, target_id: str) -> None:
        if self.state is not RoomState.VOTING:
            raise RoomRuleError("当前不在投票阶段。")
        if voter_id == target_id:
            raise RoomRuleError("不能投给自己。")

        voter_side = self.side_of(voter_id)
        target_side = self.side_of(target_id)
        if voter_side is None:
            raise RoomRuleError("你不在当前房间中。")
        if target_side is None:
            raise RoomRuleError("目标玩家不在当前房间中。")
        if voter_side is not target_side:
            raise RoomRuleError("只能投给自己阵营中的可疑对象。")
        if voter_id in self.votes:
            raise RoomRuleError("你已经投过票了。")
        if not self.player(voter_id).active_for_vote:
            raise RoomRuleError("你当前不在语音频道或离线，无法投票。")

    def record_vote(self, voter_id: str, target_id: str) -> None:
        self.validate_vote(voter_id, target_id)
        self.votes[voter_id] = target_id

    def all_active_voters_voted(self) -> bool:
        for side in TeamSide:
            for user_id in self.active_voter_ids(side):
                if user_id not in self.votes:
                    return False
        return True

    def finalize_voting(self, cipher: "RoleCipher", reason: str) -> VoteSummary:
        if self.state is not RoomState.VOTING:
            raise RoomRuleError("当前不在投票阶段。")

        def build_result(side: TeamSide) -> TeamVoteResult:
            counts: dict[str, int] = {}
            vote_records: dict[str, str] = {}
            for voter_id, target_id in self.votes.items():
                if self.side_of(voter_id) is side and self.side_of(target_id) is side:
                    counts[target_id] = counts.get(target_id, 0) + 1
                    vote_records[voter_id] = target_id

            highest = max(counts.values(), default=0)
            winners = sorted(user_id for user_id, count in counts.items() if count == highest and highest > 0)
            spy_user_id = self.spy_user_id(side, cipher)
            voted_out_user_id = winners[0] if len(winners) == 1 else None
            return TeamVoteResult(
                side=side,
                spy_user_id=spy_user_id,
                votes=counts,
                vote_records=vote_records,
                winners=winners,
                voted_out_user_id=voted_out_user_id,
                correct_hit=voted_out_user_id == spy_user_id,
            )

        summary = VoteSummary(reason=reason, left=build_result(TeamSide.LEFT), right=build_result(TeamSide.RIGHT))
        self.last_vote_summary = summary
        self.state = RoomState.FINISHED
        return summary

    def prepare_next_round(self) -> None:
        self.state = RoomState.SELECTING
        self.votes.clear()
        self.vote_started_at = None
        self.vote_deadline = None

    def team_lines(self, side: TeamSide, reveal_spies: bool, cipher: "RoleCipher") -> list[str]:
        lines: list[str] = []
        for index, user_id in enumerate(self.team_ids(side), start=1):
            player = self.players[user_id]
            flags = player.status_labels()
            if reveal_spies and player.sealed_identity and self.role_of(user_id, cipher) is IdentityRole.SPY:
                flags.append("内鬼")
            suffix = f" [{'/'.join(flags)}]" if flags else ""
            lines.append(f"{index}. {player.profile.display_name}{suffix}")

        for index in range(len(lines) + 1, self.team_size + 1):
            lines.append(f"{index}. 空位")
        return lines

    def team_display_names(self, user_ids: Iterable[str]) -> list[str]:
        return [self.players[user_id].profile.display_name for user_id in user_ids]
