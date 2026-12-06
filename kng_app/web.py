from fastapi import FastAPI
from lightrag.utils import logger

def add_web_dev_proxy_middleware(app: FastAPI, proxy_path: str, target_url: str):
    from starlette.middleware.base import BaseHTTPMiddleware
    import httpx
    class ReverseProxyMiddleware(BaseHTTPMiddleware):
        def __init__(self, app: FastAPI, proxy_path: str, target_url: str):
            super().__init__(app)
            self.proxy_path = proxy_path
            self.target_url = target_url
            # 创建并复用同一个client
            self.client = httpx.AsyncClient(
                # 连接池配置
                limits=httpx.Limits(
                    max_keepalive_connections=100,  # 最大保持活跃的连接数
                    max_connections=1000,           # 最大总连接数
                    keepalive_expiry=60.0           # 连接保持时间（秒）
                )
            )

        async def dispatch(self, request, call_next):
            # Check if the path matches an endpoint in the mapping
            # Forward the request to the target server
            if request.url.path.startswith(self.proxy_path):
                from starlette.datastructures import URL
                new_request_url = str(request.url.replace(hostname=URL(target_url).hostname, port=URL(target_url).port))
                from fastapi.responses import StreamingResponse
                from starlette.background import BackgroundTask
                
                # 复用self.client，不要创建新的
                is_sse = 'text/event-stream' in dict(request.headers).get('accept', '')
                if is_sse:
                    req = self.client.build_request(request.method, new_request_url, headers=dict(request.headers), data=await request.body())
                    response = await self.client.send(req, stream=True, timeout=None)
                else:
                    response = await self.client.request(request.method, new_request_url, headers=dict(request.headers), data=await request.body())
                    
                # Return the response to the client
                streaming = StreamingResponse(
                        content=response.aiter_bytes(),
                        status_code=response.status_code,
                        headers=dict(response.headers),
                        background=BackgroundTask(response.aclose),
                    )
                return streaming

            # 不匹配 → 继续处理 FastAPI 路由
            response = await call_next(request)
            return response

    from fastapi import WebSocket, WebSocketDisconnect
    
    @app.websocket(f"{proxy_path}/{{path:path}}")
    async def proxy_websocket(websocket: WebSocket, path: str):
        # Handle WebSocket connections
        await websocket.accept(subprotocol="vite-hmr")

        from starlette.datastructures import URL
        target_ws_url = str(websocket.url.replace(hostname=URL(target_url).hostname, port=URL(target_url).port))
        logger.info(f"Proxying WebSocket to {target_ws_url}")

        try:
            # 连接到 Vite 的 WebSocket 服务
            import websockets

            async with websockets.connect(
                target_ws_url,
                subprotocols=["vite-hmr"],
            ) as upstream_ws:
                # 双向转发任务
                async def forward_to_client():
                    try:
                        async for message in upstream_ws:
                            if isinstance(message, str):
                                logger.info(f"forward_to_client: Forwarding WebSocket message to client: {message} begin")
                                await websocket.send_text(message)
                                logger.info(f"forward_to_client: Forwarding WebSocket message to client: {message} ended")
                            else:
                                logger.info(f"forward_to_client: Forwarding WebSocket binary message to client: {len(message)} bytes begin")
                                await websocket.send_bytes(message)
                                logger.info(f"forward_to_client: Forwarding WebSocket binary message to client: {len(message)} bytes ended")
                    except Exception:
                        logger.info("forward_to_client: WebSocket server disconnected")
                        pass
                    finally:
                        logger.info("forward_to_client: Closing client WebSocket")

                async def forward_to_server():
                    try:
                        while True:
                            logger.info(f"forward_to_server: Forwarding WebSocket message to server begin")
                            message = await websocket.receive()
                            logger.info(f"forward_to_server: Forwarding WebSocket message to server: {message} begin")
                            if "bytes" in message:
                                await upstream_ws.send(message["bytes"])
                            elif "text" in message:
                                await upstream_ws.send(message["text"])
                    except Exception:
                        logger.info("forward_to_server: WebSocket client disconnected")
                        pass  # 客户端断开
                    finally:
                        await upstream_ws.close()

                # 并发运行双向转发
                import asyncio
                await asyncio.gather(forward_to_client(), forward_to_server())

        except Exception as e:
            print(f"WebSocket proxy error: {e}")
            await websocket.close(code=1011, reason=str(e))

    app.add_middleware(ReverseProxyMiddleware, proxy_path=proxy_path, target_url=target_url)

def mount_web_static_files(app: FastAPI, static_dir: str, spa_dir: str):
    from fastapi.staticfiles import StaticFiles
    from fastapi.responses import FileResponse
    from starlette.middleware.base import BaseHTTPMiddleware
    from pathlib import Path
    import mimetypes

    # Ensure correct MIME types for JavaScript modules on Windows
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/javascript", ".mjs")

    class MimeFixMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            response = await call_next(request)
            path = request.url.path
            if path.endswith(".js") or path.endswith(".mjs"):
                response.headers["Content-Type"] = "text/javascript; charset=utf-8"
            return response

    app.add_middleware(MimeFixMiddleware)

    class SinglePageApplication(StaticFiles):
        def __init__(self, directory: str, index="index.html"):
            self.index = index
            super().__init__(directory=directory, html=True)

        async def get_response(self, path: str, scope):
            response = await super().get_response(path, scope)
            if response.status_code == 404:
                response = await super().get_response(self.index, scope)
            return response

    @app.get("/login", include_in_schema=False)
    async def login_page():
        return FileResponse(Path(spa_dir) / "index.html")

    app.mount("/web/assets", StaticFiles(directory=static_dir), name="static")
    app.mount(
        "/login",
        SinglePageApplication(directory=spa_dir),
        name="login-spa",
    )
    app.mount("/web", SinglePageApplication(directory=spa_dir), name="spa")
