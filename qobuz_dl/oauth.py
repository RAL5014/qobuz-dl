"""Browser-based login. Qobuz no longer accepts email/password API logins."""

import logging
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

from qobuz_dl.color import CYAN, YELLOW
from qobuz_dl.exceptions import AuthenticationError

SIGNIN_URL = "https://www.qobuz.com/signin/oauth"
LOGIN_TIMEOUT = 300

logger = logging.getLogger(__name__)


def extract_code(url):
    """Return the authorization code of a redirect URL, or None."""
    params = parse_qs(urlparse(url).query)
    for name in ("code_autorisation", "code"):
        if params.get(name):
            return params[name][0]
    return None


class _CallbackHandler(BaseHTTPRequestHandler):
    timeout = 5  # an idle browser connection must not block the login

    def do_GET(self):
        code = extract_code(self.path)
        if code:
            self.server.auth_code = code
        body = (
            "Login received. You can close this tab and return to the terminal."
            if code
            else "No login code received."
        ).encode("utf-8")
        self.send_response(200 if code else 400)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass  # the request line contains the authorization code


def get_code_from_browser(app_id, timeout=LOGIN_TIMEOUT):
    """Open the Qobuz sign-in page and wait for the redirect to this machine."""
    with HTTPServer(("127.0.0.1", 0), _CallbackHandler) as server:
        server.auth_code = None
        server.timeout = 1
        query = urlencode(
            {
                "ext_app_id": app_id,
                "redirect_url": f"http://localhost:{server.server_port}",
            }
        )
        url = f"{SIGNIN_URL}?{query}"
        logger.info(
            f"{YELLOW}Log in to Qobuz in your browser. If it doesn't open, "
            f"visit:\n{CYAN}{url}"
        )
        webbrowser.open(url)

        deadline = time.monotonic() + timeout
        while server.auth_code is None and time.monotonic() < deadline:
            server.handle_request()

        if server.auth_code is None:
            raise AuthenticationError(
                "No login received in time. Try again with 'qobuz-dl oauth'"
            )
        return server.auth_code
