"""Settings loaded from environment variables (spec section 18).

Every variable in the repo-level .env.example is declared here with its type and
default, grouped as in section 18. Unknown variables are ignored. `validate_startup()`
implements "the app refuses to start (with a clear message) if a required variable
for an enabled feature is missing"; it is strict in production and only warns in
development so the demo runs with no configuration.
"""
from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
log = logging.getLogger("config")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", str(REPO_ROOT / ".env")), extra="ignore")

    # ---- App
    app_name: str = "Procurement Desk"
    app_env: str = "dev"
    app_base_url: str = "http://localhost:3000"
    api_base_url: str = "http://localhost:8000"
    session_secret: str = "change-me-64-random-chars"
    token_encryption_key: str = ""
    cors_origins: str = "http://localhost:3000"
    log_level: str = "INFO"
    timezone: str = "Asia/Kolkata"
    default_currency: str = "INR"
    demo_mode: bool = True

    # ---- Data. Postgres in production; SQLite keeps local dev and tests dependency-free.
    database_url: str = f"sqlite:///{REPO_ROOT / 'pdesk.db'}"
    db_pool_size: int = 10
    db_echo: bool = False
    redis_url: str = ""
    storage_backend: str = "local"                      # minio | s3 | local
    s3_endpoint_url: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_bucket: str = ""

    # ---- LLM (section 11). "off" is an extra mode: deterministic rules only, no model calls at all.
    llm_mode: str = "cloud"                             # cloud | local | hybrid | off
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    gemini_api_key: str = ""
    azure_openai_api_key: str = ""
    azure_openai_endpoint: str = ""
    azure_openai_api_version: str = ""
    llm_model_reasoning: str = "anthropic/claude-sonnet-5-5"
    llm_model_extraction: str = "anthropic/claude-sonnet-5-5"
    llm_model_fast: str = "anthropic/claude-haiku-5-5"
    llm_model_vision: str = "anthropic/claude-sonnet-5-5"
    llm_model_judge: str = "anthropic/claude-haiku-5-5"
    llm_fallback_model: str = ""
    ollama_base_url: str = "http://localhost:11434"
    local_model_reasoning: str = "ollama/qwen2.5:14b-instruct"
    local_model_extraction: str = "ollama/qwen2.5:14b-instruct"
    local_model_fast: str = "ollama/llama3.1:8b-instruct"
    local_model_vision: str = "ollama/qwen2.5vl:7b"
    llm_temperature_extraction: float = 0.0
    llm_temperature_answer: float = 0.0
    llm_temperature_draft: float = 0.3
    llm_top_p: float = 1.0
    llm_seed: int = 42
    llm_max_output_tokens: int = 4096
    llm_timeout_seconds: float = 90
    llm_max_retries: int = 3
    llm_prompt_caching: bool = True
    llm_self_consistency_runs: int = 2
    llm_monthly_budget_usd: float = 0.0                 # 0 = no cap
    llm_max_concurrency: int = 4                        # per provider
    model_cost_table: str = "config/model_costs.yaml"

    # ---- Retrieval (section 10)
    embedding_provider: str = "local"                   # local | openai | voyage | lsa (built-in, no download)
    embedding_model: str = "BAAI/bge-m3"
    embedding_dim: int = 1024
    reranker_model: str = "BAAI/bge-reranker-v2-m3"
    chunk_target_tokens: int = 350
    chunk_overlap_tokens: int = 50
    retrieve_top_k_dense: int = 30
    retrieve_top_k_sparse: int = 30
    rrf_k: int = 60
    rerank_top_k: int = 8
    retrieval_min_rerank_score: float = 0.20
    citation_match_threshold: float = 0.90

    # ---- Parsing
    parser_primary: str = "pymupdf"                     # docling | pymupdf
    ocr_engine: str = "tesseract"
    ocr_langs: str = "eng"
    ocr_min_text_chars_per_page: int = 40
    vision_fallback_enabled: bool = True

    # ---- Intake
    email_intake_mode: str = "off"                      # gmail | outlook | imap | off
    email_poll_seconds: int = 120
    bid_reference_pattern: str = r"RFQ-[A-Z0-9]+-[0-9]{2}"
    intake_allowed_extensions: str = "pdf,docx,doc,xlsx,xls,csv,jpg,jpeg,png,zip,eml,msg"
    intake_max_file_mb: int = 50
    gmail_client_id: str = ""
    gmail_client_secret: str = ""
    gmail_redirect_uri: str = ""
    gmail_label: str = ""
    ms_tenant_id: str = ""
    ms_client_id: str = ""
    ms_client_secret: str = ""
    ms_redirect_uri: str = ""
    imap_host: str = ""
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = ""
    imap_folder: str = "INBOX"
    portal_base_url: str = "http://localhost:8000/b"
    bid_link_token_bytes: int = 32
    bid_link_default_ttl_days: int = 30
    clamav_host: str = ""
    clamav_port: int = 3310

    # ---- Messaging
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "Procurement Desk <no-reply@example.com>"
    smtp_use_tls: bool = True
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_sms: str = ""
    twilio_from_whatsapp: str = ""
    alert_severity_dashboard: int = 6
    alert_severity_push: int = 8
    alert_severity_call: int = 10
    alert_min_independent_sources: int = 2
    alert_dedup_hours: int = 12

    # ---- Global Watch
    newsapi_key: str = ""
    newsapi_base_url: str = "https://newsapi.org/v2"
    gdelt_enabled: bool = True
    gdelt_doc_api_url: str = "https://api.gdeltproject.org/api/v2/doc/doc"
    open_meteo_base_url: str = "https://api.open-meteo.com/v1/forecast"
    watch_poll_minutes: int = 15
    watch_geo_radius_km: float = 150
    geocoder: str = "none"                              # nominatim | none
    nominatim_user_agent: str = "procurement-desk"
    watch_extra_rss_feeds: str = ""

    # ---- Vendor trust
    registry_mode: str = "mock"                         # mock | live
    gst_provider: str = "mock"
    gst_provider_api_key: str = ""
    mca_provider: str = "mock"
    mca_provider_api_key: str = ""
    sam_gov_api_key: str = ""
    debarment_lists_dir: str = "data/debarment"
    whois_enabled: bool = False

    # ---- ML and risk
    model_registry_dir: str = "models"
    ml_gate_enforce: bool = True
    risk_simulations: int = 10000
    risk_random_seed: int = 42
    review_cycle_days_min: float = 7
    review_cycle_days_mode: float = 14
    review_cycle_days_max: float = 28
    confidence_auto: float = 0.80
    confidence_review: float = 0.60

    # ---- MCP
    mcp_enabled: bool = True
    mcp_transport: str = "streamable-http"
    mcp_host: str = "0.0.0.0"
    mcp_port: int = 8765
    mcp_auth_token: str = ""

    # ---- Admin console and analytics (22.10)
    admin_path_prefix: str = "console"
    admin_url_token: str = ""
    admin_view_token: str = ""
    admin_session_hours: int = 12
    admin_max_failed_attempts: int = 10
    admin_ip_allowlist: str = ""
    config_safety_refresh_seconds: int = 30
    analytics_enabled: bool = True
    geoip_db_path: str = "data/geoip/GeoLite2-City.mmdb"
    maxmind_license_key: str = ""
    analytics_store_full_ip: bool = False
    analytics_retention_days: int = 180
    analytics_respect_dnt: bool = True

    # ---- Observability
    langfuse_enabled: bool = False
    langfuse_host: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    otel_exporter_otlp_endpoint: str = ""
    sentry_dsn: str = ""

    # ---- Feature flags (env defaults; the admin console overrides at runtime)
    feature_email_intake: bool = True
    feature_bid_links: bool = True
    feature_vendor_trust: bool = True
    feature_global_watch: bool = True
    feature_alternatives: bool = True
    feature_offline_mode: bool = False
    feature_tech_details_panel: bool = True

    # ---- A3 business-rule knobs
    short_validity_days: int = 45        # below this, "short validity" is flagged
    tie_band_pct: float = 1.0            # BR-21: within 1% prefer shorter delivery
    anomaly_z_threshold: float = 3.5     # BR-24
    tax_basis: str = "ex_tax"            # BR-22

    config_dir: Path = REPO_ROOT / "config"
    storage_dir: Path = REPO_ROOT / "data" / "storage"
    max_upload_mb: int = 50

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in ("prod", "production", "staging")


class ConfigError(RuntimeError):
    pass


def startup_problems(s: Settings) -> list[str]:
    """Required variables for the features that are switched on (section 18 and .env.example [required] marks)."""
    out: list[str] = []
    if s.is_production:
        if s.session_secret.startswith("change-me") or len(s.session_secret) < 32:
            out.append("SESSION_SECRET must be set to at least 32 random characters in production.")
        if not s.admin_url_token:
            out.append("ADMIN_URL_TOKEN is required in production (python -c \"import secrets;print(secrets.token_urlsafe(32))\").")
        if s.mcp_enabled and s.mcp_transport == "streamable-http" and (not s.mcp_auth_token or s.mcp_auth_token == "change-me"):
            out.append("MCP_AUTH_TOKEN is required when the MCP HTTP transport is enabled.")
    if s.feature_email_intake and s.email_intake_mode != "off":
        if not s.token_encryption_key:
            out.append("TOKEN_ENCRYPTION_KEY is required when EMAIL_INTAKE_MODE is not 'off' (it encrypts mailbox tokens).")
        need = {"gmail": ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET"), "outlook": ("MS_CLIENT_ID", "MS_CLIENT_SECRET"),
                "imap": ("IMAP_HOST", "IMAP_USER", "IMAP_PASSWORD")}.get(s.email_intake_mode, ())
        out += [f"{v} is required for EMAIL_INTAKE_MODE={s.email_intake_mode}." for v in need if not getattr(s, v.lower())]
    if s.storage_backend in ("s3", "minio") and not s.s3_bucket:
        out.append(f"S3_BUCKET is required when STORAGE_BACKEND={s.storage_backend}.")
    if s.llm_mode not in ("cloud", "local", "hybrid", "off"):
        out.append(f"LLM_MODE must be cloud, local, hybrid or off (got '{s.llm_mode}').")
    if s.registry_mode == "live" and s.gst_provider == "mock" and s.mca_provider == "mock" and not s.sam_gov_api_key and not s.whois_enabled:
        out.append("REGISTRY_MODE=live needs at least one live provider (GST_PROVIDER, MCA_PROVIDER, SAM_GOV_API_KEY or WHOIS_ENABLED).")
    return out


def validate_startup(s: Settings | None = None) -> list[str]:
    """Raise ConfigError in production; log warnings in development. Returns the problems found."""
    s = s or get_settings()
    problems = startup_problems(s)
    if problems and s.is_production:
        raise ConfigError("Procurement Desk cannot start:\n  - " + "\n  - ".join(problems))
    for p in problems:
        log.warning("config: %s", p)
    return problems


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def _file_yaml(name: str) -> dict:
    with open(get_settings().config_dir / name, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


_PLACES = {"geo_points.yaml": ("places.geo_points", "points"), "lanes.yaml": ("places.lanes", "lanes")}


def load_yaml(name: str) -> dict:
    """YAML config; places and lanes can be overridden live from the admin console (spec 22.3)."""
    base = _file_yaml(name)
    if name in _PLACES:
        key, field = _PLACES[name]
        try:
            from sqlalchemy.orm import sessionmaker

            from app import runtime_config
            from app.db import get_engine
            with sessionmaker(get_engine())() as db:
                override = runtime_config.get(db, key)
            if override:
                return {**base, field: override}
        except Exception:
            pass
    return base
