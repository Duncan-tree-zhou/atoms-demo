from fastapi import FastAPI
from httpx import AsyncClient
from pytest import MonkeyPatch
from starlette import status


async def test_health(
    client: AsyncClient,
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """
    Checks the health endpoint contract and that it leaks no environment data.

    :param client: client for the app.
    :param fastapi_app: current FastAPI application.
    :param monkeypatch: pytest monkeypatch fixture.
    """
    sentinel = "sentinel-secret-value-do-not-leak"
    monkeypatch.setenv("ATOMS_BACKEND_DB_PASS", sentinel)
    monkeypatch.setenv("ATOMS_BACKEND_REDIS_PASS", sentinel)

    url = fastapi_app.url_path_for("health_check")
    assert url == "/api/health"

    response = await client.get(url)

    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"status": "ok"}
    assert set(response.json()) == {"status"}

    body = response.text
    for leaked in (
        sentinel,
        "ATOMS_BACKEND_",
        "postgresql",
        "redis",
        "db_pass",
        "redis_pass",
        "environment",
    ):
        assert leaked not in body


async def test_health_route_is_mounted_under_api(client: AsyncClient) -> None:
    """
    Checks that the health route is served at /api/health.

    :param client: client for the app.
    """
    response = await client.get("/api/health")
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"status": "ok"}
