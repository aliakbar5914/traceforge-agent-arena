from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
ROOT = Path(__file__).resolve().parent.parent
class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / '.env', extra='ignore')
    host: str = '127.0.0.1'
    port: int = 8000
    model_provider: str = 'unconfigured'
    model_name: str = ''
    max_steps: int = Field(default=6, ge=1, le=6)
    max_tool_retries: int = Field(default=2, ge=0, le=2)
    max_output_tokens: int = Field(default=512, ge=1)
    run_timeout_seconds: float = Field(default=40, gt=0, le=40)
    tool_timeout_seconds: float = Field(default=5, gt=0, le=10)
    max_decision_repairs: int = Field(default=2, ge=0, le=2)
    max_model_retries: int = Field(default=2, ge=0, le=3)       # transient provider errors only
    model_retry_delay_seconds: float = Field(default=1.5, ge=0, le=10)
    gemini_api_key: str = ''
    allowed_models: str = ''          # comma-separated whitelist, e.g. "gemini-2.5-flash-lite,gemini-2.5-flash"
settings = Settings()
