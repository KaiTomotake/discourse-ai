import logging
import sys

import click
import uvicorn

from . import __version__
from .config import ConfigError, load_config
from .envfile import EnvFileError, build_environment
from .github_poster import GitHubPoster
from .providers import ClaudeProvider, OpenAIProvider
from .server import create_app
from .store import DeliveryStore
from .worker import RelayWorker

log = logging.getLogger("discourse_ai")

@click.command(
    help="Relay GitHub webhooks to an AI provider (Claude routine or OpenAI).",
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.option("--check-config", is_flag=True,
              help="Print the configuration and exit without starting")
@click.option("--env-file", metavar="PATH",
              help=".env file to load (default: ENV_FILE, or .env in the current directory)")
@click.version_option(__version__, prog_name="discourse-ai")
def main(check_config: bool, env_file: str | None) -> None:
    try:
        env, env_path = build_environment(env_file=env_file)
        config = load_config(env)
    except (ConfigError, EnvFileError) as exc:
        click.echo(f"Configuration error: {exc}", err=True)
        sys.exit(2)

    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if env_path:
        log.info("Loaded .env: %s", env_path)
    else:
        log.info("No .env file found; using environment variables only")

    if check_config:
        click.echo(repr(config))
        return

    store = DeliveryStore(config.db_path)
    github_poster = None
    if config.post_replies:
        github_poster = GitHubPoster(
            config.github_token,
            api_base=config.github_api_base,
            timeout=config.request_timeout,
        )

    if config.provider == "openai":
        provider = OpenAIProvider(
            config.openai_api_key,
            model=config.openai_model,
            api_base=config.openai_api_base,
            system_prompt=config.openai_system_prompt,
            timeout=config.request_timeout,
        )
        destination = f"openai:{config.openai_model}"
    else:
        provider = ClaudeProvider(
            config.fire_url,
            config.routine_token,
            anthropic_version=config.anthropic_version,
            anthropic_beta=config.anthropic_beta or None,
            timeout=config.request_timeout,
        )
        destination = config.fire_url
    worker = RelayWorker(
        store,
        provider,
        github_poster=github_poster,
        post_replies=config.post_replies,
        max_attempts=config.max_attempts,
        backoff_base=config.backoff_base,
        backoff_max=config.backoff_max,
        retention_seconds=config.retention_days * 86400,
        retry_uncertain=config.retry_uncertain,
    )
    app = create_app(config, store, worker)

    scheme = "https" if config.tls_enabled else "http"
    log.info("Listening on %s://%s:%d%s -> %s (provider=%s post_replies=%s)",
             scheme, config.host, config.port, config.webhook_path, destination, config.provider, config.post_replies)
    if not config.tls_enabled and config.host not in ("127.0.0.1", "localhost", "::1"):
        log.warning("Serving plain HTTP to other hosts. "
                    "Set TLS_CERT_FILE and TLS_KEY_FILE, or put an HTTPS reverse proxy in front")
    try:
        uvicorn.run(
            app,
            host=config.host,
            port=config.port,
            log_config=None,
            access_log=config.log_level == "DEBUG",
            server_header=False,
            ssl_certfile=config.tls_cert_file,
            ssl_keyfile=config.tls_key_file,
            proxy_headers=True,
            forwarded_allow_ips=config.forwarded_allow_ips,
        )
    finally:
        provider.close()
        if github_poster is not None:
            github_poster.close()
        store.close()
        log.info("Stopped")

if __name__ == "__main__":
    main(prog_name="discourse-ai")
