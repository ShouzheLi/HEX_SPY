import json

from kook_game_bot.cards import build_vote_card, build_vote_result_card
from kook_game_bot.crypto import RoleCipher
from kook_game_bot.models import PlayerProfile, Room, TeamSide, utc_now


def test_vote_card_contains_visual_timer() -> None:
    room = Room(
        room_id="room-card",
        guild_id="guild-1",
        text_channel_id="text-1",
        voice_channel_id="voice-1",
        voice_channel_name="Voice 1",
        created_by="admin",
        team_size=1,
    )
    room.upsert_player(PlayerProfile("u1", "Alice"), TeamSide.LEFT)
    room.upsert_player(PlayerProfile("u2", "Bob"), TeamSide.RIGHT)
    room.assign_roles(RoleCipher("secret"))
    room.start_voting(60)

    card = build_vote_card(room)
    assert "倒计时" in card
    assert "[" in card and "]" in card


def test_vote_result_card_contains_visual_chart_and_vote_details() -> None:
    cipher = RoleCipher("secret")
    room = Room(
        room_id="room-card-result",
        guild_id="guild-1",
        text_channel_id="text-1",
        voice_channel_id="voice-1",
        voice_channel_name="Voice 1",
        created_by="admin",
        team_size=2,
    )
    room.upsert_player(PlayerProfile("u1", "Alice"), TeamSide.LEFT)
    room.upsert_player(PlayerProfile("u2", "Bob"), TeamSide.LEFT)
    room.upsert_player(PlayerProfile("u3", "Cathy"), TeamSide.RIGHT)
    room.upsert_player(PlayerProfile("u4", "David"), TeamSide.RIGHT)
    room.assign_roles(cipher)
    room.start_voting(60)
    room.record_vote("u1", "u2")
    room.record_vote("u2", "u1")
    room.record_vote("u3", "u4")
    room.record_vote("u4", "u3")
    summary = room.finalize_voting(cipher, reason="all voted")

    card = build_vote_result_card(room, summary, utc_now())
    payload = json.loads(card)
    modules = payload[0]["modules"]

    assert "票型统计" in card
    assert "投票明细" in card
    assert any(
        module.get("type") == "section" and module.get("text", {}).get("type") == "paragraph"
        for module in modules
    )
    assert any(
        "最高票" in field.get("content", "")
        for module in modules
        if module.get("type") == "section" and module.get("text", {}).get("type") == "paragraph"
        for field in module["text"].get("fields", [])
    )
