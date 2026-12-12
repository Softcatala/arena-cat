"""Abast de la cookie de sessió: limitada al prefix públic de l'API."""

from http.cookies import SimpleCookie

import pytest

from app.config import get_settings
from tests.conftest import DEFAULT_PASSWORD

PREFIX = "/arena_cat/v1/api"
EMAIL = "cookie@example.com"


@pytest.fixture
def cookie_path(monkeypatch):
    def _set(path: str) -> None:
        monkeypatch.setenv("COOKIE_PATH", path)
        get_settings.cache_clear()

    return _set


def session_cookies(response) -> dict[str, str]:
    """Valor de cada `Set-Cookie` de sessió, indexat pel seu `Path` (buit si l'esborra)."""
    cookies = {}
    for header in response.headers.get_list("set-cookie"):
        morsel = SimpleCookie(header)[get_settings().cookie_name]
        cookies[morsel["path"]] = morsel.value
    return cookies


def log_in(client):
    return client.post("/api/auth/login", json={"email": EMAIL, "password": DEFAULT_PASSWORD})


def test_login_scopes_the_cookie_and_expires_the_root_one(client, create_user, cookie_path):
    cookie_path(PREFIX)
    create_user(EMAIL)

    cookies = session_cookies(log_in(client))

    assert cookies.keys() == {PREFIX, "/"}
    assert cookies[PREFIX]
    assert cookies["/"] == ""


def test_login_with_the_default_path_sets_a_single_cookie(client, create_user, cookie_path):
    cookie_path("/")
    create_user(EMAIL)

    cookies = session_cookies(log_in(client))

    assert cookies.keys() == {"/"}
    assert cookies["/"]


def test_logout_expires_the_scoped_and_the_root_cookie(client, cookie_path):
    cookie_path(PREFIX)

    response = client.post("/api/auth/logout")

    assert session_cookies(response) == {PREFIX: "", "/": ""}


def test_delete_account_expires_the_scoped_and_the_root_cookie(client, create_user, cookie_path):
    # El client de prova demana `/api/...`, així que el prefix ha de ser aquest perquè enviï
    # la cookie.
    cookie_path("/api")
    create_user(EMAIL)
    log_in(client)

    response = client.post("/api/auth/delete-account", json={"current_password": DEFAULT_PASSWORD})

    assert response.status_code == 200
    assert session_cookies(response) == {"/api": "", "/": ""}
