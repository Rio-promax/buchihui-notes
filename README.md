# 天南笔记（不吃灰收藏）

天南笔记（桌面端应用名：不吃灰收藏）是一款面向多来源内容的收藏、总结与知识归档产品。当前主线是 Windows 桌面应用，支持接入 B 站、小红书、知乎等平台内容，提供视频与图文总结、知识库整理与分类归档，并支持基于归档内容进行 AI 问答。

## 下载

### Windows x64 免环境安装包（v0.3.0）

[直接下载天南笔记 Windows x64 安装包](https://github.com/Rio-promax/buchihui-notes/releases/download/v0.3.0/tiannan-notes-setup-v0.3.0-win-x64.exe)

- 安装包约 116.2 MiB（约 121.8 MB），自带 Python 运行环境及依赖、FFmpeg/FFprobe 和自包含 .NET 桌面运行环境。
- Windows x64 用户无需预装 Python、.NET 或 FFmpeg，下载后运行安装器即可。
- 使用平台登录或 AI 模型服务时，按功能在应用中配置账号或服务凭据；安装包不含个人数据库和登录会话。

### 源码包

[下载当前 main 源码 ZIP](https://github.com/Rio-promax/buchihui-notes/archive/refs/heads/main.zip)

下载源码 ZIP 本身无需安装运行环境。仓库源码约 4.6 MiB、334 个文件；运行和开发源码需要配置对应环境：

- 核心服务需要 Python 3.12 或更新版本。
- Windows 桌面壳的编译需要 .NET SDK。

## 技术结构

- `src/services/core/` 提供 Python、FastAPI 与 SQLite 核心服务。
- `src/services/desktop-shell/` 提供 Windows 桌面壳。
- `src/services/mobile-shell/` 包含移动端壳工程。
- `src/packages/contracts/` 存放跨端共享契约。

## 本地开发

在仓库根目录使用 Python 3.12 或更新版本安装开发依赖并启动本地服务：

    python -m pip install ".[test]"
    python -m uvicorn --factory app.api.main:create_local_app --app-dir src/services/core --host 127.0.0.1 --port 8765

运行后在浏览器打开 http://127.0.0.1:8765/。运行自动化测试：

    python -m pytest -q

Windows 桌面入口为 `start-product-shell.cmd`。安装包构建入口为 `tools/build_windows_release.ps1`，安装器定义位于 `installer/MultisourceKB.iss`。

## 本地数据

数据库、登录会话、模型文件、日志和模型服务凭据由本地运行环境管理。项目根目录的 `.gitignore` 排除这些运行数据。

## 许可证

本仓库没有附带开源许可证。
