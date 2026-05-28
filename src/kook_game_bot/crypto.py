from __future__ import annotations

from dataclasses import dataclass
import base64
import hashlib
import hmac
import json

from .models import IdentityRole, TeamSide


@dataclass(frozen=True, slots=True)
class IdentityAssignment:
    room_id: str
    user_id: str
    side: TeamSide
    role: IdentityRole


class RoleCipher:
    """Small signed token helper to avoid storing plain-text identities."""

    def __init__(self, secret: str) -> None:
        self._secret = secret.encode("utf-8")

    def seal(self, room_id: str, user_id: str, side: TeamSide, role: IdentityRole) -> str:
        payload = json.dumps(
            {
                "room_id": room_id,
                "user_id": user_id,
                "side": side.value,
                "role": role.value,
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        signature = hmac.new(self._secret, payload, hashlib.sha256).hexdigest()
        payload_token = base64.urlsafe_b64encode(payload).decode("ascii")
        return f"{payload_token}.{signature}"

    def reveal(self, token: str) -> IdentityAssignment:
        payload_token, signature = token.rsplit(".", 1)
        payload = base64.urlsafe_b64decode(payload_token.encode("ascii"))
        expected = hmac.new(self._secret, payload, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("Invalid identity token.")

        data = json.loads(payload.decode("utf-8"))
        return IdentityAssignment(
            room_id=str(data["room_id"]),
            user_id=str(data["user_id"]),
            side=TeamSide(str(data["side"])),
            role=IdentityRole(str(data["role"])),
        )
