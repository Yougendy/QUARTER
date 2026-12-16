from dataclasses import dataclass
import os

ASSETS = ("BTC", "ETH", "SOL", "XRP")
PAIRS = {a: f"{a}-USD" for a in ASSETS}


@dataclass(frozen=True)
class Settings:
    mode: str = os.getenv("MODE", "live").lower()
    database: str = os.getenv("DATABASE_PATH", "./dashboard.sqlite3")
    stale_seconds: float = float(os.getenv("STALE_SECONDS", "8"))
    min_evidence: int = int(os.getenv("MIN_EVIDENCE", "48"))
    min_seconds_left: int = int(os.getenv("MIN_SECONDS_LEFT", "20"))
    snapshot_seconds: int = int(os.getenv("SNAPSHOT_SECONDS", "60"))
    tick_sample_seconds: int = int(os.getenv("TICK_SAMPLE_SECONDS", "5"))
    replay_speed: float = float(os.getenv("REPLAY_SPEED", "5"))
    kalshi_refresh_seconds: int = int(os.getenv("KALSHI_REFRESH_SECONDS", "12"))
    # Fast quote REST poll: >=2s to limit requests and respect server throttling.
    kalshi_quote_seconds: float = float(os.getenv("KALSHI_QUOTE_SECONDS", "2.0"))
    # Price-only frames arrive rapidly; the unchanged v1.4 analysis runs separately.
    fast_push_seconds: float = float(os.getenv("FAST_PUSH_SECONDS", "0.25"))
    analysis_push_seconds: float = float(os.getenv("ANALYSIS_PUSH_SECONDS", "0.75"))
    learn_sample_seconds: int = int(os.getenv("LEARN_SAMPLE_SECONDS", "60"))
    learn_retrain_seconds: int = int(os.getenv("LEARN_RETRAIN_SECONDS", "1200"))

    def __post_init__(self):
        if self.mode not in ("live", "demo", "replay"):
            raise ValueError("MODE must be live, demo or replay")
        if self.stale_seconds <= 0 or not (0 <= self.min_evidence <= 100):
            raise ValueError("Invalid stale_seconds or min_evidence")
        if not 2 <= self.kalshi_quote_seconds <= 30:
            raise ValueError("KALSHI_QUOTE_SECONDS must be between 2 and 30")
        if not .2 <= self.fast_push_seconds <= 1.0:
            raise ValueError("FAST_PUSH_SECONDS must be between 0.2 and 1")
        if not .5 <= self.analysis_push_seconds <= 2.0:
            raise ValueError("ANALYSIS_PUSH_SECONDS must be between 0.5 and 2")
        if self.learn_sample_seconds < 60 or self.learn_retrain_seconds < 300:
            raise ValueError("Learning sample cadence must be >=60s; retraining >=300s")
        if self.replay_speed <= 0 or self.snapshot_seconds < 1:
            raise ValueError("Invalid replay speed or snapshot cadence")
