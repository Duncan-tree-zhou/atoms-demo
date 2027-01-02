import enum
from pathlib import Path
from tempfile import gettempdir
from urllib.parse import urlparse

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from yarl import URL

TEMP_DIR = Path(gettempdir())
DEFAULT_PUBLISH_NPM_REGISTRY = "https://registry.npmmirror.com"
PUBLISH_TIMEOUT_DEFAULT_SECONDS = 600.0
PUBLISH_TIMEOUT_MIN_SECONDS = 30.0
PUBLISH_TIMEOUT_MAX_SECONDS = 3600.0
PUBLISH_NPM_REGISTRY_MAX_LENGTH = 512


def validate_publish_registry_url(value: str) -> str:
    """Validate a publish-only npm registry URL without exposing credentials."""
    candidate = value.strip()
    if (
        not candidate
        or len(candidate) > PUBLISH_NPM_REGISTRY_MAX_LENGTH
        or any(
            ch.isspace() or ch in "\\" or ord(ch) < 0x20 or ord(ch) == 0x7F
            for ch in value
        )
    ):
        raise ValueError("publish_npm_registry must be a valid http(s) URL.")
    try:
        parsed = urlparse(candidate)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("publish_npm_registry must be a valid http(s) URL.") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "publish_npm_registry must be an http(s) URL without credentials.",
        )
    return candidate


def publish_registry_host(value: str) -> str:
    """Return only the registry hostname for safe structured publish logs."""
    try:
        return urlparse(value).hostname or "unknown"
    except ValueError:
        return "unknown"


REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_TEMPLATE_DIR = REPO_ROOT / "templates" / "site-starter"


class LogLevel(enum.StrEnum):
    """Possible log levels."""

    NOTSET = "NOTSET"
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    FATAL = "FATAL"


class Settings(BaseSettings):
    """
    Application settings.

    These parameters can be configured
    with environment variables.
    """

    host: str = "127.0.0.1"
    port: int = 8000
    # quantity of workers for uvicorn
    workers_count: int = 1
    # Enable uvicorn reloading
    reload: bool = False

    # Current environment
    environment: str = "dev"

    log_level: LogLevel = LogLevel.INFO
    # Variables for the database
    db_host: str = "localhost"
    db_port: int = 5432
    db_user: str = "atoms_backend"
    db_pass: str = "atoms_backend"  # noqa: S105
    db_base: str = "atoms_backend"
    db_echo: bool = False

    # Variables for Redis
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_user: str | None = None
    redis_pass: str | None = None
    redis_base: int | None = None

    # Session workspace and template locations
    data_dir: Path = Path("/opt/atoms-demo/data")
    template_dir: Path = DEFAULT_TEMPLATE_DIR

    # Invite-code public registration & global capacity safety cap (issue #225)
    # and pending invite-request queue cap (issue #232)
    registration_mode: str = "invite_only"
    max_total_users: int = Field(default=200, ge=1)
    max_pending_invite_requests: int = Field(default=200, ge=1)

    @field_validator("registration_mode")
    @classmethod
    def _validate_registration_mode(cls, value: str) -> str:
        """Validate the configured public registration mode."""
        normalized = value.strip().lower()
        if normalized not in {"invite_only", "disabled"}:
            raise ValueError(
                "registration_mode must be 'invite_only' or 'disabled'.",
            )
        return normalized

    # DeepSeek model and trusted model gateway (backend API only)
    deepseek_api_key: str = Field(default="", repr=False)
    deepseek_model: str = "deepseek-flash"
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_anthropic_base_url: str | None = None

    # Generation turn limits
    max_concurrent_turns: int = Field(default=3, ge=1)
    max_request_body_bytes: int = Field(default=1_048_576, ge=1)
    # Dedicated trusted internal model gateway limit (issue #93): applies only
    # to /internal/llm/* (worker-token authenticated, private-network only).
    # Bounded to 64 MiB; default 16 MiB works with no env change. Public API
    # keeps max_request_body_bytes (1 MiB) and public data POST keeps 16 KiB.
    max_llm_request_body_bytes: int = Field(
        default=16_777_216,
        ge=1,
        le=67_108_864,
    )
    harness_idle_ttl_seconds: int = Field(default=300, ge=0)
    turn_timeout_seconds: float = Field(default=900.0, gt=0)
    # Context/tool-output hygiene guards (issue #94). Defaults work with no
    # env/Ops change: durable Harness transcript/subagent state is soft-reset
    # once it exceeds 1 MiB, and workspace .dsh-home/tmp spill artifacts are
    # cleaned after each turn and bounded to 8 MiB between turns.
    harness_durable_state_max_bytes: int = Field(
        default=1_048_576,
        ge=1,
    )
    harness_tmp_max_bytes: int = Field(
        default=8_388_608,
        ge=1,
    )

    # Internal backend <-> worker trust boundary
    internal_token: str = Field(default="", repr=False)
    worker_token: str = Field(default="", repr=False)
    worker_api_base_url: str = "http://127.0.0.1:8001"
    internal_api_base_url: str = "http://127.0.0.1:8000"
    worker_host: str = "127.0.0.1"
    worker_port: int = 8001

    # Manual publish pipeline (issue #17, #97)
    public_origin: str = "https://atoms.treezh.com"
    # Build install/build timeout with safety margin for slow networks. Bounded
    # so a misconfiguration cannot disable publish timeout protection.
    publish_timeout_seconds: float = Field(
        default=PUBLISH_TIMEOUT_DEFAULT_SECONDS,
        ge=PUBLISH_TIMEOUT_MIN_SECONDS,
        le=PUBLISH_TIMEOUT_MAX_SECONDS,
    )
    # Publish-only npm registry mirror (pnpm/npm cannot use npmjs reliably from
    # the worker). Never passed to the agent harness env; never mutates the
    # worker process env. Credentials/query/fragment are rejected.
    publish_npm_registry: str = DEFAULT_PUBLISH_NPM_REGISTRY

    @field_validator("publish_npm_registry")
    @classmethod
    def _validate_publish_npm_registry(cls, value: str) -> str:
        """Validate the configured publish-only registry URL."""
        return validate_publish_registry_url(value)

    # Optional notification delivery configuration (issue #140). These use
    # explicit contract env names (no ATOMS_BACKEND_ prefix). Webhook delivery
    # needs no environment configuration; email is available only when host and
    # from are set. Credentials are never returned by the API or logged.
    smtp_host: str = Field(
        default="",
        validation_alias=AliasChoices("ATOMS_SMTP_HOST"),
    )
    smtp_port: int = Field(
        default=587,
        ge=1,
        le=65535,
        validation_alias=AliasChoices("ATOMS_SMTP_PORT"),
    )
    smtp_username: str = Field(
        default="",
        validation_alias=AliasChoices("ATOMS_SMTP_USERNAME"),
    )
    smtp_password: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices("ATOMS_SMTP_PASSWORD"),
    )
    smtp_from: str = Field(
        default="",
        validation_alias=AliasChoices("ATOMS_SMTP_FROM"),
    )
    smtp_starttls: bool = Field(
        default=True,
        validation_alias=AliasChoices("ATOMS_SMTP_STARTTLS"),
    )
    # Public website data submission (issue #62)
    # Comma-separated IPv4/IPv6 CIDRs whose direct peer may supply X-Real-IP.
    # Empty/unset means no trusted proxy (always use the ASGI peer address).
    trusted_proxy_cidrs: str = ""
    # Fixed-window Redis counters: per (client IP, session) per contract is 60,
    # plus a global per-IP bucket bounding unknown-session/key-cardinality abuse.
    data_rate_limit_per_minute: int = Field(default=60, ge=1)
    data_global_rate_limit_per_minute: int = Field(default=300, ge=1)

    # Custom session image & MP4 media assets (issue #181 / Ops #183).
    # Canonical env var names use ATOMS_* (no ATOMS_BACKEND_ prefix), aligned
    # with Ops #183 and docs/API_CONTRACT.md. Default backend is local_fs so
    # local dev/tests run with zero external credentials.
    media_storage_backend: str = Field(
        default="local_fs",
        validation_alias=AliasChoices("ATOMS_MEDIA_STORAGE_BACKEND"),
    )
    media_public_base_url: str = Field(
        default="",
        validation_alias=AliasChoices("ATOMS_MEDIA_PUBLIC_BASE_URL"),
    )
    media_blobs_dir: Path | None = Field(
        default=None,
        validation_alias=AliasChoices("ATOMS_MEDIA_BLOBS_DIR"),
    )
    media_uploads_dir: Path | None = Field(
        default=None,
        validation_alias=AliasChoices("ATOMS_MEDIA_UPLOADS_DIR"),
    )
    published_media_dir: Path | None = Field(
        default=None,
        validation_alias=AliasChoices("ATOMS_PUBLISHED_MEDIA_DIR"),
    )
    media_disk_min_free_pct: float = Field(
        default=20.0,
        ge=0.0,
        le=100.0,
        validation_alias=AliasChoices("ATOMS_MEDIA_DISK_MIN_FREE_PCT"),
    )
    media_presign_ttl_seconds: int = Field(
        default=300,
        ge=1,
        le=300,
        validation_alias=AliasChoices("ATOMS_MEDIA_PRESIGN_TTL_SECONDS"),
    )
    media_max_concurrent_jobs: int = Field(
        default=2,
        ge=1,
        validation_alias=AliasChoices("ATOMS_MEDIA_MAX_CONCURRENT_JOBS"),
    )
    oss_endpoint: str = Field(
        default="",
        validation_alias=AliasChoices("ATOMS_OSS_ENDPOINT"),
    )
    oss_internal_endpoint: str = Field(
        default="",
        validation_alias=AliasChoices("ATOMS_OSS_INTERNAL_ENDPOINT"),
    )
    oss_bucket: str = Field(
        default="",
        validation_alias=AliasChoices("ATOMS_OSS_BUCKET"),
    )
    oss_region: str = Field(
        default="",
        validation_alias=AliasChoices("ATOMS_OSS_REGION"),
    )
    oss_access_key_id: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices("ATOMS_OSS_ACCESS_KEY_ID"),
    )
    oss_access_key_secret: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices("ATOMS_OSS_ACCESS_KEY_SECRET"),
    )
    oss_private_prefix: str = Field(
        default="private",
        validation_alias=AliasChoices("ATOMS_OSS_PRIVATE_PREFIX"),
    )
    oss_public_prefix: str = Field(
        default="public",
        validation_alias=AliasChoices("ATOMS_OSS_PUBLIC_PREFIX"),
    )

    @field_validator("media_storage_backend")
    @classmethod
    def _validate_media_storage_backend(cls, value: str) -> str:
        """Validate the configured primary media storage backend."""
        normalized = value.strip().lower()
        if normalized not in {"local_fs", "aliyun_oss"}:
            raise ValueError(
                "media_storage_backend must be 'local_fs' or 'aliyun_oss'.",
            )
        return normalized

    @property
    def media_blobs_path(self) -> Path:
        """Return the directory holding content-addressed private media blobs."""
        return (
            self.media_blobs_dir
            if self.media_blobs_dir is not None
            else self.data_dir / "media-blobs"
        )

    @property
    def media_uploads_path(self) -> Path:
        """Return the directory holding transient chunked upload parts."""
        return (
            self.media_uploads_dir
            if self.media_uploads_dir is not None
            else self.data_dir / "media-uploads"
        )

    @property
    def published_media_path(self) -> Path:
        """Return the directory holding LocalFS published media snapshots."""
        return (
            self.published_media_dir
            if self.published_media_dir is not None
            else self.data_dir / "published-media"
        )

    @property
    def media_public_base_url_normalized(self) -> str:
        """Return the public media origin without trailing slashes (or empty)."""
        return (self.media_public_base_url or "").strip().rstrip("/")

    @property
    def is_oss_configured(self) -> bool:
        """Return whether Aliyun OSS S3-compatible credentials are present."""
        endpoint = (self.oss_internal_endpoint or self.oss_endpoint).strip()
        return bool(
            self.oss_bucket.strip()
            and endpoint
            and self.oss_access_key_id.strip()
            and self.oss_access_key_secret.strip()
        )

    @property
    def db_url(self) -> URL:
        """
        Assemble database URL from settings.

        :return: database URL.
        """
        return URL.build(
            scheme="postgresql+asyncpg",
            host=self.db_host,
            port=self.db_port,
            user=self.db_user,
            password=self.db_pass,
            path=f"/{self.db_base}",
        )

    @property
    def redis_url(self) -> URL:
        """
        Assemble REDIS URL from settings.

        :return: redis URL.
        """
        path = ""
        if self.redis_base is not None:
            path = f"/{self.redis_base}"
        return URL.build(
            scheme="redis",
            host=self.redis_host,
            port=self.redis_port,
            user=self.redis_user,
            password=self.redis_pass,
            path=path,
        )

    @property
    def is_production(self) -> bool:
        """Return whether the environment is production (Secure cookies)."""
        return self.environment.strip().lower() == "production"

    @property
    def public_origin_normalized(self) -> str:
        """Return the public origin without trailing slashes."""
        origin = (self.public_origin or "https://atoms.treezh.com").strip()
        return origin.rstrip("/") or "https://atoms.treezh.com"

    def published_url_for(self, session_id: str) -> str:
        """Build the public URL for a session's published site."""
        return f"{self.public_origin_normalized}/p/{session_id}/"

    @property
    def deepseek_messages_url(self) -> str:
        """Return the upstream Anthropic-compatible Messages API URL."""
        base = (self.deepseek_anthropic_base_url or self.deepseek_base_url).rstrip("/")
        if self.deepseek_anthropic_base_url is None and not base.endswith("/anthropic"):
            base = f"{base}/anthropic"
        if base.endswith("/v1/messages"):
            return base
        if base.endswith("/v1"):
            return f"{base}/messages"
        return f"{base}/v1/messages"

    @property
    def deepseek_chat_completions_url(self) -> str:
        """Return the upstream OpenAI-compatible chat completions URL."""
        base = self.deepseek_base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    @property
    def deepseek_models_url(self) -> str:
        """Return the upstream OpenAI-compatible models URL."""
        base = self.deepseek_base_url.rstrip("/")
        if base.endswith("/models"):
            return base
        return f"{base}/models"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="ATOMS_BACKEND_",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )


settings = Settings()
