import uvicorn

from app.api.main import create_local_app
from app.logging_config import LOG_FILE_NAME, resolve_log_dir

if __name__ == "__main__":
    # create_local_app() configures logging when the service starts.  Keep
    # this entry point's prompt in sync without installing a second handler.
    log_path = resolve_log_dir() / LOG_FILE_NAME
    print(f"服务日志文件：{log_path}")
    uvicorn.run(
        create_local_app(),
        host="127.0.0.1",
        port=8765,
        reload=False,
        log_config=None,
    )
