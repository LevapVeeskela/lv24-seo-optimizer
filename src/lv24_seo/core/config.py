"""Layered configuration for ``seo.toml`` and ``LV24_SEO_*`` environment variables.

Precedence, lowest to highest::

    model defaults  ->  seo.toml  ->  LV24_SEO_* environment

The file is discovered by :func:`resolve_config_path`: an explicit path wins, then
``./seo.toml``, then ``platformdirs.user_config_dir("lv24-seo")/config.toml``. A missing
file is not an error -- the defaults describe a runnable, read-only tool. Unknown TOML keys
are rejected so a typo fails loudly instead of silently disabling a setting.

Path anchoring
--------------
``resolve_config_path`` always returns an **absolute** path, and a relative
``[storage].data_dir`` written in a config file is resolved against that file's parent
(:func:`load_config`). ``lv24-seo init`` creates ``<config dir>/data`` and writes
``data_dir = "./data"``, so ``--config /srv/site/seo.toml`` from any working directory now
uses ``/srv/site/data`` instead of a stray ``./data`` next to the shell. Two cases stay
relative on purpose, because they are process-scoped rather than file-scoped: the built-in
default (no ``[storage]`` block) and the ``LV24_SEO_DATA_DIR`` override. ``lv24-seo doctor``
flags that ambiguity.

Secrets are deliberately *not* part of this model: tokens and passwords live in
:mod:`lv24_seo.core.secrets`. :func:`redacted_dump` still masks any secret-looking key, so
a future field cannot leak through ``seo://config`` or CLI ``--json`` output.

Unsupported ``LV24_SEO_*`` variables are ignored for forward compatibility.
``LV24_SEO_LOG_LEVEL`` is accepted here but owned by the logging layer (WP0.7).
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, cast

import platformdirs
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from lv24_seo.core.errors import CONFIG_INVALID, SeoError

__all__ = [
    "BingConfig",
    "CrawlConfig",
    "CruxConfig",
    "EmailConfig",
    "GscConfig",
    "IndexingConfig",
    "ProjectConfig",
    "ProvidersConfig",
    "PsiConfig",
    "ReportConfig",
    "SeoConfig",
    "StorageConfig",
    "TelegramConfig",
    "ThresholdsConfig",
    "YandexMetrikaConfig",
    "YandexWebmasterConfig",
    "data_dir_path",
    "load_config",
    "redacted_dump",
    "resolve_config_path",
]

APP_NAME = "lv24-seo"
CONFIG_FILENAME = "seo.toml"
USER_CONFIG_FILENAME = "config.toml"

_SECRET_KEY_RE = re.compile(r"token|secret|password|api[_-]?key|authorization", re.IGNORECASE)


class _StrictModel(BaseModel):
    """Reject unknown keys so a typo can never silently disable a setting."""

    model_config = ConfigDict(extra="forbid")


class ProjectConfig(_StrictModel):
    """Identity of the site this workspace reports on."""

    name: str = ""
    base_url: str = ""
    default_property: str = ""


class GscConfig(_StrictModel):
    """Google Search Console property and credential source.

    ``service_account_file`` is an absolute path to a service-account JSON key and is
    configuration, not a secret; the key itself stays outside the repository. A relative
    path is rejected at use time because it would depend on the working directory.
    """

    property: str = ""
    auth: str = "keychain"
    service_account_file: str = ""


class YandexWebmasterConfig(_StrictModel):
    """Yandex Webmaster host id, for example ``https:example.com:443``."""

    host_id: str = ""


class YandexMetrikaConfig(_StrictModel):
    """Yandex Metrika counter and the goals that count as conversions."""

    counter: str = ""
    goals: list[int] = Field(default_factory=list)
    page_origin: str = ""

    @field_validator("page_origin")
    @classmethod
    def _validate_page_origin(cls, value: str) -> str:
        from lv24_seo.analysis.fusion import normalize_page_origin

        return normalize_page_origin(value.strip()) if value.strip() else ""

    @field_validator("counter", mode="before")
    @classmethod
    def _stringify_counter(cls, value: Any) -> Any:
        # TOML allows an unquoted counter id; normalise it to the documented string form.
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
        return value


class BingConfig(_StrictModel):
    """Bing Webmaster Tools site and the public IndexNow identifiers.

    ``indexnow_key`` and ``indexnow_key_location`` are public identifiers, not secrets: the
    key file is served openly at ``key_location`` (or ``https://<host>/<key>.txt``) and the
    same value is sent in every IndexNow request. They are safe to keep in ``seo.toml``.
    The Bing Webmaster API key is a secret and stays in the secret store.
    """

    site: str = ""
    indexnow_key: str = ""
    indexnow_key_location: str = ""


class CruxConfig(_StrictModel):
    """Chrome UX Report origin."""

    origin: str = ""


class PsiConfig(_StrictModel):
    """PageSpeed Insights defaults."""

    strategy: Literal["mobile", "desktop"] = "mobile"
    urls: list[str] = Field(default_factory=list)


class ProvidersConfig(_StrictModel):
    """Optional provider blocks; absent means "not configured", not a failure."""

    gsc: GscConfig | None = None
    yandex_webmaster: YandexWebmasterConfig | None = None
    yandex_metrika: YandexMetrikaConfig | None = None
    bing: BingConfig | None = None
    crux: CruxConfig | None = None
    psi: PsiConfig | None = None


class ThresholdsConfig(_StrictModel):
    """Report movement thresholds, in percent or absolute positions."""

    clicks_pct: float = 10.0
    impressions_pct: float = 15.0
    position_abs: float = 1.5


class EmailConfig(_StrictModel):
    """Email delivery settings. ``from`` is a keyword, hence the alias."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    enabled: bool = False
    to: list[str] = Field(default_factory=list)
    email_from: str = Field(default="", alias="from")
    only_on_change: bool = True
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str = ""


class TelegramConfig(_StrictModel):
    """Telegram delivery settings."""

    enabled: bool = False
    chat_id: str = ""
    severity: Literal["critical", "all"] = "critical"


class ReportConfig(_StrictModel):
    """Report locale, schedule and delivery channels."""

    locale: Literal["ru", "en", "zh"] = "ru"
    timezone: str = "Europe/Minsk"
    week_start: Literal["monday", "sunday"] = "monday"
    thresholds: ThresholdsConfig = Field(default_factory=ThresholdsConfig)
    email: EmailConfig = Field(default_factory=EmailConfig)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)


class CrawlConfig(_StrictModel):
    """Crawler limits. ``respect_robots`` stays on unless a user opts out explicitly.

    Crawling is serial with polite pacing (robots ``Crawl-delay`` between
    requests); ``concurrency`` is reserved for a future bounded worker pool and
    currently has no effect on execution.

    ``title_max_length`` is the upper bound used by the ``title-length`` rule.
    The 60-character default matches Google's truncation guidance; a site with a
    deliberately longer CMS template can raise it.

    ``csp_allow_style_attr_inline`` permits ``style-src-attr 'unsafe-inline'``
    when ``style-src`` itself is strict. It exists for the documented map-popup
    exception; every other unsafe token is still reported.
    """

    max_urls: int = Field(default=500, ge=1)
    concurrency: int = Field(default=4, ge=1)
    respect_robots: bool = True
    user_agent: str = "lv24-seo/0.1"
    title_max_length: int = Field(default=60, ge=15)
    csp_allow_style_attr_inline: bool = False


class StorageConfig(_StrictModel):
    """Local data directory and raw-response retention.

    A relative ``data_dir`` written in a config file is anchored to that file's directory by
    :func:`load_config`; the built-in default and ``LV24_SEO_DATA_DIR`` stay relative to the
    process working directory.
    """

    data_dir: Path = Path("data")
    raw_retention_days: int = Field(default=90, ge=0)


IndexingProvider = Literal["bing", "yandex", "gsc", "indexnow"]


def _default_indexing_providers() -> list[IndexingProvider]:
    return ["bing", "yandex", "gsc", "indexnow"]


class IndexingConfig(_StrictModel):
    """Quota-aware submission and index-check automation (``[indexing]``).

    Disabled by default: provider writes are an explicit opt-in. ``providers`` selects which
    engines participate; a provider that is not configured is reported, never guessed.
    ``max_submit_per_run`` bounds one run globally, ``max_inspect_per_run`` bounds the
    read-only URL checks (GSC URL Inspection and Bing ``GetUrlInfo``), and the two daily
    limits are local caps because those providers expose no remaining-count endpoint.
    ``stale_days`` marks stored state older than the threshold in ``indexing status``;
    ``check_interval_days`` is the re-check cadence used by the planner.
    """

    enabled: bool = False
    providers: list[IndexingProvider] = Field(default_factory=_default_indexing_providers)
    max_submit_per_run: int = Field(default=500, ge=0, le=10_000)
    max_inspect_per_run: int = Field(default=20, ge=0, le=1_000)
    stale_days: int = Field(default=7, ge=0, le=3_660)
    check_interval_days: int = Field(default=7, ge=0, le=3_660)
    gsc_inspect_daily_limit: int = Field(default=2_000, ge=0, le=50_000)
    indexnow_daily_limit: int = Field(default=1_000, ge=0, le=10_000)

    @field_validator("providers")
    @classmethod
    def _unique_providers(cls, value: list[IndexingProvider]) -> list[IndexingProvider]:
        unique: list[IndexingProvider] = []
        for item in value:
            if item not in unique:
                unique.append(item)
        return unique


class OAuthClientConfig(_StrictModel):
    """Public OAuth client settings for one provider.

    ``client_id`` is public and may live in ``seo.toml``. The client secret is **not**
    part of this model: it is stored in the OS keychain (``<provider>_oauth_client_secret``)
    and never serialized into the config or an envelope.
    """

    client_id: str = ""
    scopes: list[str] = Field(default_factory=list)
    redirect_uri: str = ""


def _default_gsc_scopes() -> list[str]:
    return ["https://www.googleapis.com/auth/webmasters.readonly"]


def _default_yandex_scopes() -> list[str]:
    return ["webmaster:hostinfo", "metrika:read"]


class AuthConfig(_StrictModel):
    """OAuth client registrations used by ``lv24-seo auth login`` (``[auth]``)."""

    gsc: OAuthClientConfig = Field(
        default_factory=lambda: OAuthClientConfig(scopes=_default_gsc_scopes())
    )
    yandex: OAuthClientConfig = Field(
        default_factory=lambda: OAuthClientConfig(scopes=_default_yandex_scopes())
    )


class SeoConfig(_StrictModel):
    """Validated, fully-defaulted configuration for one SEO workspace."""

    project: ProjectConfig = Field(default_factory=ProjectConfig)
    providers: ProvidersConfig = Field(default_factory=ProvidersConfig)
    report: ReportConfig = Field(default_factory=ReportConfig)
    crawl: CrawlConfig = Field(default_factory=CrawlConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    indexing: IndexingConfig = Field(default_factory=IndexingConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)


# Environment variables that map to one string leaf. Keep in sync with docs/config.md.
_ENV_STRING_PATHS: dict[str, tuple[str, ...]] = {
    "LV24_SEO_DATA_DIR": ("storage", "data_dir"),
    "LV24_SEO_GSC_PROPERTY": ("providers", "gsc", "property"),
    "LV24_SEO_GSC_SERVICE_ACCOUNT_FILE": ("providers", "gsc", "service_account_file"),
    "LV24_SEO_YANDEX_HOST_ID": ("providers", "yandex_webmaster", "host_id"),
    "LV24_SEO_YANDEX_METRIKA_COUNTER": ("providers", "yandex_metrika", "counter"),
    "LV24_SEO_INDEXNOW_KEY": ("providers", "bing", "indexnow_key"),
    "LV24_SEO_INDEXNOW_KEY_LOCATION": ("providers", "bing", "indexnow_key_location"),
    "LV24_SEO_GSC_CLIENT_ID": ("auth", "gsc", "client_id"),
    "LV24_SEO_GSC_REDIRECT_URI": ("auth", "gsc", "redirect_uri"),
    "LV24_SEO_YANDEX_CLIENT_ID": ("auth", "yandex", "client_id"),
    "LV24_SEO_YANDEX_REDIRECT_URI": ("auth", "yandex", "redirect_uri"),
    "LV24_SEO_SMTP_HOST": ("report", "email", "smtp_host"),
    "LV24_SEO_SMTP_USER": ("report", "email", "smtp_user"),
    "LV24_SEO_SMTP_FROM": ("report", "email", "from"),
    "LV24_SEO_TELEGRAM_CHAT_ID": ("report", "telegram", "chat_id"),
    "LV24_SEO_REPORT_LOCALE": ("report", "locale"),
    "LV24_SEO_REPORT_TIMEZONE": ("report", "timezone"),
}
_ENV_MAIL_TO = "LV24_SEO_MAIL_TO"
_ENV_SMTP_PORT = "LV24_SEO_SMTP_PORT"


def resolve_config_path(path: Path | None = None, cwd: Path | None = None) -> Path | None:
    """Find the config file: explicit path, then ``./seo.toml``, then the user config dir.

    An explicit path must point to an existing file; otherwise ``CONFIG_INVALID`` is raised.
    Returns ``None`` when nothing exists, which means "use defaults" to :func:`load_config`.

    The returned path is always **absolute** (and normalised, without resolving symlinks), so
    a caller that hands it to a scheduler or anchors a relative setting to it never depends on
    the process working directory.
    """
    if path is not None:
        candidate = _absolute_path(path)
        if not candidate.exists():
            raise _invalid_config(
                f"config file not found: {candidate}",
                "create the file or pass an existing path",
            )
        if not candidate.is_file():
            raise _invalid_config(
                f"config path is not a file: {candidate}",
                "pass a path to a TOML file",
            )
        return candidate

    base = Path.cwd() if cwd is None else Path(cwd)
    local = _absolute_path(base / CONFIG_FILENAME)
    if local.is_file():
        return local

    user_config = Path(platformdirs.user_config_dir(APP_NAME)) / USER_CONFIG_FILENAME
    if user_config.is_file():
        return user_config
    return None


def data_dir_path(config: SeoConfig) -> Path:
    """The configured data directory with ``~`` expanded.

    Absolute when the config file pinned it (see :func:`load_config`); otherwise relative to
    the process working directory, which is the historical behaviour for the built-in default
    and for ``LV24_SEO_DATA_DIR``.
    """
    return Path(config.storage.data_dir).expanduser()


def load_config(
    path: Path | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> SeoConfig:
    """Build a :class:`SeoConfig` from defaults, TOML and environment overrides.

    ``env`` defaults to :data:`os.environ`; passing an explicit mapping keeps callers and
    tests hermetic. Environment values always win over the file.

    A relative ``[storage].data_dir`` declared in the file is resolved against the file's
    parent *before* the environment is merged, so an explicit file value is never
    reinterpreted from the working directory while ``LV24_SEO_DATA_DIR`` keeps its
    process-scoped meaning.
    """
    resolved = resolve_config_path(path, cwd)
    data: dict[str, Any] = {} if resolved is None else _read_toml(resolved)
    _anchor_file_data_dir(data, resolved)
    _apply_env_overrides(data, os.environ if env is None else env)
    try:
        return SeoConfig.model_validate(data)
    except ValidationError as exc:
        raise _invalid_config(
            _format_validation_error(exc, resolved),
            "remove or fix the keys listed in the message (see docs/config.md)",
        ) from None


def redacted_dump(cfg: SeoConfig) -> dict[str, Any]:
    """Serialise a config for display, masking secret-looking keys with ``***``.

    Handles nested mappings and lists, so token/password values cannot leak through
    ``seo://config``, ``doctor --json`` or a Telegram diagnostic dump.
    """
    dumped = cfg.model_dump(mode="json", by_alias=True)
    return cast(dict[str, Any], _redact(dumped))


def _anchor_file_data_dir(data: dict[str, Any], config_path: Path | None) -> None:
    """Resolve a relative ``[storage].data_dir`` against the config file that declares it.

    Only a value written in the file is anchored. The built-in default and the
    ``LV24_SEO_DATA_DIR`` override stay process-scoped (see :func:`load_config`), which keeps
    the historical behaviour for shells that never set ``data_dir`` and makes the change
    visible instead of silent: ``lv24-seo doctor`` reports which scope is in use.

    A non-string value (for example a TOML array) is left untouched so pydantic reports the
    real schema error instead of a path error.
    """
    if config_path is None:
        return
    storage = data.get("storage")
    if not isinstance(storage, dict):
        return
    raw = cast(dict[str, Any], storage).get("data_dir")
    if not isinstance(raw, str):
        return
    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        cast(dict[str, Any], storage)["data_dir"] = str(_absolute_path(candidate))
        return
    cast(dict[str, Any], storage)["data_dir"] = str(_absolute_path(config_path.parent / candidate))


def _absolute_path(path: Path | str) -> Path:
    """Absolute, normalised path with ``~`` expanded; symlinks are deliberately kept.

    ``os.path.abspath`` normalises ``..`` (unlike ``Path.absolute``) but never resolves
    symlinks, so a config reached through a link anchors its data directory next to the link.
    """
    return Path(os.path.abspath(Path(path).expanduser()))


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except OSError:
        raise _invalid_config(
            f"cannot read the config file at {path}",
            "check the path and file permissions",
        ) from None
    except tomllib.TOMLDecodeError as exc:
        raise _invalid_config(
            f"the config file at {path} is not valid TOML: {exc}",
            "fix the TOML syntax and try again",
        ) from None


def _apply_env_overrides(data: dict[str, Any], env: Mapping[str, str]) -> None:
    # Unsupported LV24_SEO_* variables (including LV24_SEO_LOG_LEVEL) are ignored on
    # purpose: config must not reject a shell that also exports logging or future flags.
    for name, target in _ENV_STRING_PATHS.items():
        if name in env:
            _set_nested(data, target, env[name].strip())

    if _ENV_MAIL_TO in env:
        _set_nested(data, ("report", "email", "to"), _parse_csv(env[_ENV_MAIL_TO]))

    if _ENV_SMTP_PORT in env:
        port = _parse_int(_ENV_SMTP_PORT, env[_ENV_SMTP_PORT])
        _set_nested(data, ("report", "email", "smtp_port"), port)


def _set_nested(target: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    node = target
    for key in path[:-1]:
        child = node.get(key)
        if isinstance(child, dict):
            node = cast(dict[str, Any], child)
        else:
            created: dict[str, Any] = {}
            node[key] = created
            node = created
    node[path[-1]] = value


def _parse_csv(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def _parse_int(name: str, raw: str) -> int:
    try:
        return int(raw.strip())
    except ValueError:
        raise _invalid_config(
            f"{name} must be an integer, got {raw.strip()!r}",
            f"set {name} to a whole number, for example 587",
        ) from None


def _format_validation_error(exc: ValidationError, path: Path | None) -> str:
    # Build the message from locations and messages only: pydantic's `input` may echo a
    # secret that a user mistakenly put in the TOML file.
    details: list[str] = []
    for error in exc.errors()[:3]:
        location = ".".join(str(part) for part in error["loc"]) or "<root>"
        details.append(f"{location}: {error['msg']}")
    remaining = exc.error_count() - len(details)
    if remaining > 0:
        details.append(f"and {remaining} more")
    where = f" in {path}" if path is not None else ""
    return f"invalid configuration{where}: " + "; ".join(details)


def _invalid_config(message: str, next_action: str) -> SeoError:
    return SeoError(code=CONFIG_INVALID, message=message, next_action=next_action)


def _redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            key: "***" if isinstance(key, str) and _SECRET_KEY_RE.search(key) else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value
