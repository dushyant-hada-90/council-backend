"""Structured stdout logger with dev/prod modes.
Called once from main.create_app; used across conference and pipeline.
Production suppresses INFO/DEBUG; verbose dev uses component tags.
"""

from __future__ import annotations

import logging
import re
import sys
from datetime import datetime, timezone

_CONFIGURED = False

COMPONENTS = (
    "GATEWAY",
    "ORCHESTRATOR",
    "MIXER",
    "SESSION",
    "GEMINI",
    "STT",
    "TTS",
    "PIPELINE",
    "SYSTEM",
    "AUDIO_LIMIT",
    "GUEST",
)


class ComponentLogger:
    def __init__(self, component: str) -> None:
        self.component = component
        self._log = logging.getLogger(f"council.{component}")

    def info(self, message: str, *args: object) -> None:
        self._log.info("[%s] %s", self.component, message % args if args else message)

    def warn(self, message: str, *args: object) -> None:
        self._log.warning("[%s] %s", self.component, message % args if args else message)

    def error(self, message: str, *args: object) -> None:
        self._log.error("[%s] %s", self.component, message % args if args else message)

    def debug(self, message: str, *args: object) -> None:
        self._log.debug("[%s] %s", self.component, message % args if args else message)

    def api(self, message: str) -> None:
        self._log.info("[%s] %s", self.component, message)

    def state(self, from_state: str, to_state: str, reason: str = "") -> None:
        detail = f" ({reason})" if reason else ""
        self._log.info("[%s] State: %s -> %s%s", self.component, from_state, to_state, detail)


def get_logger(component: str) -> ComponentLogger:
    return ComponentLogger(component)


_QUIET_THIRD_PARTY_LOGGERS = (
    "h2",
    "hpack",
    "hyperframe",
    "httpx",
    "httpcore",
    "urllib3",
    "google",
    "google.auth",
    "google.auth.transport",
    "grpc",
    "boto3",
    "botocore",
    "s3transfer",
)


class _RedactSecretsFilter(logging.Filter):
    _bearer = re.compile(r"(Bearer\s+)\S+", re.IGNORECASE)
    _apikey = re.compile(r"(apikey['\"]?\s*[:=]\s*['\"]?)\S+", re.IGNORECASE)
    _aws_credential = re.compile(r"(Credential=)[A-Z0-9/]+", re.IGNORECASE)
    _aws_signature = re.compile(r"(Signature=)[a-f0-9]+", re.IGNORECASE)

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        redacted = msg
        for pat, repl in (
            (self._apikey, r"\1***"),
            (self._bearer, r"\1***"),
            (self._aws_credential, r"\1***"),
            (self._aws_signature, r"\1***"),
        ):
            redacted = pat.sub(repl, redacted)
        if redacted != msg:
            record.msg = redacted
            record.args = ()
        return True


def setup_logging(*, app_env: str, log_level: str) -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return

    if app_env == "production":
        level = logging.WARNING
        if log_level in ("info", "verbose", "debug"):
            level = logging.INFO
    else:
        level = logging.DEBUG if log_level in ("verbose", "debug", "info") else logging.INFO

    fmt = "%(asctime)s %(levelname)s %(message)s"
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(fmt))
    handler.addFilter(_RedactSecretsFilter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

    logging.getLogger("uvicorn.access").setLevel(logging.WARNING if app_env == "production" else logging.INFO)
    for name in _QUIET_THIRD_PARTY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    _CONFIGURED = True


def ts() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3]
