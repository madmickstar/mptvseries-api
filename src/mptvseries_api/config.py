"""Configuration for mptvseries_api.

All knobs are environment driven (12-factor) so the same wheel can run as a
home lab box or a hosted mirror.  See `.env.example`.

Naming: an environment variable is the field name in upper case (`log_level` -> `LOG_LEVEL`), with no
project prefix. Provider-specific settings start with the provider's name (`TVDB_`, `TMDB_`, `FANART_`)
where the bare name would be ambiguous.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# update window names come straight from OnlineAPI.cs:36-42 (UpdateType enum).
UPDATE_WINDOWS: dict[str, int] = {
    "day": 24 * 3600,
    "week": 7 * 24 * 3600,
    "month": 30 * 24 * 3600,
    "all": 0,
}

# Floor used for `all` so we never send since=0 (v4 rejects it as an invalid param,
# see v4-swagger.yml:2158-2161 -> 400 "Invalid since, type param").
ALL_SINCE_FLOOR = 315_532_800  # 1980-01-01


# Picked up by `serve` when no certificate is configured. Relative to the working directory, like `.env`.
DEFAULT_CERTFILE = Path("certs/cert.pem")
DEFAULT_KEYFILE = Path("certs/key.pem")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="",
        extra="ignore",
    )

    # ---------------------------------------------------------------- upstream
    # Password for the settings GUI at /gui. Unset = only reachable from the server itself.
    gui_password: str | None = None

    metadata_provider: Literal["tvdb", "tmdb"] = "tvdb"
    tmdb_token: str | None = Field(
        default=None,
        description="TMDb API Read Access Token.",
    )
    tmdb_base_url: str = "https://api.themoviedb.org/3"
    tmdb_image_origin: str = "https://image.tmdb.org/t/p"
    tmdb_logo_path: Path | None = None
    fanart_api_key: str | None = Field(
        default=None,
        description="fanart.tv project key. Adds series banners under the tmdb provider.",
    )
    fanart_client_key: str | None = Field(
        default=None,
    )
    fanart_base_url: str = "https://webservice.fanart.tv/v3.2"
    tvdb_api_key: str = Field(
        default="",
        description="TheTVDB v4 API key used by the proxy itself.",
    )
    tvdb_pin: str | None = Field(
        default=None,
        description="Optional v4 PIN paired with the API key.",
    )
    tvdb_v4_base_url: str = "https://api4.thetvdb.com/v4"

    # ------------------------------------------------------------- downstream
    public_base_url: str | None = Field(
        default=None,
        description=(
            "Absolute base URL advertised in mirrors.xml <mirrorpath>. If unset it is "
            "derived from the incoming request. Must be https:// — DBOnlineMirrors.cs:136,"
            "166-168 force-upgrades http:// to https://, so a plain-HTTP proxy is unreachable."
        ),
    )

    # --------------------------------------------------------------- behaviour
    season_type: str = Field(
        default="default",
        description="v4 season-type path segment: default|official|dvd|absolute|alternate|regional.",
    )
    enable_actors: bool = True
    actors_max_person_lookups: int = Field(
        default=25,
        ge=0,
        le=200,
        description=(
            "Cap on /people/{id} fan-out per series. v4 characters carry no actor name, so "
            "<Name> needs one extra call each."
        ),
    )
    search_limit: int = Field(default=40, ge=1, le=200, description="How many records GetSeries.php may return.")
    search_enrich_limit: int = Field(
        default=12,
        ge=0,
        le=60,
        description=(
            "Top-K search hits we fetch translations for, so <SeriesName>/<language> reflect the requested language."
        ),
    )
    updates_all_lookback_days: int = Field(
        default=84,
        ge=1,
        le=3650,
        description=(
            "`updates_all` lookback. v1 'all' returns literally everything, which would wipe the plugin's whole "
            "local cache and re-fetch it, so we bound it — and the bound has to sit INSIDE upstream's own: "
            "measured 2026-10-27, `GET /updates?since=<90 days ago>` answers HTTP 400 `InvalidValueType: since "
            "greater than 3 months ago` for both type=series and type=episodes, while the month/week/day windows "
            "answer 200. The previous default of 90 days was outside that window, so the one window this setting "
            "exists to make usable was the one upstream refused. 84 days = 12 weeks: the widest weekly-aligned "
            "window inside three months. A larger value is still accepted (a stale .env should not be a startup "
            "error) but is clamped by `updates_max_lookback_days` before the request is built."
        ),
    )
    updates_max_lookback_days: int = Field(
        default=84,
        ge=1,
        le=365,
        description=(
            "Hard ceiling on any `since` we send upstream, in days, taken from the measured 400 above. It is a "
            "bound on what we ASK for rather than on what upstream currently allows, so raising it has to be an "
            "explicit act instead of a side effect of raising the lookback."
        ),
    )
    tvdb_artwork_origin: str = "https://artworks.thetvdb.com"
    updates_include_banners: bool = Field(
        default=False,
        description=(
            "Emit <Banner> nodes in updates_*.zip. Costs per-record artwork lookups; see docs/route-map.md §1.5."
        ),
    )
    episode_details: bool = Field(
        default=False,
        description=(
            "Fan out /episodes/{id}/extended for directors/writers/guests. Expensive; v4 base records lack them."
        ),
    )
    max_episode_pages: int = Field(default=60, ge=1, le=500)
    max_update_pages: int = Field(default=20, ge=1, le=200)

    # ------------------------------------------------- language-table fallback
    languages_fallback_url: str | None = Field(
        default="https://api.thetvdb.com/languages",
        description=(
            "Keyless legacy language table used when v4 /languages yields no rows because its code field is "
            "absent or null on every record. Measured 2026-10-27: this URL answers HTTP 200 with 183 records "
            "keyed {id, abbreviation, name, englishName} and needs no key, while api.thetvdb.com/api/v1/"
            "languages/ and a keyless v4 /languages both answer 401. Set empty to disable the fallback."
        ),
    )

    # ------------------------------------------------------------------ cache
    cache_dir: Path = Path(".cache/mptvseries_api")
    token_ttl_seconds: int = Field(
        default=25 * 24 * 3600,
        description="v4 tokens live one month (v4-swagger.yml:19); refresh early.",
    )
    ttl_languages: int = 7 * 24 * 3600
    ttl_search: int = 4 * 3600
    ttl_series: int = 6 * 3600
    ttl_episodes: int = 2 * 3600
    ttl_artwork: int = 24 * 3600
    ttl_updates: int = 30 * 60

    # ------------------------------------------------------------- transport
    request_timeout: float = 30.0
    retry_max_attempts: int = Field(default=4, ge=1, le=10)
    backoff_initial: float = 1.0
    backoff_max: float = 60.0
    min_request_interval: float = Field(
        default=0.12,
        ge=0.0,
        description="Global spacing between upstream calls — the blunt 429 guard.",
    )
    user_agent: str = "mptvseries-api (legacy v1 compatibility proxy)"

    # ------------------------------------------------------------------- serve
    host: str = "0.0.0.0"
    port: int = 8443
    ssl_certfile: Path | None = None
    ssl_keyfile: Path | None = None

    # ---------------------------------------------------------------- logging
    # Consumed by `logsetup.configure_logging`; see `.env.example` for the annotated version.
    log_level: str = Field(
        default="INFO",
        description="CRITICAL|ERROR|WARNING|INFO|DEBUG. An unknown name is a startup error, not a fallback.",
    )
    log_file: Path | None = Field(
        default=Path("logs/mptvseries_api.log"),
        description=(
            "Rotating log file. A directory is accepted and gets `mptvseries_api.log` appended. "
            "Set empty to disable file logging and log to the console only."
        ),
    )
    log_max_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=1024,
        le=1024 * 1024 * 1024,
        description="Rotate once the log file passes this many bytes (default 10 MiB).",
    )
    log_backup_count: int = Field(
        default=5,
        ge=0,
        le=100,
        description=(
            "How many rotated files to keep besides the current one, so disk use is bounded at "
            "log_max_bytes * (log_backup_count + 1). 0 keeps only the live file."
        ),
    )
    log_to_console: bool = Field(
        default=True,
        description="Also mirror logs to stderr, so a foreground `serve` still shows what it is doing.",
    )

    @model_validator(mode="after")
    def _credential_for_provider(self) -> Settings:
        if self.metadata_provider == "tvdb" and not self.tvdb_api_key:
            raise ValueError("TVDB_API_KEY is required when METADATA_PROVIDER=tvdb")
        if self.metadata_provider == "tmdb" and not self.tmdb_token:
            raise ValueError("TMDB_TOKEN is required when METADATA_PROVIDER=tmdb")
        return self

    @field_validator("season_type")
    @classmethod
    def _known_season_type(cls, value: str) -> str:
        allowed = {"default", "official", "dvd", "absolute", "alternate", "regional"}
        if value not in allowed:
            raise ValueError(f"season_type must be one of {sorted(allowed)}")
        return value

    @field_validator("public_base_url")
    @classmethod
    def _normalise_base(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().rstrip("/")
        if not re.match(r"^https?://", value):
            raise ValueError("public_base_url must include a scheme (https://…)")
        return value

    @field_validator("languages_fallback_url", mode="before")
    @classmethod
    def _normalise_fallback(cls, value: object) -> str | None:
        """An empty `LANGUAGES_FALLBACK_URL=` means "no fallback", not "fetch nothing".

        Same rule as `_normalise_log_file` below: an opt-out a user cannot express is an opt-out that does not
        exist. A scheme-less value is rejected rather than coerced, because a *relative* fallback resolves
        against `tvdb_v4_base_url` and re-fetches the very v4 endpoint that produced no rows — a retry of the failure
        dressed up as a fallback.
        """
        if value is None:
            return None
        if not isinstance(value, str):
            # Named rather than handed back for pydantic to complain about: this field decides whether an
            # outbound request happens at all, so "it was not a string" must read as a config error.
            raise ValueError("languages_fallback_url must be a URL string, or empty to disable the fallback")
        text = value.strip()
        if not text:
            return None
        if not re.match(r"^https?://", text):
            raise ValueError(
                "languages_fallback_url must be absolute (https://…); a relative path resolves against "
                "tvdb_v4_base_url and re-fetches the endpoint that already produced no rows"
            )
        return text.rstrip("/")

    @field_validator("log_file", mode="before")
    @classmethod
    def _normalise_log_file(cls, value: object) -> object:
        """Treat an empty `LOG_FILE=` as "no file logging".

        pydantic would otherwise coerce the empty string to `Path(".")`, and the proxy would try to
        rotate a log *into* the current directory named `.`. An explicit opt-out has to actually work.
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def token_cache_path(self) -> Path:
        return self.cache_dir / "token.json"

    @property
    def languages_fallback_target(self) -> str | None:
        """The language-table fallback URL, or None when it is switched off.

        Read this instead of `languages_fallback_url` directly. `_normalise_fallback` turns an empty
        `LANGUAGES_FALLBACK_URL=` into None, but `Settings.model_copy()` does not re-run validators —
        so a copy made in a test (or by an embedder) can still hold `""`. Resolving emptiness here means the
        fallback cannot be enabled by a value that means "off", and every consumer (the route, `/debug/languages`,
        the log line) reports one answer rather than two.
        """
        return self.languages_fallback_url or None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
