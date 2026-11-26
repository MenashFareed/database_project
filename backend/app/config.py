"""Environment configuration shared by the API, seed, and workers."""

import os
from pathlib import Path


class Settings:
    def __init__(self) -> None:
        self.database_url = os.getenv(
            "DATABASE_URL", "postgresql://auctionlab:auctionlab-local@localhost:5432/auctionlab"
        )
        self.redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
        self.pool_size = int(os.getenv("POOL_SIZE", "16"))
        self.bidding_engine = self._choice("BIDDING_ENGINE", "redis", {"postgres", "redis"})
        self.event_mode = self._choice("EVENT_MODE", "streams", {"streams", "pubsub"})
        self.redis_persistence = self._choice(
            "REDIS_PERSISTENCE", "aof_everysec", {"none", "rdb", "aof_everysec", "aof_always"}
        )
        self.app_mode = self._choice("APP_MODE", "development", {"development", "testing", "benchmark"})
        self.results_dir = Path(os.getenv("RESULTS_DIR", "results/processed"))
        self.demo_token_secret = os.getenv("DEMO_TOKEN_SECRET", "auctionlab-local-demo-signing-key")
        if not 1 <= self.pool_size <= 96:
            raise ValueError("POOL_SIZE must be between 1 and 96")

    @staticmethod
    def _choice(name: str, default: str, options: set[str]) -> str:
        value = os.getenv(name, default)
        if value not in options:
            raise ValueError(f"{name} must be one of {', '.join(sorted(options))}")
        return value
