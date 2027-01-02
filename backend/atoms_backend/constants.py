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
# Transaction-scoped PostgreSQL advisory lock key that serializes public
# invite-code user registration capacity checks; big-endian ASCII "atomsReg".
USER_REGISTRATION_ADVISORY_LOCK_KEY = 0x61746F6D73526567
# Transaction-scoped PostgreSQL advisory lock key that serializes public
# invite-request pending queue capacity checks; big-endian ASCII "atomsInv".
INVITE_REQUEST_ADVISORY_LOCK_KEY = 0x61746F6D73496E76
DEFAULT_MAX_TOTAL_USERS = 200
DEFAULT_MAX_PENDING_INVITE_REQUESTS = 200
MAX_TOTAL_TOKENS_LIMIT = 9_007_199_254_740_991
DEFAULT_INVITE_MAX_USES = 1
MIN_INVITE_MAX_USES = 1
MAX_INVITE_MAX_USES = 1000
DEFAULT_INVITE_EXPIRES_IN_HOURS = 168
MIN_INVITE_EXPIRES_IN_HOURS = 1
MAX_INVITE_EXPIRES_IN_HOURS = 8760
DEFAULT_INVITE_MAX_RETAINED_SESSIONS = 3
DEFAULT_INVITE_MAX_TOTAL_TOKENS = 5_000_000
MAX_INVITE_NOTE_LENGTH = 200
MAX_INVITE_CODE_INPUT_LENGTH = 64
MAX_INVITE_REQUEST_NAME_LENGTH = 80
MAX_INVITE_REQUEST_EMAIL_LENGTH = 254
MAX_INVITE_REQUEST_EMAIL_LOCAL_LENGTH = 64
MAX_INVITE_REQUEST_REASON_LENGTH = 500
MAX_INVITE_REQUEST_ADMIN_NOTE_LENGTH = 300
MAX_INVITE_REQUEST_EMAIL_ERROR_LENGTH = 300
DEFAULT_INVITE_REQUEST_EXPIRES_IN_DAYS = 7
MIN_INVITE_REQUEST_EXPIRES_IN_DAYS = 1
MAX_INVITE_REQUEST_EXPIRES_IN_DAYS = 365
STALE_EMAIL_SENDING_SECONDS = 60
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
USER_TOKEN_LIMIT_MESSAGE = (
    "Your account has reached its token limit. "  # noqa: S105
    "Please contact an administrator to increase your quota."
)
USER_TOKEN_LIMIT_UNAVAILABLE_MESSAGE = "The account token limit could not be verified."  # noqa: S105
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
