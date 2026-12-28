from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_name: str = "DamageGate"
    app_base_url: str = os.getenv("APP_BASE_URL", "https://damagegate.decisionmodels.io").rstrip("/")
    legacy_hosts: tuple[str, ...] = ("damagegate.app.mintapis.com", "returnguard.app.mintapis.com")
    # Served on the old hosts without a redirect: API, webhooks, running checkouts, files
    legacy_direct_prefixes: tuple[str, ...] = ("/api/", "/checkout/", "/static/", "/healthz")
    dm_api_base_url: str = os.getenv("DM_API_BASE_URL", "https://api.decisionmodels.io").rstrip("/")
    dm_api_key: str = os.getenv("DM_API_KEY", "").strip()
    dm_model: str = "reax-1.5"  # Locked strictly to EU-TEE reax-1.5
    dm_region: str = "eu"       # Locked strictly to EU-TEE tier
    stripe_secret_key: str = os.getenv("STRIPE_SECRET_KEY", "").strip()
    stripe_price_starter: str = os.getenv("STRIPE_PRICE_STARTER", "price_1Urc28CozVR51Oga41xdVcPm").strip()
    stripe_price_scale: str = os.getenv("STRIPE_PRICE_SCALE", "price_1Urc2ACozVR51OgamwLBef9s").strip()
    app_secret: str = os.getenv("APP_SECRET", "").strip()
    stats_token: str = os.getenv("STATS_TOKEN", "").strip()
    data_dir: str = os.getenv("DATA_DIR", "/srv/data").strip()
    database_url: str = os.getenv("DATABASE_URL", "").strip()  # Postgres in production; empty = local SQLite in data_dir
    git_sha: str = os.getenv("GIT_SHA", "dev").strip()
    free_photo_limit_per_day: int = int(os.getenv("FREE_PHOTO_LIMIT_PER_DAY", "3"))
    free_csv_limit_per_day: int = int(os.getenv("FREE_CSV_LIMIT_PER_DAY", "3"))
    free_csv_max_rows: int = int(os.getenv("FREE_CSV_MAX_ROWS", "100"))
    free_csv_ai_sample_cap: int = int(os.getenv("FREE_CSV_AI_SAMPLE_CAP", "100"))
    paid_csv_max_batch_rows: int = int(os.getenv("PAID_CSV_MAX_BATCH_ROWS", "500"))
    high_value_human_review_eur: float = float(os.getenv("HIGH_VALUE_HUMAN_REVIEW_EUR", "80.0"))


def get_settings() -> Settings:
    return Settings()
