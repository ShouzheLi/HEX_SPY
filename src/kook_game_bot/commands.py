from __future__ import annotations

from dataclasses import dataclass
import re

from .models import TeamSide


MENTION_PATTERN = re.compile(r"^\(met\)\d+\(met\)$")
MODE_PATTERN = re.compile(r"^(?P<left>\d+)(?:\s*[vVxX]\s*(?P<right>\d+))?$")


class CommandParseError(ValueError):
    """Raised when a slash command is malformed."""


@dataclass(frozen=True, slots=True)
class InitCommand:
    team_size: int


@dataclass(frozen=True, slots=True)
class TeamCommand:
    user_id: str
    side: TeamSide


@dataclass(frozen=True, slots=True)
class SwapCommand:
    user_id: str
    other_user_id: str | None = None


@dataclass(frozen=True, slots=True)
class MuteCommand:
    user_id: str
    value: bool | None = None


@dataclass(frozen=True, slots=True)
class RoomCommand:
    pass


@dataclass(frozen=True, slots=True)
class HelpCommand:
    pass


@dataclass(frozen=True, slots=True)
class ClearCommand:
    pass


@dataclass(frozen=True, slots=True)
class FakeCommand:
    action: str
    count: int = 0
    side: TeamSide | None = None


@dataclass(frozen=True, slots=True)
class StartCommand:
    pass


@dataclass(frozen=True, slots=True)
class EndCommand:
    pass


ParsedCommand = (
    InitCommand
    | TeamCommand
    | SwapCommand
    | MuteCommand
    | RoomCommand
    | HelpCommand
    | ClearCommand
    | FakeCommand
    | StartCommand
    | EndCommand
)


def _strip_mention_tokens(tokens: list[str]) -> list[str]:
    return [token for token in tokens if not MENTION_PATTERN.match(token)]


def _parse_side(value: str) -> TeamSide:
    normalized = value.strip().lower()
    if normalized in {"left", "l", "左", "左边", "左方"}:
        return TeamSide.LEFT
    if normalized in {"right", "r", "右", "右边", "右方"}:
        return TeamSide.RIGHT
    raise CommandParseError("阵营参数只能是 left 或 right。")


def parse_command(content: str, mention_ids: tuple[str, ...] | list[str] | None = None) -> ParsedCommand | None:
    content = (content or "").strip()
    if not content.startswith("/"):
        return None

    mentions = tuple(mention_ids or ())
    tokens = content.split()
    keyword = tokens[0].lower()
    args = _strip_mention_tokens(tokens[1:])

    if keyword == "/init":
        if not args:
            raise CommandParseError("请提供人数模式，例如 /init 5V5。")
        match = MODE_PATTERN.match(args[0])
        if not match:
            raise CommandParseError("人数格式无效，请使用 /init 5V5。")
        left = int(match.group("left"))
        right = int(match.group("right") or left)
        if left != right:
            raise CommandParseError("当前版本只支持左右人数相同的模式。")
        if left <= 0:
            raise CommandParseError("人数必须大于 0。")
        return InitCommand(team_size=left)

    if keyword == "/start":
        return StartCommand()

    if keyword == "/end":
        return EndCommand()

    if keyword in {"/room", "/board", "/status"}:
        return RoomCommand()

    if keyword in {"/help", "/commands"}:
        return HelpCommand()

    if keyword == "/clear":
        return ClearCommand()

    if keyword == "/team":
        if len(mentions) < 1:
            raise CommandParseError("请在 /team 命令中 @ 一名玩家。")
        if not args:
            raise CommandParseError("请指定目标阵营，例如 /team @User left。")
        return TeamCommand(user_id=mentions[0], side=_parse_side(args[-1]))

    if keyword == "/swap":
        if len(mentions) < 1:
            raise CommandParseError("请至少 @ 一名玩家。")
        other = mentions[1] if len(mentions) > 1 else None
        return SwapCommand(user_id=mentions[0], other_user_id=other)

    if keyword == "/mute":
        if len(mentions) < 1:
            raise CommandParseError("请在 /mute 命令中 @ 一名玩家。")
        value: bool | None = None
        if args:
            normalized = args[-1].lower()
            if normalized in {"on", "true", "1", "mute"}:
                value = True
            elif normalized in {"off", "false", "0", "unmute"}:
                value = False
            else:
                raise CommandParseError("mute 只支持 on/off，或省略以进行切换。")
        return MuteCommand(user_id=mentions[0], value=value)

    if keyword == "/fake":
        if not args:
            raise CommandParseError("请使用 /fake add 2 left、/fake fill、/fake vote 或 /fake clear。")
        action = args[0].lower()
        if action == "clear":
            return FakeCommand(action="clear")
        if action == "fill":
            return FakeCommand(action="fill")
        if action == "vote":
            if len(args) >= 2:
                return FakeCommand(action="vote", side=_parse_side(args[1]))
            return FakeCommand(action="vote")
        if action == "add":
            if len(args) < 3:
                raise CommandParseError("请使用 /fake add 2 left。")
            try:
                count = int(args[1])
            except ValueError as exc:
                raise CommandParseError("假人数量必须是整数。") from exc
            if count <= 0:
                raise CommandParseError("假人数量必须大于 0。")
            return FakeCommand(action="add", count=count, side=_parse_side(args[2]))
        raise CommandParseError("fake 只支持 add/fill/vote/clear。")

    return None
