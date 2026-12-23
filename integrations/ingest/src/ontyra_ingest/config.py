"""The client's settings: environment (`ONTYRA_INGEST_*`, plus `ONTYRA_URL`/`ONTYRA_TOKEN` shared
with the plugins), overridden by command-line options."""

from __future__ import annotations

from ontyra_ingest_core.options import Options
from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings, Options):  # pyright: ignore[reportIncompatibleVariableOverride]
    model_config = SettingsConfigDict(
        env_prefix="ONTYRA_INGEST_", extra="ignore", populate_by_name=True
    )

    url: str = Field(
        default="http://127.0.0.1:8787",
        validation_alias=AliasChoices("ONTYRA_URL", "ONTYRA_INGEST_URL"),
    )
    token: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("ONTYRA_TOKEN", "ONTYRA_INGEST_TOKEN")
    )
