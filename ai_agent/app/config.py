from pydantic import AnyHttpUrl, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    nvidia_base_url: AnyHttpUrl = AnyHttpUrl("https://integrate.api.nvidia.com/v1")
    nvidia_model: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    nvidia_api_key: SecretStr = SecretStr("")
    apex_upstream_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:8080")
    gateway_token: SecretStr = SecretStr("")
    upstream_watchlist: bool = False
    secure_cookies: bool = False

    quote_ttl: float = Field(10, gt=0, le=86400)
    intraday_ttl: float = Field(45, gt=0, le=86400)
    daily_ttl: float = Field(1800, gt=0, le=86400)
    news_ttl: float = Field(180, gt=0, le=86400)
    catalog_ttl: float = Field(3600, gt=0, le=86400)
    stale_grace: float = Field(900, ge=0, le=86400)
    max_cache_inflight: int = Field(64, ge=1, le=512)
    cache_size: int = Field(512, ge=1, le=10000)
    upstream_rps: float = Field(8, gt=0, le=1000)
    upstream_timeout: float = Field(28, gt=0, le=120)
    max_retries: int = Field(2, ge=0, le=4)

    max_active_executions: int = Field(8, ge=1, le=100)
    max_active_per_user: int = Field(2, ge=1, le=20)
    execution_retention_seconds: int = Field(900, ge=1, le=86400)
    max_executions: int = Field(96, ge=1, le=2000)
    max_agents: int = Field(6, ge=0, le=20)
    max_concurrent_agents: int = Field(8, ge=1, le=64)
    max_depth: int = Field(1, ge=0, le=1)
    max_tool_calls: int = Field(56, ge=1, le=200)
    max_parallel_tools: int = Field(8, ge=1, le=16)
    max_iterations: int = Field(16, ge=1, le=40)
    max_tokens: int = Field(180000, ge=1024, le=2000000)
    max_completion_tokens: int = Field(4096, ge=64, le=16384)
    max_execution_seconds: float = Field(180, gt=0, le=900)
    model_timeout: float = Field(55, gt=0, le=120)
