#!/usr/bin/env python3
"""
Read-only check of a refresh token copied from a browser session (eegf_auth.py fallback).

1. Log in at https://eegfaktura.at, open DevTools (F12) -> Console and run
     copy(JSON.parse(sessionStorage.getItem(Object.keys(sessionStorage).find(k => k.startsWith("oidc.user:")))).refresh_token)
2. Save the clipboard: pbpaste > .eegf_refresh_token (macOS) or xclip -o -selection clipboard > .eegf_refresh_token
3. EEGF_TENANT=RC... python3 verify_refresh_file.py

Prints only lifetimes, status codes and field names, no tokens or personal data. It does not log out (that would
end the browser session). The refresh token file is replaced with the newest refresh token, as eegf_auth.py does.
"""
import base64
import json
import os
import time

import requests

import eegf_auth

for name in ("EEGF_TOKEN", "EEGF_USER", "EEGF_PASS"):   # make sure only the refresh token file is used
    os.environ.pop(name, None)
TENANT = os.environ.get("EEGF_TENANT", "")
FILE = os.environ.get("EEGF_REFRESH_FILE", ".eegf_refresh_token")


def claims(token):
    return json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))


result = {}
try:
    with open(FILE, encoding="utf-8-sig") as f:
        copied = eegf_auth.clean_token(f.read(), f"refresh token in {FILE}")
    c = claims(copied)
    result["copied_token"] = {"typ": c.get("typ"), "azp": c.get("azp"),
                              "seconds_left": int(c["exp"] - time.time()) if "exp" in c else None,
                              "age_seconds": int(time.time() - c["iat"]) if "iat" in c else None}

    r = requests.post(eegf_auth.TOKEN_URL, timeout=30, data={
        "grant_type": "refresh_token", "client_id": eegf_auth.CLIENT_ID, "refresh_token": copied})
    result["refresh"] = {"status": r.status_code}
    if r.ok:
        d = r.json()
        a = claims(d["access_token"])
        result["refresh"].update(expires_in=d.get("expires_in"), refresh_expires_in=d.get("refresh_expires_in"),
                                 access_token_exp_minus_iat=a["exp"] - a["iat"],
                                 same_session_as_copied=d.get("session_state") == c.get("sid"),
                                 groups=a.get("access_groups"))
    else:
        result["refresh"]["error"] = r.json().get("error") if "json" in r.headers.get("content-type", "") else r.text[:100]

    # the normal path: eegf_auth.py with only the refresh token file (renews and rewrites the file)
    p = eegf_auth.TokenProvider(refresh_file=FILE)
    p.token()
    result["eegf_auth"] = {"mode": p.describe().split(":")[0], "uses_login": p.uses_login, "fixed": p.fixed,
                           "seconds_left": int(p.seconds_left())}
    if TENANT:
        r = requests.get("https://eegfaktura.at/api/participant", timeout=60,
                         auth=eegf_auth.BearerAuth(p), headers={"tenant": TENANT, "Accept": "application/json"})
        result["api_participant"] = {"status": r.status_code, "members": len(r.json()) if r.ok else None}
    result["file_rewritten_with_new_token"] = open(FILE).read().strip() != copied
except Exception as e:
    result["error"] = f"{type(e).__name__}: {str(e)[:200]}"

print(json.dumps(result, indent=1))
print("\nNow reload eegfaktura.at in the browser: does the web app still work without a new login?")
