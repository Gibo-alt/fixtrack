"""Acceptance tests exercise the real WSGI routes and SQLite persistence."""
from http import HTTPStatus
from io import BytesIO
from http.cookies import SimpleCookie
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

from app import create_app, seed


class Browser:
    def __init__(self, app):
        self.app = app
        self.cookies = {}

    def request(self, method, route, fields=None):
        env = {}
        setup_testing_defaults(env)
        body = urlencode(fields or {}).encode()
        path, _, query = route.partition("?")
        env.update(REQUEST_METHOD=method, PATH_INFO=path, QUERY_STRING=query, CONTENT_LENGTH=str(len(body)),
                   CONTENT_TYPE="application/x-www-form-urlencoded", HTTP_COOKIE="; ".join(
                       f"{k}={v}" for k, v in self.cookies.items()))
        env["wsgi.input"] = BytesIO(body)
        result = {}

        def start(status, headers):
            result["status"] = int(status.split()[0])
            result["headers"] = dict(headers)
            for name, value in headers:
                if name == "Set-Cookie":
                    for key, item in SimpleCookie(value).items():
                        if item["max-age"] == "0":
                            self.cookies.pop(key, None)
                        else:
                            self.cookies[key] = item.value

        result["body"] = b"".join(self.app(env, start)).decode()
        return result

    def login(self, username, password):
        login = self.request("GET", "/login")
        return self.request("POST", "/login", {"username": username, "password": password, "csrf": token(login)})


def token(response):
    return re.search(r'name="csrf" value="([^"]+)"', response["body"]).group(1)


class FixTrackTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "test.sqlite"
        self.app = create_app(self.db)
        seed(self.db)
        self.browser = Browser(self.app)

    def assert_status(self, response, status):
        self.assertEqual(response["status"], status, response["body"][:500])

    def tenant(self, name="alex"):
        self.assert_status(self.browser.login("tenant." + name, "tenant-demo-2026"), HTTPStatus.SEE_OTHER)
        return token(self.browser.request("GET", "/"))

    def test_public_signin_and_invalid_credentials(self):
        self.assertEqual(self.browser.request("GET", "/")["headers"]["Location"], "/login")
        self.assert_status(self.browser.login("tenant.alex", "incorrect"), HTTPStatus.UNAUTHORIZED)
        self.assert_status(self.browser.request("GET", "/static/app.css"), HTTPStatus.OK)
        self.assert_status(self.browser.request("POST", "/login", {"username": "tenant.alex"}), HTTPStatus.FORBIDDEN)

    def test_tenant_list_and_detail_ownership(self):
        csrf = self.tenant()
        listing = self.browser.request("GET", "/")["body"]
        self.assertIn("Kitchen tap drips", listing)
        self.assertNotIn("Bedroom window sticks", listing)
        self.assert_status(self.browser.request("GET", "/tickets/1"), HTTPStatus.OK)
        other = self.browser.request("GET", "/tickets/3")
        self.assert_status(other, HTTPStatus.NOT_FOUND)
        self.assertNotIn("Bedroom window sticks", other["body"])
        self.assert_status(self.browser.request("POST", "/tickets/3/advance", {"csrf": csrf}), HTTPStatus.NOT_FOUND)
        self.assert_status(self.browser.request("POST", "/tickets/1/advance", {"csrf": csrf}), HTTPStatus.FORBIDDEN)

    def test_tenant_can_filter_without_expanding_visibility(self):
        self.tenant()
        opened = self.browser.request("GET", "/?status=open")["body"]
        self.assertIn("Kitchen tap drips", opened)
        self.assertNotIn("Bedroom window sticks", opened)
        self.assertIn('href="/?status=open" aria-current="true"', opened)
        resolved = self.browser.request("GET", "/?status=resolved")["body"]
        self.assertNotIn("Kitchen tap drips", resolved)
        self.assertIn("No requests match this view.", resolved)

    def test_create_validate_persist_and_escape(self):
        csrf = self.tenant()
        form = {"csrf": csrf, "title": "<b>New leak</b>", "category": "Plumbing", "details": "Water pools by the sink."}
        self.assert_status(self.browser.request("POST", "/tickets", {**form, "csrf": "bad"}), HTTPStatus.FORBIDDEN)
        self.assert_status(self.browser.request("POST", "/tickets", {**form, "category": "Other"}), HTTPStatus.BAD_REQUEST)
        response = self.browser.request("POST", "/tickets", form)
        self.assert_status(response, HTTPStatus.SEE_OTHER)
        location = response["headers"]["Location"]
        self.browser.app = create_app(self.db)
        page = self.browser.request("GET", location)["body"]
        self.assertIn("&lt;b&gt;New leak&lt;/b&gt;", page)
        self.assertNotIn("<b>New leak</b>", page)
        self.assertIn("Water pools by the sink.", page)

    def test_staff_assignment_and_status_are_visible_to_owner(self):
        self.assert_status(self.browser.login("staff.jo", "staff-demo-2026"), HTTPStatus.SEE_OTHER)
        csrf = token(self.browser.request("GET", "/"))
        self.assertIn("Bedroom window sticks", self.browser.request("GET", "/")["body"])
        self.assert_status(self.browser.request("POST", "/tickets/1/advance", {"csrf": csrf}), HTTPStatus.CONFLICT)
        self.assert_status(self.browser.request("POST", "/tickets/1/assign", {"csrf": csrf}), HTTPStatus.SEE_OTHER)
        self.assert_status(self.browser.request("POST", "/tickets/1/assign", {"csrf": csrf}), HTTPStatus.CONFLICT)
        for _ in range(2):
            self.assert_status(self.browser.request("POST", "/tickets/1/advance", {"csrf": csrf}), HTTPStatus.SEE_OTHER)
        self.assert_status(self.browser.request("POST", "/tickets/1/advance", {"csrf": csrf}), HTTPStatus.CONFLICT)
        self.assert_status(self.browser.request("POST", "/tickets", {"csrf": csrf}), HTTPStatus.FORBIDDEN)
        self.browser = Browser(self.app)
        self.tenant()
        page = self.browser.request("GET", "/tickets/1")["body"]
        self.assertIn("Status updated to resolved", page)
        self.assertIn("staff.jo", page)

    def test_signout_revokes_existing_session(self):
        csrf = self.tenant()
        saved = dict(self.browser.cookies)
        self.assert_status(self.browser.request("POST", "/logout", {"csrf": csrf}), HTTPStatus.SEE_OTHER)
        self.browser.cookies = saved
        self.assertEqual(self.browser.request("GET", "/")["headers"]["Location"], "/login")


if __name__ == "__main__":
    unittest.main()
