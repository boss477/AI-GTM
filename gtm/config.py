"""Process-environment settings. Everything defaults to offline and dry-run."""

import os
from collections.abc import Mapping
from dataclasses import dataclass


def _names(value: str) -> tuple[str, ...]:
    return tuple(part.strip().lower() for part in value.split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    send_mode: str = "dry_run"
    paused: bool = False
    daily_send_cap: int = 20
    recipient_allowlist: tuple[str, ...] = ()
    approval_ttl_minutes: int = 24 * 60

    def __post_init__(self) -> None:
        if self.send_mode not in ("dry_run", "live"):
            raise ValueError("GTM_SEND_MODE must be dry_run or live")
        if self.daily_send_cap < 0 or self.approval_ttl_minutes < 1:
            raise ValueError("Send cap must be >= 0 and approval lifetime >= 1 minute")

    @property
    def external_calls(self) -> bool:
        return self.send_mode == "live"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        return cls(
            send_mode=env.get("GTM_SEND_MODE") or "dry_run",
            paused=env.get("GTM_KILL_SWITCH", "") not in ("", "0"),
            daily_send_cap=int(env.get("GTM_DAILY_SEND_CAP") or 20),
            recipient_allowlist=_names(env.get("GTM_RECIPIENT_ALLOWLIST", "")),
            approval_ttl_minutes=int(env.get("GTM_APPROVAL_TTL_MINUTES") or 24 * 60),
        )
