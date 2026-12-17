# © agrprojects
import asyncio
import logging
import os
from datetime import datetime, timezone
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from ..utils.request_log import RequestLog
from ..vars import Var
from .stream_routes import router

logger = logging.getLogger("streamgram.server")

# Every web request is appended to <LOG_DIR>/request_logs.csv (current month); older months are rotated
# into request_logs_YYYY-MM.csv and nothing is deleted.
request_log = RequestLog(os.path.join(Var.LOG_DIR, "request_logs.csv"))
try:
    request_log.migrate()  # one-time split of an old multi-month file
    request_log.ensure()
except Exception:
    logger.exception("Could not prepare the request log")

# Initialize FastAPI app
app = FastAPI(docs_url=None, redoc_url=None)
logger.debug("FastAPI app created (docs disabled)")

# Pure ASGI middleware, not @app.middleware("http") (= Starlette's BaseHTTPMiddleware): that
# style re-wraps the whole response through its own body iterator, and for a StreamingResponse
# that ends with fewer bytes than its Content-Length (a Telegram timeout, or simply a video
# player abandoning a request mid-seek -- completely normal) it still sends a final "done"
# message, which h11 then rejects as LocalProtocolError("Too little data for declared
# Content-Length") -- seen 400+ times in production, each one a download that broke for the
# viewer. A pure ASGI middleware only has to pass messages through; it never touches the body.
class RequestLoggingMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        request = Request(scope, receive=receive)
        timestamp = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        ip_address = request.client.host
        endpoint = str(request.url)

        # Log to the CSV file (in a worker thread so the event loop is never blocked); a logging
        # problem must never fail the request itself.
        try:
            await asyncio.to_thread(request_log.append, [timestamp, ip_address, endpoint])
        except Exception:
            logger.exception("Could not write the request log")

        status = {}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        await self.app(scope, receive, send_wrapper)
        logger.debug("%s %s -> %s", request.method, endpoint, status.get("code"))


app.add_middleware(RequestLoggingMiddleware)

# Define the route to serve the favicon.ico
@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    # Adjust the file path to where your favicon.ico is located
    logger.debug("Serving favicon.ico")
    return FileResponse("streamgram/favicon.ico")

# Include routes from stream_routes
app.include_router(router)
logger.info("Streaming routes mounted")
