"""
Bearer token for the eegfaktura API (eegfaktura.at).

Normal way: username and password (EEGF_USER, EEGF_PASS), the same EEG_ADMIN login as for Basic auth.
  The script logs in like the web app does: it opens Keycloak's login page for the web app's client
  (at.ourproject.vfeeg.app, authorization code with PKCE), submits the login form, takes the one-time code from
  the redirect and exchanges it for tokens. It renews the 60-second access token with the refresh token (in memory
  only) and logs in again when the session has ended. If EEGF_USER is set without a password, it asks at the prompt.
  When the script ends, it logs its session out again: on eegfaktura.at a session would otherwise stay valid for
  up to a year. (Copied browser tokens are never logged out: that would end the browser session.)
  - Only for logins without two-factor authentication and without pending actions such as "update password".
  - It uses Keycloak's login page, which is not an official API: a change by the operator can break it.
  - 10 failed logins lock the user temporarily: a refused password stops the script, it is never retried.

Fallback: a token copied from a logged-in browser session (e.g. for a login with two-factor authentication).
  Log in at https://eegfaktura.at, open DevTools (F12) -> Console, paste one of these lines and press Enter; the
  browser copies the complete token (Chrome may ask you to type "allow pasting" first):
    copy(JSON.parse(sessionStorage.getItem(Object.keys(sessionStorage).find(k => k.startsWith("oidc.user:")))).access_token)
    copy(JSON.parse(sessionStorage.getItem(Object.keys(sessionStorage).find(k => k.startsWith("oidc.user:")))).refresh_token)
  Never select a token by hand: the browser shows long values shortened with '…', which cannot work.
  - access token  -> export EEGF_TOKEN='...'. Lives 60 seconds and is not renewed: one quick run.
  - refresh token -> save it as .eegf_refresh_token (EEGF_REFRESH_FILE), e.g. pbpaste > .eegf_refresh_token (macOS)
                     or xclip -o -selection clipboard > .eegf_refresh_token (Linux). Renewed automatically while
                     the browser session lasts (until logout; on eegfaktura.at up to a year).

Which one is used: EEGF_TOKEN if set, else the login if EEGF_USER and a password are available, else the refresh
token file. Check with: python3 eegf_auth.py

Passwords and tokens grant full EEG_ADMIN access: keep them out of shared files and version control.
"""
import base64
import atexit
import hashlib
import html
import json
import os
import re
import secrets
import stat
import sys
import time
from urllib.parse import parse_qs, urlencode, urlparse

import requests

OIDC_URL = "https://login.eegfaktura.at/realms/EEGFaktura/protocol/openid-connect"
TOKEN_URL = OIDC_URL + "/token"
LOGOUT_URL = OIDC_URL + "/logout"
CLIENT_ID = "at.ourproject.vfeeg.app"
REDIRECT_URI = "https://eegfaktura.at/"   # must be on the web app's host; the script never opens it


class AuthError(Exception):
    pass


_QUOTES = "'\"\u2018\u2019\u201a\u201b\u201c\u201d\u201e\u00ab\u00bb\u2039\u203a`"
_INVISIBLE = "\u00a0\u200b\u200c\u200d\u2060\ufeff"


def clean_token(raw: str, what: str) -> str:
    """Repair what copying from a browser or an editor typically adds; refuse what cannot be repaired."""
    t = raw.strip()
    for ch in _INVISIBLE:                 # non-breaking/zero-width spaces, BOM
        t = t.replace(ch, "")
    t = t.strip().strip(_QUOTES).strip()  # straight or typographic quotes around it
    if t.lower().startswith("bearer "):
        t = t[7:].strip()
    t = "".join(t.split())                # line breaks / spaces inside a wrapped paste
    bad = [(i, ch) for i, ch in enumerate(t) if ord(ch) > 127]
    if bad:
        i, ch = bad[0]
        hint = ("the token was shortened when it was copied (the browser displays long values cut with '…') "
                "and cannot work. Copy it with the browser console instead, see the top of eegf_auth.py"
                if ch == "\u2026" else
                "typographic quotes or another special character got in, e.g. from a word processor or the "
                "macOS 'smart quotes' setting. Use plain ' quotes or paste into a plain-text editor")
        raise AuthError(f"The {what} contains the non-ASCII character {ch!r} (U+{ord(ch):04X}) at position {i} "
                        f"of {len(t)}: {hint}.")
    if t.count(".") != 2 or not t.startswith("eyJ"):
        raise AuthError(f"The {what} does not look like a token: it should start with 'eyJ' and have three parts "
                        f"separated by dots (it has {t.count('.') + 1} part(s), {len(t)} characters). "
                        f"Copy the complete value again.")
    return t


def _exp(token: str) -> float:
    try:
        payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))
        return payload["exp"]
    except Exception as e:
        raise AuthError(f"The access token cannot be read ({e}): copy the complete value again.")


def _page_message(page: str) -> str:
    """The error or info text Keycloak shows on its login page, if any."""
    for pattern in (r'id="input-error[^"]*"[^>]*>(.*?)</span>', r'class="[^"]*kc-feedback-text[^"]*"[^>]*>(.*?)</span>',
                    r'class="[^"]*(?:alert|pf-c-alert__title)[^"]*"[^>]*>(.*?)</'):
        m = re.search(pattern, page, re.S)
        if m:
            text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", m.group(1))).split())
            if text:
                return text
    return ""


def login_with_password(username: str, password: str, timeout: int = 30) -> dict:
    """Log in through the web app's Keycloak login page (authorization code + PKCE) and return the token answer
    (access_token, refresh_token, expires_in, refresh_expires_in, ...)."""
    s = requests.Session()
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    r = s.get(f"{OIDC_URL}/auth?" + urlencode({
        "client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI, "response_type": "code", "scope": "openid",
        "state": state, "nonce": secrets.token_urlsafe(16),
        "code_challenge": challenge, "code_challenge_method": "S256"}), timeout=timeout)
    form = re.search(r'<form[^>]*id="kc-form-login"[^>]*action="([^"]+)"', r.text)
    if r.status_code != 200 or not form:
        raise AuthError(f"Keycloak did not show its login page ({r.status_code}). {_page_message(r.text)}".strip())

    r = s.post(html.unescape(form.group(1)), timeout=timeout, allow_redirects=False,
               data={"username": username, "password": password, "credentialId": ""})
    location = r.headers.get("Location", "")
    if not (r.is_redirect and location.startswith(REDIRECT_URI)):
        message = _page_message(r.text)
        if re.search(r'id="kc-form-login"', r.text):
            raise AuthError(f"Login refused: {message.rstrip('.') or 'wrong username or password'}. Not retried: 10 failed "
                            f"logins lock the user. Check EEGF_USER / EEGF_PASS.")
        if re.search(r'name="otp"|name="totp"', r.text):
            raise AuthError("This login uses two-factor authentication, which a script cannot answer. Use a "
                            "login without 2FA, or a refresh token file (see the top of eegf_auth.py).")
        raise AuthError(f"Keycloak wants something else before the login is complete ({message or 'e.g. update the '
                        f'password, accept terms or verify the e-mail address'}). Log in once in the browser "
                        f"with this user and finish that step, then try again.")

    answer = parse_qs(urlparse(location).query or urlparse(location).fragment)
    if "error" in answer:
        raise AuthError(f"Login failed: {answer['error'][0]} {answer.get('error_description', [''])[0]}".strip())
    if answer.get("state", [""])[0] != state or "code" not in answer:
        raise AuthError("Unexpected answer from Keycloak after the login (no code or wrong state).")

    r = s.post(TOKEN_URL, timeout=timeout, data={
        "grant_type": "authorization_code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI,
        "code": answer["code"][0], "code_verifier": verifier})
    if r.status_code != 200:
        raise AuthError(f"Exchanging the login code failed ({r.status_code}): {r.text.strip()[:200]}")
    return r.json()


class TokenProvider:
    def __init__(self, refresh_file: str | None = None, access_token: str | None = None,
                 username: str | None = None, password: str | None = None):
        self.refresh_file = refresh_file or os.environ.get("EEGF_REFRESH_FILE", ".eegf_refresh_token")
        raw = access_token or os.environ.get("EEGF_TOKEN")
        self.access_token = clean_token(raw, "access token (EEGF_TOKEN)") if raw else None
        self.fixed = bool(self.access_token)      # a copied access token: used as is, never renewed
        self.username = username or os.environ.get("EEGF_USER") or None
        self.password = password or os.environ.get("EEGF_PASS") or None
        if self.username and not self.password and not self.fixed and sys.stdin.isatty():
            import getpass
            self.password = getpass.getpass(f"Password for {self.username}: ") or None
        self.uses_login = bool(self.username and self.password) and not self.fixed
        self._refresh_token = None   # login mode: kept in memory only
        self._logout_registered = False

    def _login(self):
        self.logout()                # a session that can no longer be refreshed: end it if Keycloak still has it
        data = login_with_password(self.username, self.password)
        self.access_token, self._refresh_token = data["access_token"], data.get("refresh_token")
        if not self._logout_registered:
            atexit.register(self.logout)
            self._logout_registered = True

    def logout(self) -> bool:
        """End the session of the scripted login (login mode only; runs automatically when the script ends).
        Returns True if Keycloak confirmed it. Copied browser tokens are left alone."""
        if not (self.uses_login and self._refresh_token):
            return False
        refresh_token, self._refresh_token, self.access_token = self._refresh_token, None, None
        try:
            r = requests.post(LOGOUT_URL, timeout=10,
                              data={"client_id": CLIENT_ID, "refresh_token": refresh_token})
            return r.status_code in (200, 204)
        except requests.RequestException:
            return False             # best effort: never let the logout break a script

    def _refresh_in_memory(self) -> bool:
        if not self._refresh_token:
            return False
        r = requests.post(TOKEN_URL, timeout=30, data={
            "grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": self._refresh_token})
        if r.status_code != 200:   # session ended (idle, maximum length, logout): log in again
            return False
        data = r.json()
        self.access_token = data["access_token"]
        self._refresh_token = data.get("refresh_token") or self._refresh_token
        return True

    def _refresh_from_file(self):
        with open(self.refresh_file, encoding="utf-8-sig") as f:
            refresh_token = clean_token(f.read(), f"refresh token in {self.refresh_file}")
        r = requests.post(TOKEN_URL, timeout=30, data={
            "grant_type": "refresh_token",
            "client_id": CLIENT_ID,
            "refresh_token": refresh_token,
        })
        if r.status_code != 200:
            raise AuthError(f"Refresh failed ({r.status_code}): {r.text.strip()[:200]}. The browser session has "
                            f"probably ended: set EEGF_USER and EEGF_PASS, or copy a fresh refresh token.")
        data = r.json()
        self.access_token = data["access_token"]
        if data.get("refresh_token"):
            tmp = self.refresh_file + ".tmp"
            with open(tmp, "w") as f:
                f.write(data["refresh_token"])
            os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
            os.replace(tmp, self.refresh_file)

    def token(self, min_seconds: int = 30) -> str:
        """A valid access token with at least min_seconds left."""
        # a copied token cannot be renewed: use it until a few seconds before it expires (it lives only ~60 s)
        threshold = min(min_seconds, 5) if self.fixed else min_seconds
        if self.access_token and _exp(self.access_token) - time.time() > threshold:
            return self.access_token
        if self.fixed:
            raise AuthError("The copied access token (EEGF_TOKEN) has expired: unset EEGF_TOKEN to log in with "
                            "EEGF_USER/EEGF_PASS, or copy a new one.")
        if self.uses_login:
            if not self._refresh_in_memory():
                self._login()
            return self.access_token
        if not os.path.exists(self.refresh_file):
            raise AuthError(f"No Bearer login set up: set EEGF_USER and EEGF_PASS (recommended), or create the "
                            f"refresh token file {self.refresh_file!r}, or set EEGF_TOKEN. See eegf_auth.py.")
        self._refresh_from_file()
        return self.access_token

    def seconds_left(self) -> float:
        return _exp(self.token(min_seconds=0)) - time.time()

    def describe(self) -> str:
        """How the token was obtained and for whom, e.g. for a script's first line of output."""
        claims = json.loads(base64.urlsafe_b64decode(self.token(min_seconds=0).split(".")[1] + "=="))
        how = ("login with EEGF_USER/EEGF_PASS" if self.uses_login else "copied access token (EEGF_TOKEN)"
               if self.fixed else f"refresh token file {self.refresh_file}")
        return f"{how}: user {claims.get('preferred_username')}, tenants {claims.get('tenant')}"


class BearerAuth(requests.auth.AuthBase):
    """requests auth that inserts a fresh token on every request: session.auth = BearerAuth(provider)."""

    def __init__(self, provider: TokenProvider):
        self.provider = provider

    def __call__(self, r):
        r.headers["Authorization"] = f"Bearer {self.provider.token()}"
        return r


if __name__ == "__main__":
    # Check: python3 eegf_auth.py  -> prints how the token was obtained, who you are and how long it lives
    try:
        p = TokenProvider()
        claims = json.loads(base64.urlsafe_b64decode(p.token().split(".")[1] + "=="))
        print(f"{p.describe()}, groups {claims.get('access_groups')}, token valid {p.seconds_left():.0f} s")
    except AuthError as e:
        sys.exit(f"Error: {e}")
