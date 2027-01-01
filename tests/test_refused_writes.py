"""Tests for writes MyFitnessPal turns away.

Pure: the network is faked. Asked with no session at all (2027-01-01), MyFitnessPal
answers `DELETE food/remove/<id>` with a 302 and `POST measurements/new` with a 307,
both to /account/login. Followed, that ends in a 200; not followed, a 302 is also what
a removal that worked looks like. Either way the tool said the write was done.

The custom-food API answers the same request with a 400, which was already an error.
Its test here pins the answer that says nothing: a 200 without a food id.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mfp_mcp import server  # noqa: E402

BASE = "https://www.myfitnesspal.com/"
LOGIN = BASE + "account/login?callbackUrl=x"
CSRF_PAGE = '<html><head><meta name="csrf-token" content="tok-123"></head></html>'


def _answer(status=200, *, url="", location=None, body=None, text=""):
    headers = {"Location": location} if location else {}

    def json():
        if body is None:
            raise ValueError("not JSON")
        return body

    return SimpleNamespace(status_code=status, url=url, headers=headers, text=text, json=json)


# --- removing a diary entry: redirects are not followed ---------------------------------


def _diary_client(removal):
    session = SimpleNamespace(
        get=lambda *_, **__: _answer(text=CSRF_PAGE), request=lambda *_, **__: removal
    )
    return SimpleNamespace(BASE_URL_SECURE=BASE, session=session)


def test_a_removal_redirected_to_the_login_page_is_an_error():
    with pytest.raises(RuntimeError, match="removing diary entry 101 to its login page"):
        server.remove_food_entry(_diary_client(_answer(302, location=LOGIN)), "101")


@pytest.mark.parametrize("location", ["food/diary", "food/diary?callbackUrl=/account/login"])
def test_a_removal_redirected_to_the_diary_is_done(location):
    server.remove_food_entry(_diary_client(_answer(302, location=BASE + location)), "101")


# --- custom foods -----------------------------------------------------------------------


def _food_client(answer):
    session = SimpleNamespace(
        get=lambda *_, **__: _answer(body={"csrfToken": "tok"}),
        post=lambda *_, **__: answer,
    )
    return SimpleNamespace(session=session)


SPEC = {"description": "Test Food", "calories": 100}


NO_ID = [_answer(body={}), _answer(body=[]), _answer(body=[{"id": ""}]), _answer(url=LOGIN)]


@pytest.mark.parametrize("answer", NO_ID)
def test_a_food_answered_without_an_id_is_not_reported_as_created(answer):
    with pytest.raises(RuntimeError, match="without a food id"):
        server.create_custom_food(_food_client(answer), SPEC)


@pytest.mark.parametrize("answer", NO_ID)
def test_a_quick_add_whose_food_has_no_id_logs_nothing(answer, monkeypatch):
    monkeypatch.setattr(server, "add_food_to_diary", lambda *_, **__: pytest.fail("logged"))
    with pytest.raises(RuntimeError, match="without a food id"):
        server.quick_add_to_diary(
            _food_client(answer), calories=100, meal="snacks", target_date=date(2037, 3, 5)
        )


# --- measurements: the library follows redirects and checks the last status only ---------


class _Canned(requests.adapters.BaseAdapter):
    """Answers from a table instead of the network, so requests' own redirects and hooks run."""

    def __init__(self, answers):
        super().__init__()
        self.answers = answers

    def send(self, request, **kwargs):
        status, location = self.answers[urlsplit(request.url).path]
        response = requests.Response()
        response.status_code, response.url, response.request = status, request.url, request
        response._content = b""
        if location:
            response.headers["Location"] = location
        return response

    def close(self):
        pass


def _measuring_client(answers, steps):
    """A client whose `set_measurements` makes the library's requests: (method, path) in order."""
    session = requests.Session()
    session.mount("https://", _Canned(answers))

    def set_measurements(measurement, value):
        for method, path in steps:
            last = session.request(method, BASE + path)
        assert last.ok  # all the library asks
        if path != "measurements/new":
            raise IndexError("list index out of range")  # no form on the page it was given

    return SimpleNamespace(session=session, set_measurements=set_measurements)


FORM_THEN_POST = [("GET", "measurements/edit"), ("POST", "measurements/new")]
REFUSED = {
    "/measurements/edit": (200, None),
    "/measurements/new": (307, LOGIN),
    "/account/login": (302, BASE),
    "/": (200, None),
}


def test_a_measurement_sent_on_to_the_login_page_is_an_error():
    client = _measuring_client(REFUSED, FORM_THEN_POST)
    with pytest.raises(RuntimeError, match="logging Weight to its login page"):
        server.set_measurement(client, "Weight", 185.5)
    assert client.session.hooks["response"] == []


def test_a_measurement_page_sent_to_logout_says_so_instead_of_an_index_error():
    answers = {"/measurements/edit": (307, BASE + "account/logout"), "/account/logout": (200, None)}
    client = _measuring_client(answers, FORM_THEN_POST[:1])
    with pytest.raises(RuntimeError, match="logging Weight to its logout page"):
        server.set_measurement(client, "Weight", 185.5)


def test_a_measurement_that_is_taken_is_logged(monkeypatch):
    answers = {"/measurements/edit": (200, None), "/measurements/new": (200, None)}
    client = _measuring_client(answers, FORM_THEN_POST)
    server.set_measurement(client, "Weight", 185.5)
    assert client.session.hooks["response"] == []

    monkeypatch.setattr(server, "get_mfp_client", lambda: client)
    said = asyncio.run(server.mfp_set_measurement(server.SetMeasurementInput(value=185.5)))
    assert '"success": true' in said


def test_where_an_answered_measurement_is_sent_next_is_not_held_against_it():
    answers = {
        "/measurements/edit": (200, None),
        "/measurements/new": (302, BASE + "measurements/check-in"),
        "/measurements/check-in": (307, BASE + "account/logout"),
        "/account/logout": (200, None),
    }
    server.set_measurement(_measuring_client(answers, FORM_THEN_POST), "Weight", 185.5)


def test_the_tool_reports_a_refused_measurement(monkeypatch):
    monkeypatch.setattr(
        server, "get_mfp_client", lambda: _measuring_client(REFUSED, FORM_THEN_POST)
    )
    said = asyncio.run(server.mfp_set_measurement(server.SetMeasurementInput(value=185.5)))
    assert said.startswith("Error setting measurement:") and "login page" in said
