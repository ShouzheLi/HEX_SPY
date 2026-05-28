from __future__ import annotations

from datetime import datetime
import json
from typing import Iterable

from .crypto import RoleCipher
from .models import Room, RoomState, TeamSide, TeamVoteResult, VoteSummary, utc_now


def _plain_text(content: str) -> dict:
    return {"type": "plain-text", "content": content}


def _kmarkdown(content: str) -> dict:
    return {"type": "kmarkdown", "content": content}


def _paragraph(fields: Iterable[dict], cols: int = 2) -> dict:
    return {"type": "paragraph", "cols": cols, "fields": list(fields)}


def _button(label: str, value: str, theme: str = "primary") -> dict:
    return {
        "type": "button",
        "theme": theme,
        "value": value,
        "click": "return-val",
        "text": _plain_text(label),
    }


def _action_group(buttons: Iterable[dict]) -> dict:
    return {"type": "action-group", "elements": list(buttons)}


def _render_team_section(room: Room, side: TeamSide, cipher: RoleCipher) -> dict:
    reveal_spies = room.state is RoomState.FINISHED and room.last_vote_summary is not None
    lines = room.team_lines(side, reveal_spies=reveal_spies, cipher=cipher)
    content = f"**{side.label}** `{room.team_count(side)}/{room.team_size}`\n" + "\n".join(lines)
    return {"type": "section", "text": _kmarkdown(content)}


def _progress_bar(ratio: float, width: int = 12) -> str:
    clamped = max(0.0, min(1.0, ratio))
    filled = int(round(clamped * width))
    return "[" + ("#" * filled) + ("-" * (width - filled)) + "]"


def _vote_timer_text(room: Room) -> str:
    now = utc_now()
    remaining = room.vote_remaining_seconds(now=now)
    ratio = room.vote_elapsed_ratio(now=now)
    return f"{_progress_bar(ratio)} `{remaining}s`"


def _state_context(room: Room) -> str:
    base = f"房间 `{room.room_id}` | 状态 `{room.state.label}` | 语音 `{room.voice_channel_name}`"
    if room.state is RoomState.VOTING:
        left_done, left_total = room.vote_progress(TeamSide.LEFT)
        right_done, right_total = room.vote_progress(TeamSide.RIGHT)
        base += f"\n投票进度: 左方 `{left_done}/{left_total}` | 右方 `{right_done}/{right_total}`"
        base += f"\n倒计时: {_vote_timer_text(room)}"
    elif room.last_vote_summary:
        base += f"\n结算原因: `{room.last_vote_summary.reason}`"
    return base


def _ordered_vote_targets(room: Room, result: TeamVoteResult) -> list[str]:
    return sorted(
        result.votes,
        key=lambda user_id: (-result.votes[user_id], room.team_ids(result.side).index(user_id)),
    )


def _team_vote_bar(room: Room, result: TeamVoteResult, target_id: str) -> str:
    votes = result.votes.get(target_id, 0)
    max_votes = max(result.votes.values(), default=1)
    ratio = votes / max_votes if max_votes > 0 else 0.0
    return f"{_progress_bar(ratio, width=8)} `{votes}票`"


def _team_vote_tally_text(room: Room, result: TeamVoteResult) -> str:
    if not result.votes:
        return "票型统计:\n- 无人投票"
    lines = ["票型统计:"]
    for target_id in _ordered_vote_targets(room, result):
        name = room.players[target_id].profile.display_name
        lines.append(f"- {name} {_team_vote_bar(room, result, target_id)}")
    return "\n".join(lines)


def _team_vote_details_text(room: Room, result: TeamVoteResult) -> str:
    if not result.vote_records:
        return "投票明细:\n- 无人投票"
    lines = ["投票明细:"]
    for voter_id in room.team_ids(result.side):
        target_id = result.vote_records.get(voter_id)
        if target_id is None:
            continue
        voter_name = room.players[voter_id].profile.display_name
        target_name = room.players[target_id].profile.display_name
        lines.append(f"- {voter_name} -> {target_name}")
    return "\n".join(lines)


def _team_result_title(result: TeamVoteResult) -> str:
    return "成功抓出内鬼" if result.correct_hit else "投票失败"


def _team_result_text(room: Room, result: TeamVoteResult) -> str:
    spy_name = room.players[result.spy_user_id].profile.display_name
    voted_out_name = (
        room.players[result.voted_out_user_id].profile.display_name
        if result.voted_out_user_id is not None
        else "无人出局（平票或无人投票）"
    )
    status = "成功" if result.correct_hit else "失败"
    return (
        f"**{result.side.label}：{_team_result_title(result)}**\n"
        f"真实内鬼: `{spy_name}`\n"
        f"投出对象: `{voted_out_name}`\n"
        f"判定: `{status}`"
    )


def _team_result_fields(room: Room, result: TeamVoteResult) -> list[dict]:
    spy_name = room.players[result.spy_user_id].profile.display_name
    voted_out_name = (
        room.players[result.voted_out_user_id].profile.display_name
        if result.voted_out_user_id is not None
        else "无人出局"
    )
    return [
        _kmarkdown(f"**判定**\n{_team_result_title(result)}"),
        _kmarkdown(f"**真实内鬼**\n`{spy_name}`"),
        _kmarkdown(f"**出局对象**\n`{voted_out_name}`"),
    ]


def _team_vote_chart_fields(room: Room, result: TeamVoteResult) -> list[dict]:
    fields = [
        _kmarkdown("**嫌疑人**"),
        _kmarkdown("**票数**"),
        _kmarkdown("**分布**"),
    ]
    if not result.votes:
        return fields + [
            _kmarkdown("无人投票"),
            _kmarkdown("`0票`"),
            _kmarkdown("`[--------]` `0%`"),
        ]

    total_votes = sum(result.votes.values())
    max_votes = max(result.votes.values(), default=1)
    for target_id in _ordered_vote_targets(room, result):
        name = room.players[target_id].profile.display_name
        votes = result.votes[target_id]
        ratio = votes / max_votes if max_votes > 0 else 0.0
        percent = int(round((votes / total_votes) * 100)) if total_votes > 0 else 0
        winner_tag = " · 最高票" if target_id in result.winners else ""
        fields.extend(
            [
                _kmarkdown(f"**{name}{winner_tag}**"),
                _kmarkdown(f"`{votes}票`"),
                _kmarkdown(f"`{_progress_bar(ratio, width=8)}` `{percent}%`"),
            ]
        )
    return fields


def _team_result_summary_section(room: Room, result: TeamVoteResult) -> dict:
    return {"type": "section", "text": _paragraph(_team_result_fields(room, result), cols=3)}


def _team_vote_chart_section(room: Room, result: TeamVoteResult) -> dict:
    return {"type": "section", "text": _paragraph(_team_vote_chart_fields(room, result), cols=3)}


def build_board_card(room: Room, cipher: RoleCipher) -> str:
    modules: list[dict] = [
        {"type": "header", "text": _plain_text(f"内鬼局 {room.team_size}V{room.team_size}")},
        {"type": "context", "elements": [_kmarkdown(_state_context(room))]},
        {"type": "divider"},
        _render_team_section(room, TeamSide.LEFT, cipher),
        _render_team_section(room, TeamSide.RIGHT, cipher),
    ]
    if room.state is RoomState.SELECTING:
        modules.extend(
            [
                {"type": "divider"},
                _action_group(
                    [
                        _button("加入左边", f"join:left:{room.room_id}", "danger"),
                        _button("切换队伍", f"switch:{room.room_id}", "warning"),
                        _button("加入右边", f"join:right:{room.room_id}", "primary"),
                        _button("离开房间", f"leave:{room.room_id}", "secondary"),
                    ]
                ),
            ]
        )

    if room.last_vote_summary:
        summary = room.last_vote_summary
        modules.extend(
            [
                {"type": "divider"},
                {"type": "section", "text": _kmarkdown(_team_result_text(room, summary.left))},
                {"type": "section", "text": _kmarkdown(_team_result_text(room, summary.right))},
            ]
        )

    return json.dumps([{"type": "card", "theme": "warning", "size": "lg", "modules": modules}], ensure_ascii=False)


def _chunk_buttons(buttons: list[dict], size: int = 4) -> list[list[dict]]:
    return [buttons[index : index + size] for index in range(0, len(buttons), size)]


def build_vote_card(room: Room) -> str:
    deadline = room.vote_deadline.isoformat(timespec="seconds") if room.vote_deadline else "未知"
    modules: list[dict] = [
        {"type": "header", "text": _plain_text("投票阶段已开启")},
        {
            "type": "section",
            "text": _kmarkdown(
                "每名玩家只能投给**自己阵营**里的可疑对象，而且不能投给自己。"
                f"\n倒计时: {_vote_timer_text(room)}"
                f"\n截止时间: `{deadline}`"
            ),
        },
        {"type": "divider"},
        {"type": "section", "text": _kmarkdown(f"**左方可疑对象**\n" + "\n".join(room.team_display_names(room.left_team)))},
    ]
    left_buttons = [_button(room.players[user_id].profile.display_name, f"vote:{room.room_id}:{user_id}", "danger") for user_id in room.left_team]
    for chunk in _chunk_buttons(left_buttons):
        modules.append(_action_group(chunk))

    modules.extend(
        [
            {"type": "divider"},
            {"type": "section", "text": _kmarkdown(f"**右方可疑对象**\n" + "\n".join(room.team_display_names(room.right_team)))},
        ]
    )
    right_buttons = [_button(room.players[user_id].profile.display_name, f"vote:{room.room_id}:{user_id}", "primary") for user_id in room.right_team]
    for chunk in _chunk_buttons(right_buttons):
        modules.append(_action_group(chunk))

    return json.dumps([{"type": "card", "theme": "danger", "size": "lg", "modules": modules}], ensure_ascii=False)


def _winner_text(room: Room, result: TeamVoteResult) -> str:
    if not result.winners:
        return "无人得票"
    if len(result.winners) == 1:
        return room.players[result.winners[0]].profile.display_name
    return " / ".join(room.players[user_id].profile.display_name for user_id in result.winners) + " (平票)"


def build_vote_result_card(room: Room, summary: VoteSummary, finished_at: datetime) -> str:
    modules: list[dict] = [
        {"type": "header", "text": _plain_text("投票结算")},
        {"type": "context", "elements": [_kmarkdown(f"结束时间 `{finished_at.isoformat(timespec='seconds')}` | 原因 `{summary.reason}`")]},
        {
            "type": "section",
            "text": _paragraph(
                [
                    _kmarkdown(f"**{summary.left.side.label}**\n{_team_result_title(summary.left)}"),
                    _kmarkdown(f"**{summary.right.side.label}**\n{_team_result_title(summary.right)}"),
                ],
                cols=2,
            ),
        },
        {"type": "divider"},
        {"type": "header", "text": _plain_text(summary.left.side.label)},
        _team_result_summary_section(room, summary.left),
        {"type": "section", "text": _kmarkdown("**票型统计**")},
        _team_vote_chart_section(room, summary.left),
        {"type": "section", "text": _kmarkdown(_team_vote_details_text(room, summary.left))},
        {"type": "divider"},
        {"type": "header", "text": _plain_text(summary.right.side.label)},
        _team_result_summary_section(room, summary.right),
        {"type": "section", "text": _kmarkdown("**票型统计**")},
        _team_vote_chart_section(room, summary.right),
        {"type": "section", "text": _kmarkdown(_team_vote_details_text(room, summary.right))},
    ]
    return json.dumps([{"type": "card", "theme": "success", "size": "lg", "modules": modules}], ensure_ascii=False)
