"""Environment configuration via pydantic-settings.
Loaded once at startup; read by main, pipeline, and integrations.
Mirrors council_of_agents lib/env.ts with cross-domain extras.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["development", "production", "test"] = "development"
    port: int = 8000
    log_level: Literal["minimal", "verbose", "info", "debug", "warning"] = "minimal"
    cors_origins: str = "http://localhost:3000"

    supabase_url: str = Field(validation_alias="SUPABASE_URL")
    supabase_service_role_key: str
    supabase_jwt_secret: str = ""
    auth_secret: str = Field(min_length=32)

    gcp_project_id: str
    google_api_key: str
    google_application_credentials: str

    sarvam_api_key: str
    sarvam_stt_model: str = "saarika:v2.5"
    sarvam_stt_language_code: str = "unknown"

    gemini_planner_model: str = "gemini-3.5-flash"
    gemini_chat_model: str = "gemini-3.5-flash"
    gemini_merged_turn_timeout_ms: int = 12000
    gemini_google_search_grounding: bool = False
    gemini_google_search_operations: str = "structured_json"

    aws_region: str
    aws_access_key_id: str
    aws_secret_access_key: str
    s3_bucket_name: str

    guest_audio_warn_seconds: int = 480
    guest_audio_max_seconds: int = 600
    guest_min_agents: int = 4

    human_stt_timeout_ms: int = 10000
    human_stt_segment_sec: int = 30
    human_stt_overlap_sec: int = 5
    post_transcript_silence_ms: int = 200
    transcript_flush_interval_ms: int = 60000
    meeting_idle_timeout_ms: int = 240000
    max_ai_turns_before_human: Literal[2, 4, 6] = 4

    tts_model_url: str = ""
    tts_model_api_key: str = ""

    @field_validator("cors_origins", mode="before")
    @classmethod
    def split_origins(cls, v: str) -> str:
        return v

    @field_validator("max_ai_turns_before_human", mode="before")
    @classmethod
    def coerce_max_ai_turns(cls, v: object) -> object:
        if isinstance(v, str) and v.isdigit():
            return int(v)
        return v

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def is_verbose_logging(self) -> bool:
        return self.log_level in ("verbose", "info", "debug") and not self.is_production


@lru_cache
def get_settings() -> Settings:
    return Settings()
