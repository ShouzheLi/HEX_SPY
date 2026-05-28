from kook_game_bot.crypto import RoleCipher
from kook_game_bot.models import IdentityRole, PlayerProfile, Room, RoomState, TeamSide


def _make_room() -> Room:
    room = Room(
        room_id="room1",
        guild_id="guild1",
        text_channel_id="text1",
        voice_channel_id="voice1",
        voice_channel_name="语音1",
        created_by="admin",
        team_size=2,
    )
    room.upsert_player(PlayerProfile("u1", "Alice"), TeamSide.LEFT)
    room.upsert_player(PlayerProfile("u2", "Bob"), TeamSide.LEFT)
    room.upsert_player(PlayerProfile("u3", "Cathy"), TeamSide.RIGHT)
    room.upsert_player(PlayerProfile("u4", "David"), TeamSide.RIGHT)
    return room


def test_assign_roles_and_find_spies() -> None:
    cipher = RoleCipher("secret")
    room = _make_room()
    room.assign_roles(cipher)
    assert room.state is RoomState.RUNNING

    left_roles = [room.role_of(user_id, cipher) for user_id in room.left_team]
    right_roles = [room.role_of(user_id, cipher) for user_id in room.right_team]
    assert left_roles.count(IdentityRole.SPY) == 1
    assert right_roles.count(IdentityRole.SPY) == 1


def test_vote_requires_same_side_and_tracks_progress() -> None:
    cipher = RoleCipher("secret")
    room = _make_room()
    room.assign_roles(cipher)
    room.start_voting(60)
    assert room.vote_remaining_seconds() <= 60
    assert room.vote_remaining_seconds() >= 59

    room.record_vote("u1", "u2")
    room.record_vote("u3", "u4")

    left_done, left_total = room.vote_progress(TeamSide.LEFT)
    right_done, right_total = room.vote_progress(TeamSide.RIGHT)
    assert (left_done, left_total) == (1, 2)
    assert (right_done, right_total) == (1, 2)


def test_finalize_voting_returns_summary() -> None:
    cipher = RoleCipher("secret")
    room = _make_room()
    room.assign_roles(cipher)
    room.start_voting(60)

    room.record_vote("u1", "u2")
    room.record_vote("u2", "u1")
    room.record_vote("u3", "u4")
    room.record_vote("u4", "u3")

    summary = room.finalize_voting(cipher, reason="all voted")
    assert room.state is RoomState.FINISHED
    assert summary.reason == "all voted"
    assert summary.left.spy_user_id in room.left_team
    assert summary.right.spy_user_id in room.right_team


def test_tie_vote_does_not_vote_out_spy() -> None:
    cipher = RoleCipher("secret")
    room = _make_room()
    room.assign_roles(cipher)
    room.start_voting(60)

    room.record_vote("u1", "u2")
    room.record_vote("u2", "u1")

    summary = room.finalize_voting(cipher, reason="tie")
    assert summary.left.voted_out_user_id is None
    assert summary.left.correct_hit is False


def test_fake_players_are_marked_and_can_fill_room() -> None:
    cipher = RoleCipher("secret")
    room = Room(
        room_id="room-fake",
        guild_id="guild1",
        text_channel_id="text1",
        voice_channel_id="voice1",
        voice_channel_name="voice1",
        created_by="admin",
        team_size=1,
    )
    room.upsert_player(PlayerProfile("fake-1", "Test Fake", is_fake=True), TeamSide.LEFT)
    room.upsert_player(PlayerProfile("u-real", "Real User"), TeamSide.RIGHT)

    assert room.players["fake-1"].status_labels()[0] == "假人"

    room.assign_roles(cipher)
    assert room.state is RoomState.RUNNING
