"""Runtime logging for the local sidecar service.

The desktop service is started by a Windows ``.cmd`` file as well as by
``uvicorn`` directly.  Keeping the setup here, next to the application
package, means both launch paths use the same local, redacted log file.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import sys
import threading
import traceback
from contextvars import ContextVar
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TextIO


LOG_FILE_NAME = "backend.log"
MAX_LOG_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 5
LOG_DIRECTORY_ENV = "PRODUCT_LOG_DIR"
# 11-25 诊断包 P0-1：默认目录固定在产品目录下，与数据库默认位置同一规则，
# 不再随启动时的工作目录漂移。打包版由启动器设置 PRODUCT_LOG_DIR 覆盖。
PRODUCT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_LOG_DIRECTORY = PRODUCT_ROOT / "local" / "logs"

_PRODUCT_HANDLER_MARKER = "_multisource_runtime_handler"
_HOOK_MARKER = "_multisource_exception_hook"
request_ref_context: ContextVar[str] = ContextVar("request_ref", default="-")
_SENSITIVE_KEY = (
    r"authorization|proxy[-_]?authorization|auth|cookie|set[-_]?cookie|"
    r"x[-_]?api[-_]?key|api[-_]?key|key|access[-_]?token|refresh[-_]?token|"
    r"id[-_]?token|token|password|passwd|secret|client[-_]?secret|"
    r"session(?:[-_]?(?:id|key))?|signature|"
    # 平台登录 Cookie 与签名参数（B站、知乎、小红书）
    r"sessdata|bili_jct|dedeuserid(?:__ckmd5)?|z_c0|web_session|a1|w_rid|sign"
)
_SENSITIVE_CONTENT_KEY = (
    r"request[-_]?body|body|payload|transcript|prompt|messages|title|"
    r"source[-_]?url|canonical[-_]?url|content[-_]?url|url|link|"
    r"request[-_]?headers|headers|cookie|set[-_]?cookie"
)
_KEY_BOUNDARY = r"(?<![A-Za-z0-9_])"

# Match bearer/basic credentials before generic key/value replacement.  This
# also protects messages such as ``Authorization: Bearer <token>`` when the
# value is separated by whitespace rather than ``=``.
_BEARER_TOKEN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_BASIC_TOKEN = re.compile(r"(?i)\bBasic\s+[A-Za-z0-9+/=]+")
_API_KEY_TOKEN = re.compile(r"(?i)(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{8,}")

# A body, payload, or transcript is never useful in a service log and may
# contain arbitrary user content.  Redact the remainder of that log line so
# JSON, quoted text, and values containing spaces cannot leak through.
_SENSITIVE_CONTENT = re.compile(
    rf"(?im)(?P<key>{_KEY_BOUNDARY}(?:{_SENSITIVE_CONTENT_KEY}))"
    rf"(?P<separator>\s*[\"']?\s*[:=]\s*)(?P<value>[^\r\n]*)"
)

# Quoted values need a separate expression so cookies or JSON strings with
# spaces are redacted in full.  The optional quote before ``:``/``=`` allows
# both ``{'api_key': 'value'}`` and ``api_key='value'`` forms.
_SENSITIVE_QUOTED = re.compile(
    rf"(?i)(?P<key>{_KEY_BOUNDARY}(?:{_SENSITIVE_KEY}))"
    rf"(?P<separator>\s*[\"']?\s*[:=]\s*)"
    rf"(?P<quote>[\"'])(?P<value>[^\r\n]*?)(?P=quote)"
)

# Unquoted values cover URLs, query strings, and common ``key=value`` log
# messages.  Delimiters stop the match before adjacent fields.
_SENSITIVE_UNQUOTED = re.compile(
    rf"(?i)(?P<key>{_KEY_BOUNDARY}(?:{_SENSITIVE_KEY}))"
    rf"(?P<separator>\s*[\"']?\s*[:=]\s*)"
    r"(?P<value>[^\s,;&\[\]}\)\"']+)"
)

# 用户目录名可能是真实姓名：C:\Users\张三\…、/Users/name/…、/home/name/…
# 反斜杠数量不限，JSON 转义后的路径同样处理。
_WINDOWS_USER_DIR = re.compile(r"(?i)(?P<prefix>\b[A-Z]:(?:\\+|/)Users(?:\\+|/))(?P<name>[^\\/\"':;,]+)")
_POSIX_USER_DIR = re.compile(r"(?P<prefix>(?<![\w.])/(?:Users|home)/)(?P<name>[^/\"':;,]+)")
_CONTENT_URL = re.compile(
    r"(?i)https?://(?:www\.)?(?:bilibili\.com|b23\.tv|youtube\.com|youtu\.be|"
    r"xiaohongshu\.com|xhslink\.com|zhihu\.com|douyin\.com|iesdouyin\.com)"
    r"[^\s\"'<>\])}]*"
)


def _redact_user_dirs(text: str) -> str:
    def keep_prefix(match: re.Match[str]) -> str:
        name = match.group("name")
        if name.lower() in {"public", "default", "shared", "<user>"}:
            return match.group(0)
        return f"{match.group('prefix')}<user>"

    return _POSIX_USER_DIR.sub(keep_prefix, _WINDOWS_USER_DIR.sub(keep_prefix, text))


def redact_log_text(value: object) -> str:
    """Return a log-safe representation without credentials or user content."""

    text = str(value)
    text = _redact_user_dirs(text)
    text = _BEARER_TOKEN.sub("Bearer [REDACTED]", text)
    text = _BASIC_TOKEN.sub("Basic [REDACTED]", text)
    text = _API_KEY_TOKEN.sub("sk-[REDACTED]", text)
    text = _SENSITIVE_CONTENT.sub(
        lambda match: f"{match.group('key')}{match.group('separator')}[REDACTED]",
        text,
    )
    text = _SENSITIVE_QUOTED.sub(
        lambda match: (
            f"{match.group('key')}{match.group('separator')}"
            f"{match.group('quote')}[REDACTED]{match.group('quote')}"
        ),
        text,
    )
    text = _SENSITIVE_UNQUOTED.sub(
        lambda match: f"{match.group('key')}{match.group('separator')}[REDACTED]",
        text,
    )
    return _CONTENT_URL.sub("[CONTENT_URL_REDACTED]", text)


def new_error_ref() -> str:
    """Return a short support reference that does not expose error details."""

    return f"E-{datetime.now().strftime('%m%d')}-{secrets.token_hex(4).upper()}"


class RedactingFormatter(logging.Formatter):
    """Format the complete record, including exception text, then redact it."""

    def format(self, record: logging.LogRecord) -> str:
        return redact_log_text(super().format(record))


class SensitiveDataFilter(logging.Filter):
    """Redact the message before it reaches handlers not owned by this module."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_ref = request_ref_context.get()
        try:
            rendered = record.getMessage()
        except Exception:
            # Logging must not turn a formatting problem into an application
            # failure.  RedactingFormatter still protects the final output.
            return True
        record.msg = redact_log_text(rendered)
        record.args = ()
        if record.exc_text:
            record.exc_text = redact_log_text(record.exc_text)
        return True


class LoggingStream:
    """Line-buffered stdout/stderr bridge for code that still uses ``print``."""

    def __init__(self, logger: logging.Logger, level: int, original: TextIO) -> None:
        self._logger = logger
        self._level = level
        self._original = original
        self._buffer = ""

    def write(self, value: str) -> int:
        self._buffer += value
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            line = line.rstrip("\r")
            if line:
                self._logger.log(self._level, line)
        return len(value)

    def flush(self) -> None:
        if self._buffer:
            self._logger.log(self._level, self._buffer.rstrip("\r"))
            self._buffer = ""
        for handler in logging.getLogger().handlers:
            handler.flush()

    def isatty(self) -> bool:
        return self._original.isatty()

    @property
    def encoding(self) -> str | None:
        return getattr(self._original, "encoding", None)

    def fileno(self) -> int:
        return self._original.fileno()


from app.paths import resolve_product_data_dir


def resolve_log_dir(value: str | Path | None = None) -> Path:
    """Resolve the service log directory from an explicit path or environment."""

    configured = value if value is not None else os.environ.get(LOG_DIRECTORY_ENV)
    if configured:
        selected = Path(configured)
    elif os.environ.get("PRODUCT_DATA_DIR") or os.environ.get("PRODUCT_PACKAGED") == "1":
        selected = resolve_product_data_dir() / "logs"
    elif os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        selected = Path(os.environ["LOCALAPPDATA"]) / "MultisourceKB" / "logs"
    else:
        selected = DEFAULT_LOG_DIRECTORY
    return selected.expanduser().resolve()


def _close_product_handlers(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        if getattr(handler, _PRODUCT_HANDLER_MARKER, False):
            logger.removeHandler(handler)
            handler.close()


def _install_exception_hooks() -> None:
    if not getattr(sys.excepthook, _HOOK_MARKER, False):
        previous_sys_hook = sys.excepthook

        def log_main_exception(exc_type, exc_value, exc_traceback) -> None:
            if issubclass(exc_type, KeyboardInterrupt):
                previous_sys_hook(exc_type, exc_value, exc_traceback)
                return
            logging.getLogger("app.uncaught").critical(
                "uncaught main-thread exception",
                exc_info=(exc_type, exc_value, exc_traceback),
            )

        setattr(log_main_exception, _HOOK_MARKER, True)
        sys.excepthook = log_main_exception

    if not getattr(threading.excepthook, _HOOK_MARKER, False):
        previous_thread_hook = threading.excepthook

        def log_thread_exception(args: threading.ExceptHookArgs) -> None:
            if issubclass(args.exc_type, SystemExit):
                previous_thread_hook(args)
                return
            thread_name = args.thread.name if args.thread is not None else "unknown"
            logging.getLogger("app.uncaught").critical(
                "uncaught thread exception thread=%s",
                thread_name,
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )

        setattr(log_thread_exception, _HOOK_MARKER, True)
        threading.excepthook = log_thread_exception


def configure_logging(log_dir: str | Path | None = None) -> Path:
    """Configure console and rotating file logging and return the active path.

    The file is UTF-8 encoded and rotates at ``MAX_LOG_BYTES``.  The active
    file plus ``LOG_BACKUP_COUNT`` numbered backups are retained.  Existing
    non-product handlers (for example pytest's capture handler) are kept, so
    calling this function during tests does not disable test diagnostics.
    """

    selected_dir = resolve_log_dir(log_dir)
    selected_dir.mkdir(parents=True, exist_ok=True)
    log_path = selected_dir / LOG_FILE_NAME

    root_logger = logging.getLogger()
    _close_product_handlers(root_logger)
    root_logger.disabled = False
    root_logger.setLevel(logging.INFO)

    formatter = RedactingFormatter(
        fmt="%(asctime)s %(levelname)s %(threadName)s %(request_ref)s %(name)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S%z",
    )
    sensitive_filter = SensitiveDataFilter()

    console_handler = logging.StreamHandler(sys.__stdout__)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)
    console_handler.addFilter(sensitive_filter)
    setattr(console_handler, _PRODUCT_HANDLER_MARKER, True)

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=MAX_LOG_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
        errors="backslashreplace",
        delay=True,
    )
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(formatter)
    file_handler.addFilter(sensitive_filter)
    setattr(file_handler, _PRODUCT_HANDLER_MARKER, True)

    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)
    _install_exception_hooks()
    logging.captureWarnings(True)

    # Uvicorn's defaults attach their own handlers and disable propagation;
    # remove those handlers so its startup, access, and exception records use
    # the same redacted rotating file as application records.
    for logger_name in (
        "uvicorn",
        "uvicorn.error",
        "uvicorn.access",
        "uvicorn.asgi",
    ):
        logger = logging.getLogger(logger_name)
        logger.handlers.clear()
        logger.disabled = False
        logger.setLevel(logging.INFO)
        logger.propagate = True

    # Alembic's legacy ``fileConfig`` uses ``disable_existing_loggers=True``
    # by default.  Restore the application logger namespace so a migration
    # run in this process cannot permanently silence the startup hint or later
    # service records.
    for logger_name, logger in logging.root.manager.loggerDict.items():
        if logger_name == "app" or logger_name.startswith("app."):
            if isinstance(logger, logging.Logger):
                logger.disabled = False

    runtime_logger = logging.getLogger("app.runtime")
    runtime_logger.disabled = False
    runtime_logger.info(
        "服务日志已启用：%s（单文件上限 %d MB，保留 %d 个轮转文件）",
        log_path,
        MAX_LOG_BYTES // (1024 * 1024),
        LOG_BACKUP_COUNT,
    )
    return log_path


def redirect_standard_streams() -> None:
    """Route direct stdout/stderr writes through the configured logger once."""

    if not isinstance(sys.stdout, LoggingStream):
        sys.stdout = LoggingStream(logging.getLogger("stdout"), logging.INFO, sys.__stdout__)
    if not isinstance(sys.stderr, LoggingStream):
        sys.stderr = LoggingStream(logging.getLogger("stderr"), logging.ERROR, sys.__stderr__)
