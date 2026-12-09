from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    temporal_address: str
    temporal_namespace: str = "default"

    s3_endpoint: str
    s3_bucket: str
    s3_access_key: str
    s3_secret_key: str

    api_internal_url: str
    internal_api_token: str
    agent_api_token: str = ""

    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""
    livekit_sip_trunk_id: str = ""
    agent_name: str = "hr-screener"

    deepgram_api_key: str = ""
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_call_model: str = ""
    llm_summary_model: str = ""
    tts_api_key: str = ""
    tts_voice_id: str = ""
    provider_encryption_key: str = ""

    keycloak_url: str = ""
    keycloak_issuer_url: str = ""
    keycloak_realm: str = "aihr"
    keycloak_audience: str = "aihr-api"
    keycloak_admin_client_id: str = "aihr-admin"
    keycloak_admin_client_secret: str = ""

    public_base_url: str = "http://localhost:8000"
    invite_signing_key: str = ""
    invite_ttl_hours: int = 72

    smtp_host: str = ""
    smtp_port: int = 1025
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = False
    smtp_from: str = "Hireloop <no-reply@aihr.local>"

    assistant_retention_days: int = 30

    dev_routes_enabled: bool = False

    call_mode: str = "web"
    call_signal_timeout_min: int = 45
    max_call_duration_min: int = 20
    recording_enabled: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]
