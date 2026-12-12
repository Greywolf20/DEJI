import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: str) -> str:
    """Read the environment when Settings() is created, not at import time."""
    return os.getenv(name, default)


@dataclass(frozen=True)
class Settings:
    http_url: str = field(default_factory=lambda: _env("BASE_RPC_HTTP", "https://mainnet.base.org"))
    ws_url: str = field(default_factory=lambda: _env("BASE_RPC_WS", "").strip())
    expected_chain_id: int = field(default_factory=lambda: int(_env("EXPECTED_CHAIN_ID", "8453")))
    timeout: float = field(default_factory=lambda: float(_env("REQUEST_TIMEOUT_SECONDS", "12")))
    rpc_max_concurrency: int = field(
        default_factory=lambda: int(_env("RPC_MAX_CONCURRENCY", "8"))
    )
    poll_interval: float = field(default_factory=lambda: float(_env("POLL_INTERVAL_SECONDS", "2")))
    log_level: str = field(default_factory=lambda: _env("LOG_LEVEL", "INFO"))
    data_dir: str = field(default_factory=lambda: _env("DATA_DIR", "./data"))
    report_dir: str = field(default_factory=lambda: _env("REPORT_DIR", "./reports"))
    # Largest eth_getLogs block range the RPC provider accepts (Alchemy free tier: 10).
    max_log_range: int = field(default_factory=lambda: int(_env("MAX_LOG_RANGE", "10")))
    # Maximum eth_getLogs / eth_call requests in flight during discovery.
    discovery_concurrency: int = field(
        default_factory=lambda: int(_env("DISCOVERY_CONCURRENCY", "4"))
    )
    live_execution_enabled: bool = field(
        default_factory=lambda: _env("LIVE_EXECUTION_ENABLED", "false").lower() == "true"
    )
    paper_trading_enabled: bool = field(
        default_factory=lambda: _env("PAPER_TRADING_ENABLED", "true").lower() == "true"
    )

    def validate(self) -> None:
        if self.live_execution_enabled:
            raise RuntimeError(
                "Safety lock: LIVE_EXECUTION_ENABLED=true is forbidden in this build."
            )
        if not self.paper_trading_enabled:
            raise RuntimeError("Safety lock: PAPER_TRADING_ENABLED must remain true in this build.")
        if self.expected_chain_id != 8453:
            raise ValueError("This build is pinned to Base Mainnet chain ID 8453.")
        if not self.http_url.startswith(("http://", "https://")):
            raise ValueError("BASE_RPC_HTTP must be an HTTP(S) URL.")
        if self.ws_url and not self.ws_url.startswith(("ws://", "wss://")):
            raise ValueError("BASE_RPC_WS must be a WS(S) URL.")
        if self.timeout <= 0 or self.poll_interval <= 0:
            raise ValueError("Timeout and polling interval must be positive.")
        if not 1 <= self.rpc_max_concurrency <= 64:
            raise ValueError("RPC_MAX_CONCURRENCY must be between 1 and 64.")
        if self.max_log_range < 1:
            raise ValueError("MAX_LOG_RANGE must be at least 1.")
        if not 1 <= self.discovery_concurrency <= 64:
            raise ValueError("DISCOVERY_CONCURRENCY must be between 1 and 64.")
