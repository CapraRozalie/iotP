"""Typed application settings, loaded from environment variables and `.env`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigError(Exception):
    """Raised when the settings are missing or invalid."""


class Settings(BaseSettings):
    """All runtime configuration. Each field is read from the env var of the same name."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    # Golemio API
    golemio_api_key: SecretStr
    golemio_url: str = "https://api.golemio.cz/v2/sortedwastestations"
    golemio_latlng: str = "50.124935,14.457204"
    golemio_range: int = Field(default=1000, gt=0, description="Search radius in metres.")
    golemio_page_limit: int = Field(default=5, gt=0, description="Stations per API page.")
    golemio_max_pages: int = Field(
        default=100, gt=0, description="Safety stop: fail if paging goes on longer than this."
    )
    http_connect_timeout: float = Field(default=10.0, gt=0, description="Seconds to connect.")
    http_read_timeout: float = Field(default=120.0, gt=0, description="Seconds to wait for data.")

    # Output
    output_dir: Path = Path("waste_station_data")

    # ThingsBoard (optional: upload is skipped unless host and token are both set)
    tb_host: str | None = None
    tb_port: int = Field(default=1883, gt=0, lt=65536)
    tb_gateway_token: SecretStr | None = None

    # Scheduling
    interval_seconds: int = Field(default=300, gt=0)

    @field_validator("golemio_api_key", "tb_host", "tb_gateway_token", mode="before")
    @classmethod
    def _blank_to_none(cls, value: Any) -> Any:
        """Treat empty or whitespace-only values as unset."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def xml_file(self) -> Path:
        return self.output_dir / "waste_stations.xml"

    @property
    def thingsboard_enabled(self) -> bool:
        return bool(self.tb_host) and self.tb_gateway_token is not None


def load_settings(**overrides: Any) -> Settings:
    """Build `Settings`, turning validation failures into a readable `ConfigError`."""
    try:
        return Settings(**overrides)
    except ValidationError as exc:
        problems = []
        for err in exc.errors():
            name = ".".join(str(part) for part in err["loc"]).upper()
            if name == "GOLEMIO_API_KEY":
                problems.append(
                    "GOLEMIO_API_KEY is not set. Add it to .env or the environment "
                    "(get one at https://api.golemio.cz/api-keys)."
                )
            else:
                problems.append(f"{name}: {err['msg']}")
        raise ConfigError("Invalid configuration:\n  " + "\n  ".join(problems)) from None
