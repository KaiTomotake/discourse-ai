import collections.abc
import dataclasses
import os
import urllib.parse

DEFAULT_API_BASE = "https://api.anthropic.com"
DEFAULT_ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_ANTHROPIC_BETA = "experimental-cc-routine-2026-04-01"
DEFAULT_OPENAI_API_BASE = "https://api.openai.com/v1"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
API_TEXT_LIMIT = 65_536

class ConfigError(ValueError):
    pass

@dataclasses.dataclass(frozen=True)
class Config:
    provider: str
    webhook_secret: bytes
    fire_url: str = ""
    routine_token: str = dataclasses.field(default="", repr=False)
    openai_api_key: str = dataclasses.field(default="", repr=False)
    openai_model: str = DEFAULT_OPENAI_MODEL
    openai_api_base: str = DEFAULT_OPENAI_API_BASE
    openai_system_prompt: str = ""
    github_token: str = dataclasses.field(default="", repr=False)
    github_api_base: str = "https://api.github.com"
    post_replies: bool = False
    host: str = "0.0.0.0"
    port: int = 8080
    webhook_path: str = "/webhook"
    db_path: str = "discourse-ai.db"
    allowed_events: frozenset[str] | None = None
    include_payload: bool = True
    metadata_only: bool = False
    max_text_chars: int = API_TEXT_LIMIT
    max_attempts: int = 8
    backoff_base: float = 5.0
    backoff_max: float = 900.0
    request_timeout: float = 30.0
    anthropic_version: str = DEFAULT_ANTHROPIC_VERSION
    anthropic_beta: str = DEFAULT_ANTHROPIC_BETA
    retention_days: int = 7
    max_body_bytes: int = 25 * 1024 * 1024
    log_level: str = "INFO"
    retry_uncertain: bool = False
    tls_cert_file: str | None = None
    tls_key_file: str | None = None
    forwarded_allow_ips: str = "127.0.0.1"
    ignored_senders: frozenset[str] = frozenset()

    @property
    def tls_enabled(self) -> bool:
        return self.tls_cert_file is not None

    def __repr__(self) -> str:
        return (
            f"Config(provider={self.provider!r}, fire_url={self.fire_url!r}, openai_model={self.openai_model!r}, "
            f"host={self.host!r}, port={self.port}, webhook_path={self.webhook_path!r}, db_path={self.db_path!r}, "
            f"allowed_events={sorted(self.allowed_events) if self.allowed_events else None}, "
            f"include_payload={self.include_payload}, metadata_only={self.metadata_only}, max_attempts={self.max_attempts}, "
            f"retry_uncertain={self.retry_uncertain}, tls={self.tls_enabled}, "
            f"forwarded_allow_ips={self.forwarded_allow_ips!r}, "
            f"ignored_senders={sorted(self.ignored_senders)})"
        )

def _get_int(env: collections.abc.Mapping[str, str], name: str, default: int, minimum: int = 0) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer: {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum}: {value}")
    return value

def _get_float(env: collections.abc.Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number: {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{name} must be greater than 0: {value}")
    return value

def _get_bool(env: collections.abc.Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{name} must be true or false: {raw!r}")

def _read_secret(env: collections.abc.Mapping[str, str], name: str) -> str | None:
    file_path = env.get(f"{name}_FILE")
    if file_path:
        try:
            with open(file_path, encoding="utf-8") as f:
                return f.read().strip()
        except OSError as exc:
            raise ConfigError(f"Cannot read {name}_FILE: {file_path}: {exc}") from exc
    value = env.get(name)
    return value.strip() if value else None

def load_config(env: collections.abc.Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    missing: list[str] = []

    provider = (env.get("AI_PROVIDER") or "claude").strip().lower()
    if provider not in ("claude", "openai"):
        raise ConfigError(f"AI_PROVIDER must be 'claude' or 'openai': {provider!r}")

    secret = _read_secret(env, "GITHUB_WEBHOOK_SECRET")
    if not secret:
        missing.append("GITHUB_WEBHOOK_SECRET")

    routine_token = ""
    fire_url = ""
    openai_api_key = ""
    openai_model = (env.get("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL).strip() or DEFAULT_OPENAI_MODEL
    openai_api_base = (env.get("OPENAI_API_BASE") or DEFAULT_OPENAI_API_BASE).strip().rstrip("/")
    openai_system_prompt = (env.get("OPENAI_SYSTEM_PROMPT") or "").strip()
    github_token = _read_secret(env, "GITHUB_TOKEN") or ""
    github_api_base = (env.get("GITHUB_API_BASE") or "https://api.github.com").strip().rstrip("/")
    post_replies = _get_bool(env, "POST_REPLIES", provider == "openai")

    if provider == "claude":
        routine_token = _read_secret(env, "ROUTINE_TOKEN") or ""
        if not routine_token:
            missing.append("ROUTINE_TOKEN")

        fire_url = (env.get("ROUTINE_FIRE_URL") or "").strip()
        routine_id = (env.get("ROUTINE_ID") or "").strip()
        if not fire_url and routine_id:
            base = (env.get("ANTHROPIC_API_BASE") or DEFAULT_API_BASE).rstrip("/")
            fire_url = f"{base}/v1/claude_code/routines/{routine_id}/fire"
        if not fire_url:
            missing.append("ROUTINE_FIRE_URL (or ROUTINE_ID)")
    else:
        openai_api_key = _read_secret(env, "OPENAI_API_KEY") or ""
        if not openai_api_key:
            missing.append("OPENAI_API_KEY")

    explicit_post = env.get("POST_REPLIES")
    if post_replies and not github_token:
        missing.append("GITHUB_TOKEN (or disable POST_REPLIES)")
    if explicit_post is not None and explicit_post.strip() != "" and not post_replies and provider == "openai":
        # explicit disable is allowed
        pass

    if missing:
        raise ConfigError("Missing required environment variables: " + ", ".join(missing))

    if provider == "claude":
        parsed = urllib.parse.urlparse(fire_url)
        if parsed.scheme != "https" or not parsed.netloc or not parsed.path.endswith("/fire"):
            raise ConfigError(f"ROUTINE_FIRE_URL must look like https://.../fire: {fire_url!r}")
    else:
        parsed = urllib.parse.urlparse(openai_api_base)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ConfigError(f"OPENAI_API_BASE must be an https URL: {openai_api_base!r}")

    parsed = urllib.parse.urlparse(github_api_base)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ConfigError(f"GITHUB_API_BASE must be an https URL: {github_api_base!r}")

    path = (env.get("WEBHOOK_PATH") or "/webhook").strip()
    if not path.startswith("/"):
        raise ConfigError(f"WEBHOOK_PATH must start with /: {path!r}")

    events_raw = (env.get("ALLOWED_EVENTS") or "").strip()
    allowed = None
    if events_raw and events_raw != "*":
        allowed = frozenset(e.strip() for e in events_raw.split(",") if e.strip())

    max_text = _get_int(env, "MAX_TEXT_CHARS", API_TEXT_LIMIT, minimum=1000)
    if max_text > API_TEXT_LIMIT:
        raise ConfigError(f"MAX_TEXT_CHARS must be at most {API_TEXT_LIMIT}: {max_text}")

    tls_cert_file = (env.get("TLS_CERT_FILE") or "").strip() or None
    tls_key_file = (env.get("TLS_KEY_FILE") or "").strip() or None
    if (tls_cert_file is None) != (tls_key_file is None):
        raise ConfigError("Set both TLS_CERT_FILE and TLS_KEY_FILE")
    for name, value in (("TLS_CERT_FILE", tls_cert_file), ("TLS_KEY_FILE", tls_key_file)):
        if value is not None and not os.path.isfile(value):
            raise ConfigError(f"{name} file not found: {value}")

    return Config(
        provider=provider,
        webhook_secret=secret.encode("utf-8"),
        fire_url=fire_url,
        routine_token=routine_token,
        openai_api_key=openai_api_key,
        openai_model=openai_model,
        openai_api_base=openai_api_base,
        openai_system_prompt=openai_system_prompt,
        github_token=github_token,
        github_api_base=github_api_base,
        post_replies=post_replies,
        host=(env.get("LISTEN_HOST") or "0.0.0.0").strip(),
        port=_get_int(env, "LISTEN_PORT", 8080),
        webhook_path=path,
        db_path=(env.get("DB_PATH") or "discourse-ai.db").strip(),
        allowed_events=allowed,
        include_payload=_get_bool(env, "INCLUDE_PAYLOAD", True),
        metadata_only=_get_bool(env, "METADATA_ONLY", False),
        max_text_chars=max_text,
        max_attempts=_get_int(env, "MAX_ATTEMPTS", 8, minimum=1),
        backoff_base=_get_float(env, "BACKOFF_BASE_SECONDS", 5.0),
        backoff_max=_get_float(env, "BACKOFF_MAX_SECONDS", 900.0),
        request_timeout=_get_float(env, "REQUEST_TIMEOUT_SECONDS", 30.0),
        anthropic_version=(env.get("ANTHROPIC_VERSION") or DEFAULT_ANTHROPIC_VERSION).strip(),
        anthropic_beta=(env.get("ANTHROPIC_BETA") or DEFAULT_ANTHROPIC_BETA).strip(),
        retention_days=_get_int(env, "RETENTION_DAYS", 7, minimum=1),
        log_level=(env.get("LOG_LEVEL") or "INFO").strip().upper(),
        retry_uncertain=_get_bool(env, "RETRY_UNCERTAIN", False),
        tls_cert_file=tls_cert_file,
        tls_key_file=tls_key_file,
        forwarded_allow_ips=(env.get("FORWARDED_ALLOW_IPS") or "127.0.0.1").strip(),
        ignored_senders=frozenset(
            s.strip().lower() for s in (env.get("IGNORED_SENDERS") or "").split(",") if s.strip()
        ),
    )
