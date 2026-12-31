"""Shared constants for the atoms-demo backend."""

DEFAULT_SESSION_TITLE = "New session"
MAX_RETAINED_SESSIONS = 10
DEFAULT_MAX_RETAINED_SESSIONS = MAX_RETAINED_SESSIONS
MIN_USER_MAX_RETAINED_SESSIONS = 1
MAX_USER_MAX_RETAINED_SESSIONS = 100
GLOBAL_MAX_RETAINED_SESSIONS = 100
USER_MAX_INFLIGHT_TURNS = 2
# Transaction-scoped PostgreSQL advisory lock key that serializes retained
# session counting and creation; big-endian ASCII bytes spell "atomsSes".
SESSION_CREATION_ADVISORY_LOCK_KEY = 0x61746F6D73536573
UNINITIALIZED_PASSWORD_HASH_SENTINEL = "!uninitialized_bootstrap_required"  # noqa: S105
MAX_TITLE_LENGTH = 200
MAX_AUTO_TITLE_LENGTH = 60
# Fixed per-session cumulative token cap across all providers (issue #168).
# Deliberately a code constant: not configurable via env, settings, API, UI,
# admin or file override.
SESSION_TOKEN_LIMIT_TOKENS = 100_000_000
SESSION_TOKEN_LIMIT_MESSAGE = (
    "This session has reached its 100M token limit. "  # noqa: S105
    "Start a new session to continue."
)
SESSION_TOKEN_LIMIT_UNAVAILABLE_MESSAGE = (
    "The session token limit could not be verified."  # noqa: S105
)
PUBLISH_METADATA_FILENAME = "publish.json"
PUBLISH_BUILD_HOME_DIRNAME = ".publish-home"
PUBLISH_LOG_PREFIX = "publish-"
REQUIREMENTS_FILENAME = "requirements.md"
APP_DIRNAME = "app"
LOGS_DIRNAME = "logs"
DSH_HOME_DIRNAME = ".dsh-home"
PUBLISH_INITIAL_REQUIREMENTS = "# Requirements\n\n_No requirements recorded yet._\n"

# Model provider ids for provider-aware token usage (ordered for API output).
MODEL_PROVIDER_DEEPSEEK = "deepseek"
CONFIGURED_MODEL_PROVIDERS = (MODEL_PROVIDER_DEEPSEEK,)
MAX_ROUTE_NAMES = 1
MAX_ROUTE_NAME_LENGTH = 64
SESSION_META_NAME = "atoms-session-id"
