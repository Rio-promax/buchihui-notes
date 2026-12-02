"""Product release metadata exposed to the desktop shell."""

APP_VERSION = "0.3.0"

# Increment only when the frontend and backend request/response contract is no
# longer compatible.  This is the single source of truth used by the API,
# generated frontend script, startup script, and their tests.
API_CONTRACT_VERSION = "2026-11-29.1"

CHANGELOG = [
    {
        "version": APP_VERSION,
        "date": "2026-11-26",
        "summary": "提升本地化路径配置可靠性、增强时区时钟回退、统一多媒体二进制解析与离线诊断包完整性。",
    }
]

KNOWN_ISSUES = [
    "部分系统下如未装系统时区库或运行环境隔离，时间戳已加入自动回退以保障核心运行。",
    "浏览器级自动操作及部分云端模型 API 仍需用户完成交互式登录与确认。",
]
