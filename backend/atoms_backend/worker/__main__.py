"""Entrypoint for the generation worker service."""

import uvicorn

from atoms_backend.settings import settings


def main() -> None:
    """Run the internal worker HTTP API with uvicorn."""
    uvicorn.run(
        "atoms_backend.worker.application:get_app",
        host=settings.worker_host,
        port=settings.worker_port,
        reload=False,
        log_level=settings.log_level.value.lower(),
        access_log=True,
        factory=True,
    )


if __name__ == "__main__":
    main()
