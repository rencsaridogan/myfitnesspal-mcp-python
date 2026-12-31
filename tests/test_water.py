"""Tests for the water write.

Pure: the network is faked. A stored session cookie that outlives its session made MyFitnessPal
send every water write to its login page, and the tool called that a success.
"""

from __future__ import annotations

import email
import sys
import urllib.request
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mfp_mcp import server  # noqa: E402

BASE = "https://www.myfitnesspal.com/"
CSRF_PAGE = '<html><head><meta name="csrf-token" content="tok-123"></head></html>'


class _SetCookie:
    """What http.cookiejar asks of a response that sets the session cookie, as the site does."""

    def info(self):
        return email.message_from_string("Set-Cookie: _mfp_session=fresh; path=/; secure; HttpOnly\n\n")


def test_the_sites_own_session_cookie_replaces_the_stored_one():
    jar = server.dict_to_cookiejar({"_mfp_session": "stored", "remember_me": "kept"})
    jar.extract_cookies(_SetCookie(), urllib.request.Request(BASE + "food/diary"))
    assert [cookie.value for cookie in jar if cookie.name == "_mfp_session"] == ["fresh"]
    assert [cookie.domain for cookie in jar if cookie.name == "remember_me"] == [".myfitnesspal.com"]


class _Answer:
    def __init__(self, text="", body=None):
        self.text = text
        self._body = body

    def raise_for_status(self):
        return None

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body


def _client(answer):
    session = SimpleNamespace(get=lambda *_, **__: _Answer(CSRF_PAGE), post=lambda *_, **__: answer)
    return SimpleNamespace(BASE_URL_SECURE=BASE, session=session)


def test_a_write_answered_with_the_total_is_taken():
    taken = _Answer(body={"item": {"date": "2037-03-05", "milliliters": 750.0}})
    server.set_water_intake(_client(taken), date(2037, 3, 5), 3.0)


@pytest.mark.parametrize("answer", [_Answer("<html>Log in</html>"), _Answer(body={"error": "no"})])
def test_a_write_answered_with_another_page_is_an_error(answer):
    with pytest.raises(RuntimeError, match="not taken"):
        server.set_water_intake(_client(answer), date(2037, 3, 5), 3.0)
