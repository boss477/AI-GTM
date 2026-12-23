"""Process-environment settings. Everything defaults to offline and dry-run."""

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field


def _names(value: str) -> tuple[str, ...]:
    return tuple(part.strip().lower() for part in value.split(",") if part.strip())


@dataclass(frozen=True, kw_only=True)
class Settings:
    send_mode: str = "dry_run"
    paused: bool = False
    daily_send_cap: int = 20
    recipient_allowlist: tuple[str, ...] = ()
    approval_ttl_minutes: int = 24 * 60
    connectors: tuple[str, ...] = ("gmail", "slack", "hubspot")
    slack_channel: str = "#gtm"
    composio_api_key: str = field(default="", repr=False)
    composio_mcp_url: str = field(default="", repr=False)
    composio_account: str = "composio"
    leads_file: str = ""
    icp_file: str = ""
    offer_file: str = ""
    market_file: str = ""
    enrichment_providers: tuple[str, ...] = ()
    enrichment_budget_usd: float = 1.0
    lookup_cost_usd: float = 0.05
    clay_webhook_url: str = field(default="", repr=False)
    clay_webhook_token: str = field(default="", repr=False)
    opengtm_url: str = ""
    opengtm_workbook_id: str = ""
    opengtm_ingest_token: str = field(default="", repr=False)
    hunter_api_key: str = field(default="", repr=False)
    model_base_url: str = ""
    model_id: str = ""
    model_api_key: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if self.send_mode not in ("dry_run", "live"):
            raise ValueError("GTM_SEND_MODE must be dry_run or live")
        if self.daily_send_cap < 0 or self.approval_ttl_minutes < 1:
            raise ValueError("Send cap must be >= 0 and approval lifetime >= 1 minute")
        for amount in (self.enrichment_budget_usd, self.lookup_cost_usd):
            if not math.isfinite(amount) or amount < 0:
                raise ValueError("Enrichment budget and lookup cost must be finite and >= 0")
        if bool(self.model_base_url) != bool(self.model_id):
            raise ValueError("Set GTM_MODEL_BASE_URL and GTM_MODEL_ID together")
        if unknown := set(self.connectors) - {"gmail", "slack", "hubspot"}:
            raise ValueError(f"Unknown connectors: {', '.join(sorted(unknown))}")

    @property
    def external_calls(self) -> bool:
        return bool(self.send_mode == "live" or self.enrichment_providers or self.model_base_url)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        return cls(
            send_mode=env.get("GTM_SEND_MODE") or "dry_run",
            # Anything that is not clearly "off" stops sending.
            paused=env.get("GTM_KILL_SWITCH", "").strip().lower()
            not in ("", "0", "false", "off", "no"),
            daily_send_cap=int(env.get("GTM_DAILY_SEND_CAP") or 20),
            recipient_allowlist=_names(env.get("GTM_RECIPIENT_ALLOWLIST", "")),
            approval_ttl_minutes=int(env.get("GTM_APPROVAL_TTL_MINUTES") or 24 * 60),
            connectors=_names(env.get("GTM_CONNECTORS", "gmail,slack,hubspot")),
            slack_channel=env.get("GTM_SLACK_CHANNEL") or "#gtm",
            composio_api_key=env.get("COMPOSIO_API_KEY", ""),
            composio_mcp_url=env.get("COMPOSIO_MCP_URL", ""),
            composio_account=env.get("COMPOSIO_ACCOUNT") or "composio",
            leads_file=env.get("GTM_LEADS_FILE", ""),
            icp_file=env.get("GTM_ICP_FILE", ""),
            offer_file=env.get("GTM_OFFER_FILE", ""),
            market_file=env.get("GTM_MARKET_FILE", ""),
            enrichment_providers=_names(env.get("GTM_ENRICHMENT_PROVIDERS", "")),
            enrichment_budget_usd=float(env.get("GTM_ENRICHMENT_BUDGET_USD") or 1),
            lookup_cost_usd=float(env.get("GTM_LOOKUP_COST_USD") or 0.05),
            clay_webhook_url=env.get("CLAY_WEBHOOK_URL", ""),
            clay_webhook_token=env.get("CLAY_WEBHOOK_TOKEN", ""),
            opengtm_url=env.get("OPENGTM_URL", ""),
            opengtm_workbook_id=env.get("OPENGTM_WORKBOOK_ID", ""),
            opengtm_ingest_token=env.get("OPENGTM_INGEST_TOKEN", ""),
            hunter_api_key=env.get("HUNTER_API_KEY", ""),
            model_base_url=env.get("GTM_MODEL_BASE_URL", ""),
            model_id=env.get("GTM_MODEL_ID", ""),
            model_api_key=env.get("GTM_MODEL_API_KEY", ""),
        )
