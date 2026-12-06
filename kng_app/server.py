import argparse
import asyncio
import os
import socket
import sys
import threading
import time
from fastapi import FastAPI
import uvicorn
from lightrag.utils import logger
from .api import create_api
from .web import add_web_dev_proxy_middleware, mount_web_static_files
from .core import kng
from .office_file_converter import convert_legacy_office_files

def watch_stdin():
    # 當父進程關閉 stdin 管道時，read() 會回傳空字串 (EOF)
    # 但如果 stdin 本身就是 EOF（如某些自动化环境），则不应退出
    data = sys.stdin.read()
    if data == '' and not sys.stdin.isatty():
        # 只有在非 tty 模式下收到 EOF 才退出（说明父进程关闭了管道）
        os._exit(0)
    # 如果是 tty 模式下立即返回空字符串，说明 stdin 没有真实数据源
    # 此时不应退出，继续等待

async def main():
    parser = argparse.ArgumentParser(description="KnG Server")
    parser.add_argument("file_path", help="Path to the document to process")
    parser.add_argument(
        "--data-dir", "-w", default="./data", help="Data directory path"
    )
    parser.add_argument(
        "--api-key",
        default=os.getenv("KNG_OPENAI_API_KEY"),
        help="OpenAI API key (defaults to KNG_OPENAI_API_KEY env var)",
    )
    parser.add_argument("--base-url", default=os.getenv("KNG_BASE_URL"), help="Base URL for API (defaults to KNG_BASE_URL env var)")
    parser.add_argument("--llm-base-url", default=os.getenv("KNG_LLM_BASE_URL"), help="LLM base URL (defaults to KNG_LLM_BASE_URL env var)")
    parser.add_argument("--embed-base-url", default=os.getenv("KNG_EMBED_BASE_URL"), help="Embedding base URL (defaults to KNG_EMBED_BASE_URL env var)")
    parser.add_argument("--vlm-base-url", default=os.getenv("KNG_VLM_BASE_URL"), help="Vision LLM base URL (defaults to KNG_VLM_BASE_URL env var)")
    parser.add_argument("--llm-api-key", default=os.getenv("KNG_LLM_API_KEY"), help="LLM API key (defaults to KNG_LLM_API_KEY env var)")
    parser.add_argument("--embed-api-key", default=os.getenv("KNG_EMBED_API_KEY"), help="Embedding API key (defaults to KNG_EMBED_API_KEY env var)")
    parser.add_argument("--vlm-api-key", default=os.getenv("KNG_VLM_API_KEY"), help="Vision LLM API key (defaults to KNG_VLM_API_KEY env var)")
    parser.add_argument("--llm-model-name", default=os.getenv("KNG_LLM_MODEL_NAME"), help="LLM model name (defaults to KNG_LLM_MODEL_NAME env var)")
    parser.add_argument("--embed-model-name", default=os.getenv("KNG_EMBED_MODEL_NAME"), help="Embedding model name (defaults to KNG_EMBED_MODEL_NAME env var)")
    parser.add_argument("--rerank-api-key", default=os.getenv("KNG_RERANK_API_KEY"), help="Rerank API key (defaults to KNG_RERANK_API_KEY env var)")
    parser.add_argument("--rerank-base-url", default=os.getenv("KNG_RERANK_BASE_URL"), help="Rerank base URL (defaults to KNG_RERANK_BASE_URL env var)")
    parser.add_argument("--rerank-model-name", default=os.getenv("KNG_RERANK_MODEL_NAME"), help="Rerank model name (defaults to KNG_RERANK_MODEL_NAME env var)")
    parser.add_argument("--vlm-model-name", default=os.getenv("KNG_VLM_MODEL_NAME"), help="Vision LLM model name (defaults to KNG_VLM_MODEL_NAME env var)")
    parser.add_argument("--exclude-patterns", nargs="*", default=[], help="Regex patterns to exclude files/dirs from scanning")
    parser.add_argument("--no-image", action="store_true", help="Disable image processing")
    parser.add_argument("--no-table", action="store_true", help="Disable table processing")
    parser.add_argument("--no-equation", action="store_true", help="Disable equation processing")
    parser.add_argument("--parser", default=os.getenv("PARSER", "hybrid"), choices=["hybrid", "mineru", "docling"], help="Document parser (defaults to PARSER env var or hybrid)")
    parser.add_argument("--mineru-api-url", default=os.getenv("MINERU_API_URL"), help="MinerU API server URL for remote parsing (defaults to MINERU_API_URL env var)")
    parser.add_argument("--docling-api-url", default=os.getenv("DOCLING_API_URL"), help="Docling API server URL for remote parsing (defaults to DOCLING_API_URL env var)")
    parser.add_argument("--web-dev-url", default=os.getenv("KNG_WEB_DEV_URL"), help="Web development URL")
    parser.add_argument("--llm-max-tokens", type=int, default=int(os.getenv("KNG_LLM_MAX_TOKENS", "0")), help="Max output tokens for LLM (0=unlimited)")
    parser.add_argument("--vlm-max-tokens", type=int, default=int(os.getenv("KNG_VLM_MAX_TOKENS", "0")), help="Max output tokens for VLM (0=unlimited)")
    parser.add_argument("--embed-max-token-size", type=int, default=int(os.getenv("KNG_EMBED_MAX_TOKEN_SIZE", "8192")), help="Max input token size for embedding model")
    parser.add_argument("--host", default="0.0.0.0", help="Host to run the server on")
    parser.add_argument("--port", type=int, default=50000, help="Port to run the server on")
    parser.add_argument(
        "--no-office-conversion",
        action="store_true",
        help="Do not convert legacy .doc/.ppt/.xls files during startup",
    )
    parser.add_argument(
        "--legacy-office-archive-dir",
        default=os.getenv("KNG_LEGACY_OFFICE_ARCHIVE_DIR"),
        help="Archive directory for original legacy Office files",
    )

    args = parser.parse_args()

    # Create and bind socket early
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((args.host, args.port))
    sock.listen()
    logger.info(f"Socket listening on {args.host}:{args.port}")

    if not args.no_office_conversion:
        logger.info("Normalizing legacy Office files before KnG initialization...")
        try:
            conversion_summary = await asyncio.to_thread(
                convert_legacy_office_files,
                args.file_path,
                args.legacy_office_archive_dir,
            )
            logger.info(
                "Legacy Office normalization complete: converted=%s, "
                "archived_existing=%s, failed=%s, archive=%s",
                conversion_summary["converted"],
                conversion_summary["archived_existing"],
                conversion_summary["failed"],
                conversion_summary["archive_dir"],
            )
            for entry in conversion_summary["entries"]:
                if entry["status"] == "failed":
                    logger.warning(
                        "Legacy Office conversion failed for %s: %s",
                        entry["source"],
                        entry.get("error", "unknown error"),
                    )
        except Exception as conversion_error:
            # Startup remains available because the existing parser can still
            # process legacy formats when normalization is unavailable.
            logger.error(
                "Legacy Office normalization could not run: %s",
                conversion_error,
                exc_info=True,
            )

    # Create model parameter callbacks for dynamic retrieval
    def llm_model_func():
        return {
            'model': args.llm_model_name,
            'api_key': args.llm_api_key or args.api_key,
            'base_url': args.llm_base_url or args.base_url,
            'max_tokens': args.llm_max_tokens or None,
        }

    def vision_model_func():
        return {
            'model': args.vlm_model_name,
            'api_key': args.vlm_api_key or args.api_key,
            'base_url': args.vlm_base_url or args.base_url,
            'max_tokens': args.vlm_max_tokens or None,
        }

    def embedding_func():
        return {
            'model': args.embed_model_name,
            'api_key': args.embed_api_key or args.api_key,
            'base_url': args.embed_base_url or args.base_url,
            'max_token_size': args.embed_max_token_size or 8192,
        }

    def rerank_func():
        return {
            'model': args.rerank_model_name,
            'api_key': args.rerank_api_key or args.api_key,
            'base_url': args.rerank_base_url or args.base_url,
        }

    logger.info(f"Parser: {args.parser}, MinerU API: {args.mineru_api_url or 'local'}, Docling API: {args.docling_api_url or 'local'}")

    kng_instance = kng(
        input_dir=args.file_path,
        data_dir=args.data_dir,
        llm_model_func=llm_model_func,
        vision_model_func=vision_model_func,
        embedding_func=embedding_func,
        rerank_func=rerank_func,
        exclude_patterns=args.exclude_patterns,
        enable_image=not args.no_image,
        enable_table=not args.no_table,
        enable_equation=not args.no_equation,
        parser=args.parser,
        mineru_api_url=args.mineru_api_url,
        docling_api_url=args.docling_api_url,
    )
    init_start_time = time.time()
    await kng_instance.init()
    init_end_time = time.time()
    logger.info(f"Initialization completed in {init_end_time - init_start_time:.2f} seconds")

    # Load saved status from previous run
    saved_status = kng_instance.load_status()
    # A persisted "scanning" flag only describes a process from a previous
    # server lifetime. Never treat it as resumable work: clear stale state so
    # startup remains idle until the user clicks the scan button.
    if saved_status and saved_status.get("scanning"):
        logger.info("Clearing stale persisted scanning state; automatic resume is disabled")
        kng_instance.scanning = False
        kng_instance.save_status()

    # Restore bot system prompt from saved status (writes SOUL.md for nanobot)
    if saved_status and saved_status.get("bot_system_prompt"):
        kng_instance.update_bot_system_prompt(saved_status["bot_system_prompt"])

    app = FastAPI()
    if args.web_dev_url:
        add_web_dev_proxy_middleware(app, proxy_path="/web", target_url=args.web_dev_url)
        add_web_dev_proxy_middleware(app, proxy_path="/login", target_url=args.web_dev_url)
    else:
        mount_web_static_files(app, static_dir="web/dist/assets", spa_dir="web/dist")
    api, scan_manager = create_api(kng_instance)
    app.mount("/api", api)

    # Wire up cancel_scan callback for bot tool
    kng_instance._cancel_scan_callback = scan_manager.cancel_scan

    config = uvicorn.Config(
        app=app,
        log_level="debug",
        loop="asyncio",
    )
    server = uvicorn.Server(config)
    try:
        await server.serve([sock])
    finally:
        sock.close()
        logger.info("Socket closed")


def run_cli():
    # A process supervisor such as systemd normally connects stdin to /dev/null.
    # In that environment the EOF watcher would terminate the server immediately.
    # Keep the existing parent-process behavior for desktop/local launches, while
    # allowing supervised production deployments to disable it explicitly.
    if os.getenv("KNG_DISABLE_STDIN_WATCH", "false").lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        threading.Thread(target=watch_stdin, daemon=True).start()
    asyncio.run(main())


if __name__ == "__main__":
    run_cli()
