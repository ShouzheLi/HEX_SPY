from __future__ import annotations

from dataclasses import dataclass
import os


def _load_dotenv(path: str = ".env") -> None:
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip("'").strip('"')
            os.environ.setdefault(key, value)


def _parse_csv(value: str | None) -> frozenset[str]:
    if not value:
        return frozenset()
    return frozenset(part.strip() for part in value.split(",") if part.strip())


@dataclass(frozen=True, slots=True)
class BotConfig:
    bot_token: str
    game_secret: str
    admin_user_ids: frozenset[str]
    api_base_url: str = "https://www.kookapp.cn/api/v3"
    gateway_compress: int = 0
    vote_duration_seconds: int = 60
    log_level: str = "INFO"
    request_timeout_seconds: float = 15.0

    @classmethod
    def from_env(cls) -> "BotConfig":
        _load_dotenv()

        bot_token = os.getenv("KOOK_BOT_TOKEN", "").strip()
        game_secret = os.getenv("KOOK_GAME_SECRET", "").strip()
        if not bot_token:
            raise ValueError("KOOK_BOT_TOKEN is required.")
        if not game_secret:
            raise ValueError("KOOK_GAME_SECRET is required.")

        return cls(
            bot_token=bot_token,
            game_secret=game_secret,
            admin_user_ids=_parse_csv(os.getenv("KOOK_ADMIN_USER_IDS")),
            api_base_url=os.getenv("KOOK_API_BASE_URL", "https://www.kookapp.cn/api/v3").rstrip("/"),
            gateway_compress=int(os.getenv("KOOK_GATEWAY_COMPRESS", "0")),
            vote_duration_seconds=int(os.getenv("KOOK_VOTE_DURATION_SECONDS", "60")),
            log_level=os.getenv("KOOK_LOG_LEVEL", "INFO").upper(),
            request_timeout_seconds=float(os.getenv("KOOK_REQUEST_TIMEOUT_SECONDS", "15")),
        )
