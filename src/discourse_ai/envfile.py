import collections.abc
import os

import dotenv

DEFAULT_ENV_FILE = ".env"

class EnvFileError(ValueError):
    pass

def read_env_file(path: str) -> dict[str, str]:
    try:
        values = dotenv.dotenv_values(path, encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise EnvFileError(f"Cannot read {path} as UTF-8") from exc
    except OSError as exc:
        raise EnvFileError(f"Cannot read {path}: {exc}") from exc
    return {k: v for k, v in values.items() if v is not None}

def build_environment(
    environ: collections.abc.Mapping[str, str] | None = None,
    env_file: str | None = None,
) -> tuple[dict[str, str], str | None]:
    environ = os.environ if environ is None else environ
    explicit = env_file or environ.get("ENV_FILE") or None
    path = explicit or DEFAULT_ENV_FILE

    if not os.path.isfile(path):
        if explicit:
            raise EnvFileError(f".env file not found: {path}")
        return dict(environ), None

    merged = read_env_file(path)
    merged.update(environ)
    return merged, os.path.abspath(path)
