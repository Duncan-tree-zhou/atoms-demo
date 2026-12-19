import uvicorn

from atoms_backend.settings import settings


def main() -> None:
    """Entrypoint of the application."""
    uvicorn.run(
        "atoms_backend.web.application:get_app",
        workers=settings.workers_count,
        host=settings.host,
        port=settings.port,
        reload=settings.reload,
        log_level=settings.log_level.value.lower(),
        access_log=True,
        factory=True,
        # Never let uvicorn rewrite the ASGI peer from client-supplied
        # X-Forwarded-For headers; data rate limiting resolves the client IP
        # only from the direct peer and configured trusted-proxy allowlist.
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
