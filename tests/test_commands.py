from kook_game_bot.commands import (
    ClearCommand,
    CommandParseError,
    EndCommand,
    FakeCommand,
    HelpCommand,
    InitCommand,
    MuteCommand,
    RoomCommand,
    StartCommand,
    SwapCommand,
    TeamCommand,
    parse_command,
)
from kook_game_bot.models import TeamSide


def test_parse_init_command() -> None:
    command = parse_command("/init 5V5")
    assert isinstance(command, InitCommand)
    assert command.team_size == 5


def test_parse_team_command_uses_mention_ids() -> None:
    command = parse_command("/team (met)123(met) left", mention_ids=("123",))
    assert isinstance(command, TeamCommand)
    assert command.user_id == "123"
    assert command.side is TeamSide.LEFT


def test_parse_swap_two_mentions() -> None:
    command = parse_command("/swap (met)1(met) (met)2(met)", mention_ids=("1", "2"))
    assert isinstance(command, SwapCommand)
    assert command.user_id == "1"
    assert command.other_user_id == "2"


def test_parse_mute_toggle() -> None:
    command = parse_command("/mute (met)42(met)", mention_ids=("42",))
    assert isinstance(command, MuteCommand)
    assert command.user_id == "42"
    assert command.value is None


def test_parse_start_and_end_commands() -> None:
    assert isinstance(parse_command("/start"), StartCommand)
    assert isinstance(parse_command("/end"), EndCommand)


def test_parse_room_command() -> None:
    assert isinstance(parse_command("/room"), RoomCommand)
    assert isinstance(parse_command("/board"), RoomCommand)


def test_parse_help_command() -> None:
    assert isinstance(parse_command("/help"), HelpCommand)
    assert isinstance(parse_command("/commands"), HelpCommand)


def test_parse_clear_command() -> None:
    assert isinstance(parse_command("/clear"), ClearCommand)


def test_parse_fake_add_command() -> None:
    command = parse_command("/fake add 3 right")
    assert isinstance(command, FakeCommand)
    assert command.action == "add"
    assert command.count == 3
    assert command.side is TeamSide.RIGHT


def test_parse_fake_fill_and_clear_commands() -> None:
    fill = parse_command("/fake fill")
    vote = parse_command("/fake vote")
    vote_right = parse_command("/fake vote right")
    clear = parse_command("/fake clear")
    assert isinstance(fill, FakeCommand)
    assert fill.action == "fill"
    assert isinstance(vote, FakeCommand)
    assert vote.action == "vote"
    assert isinstance(vote_right, FakeCommand)
    assert vote_right.action == "vote"
    assert vote_right.side is TeamSide.RIGHT
    assert isinstance(clear, FakeCommand)
    assert clear.action == "clear"


def test_parse_invalid_mode_raises() -> None:
    try:
        parse_command("/init 5V4")
    except CommandParseError:
        return
    raise AssertionError("Expected CommandParseError")
