import gzip
import ssl

import httpx


def is_transient_network_error(error: BaseException) -> bool:
    reason = getattr(error, "reason", error)
    cause = getattr(reason, "__cause__", None) or getattr(error, "__cause__", None)
    # 11-25 R10：证书校验失败是确定性错误，重试不会成功，必须排在
    # 通用 SSLError 判断之前。
    if isinstance(reason, ssl.SSLCertVerificationError) or isinstance(
        cause, ssl.SSLCertVerificationError
    ):
        return False
    if isinstance(reason, httpx.TimeoutException):
        return True
    if isinstance(
        reason,
        (
            ssl.SSLError,
            ConnectionResetError,
            ConnectionAbortedError,
            TimeoutError,
            EOFError,
            gzip.BadGzipFile,
        ),
    ) or isinstance(
        cause,
        (
            ssl.SSLError,
            ConnectionResetError,
            ConnectionAbortedError,
            TimeoutError,
            EOFError,
        ),
    ):
        return True
    text = str(reason).casefold()
    return any(
        marker in text
        for marker in (
            "timed out",
            "timeout",
            "connection reset",
            "connection aborted",
            "unexpected eof",
            "eof occurred",
            "bad gzip",
            "incomplete or truncated",
        )
    )
