import logging
import sys

import click
import uvicorn

from . import __version__
from .config import ConfigError, load_config
from .envfile import EnvFileError, build_environment
from .routine_client import RoutineClient
from .server import create_app
from .store import DeliveryStore
from .worker import RelayWorker

log = logging.getLogger("discourse_ai")

@click.command(
    help="GitHub webhookをClaude Codeのスケジュール済みタスク（APIトリガー）へ中継します。",
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.option("--check-config", is_flag=True,
              help="設定を読み込んで内容を表示し、起動せずに終了します")
@click.option("--env-file", metavar="PATH",
              help="読み込む.envファイル（既定: 環境変数ENV_FILE、なければカレントディレクトリの.env）")
@click.version_option(__version__, prog_name="discourse-ai")
def main(check_config: bool, env_file: str | None) -> None:
    try:
        env, env_path = build_environment(env_file=env_file)
        config = load_config(env)
    except (ConfigError, EnvFileError) as exc:
        click.echo(f"設定エラー: {exc}", err=True)
        sys.exit(2)

    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if env_path:
        log.info(".envを読み込みました: %s", env_path)
    else:
        log.info(".envは見つからなかったため、環境変数だけを使います")

    if check_config:
        click.echo(repr(config))
        return

    store = DeliveryStore(config.db_path)
    client = RoutineClient(
        config.fire_url,
        config.routine_token,
        anthropic_version=config.anthropic_version,
        anthropic_beta=config.anthropic_beta or None,
        timeout=config.request_timeout,
    )
    worker = RelayWorker(
        store,
        client,
        max_attempts=config.max_attempts,
        backoff_base=config.backoff_base,
        backoff_max=config.backoff_max,
        retention_seconds=config.retention_days * 86400,
        retry_uncertain=config.retry_uncertain,
    )
    app = create_app(config, store, worker)

    scheme = "https" if config.tls_enabled else "http"
    log.info("待ち受けを開始しました %s://%s:%d%s -> %s",
             scheme, config.host, config.port, config.webhook_path, config.fire_url)
    if not config.tls_enabled and config.host not in ("127.0.0.1", "localhost", "::1"):
        log.warning("平文のHTTPで外部から接続できる状態です。"
                    "TLS_CERT_FILEとTLS_KEY_FILEを設定するか、HTTPSのリバースプロキシを前に置いてください")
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
        client.close()
        store.close()
        log.info("停止しました")

if __name__ == "__main__":
    main(prog_name="discourse-ai")
