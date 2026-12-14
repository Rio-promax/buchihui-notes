"""Redacted task diagnostics shared by the API and feedback capture."""

from __future__ import annotations

from datetime import UTC, datetime
import errno
import re
from urllib.error import HTTPError, URLError
from typing import Any

from app.logging_config import redact_log_text


def provider_failure_type(error: BaseException) -> str | None:
    """Preserve transport causes, including across the ASR worker boundary."""
    current = error
    while current is not None:
        known = getattr(current, "failure_type", None)
        if known:
            return known
        if isinstance(current, HTTPError):
            return {401: "invalid_key", 403: "access_denied", 429: "rate_limited"}.get(current.code, "service_error")
        if isinstance(current, TimeoutError):
            return "timeout"
        if isinstance(current, URLError):
            return "timeout" if isinstance(current.reason, TimeoutError) else "connection_failed"
        current = current.__cause__
    return None


def task_failure(job, error: BaseException, error_code: str | None = None) -> dict[str, str]:
    """Classify within the owning stage; never infer ownership from HTTP text."""
    stage = job.metadata.get("active_stage") or {
        "queued": "queue", "acquiring": "source", "extracting": "source",
        "transcribing": "transcription", "chunking": "chunking",
        "summarizing": "summary", "archiving": "archive", "indexing": "archive",
    }.get(job.state.value, "task")
    kind = provider_failure_type(error)
    raw = str(error)
    code = error_code or getattr(getattr(error, "code", None), "value", None)
    reason, suggestion, action = "暂时无法确定失败原因", "请查看诊断详情", "diagnostics"
    material = job.metadata.get("xhs_video_material")
    if isinstance(material, dict) and material.get("video_status") == "failed":
        stage, kind, reason = "source", "xhs_video_download_failed", "小红书视频下载失败"
        suggestion, action = "请重新导入原笔记", "change_source"
    elif stage == "source" and "不允许访问本地或内网地址" in raw:
        kind = "private_address_blocked"
        reason = "来源地址解析到了本地或内网地址，已出于安全原因拦截"
        suggestion, action = "请检查网络代理或虚拟网卡分流规则，关闭域名劫持或更换直连网络后重试", "retry"
    elif code == "asr_cloud_not_configured":
        kind, reason = code, "未取得可用字幕，且未配置可用的语音识别"
        suggestion, action = "请在设置页配置云端语音识别，或安装并选择本地模型后重试", "settings"
    elif code in {"asr_runtime_unavailable", "asr_local_model_not_installed"}:
        kind = code
        reason = "本地语音识别组件尚未安装" if code == "asr_runtime_unavailable" else "本地语音识别模型尚未就绪"
        suggestion, action = "请在设置页安装组件并选择已下载的本地模型后重试", "settings"
    elif code == "transcript_incomplete":
        kind, reason = code, "转写内容不完整，只覆盖了视频的一部分"
        suggestion, action = "请更换内容来源；若仍有问题，请查看诊断详情", "change_source"
    elif stage == "archive" and isinstance(error, OSError):
        kind, action = "archive_write_failed", "settings"
        if error.errno == errno.ENOSPC:
            reason, suggestion = "磁盘空间不足，无法写入笔记", "请清理磁盘空间或更换归档目录后重试"
        elif error.errno == errno.ENAMETOOLONG or getattr(error, "winerror", None) == 206:
            reason, suggestion = "归档目录或文件名超过系统长度上限", "请缩短归档目录或标题后重试"
        else:
            reason, suggestion = "归档文件写入失败", "请检查归档目录与写入权限；若仍失败，请查看诊断详情"
    elif stage == "summary" and ("未配置总结" in raw or "总结配置已更新" in raw or "总结 API Key 已更新" in raw or "总结接口配置无效" in raw):
        kind, reason = "summary_not_configured", "总结模型配置不可用，请检查接口地址、模型名与密钥"
        suggestion, action = "请在设置页检查总结配置并测试连接后重试", "settings"
    elif kind in {"invalid_key", "access_denied"}:
        service = {"summary": "总结服务", "transcription": "语音识别服务", "source": "来源平台"}.get(stage, "当前服务")
        reason = service + ("拒绝了当前密钥" if kind == "invalid_key" else "拒绝了本次访问")
        suggestion = "请检查平台登录状态后重试" if stage == "source" else "请在设置页检查密钥和模型权限，并测试连接后重试"
        action = "login_recheck" if stage == "source" else "settings"
    elif code == "asr_timeout" or kind == "timeout" or "请求超时" in raw:
        kind, reason, suggestion, action = "timeout", "服务请求超时，未及时返回结果", "请稍后重试", "retry"
    elif kind == "connection_failed":
        reason, suggestion, action = "无法连接服务", "请检查网络与接口地址后重试", "retry"
    elif kind == "rate_limited":
        reason, suggestion, action = "服务请求受到限制", "请检查服务商额度与请求限制，稍后重试", "retry"
    elif kind == "service_error":
        reason, suggestion, action = "服务返回错误", "请稍后重试；若仍失败，请查看诊断详情", "retry"
    elif stage == "summary" and ("空响应" in raw or "未产生可用总结内容" in raw):
        kind, reason, suggestion, action = "empty_output", "模型未返回可用总结内容", "请重试；若仍失败，请检查模型配置或查看诊断详情", "retry"
    elif stage == "source" and ("没有可读取的" in raw or "没有公开字幕" in raw) and ("未配置" in raw or "没有配置" in raw):
        kind, reason = "asr_cloud_not_configured", "未取得可用字幕，且未配置可用的语音识别"
        suggestion, action = "请在设置页配置云端语音识别，或安装并选择本地模型后重试", "settings"
    return dict(stage=stage, type=kind or "unknown", reason=reason, suggestion=suggestion, action=action)


_CHECKPOINT_STAGE = {
    "source_ready": "source",
    "acquiring": "source",
    "extracting": "source",
    "transcript_ready": "transcription",
    "transcribing": "transcription",
    "chunks_ready": "chunking",
    "chunking": "chunking",
    "summary_ready": "summary",
    "summarizing": "summary",
    "archiving": "archive",
    "indexing": "archive",
}

_ERROR_CATEGORY = {
    "summary_generation_failed": "summary",
    "invalid_output": "summary",
    "transcript_incomplete": "transcription",
    "asr_runtime_unavailable": "transcription",
    "asr_local_model_not_installed": "transcription",
    "asr_cloud_not_configured": "configuration",
    "asr_timeout": "transcription",
    "model_unavailable": "configuration",
    "auth_required": "source",
    "access_restricted": "source",
    "source_not_found": "source",
    "unsupported_source": "source",
    "transient_network": "network",
    "disk_space": "storage",
}

_RECOVERY_GUIDANCE_BY_CODE = {
    "auth_required": {
        "action": "login_recheck",
        "suggestion": "请登录来源平台后重新检测来源。",
    },
    "access_restricted": {
        "action": "login_recheck",
        "suggestion": "请登录来源平台后重新检测来源。",
    },
    "source_not_found": {
        "action": "change_source",
        "suggestion": "该来源无法由当前应用修复，请更换内容。",
    },
    "unsupported_source": {
        "action": "change_source",
        "suggestion": "该来源无法由当前应用处理，请更换内容。",
    },
    "transcript_incomplete": {
        "action": "change_source",
        "suggestion": "转写内容不足，请更换内容；无需再次提交当前来源。",
    },
    "asr_runtime_unavailable": {
        "action": "settings",
        "suggestion": "请在设置页安装本地 ASR 组件后重试。",
    },
    "asr_local_model_not_installed": {
        "action": "settings",
        "suggestion": "请在设置页下载并选择本地 ASR 模型后重试。",
    },
    "asr_cloud_not_configured": {
        "action": "settings",
        "suggestion": "请在设置页配置云端 ASR 后重试。",
    },
    "asr_timeout": {
        "action": "retry",
        "suggestion": "已保留已完成阶段，请重试当前任务。",
    },
    "summary_generation_failed": {
        "action": "retry",
        "suggestion": "已保留已完成阶段，请重试当前任务。",
    },
    "invalid_output": {
        "action": "retry",
        "suggestion": "已保留已完成阶段，请重试当前任务。",
    },
    "transient_network": {
        "action": "retry",
        "suggestion": "请检查网络连接后重试当前任务。",
    },
    "model_unavailable": {
        "action": "settings",
        "suggestion": "请检查模型配置或更换可用模型后重试。",
    },
    "disk_space": {
        "action": "settings",
        "suggestion": "请清理可用磁盘空间或更换归档目录后重试。",
    },
    "unknown": {
        "action": "diagnostics",
        "suggestion": "当前错误无法由用户直接修复，请保留诊断信息反馈。",
    },
}

_RECOVERY_GUIDANCE_BY_CATEGORY = {
    "summary": _RECOVERY_GUIDANCE_BY_CODE["summary_generation_failed"],
    "transcription": {
        "action": "diagnostics",
        "suggestion": "当前转写问题无法由用户直接确认，请保留诊断信息并进入诊断。",
    },
    "configuration": _RECOVERY_GUIDANCE_BY_CODE["asr_runtime_unavailable"],
    "source": _RECOVERY_GUIDANCE_BY_CODE["auth_required"],
    "network": _RECOVERY_GUIDANCE_BY_CODE["transient_network"],
    "storage": _RECOVERY_GUIDANCE_BY_CODE["disk_space"],
    "unknown": _RECOVERY_GUIDANCE_BY_CODE["unknown"],
}


def _error_code(job) -> str | None:
    return job.error_code.value if job.error_code is not None else None


def recovery_guidance(
    error_code: str | None,
    *,
    error_category: str | None = None,
) -> dict[str, str]:
    """Return one stable recovery action for an existing error code."""

    code = str(error_code or "").strip()
    guidance = _RECOVERY_GUIDANCE_BY_CODE.get(code)
    if guidance is None:
        guidance = _RECOVERY_GUIDANCE_BY_CATEGORY.get(
            str(error_category or "unknown"),
            _RECOVERY_GUIDANCE_BY_CODE["unknown"],
        )
    return dict(guidance)


def _stage(job) -> str:
    if job.metadata.get("failure"):
        return job.metadata["failure"]["stage"]
    return _CHECKPOINT_STAGE.get(str(job.checkpoint or ""), "task")


def sanitize_context(job, run, app_version: str) -> dict[str, Any]:
    code = _error_code(job)
    category = _ERROR_CATEGORY.get(code or "", "unknown")
    settings = run.settings_snapshot or {}
    return {
        "job_id": job.id,
        "content_id": run.content_id,
        "state": job.state.value,
        "checkpoint": job.checkpoint,
        "progress": job.progress,
        "attempt": job.attempt,
        "error_code": code,
        "error_stage": _stage(job),
        "error_category": category,
        "summary_model": _safe_setting_value(settings.get("model")),
        "summary_provider": _safe_setting_value(settings.get("summary_provider")),
        "summary_template": _safe_setting_value(settings.get("summary_template")),
        "summary_style": _safe_setting_value(settings.get("summary_style")),
        "prompt_version": run.prompt_version,
        "asr_engine": _safe_setting_value(settings.get("asr_engine")),
        "app_version": app_version,
    }


def _safe_setting_value(value: object) -> str | None:
    if not isinstance(value, (str, int, float)):
        return None
    return redact_log_text(value)[:200]


def _diagnostic_event(event, *, include_error_detail: bool = False) -> dict[str, Any]:
    """Keep the timeline useful without copying arbitrary task metadata."""

    occurred_at = getattr(event, "occurred_at", None)
    if isinstance(occurred_at, datetime):
        if occurred_at.tzinfo is None:
            occurred_at = occurred_at.replace(tzinfo=UTC)
        occurred_at_value = occurred_at.isoformat()
    else:
        occurred_at_value = str(occurred_at or "")
    event_type = str(getattr(event, "event_type", ""))
    raw_message = str(getattr(event, "message", ""))
    message = "任务发生错误" if event_type in {"failed", "error"} and not include_error_detail else redact_log_text(raw_message)[:500]
    details = getattr(event, "details", {})
    safe_details: dict[str, Any] = {}
    if isinstance(details, dict):
        for key in ("previous_state", "previous_progress", "previous_checkpoint", "error_code", "error_ref"):
            value = details.get(key)
            if key == "previous_progress" and isinstance(value, int):
                safe_details[key] = value
            elif isinstance(value, str):
                if key == "error_ref" and re.fullmatch(r"E-\d{4}-[A-F0-9]{8}", value):
                    safe_details[key] = value
                elif key != "error_ref":
                    safe_details[key] = redact_log_text(value)[:100]
    return {
        "id": str(getattr(event, "id", "")),
        "job_id": str(getattr(event, "job_id", "")),
        "sequence": int(getattr(event, "sequence", 0)),
        "attempt": int(getattr(event, "attempt", 0)),
        "event_type": event_type,
        "stage": getattr(event, "stage", None),
        "state": str(getattr(event, "state", "")),
        "progress": int(getattr(event, "progress", 0)),
        "checkpoint": getattr(event, "checkpoint", None),
        "error_code": getattr(event, "error_code", None),
        "message": message,
        "details": safe_details,
        "occurred_at": occurred_at_value,
    }


def build_diagnostic_report(
    job,
    run,
    app_version: str,
    *,
    events: list[Any] | None = None,
    include_error_detail: bool = False,
) -> dict[str, Any]:
    context = sanitize_context(job, run, app_version)
    guidance = recovery_guidance(
        context["error_code"],
        error_category=context["error_category"],
    )
    failure = job.metadata.get("failure")
    if failure:
        guidance = {"action": failure["action"], "suggestion": failure["suggestion"]}
    report = {
        "job_id": job.id,
        "content_id": run.content_id,
        "app_version": app_version,
        "state": job.state.value,
        "checkpoint": job.checkpoint,
        "progress": job.progress,
        "attempt": job.attempt,
        "error_code": context["error_code"],
        "error_stage": context["error_stage"],
        "error_category": context["error_category"],
        "failure_type": failure["type"] if failure else None,
        "recovery_action": guidance["action"],
        "recovery_suggestion": guidance["suggestion"],
        "context": context,
        "events": [
            _diagnostic_event(event, include_error_detail=include_error_detail)
            for event in (events or [])
        ],
    }
    if include_error_detail:
        metadata = job.metadata if isinstance(job.metadata, dict) else {}
        error_ref = metadata.get("error_ref")
        error_type = metadata.get("error_type")
        error_trace_tail = metadata.get("error_trace_tail")
        if isinstance(error_ref, str) and re.fullmatch(r"E-\d{4}-[A-F0-9]{8}", error_ref):
            report["error_ref"] = error_ref
        if isinstance(error_type, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,99}", error_type):
            report["error_type"] = error_type
        if isinstance(error_trace_tail, str):
            safe_trace = redact_log_text(error_trace_tail)
            report["error_trace_tail"] = safe_trace.encode("utf-8")[-4096:].decode("utf-8", errors="replace")
        if job.error_message:
            report["error_message"] = redact_log_text(job.error_message)[:2000]
    return report
