from types import SimpleNamespace

from app.workflows.diagnostics import task_failure


def test_private_address_block_is_actionable_only_in_source_stage() -> None:
    error = RuntimeError("不允许访问本地或内网地址")
    source_job = SimpleNamespace(
        metadata={"active_stage": "source"},
        state=SimpleNamespace(value="acquiring"),
    )
    other_stage_job = SimpleNamespace(
        metadata={"active_stage": "transcription"},
        state=SimpleNamespace(value="transcribing"),
    )

    source_failure = task_failure(source_job, error)
    other_stage_failure = task_failure(other_stage_job, error)

    assert source_failure == {
        "stage": "source",
        "type": "private_address_blocked",
        "reason": "来源地址解析到了本地或内网地址，已出于安全原因拦截",
        "suggestion": "请检查网络代理或虚拟网卡分流规则，关闭域名劫持或更换直连网络后重试",
        "action": "retry",
    }
    assert other_stage_failure["type"] == "unknown"
    assert other_stage_failure["reason"] == "暂时无法确定失败原因"
