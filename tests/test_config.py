"""Tests for iot_project.config."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from iot_project.config import ConfigError, load_settings

ENV_VARS = (
    "GOLEMIO_API_KEY",
    "GOLEMIO_URL",
    "GOLEMIO_LATLNG",
    "GOLEMIO_RANGE",
    "GOLEMIO_PAGE_LIMIT",
    "GOLEMIO_MAX_PAGES",
    "HTTP_CONNECT_TIMEOUT",
    "HTTP_READ_TIMEOUT",
    "OUTPUT_DIR",
    "TB_HOST",
    "TB_PORT",
    "TB_GATEWAY_TOKEN",
    "INTERVAL_SECONDS",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Isolate every test from the real environment and the project's .env file."""
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # no .env here unless a test writes one


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOLEMIO_API_KEY", "secret-key")
    s = load_settings()

    assert s.golemio_api_key.get_secret_value() == "secret-key"
    assert s.golemio_url == "https://api.golemio.cz/v2/sortedwastestations"
    assert s.golemio_latlng == "50.124935,14.457204"
    assert s.golemio_range == 1000
    assert s.golemio_page_limit == 5
    assert s.golemio_max_pages == 100
    assert s.http_connect_timeout == 10.0
    assert s.http_read_timeout == 120.0
    assert s.output_dir == Path("waste_station_data")
    assert s.xml_file == Path("waste_station_data/waste_stations.xml")
    assert s.tb_host is None
    assert s.tb_port == 1883
    assert s.tb_gateway_token is None
    assert s.interval_seconds == 300


def test_env_overrides_and_type_coercion(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOLEMIO_API_KEY", "k")
    monkeypatch.setenv("GOLEMIO_RANGE", "2500")
    monkeypatch.setenv("TB_PORT", "8883")
    monkeypatch.setenv("OUTPUT_DIR", "/data/out")
    monkeypatch.setenv("INTERVAL_SECONDS", "60")
    s = load_settings()

    assert s.golemio_range == 2500
    assert s.tb_port == 8883
    assert s.xml_file == Path("/data/out/waste_stations.xml")
    assert s.interval_seconds == 60


def test_reads_dotenv_file(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("GOLEMIO_API_KEY=from-file\nTB_HOST=tb.local\n")
    s = load_settings()

    assert s.golemio_api_key.get_secret_value() == "from-file"
    assert s.tb_host == "tb.local"


def test_environment_wins_over_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("GOLEMIO_API_KEY=from-file\n")
    monkeypatch.setenv("GOLEMIO_API_KEY", "from-env")

    assert load_settings().golemio_api_key.get_secret_value() == "from-env"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_api_key_raises_clear_error(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is not None:
        monkeypatch.setenv("GOLEMIO_API_KEY", value)

    with pytest.raises(ConfigError, match="GOLEMIO_API_KEY is not set"):
        load_settings()


def test_invalid_value_reports_field_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOLEMIO_API_KEY", "k")
    monkeypatch.setenv("TB_PORT", "not-a-number")

    with pytest.raises(ConfigError, match="TB_PORT"):
        load_settings()


def test_thingsboard_is_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOLEMIO_API_KEY", "k")
    assert load_settings().thingsboard_enabled is False


@pytest.mark.parametrize(
    ("host", "token", "enabled"),
    [
        ("tb.local", "tok", True),
        ("tb.local", "", False),
        ("", "tok", False),
        ("  ", "tok", False),
    ],
)
def test_thingsboard_enabled_needs_host_and_token(
    monkeypatch: pytest.MonkeyPatch, host: str, token: str, enabled: bool
) -> None:
    monkeypatch.setenv("GOLEMIO_API_KEY", "k")
    monkeypatch.setenv("TB_HOST", host)
    monkeypatch.setenv("TB_GATEWAY_TOKEN", token)

    assert load_settings().thingsboard_enabled is enabled


def test_secrets_are_not_leaked_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOLEMIO_API_KEY", "super-secret-key")
    monkeypatch.setenv("TB_HOST", "tb.local")
    monkeypatch.setenv("TB_GATEWAY_TOKEN", "super-secret-token")
    s = load_settings()

    text = repr(s) + str(s)
    assert "super-secret-key" not in text
    assert "super-secret-token" not in text


def test_settings_are_immutable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOLEMIO_API_KEY", "k")
    s = load_settings()

    with pytest.raises(ValidationError):
        s.tb_port = 1  # type: ignore[misc]


def test_env_example_documents_every_setting() -> None:
    """`.env.example` must mention every setting (commented-out lines count)."""
    import re

    from iot_project.config import Settings

    example = Path(__file__).parents[1] / ".env.example"
    documented = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", example.read_text(), re.MULTILINE))
    assert documented == {name.upper() for name in Settings.model_fields}
