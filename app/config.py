"""Configurações lidas de variáveis de ambiente (arquivo .env)."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./payments.db"
    api_key: str = "change-me"
    pagsmile_base_url: str = "https://gateway-test.pagsmile.com"
    pagsmile_app_id: str = ""
    pagsmile_security_key: str = ""
    public_base_url: str = "http://localhost:8000"  # onde a Pagsmile envia o webhook


@lru_cache
def get_settings() -> Settings:
    return Settings()
