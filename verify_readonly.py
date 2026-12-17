#!/usr/bin/env python3
"""
Read-only verification of the eegfaktura API (eegfaktura.at) for README.md (the verified guide).

Only reads: GET requests and the read-only POST queries of the energystore. Nothing is created, changed,
deleted, billed, mailed or sent to the grid operator.

The report contains only structure: HTTP status codes, field names, counts, value types and token lifetimes.
No names, e-mail addresses, metering point IDs, tenant IDs, IBANs or tokens. It is printed and saved to
verify_report.json; check it before you share it.

Settings as for eegf_read.py (command line not needed): EEGF_TENANT, EEGF_USER, EEGF_PASS (asked for if missing),
optional EEGF_RC_NR (GEA sub-communities). The community id is read from GET /api/eeg.
Run next to eegf_auth.py and eegf_read.py:  python3 verify_readonly.py
It makes one scripted Bearer login (renewed with the refresh token) plus a Basic login per Basic request, and
takes one or two minutes.
"""
import base64
import contextlib
import io
import json
import time
import types
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests

import eegf_auth
import eegf_read

if not hasattr(eegf_auth.TokenProvider, "logout") or not hasattr(eegf_auth, "login_with_password"):
    raise SystemExit(f"eegf_auth.py is outdated ({eegf_auth.__file__}): copy the current eegf_auth.py and "
                     f"eegf_read.py next to verify_readonly.py, then run it again.")

VIENNA = ZoneInfo("Europe/Vienna")
report = {"date": date.today().isoformat(), "checks": {}}


def check(name):
    """Decorator: run a check, store its result or its error under name."""
    def wrap(fn):
        try:
            report["checks"][name] = fn()
        except Exception as e:
            report["checks"][name] = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
        return fn
    return wrap


def shape(value, depth=0):
    """Field names and value types, without the values themselves."""
    if isinstance(value, dict):
        return {k: shape(v, depth + 1) for k, v in sorted(value.items())} if depth < 4 else "object"
    if isinstance(value, list):
        return [shape(value[0], depth + 1)] if value else []
    return type(value).__name__


def merged_keys(items):
    keys = set()
    for i in items:
        keys |= set(i)
    return sorted(keys)


def claims(token):
    return json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))


def month_bounds():
    """Last complete month: (first day, last day, year, month)."""
    first_this = date.today().replace(day=1)
    last_prev = first_this - timedelta(days=1)
    return last_prev.replace(day=1), last_prev, last_prev.year, last_prev.month


def ms(d, end=False):
    t = datetime.combine(d, datetime.max.time() if end else datetime.min.time(), tzinfo=VIENNA)
    return int(t.timestamp() * 1000)


# --- settings and login ------------------------------------------------------------------------------------------
APP = eegf_read.setting("EEGF_APP", required=True).rstrip("/")
TENANT = eegf_read.setting("EEGF_TENANT", required=True, label="Tenant")
USER = eegf_read.setting("EEGF_USER", required=True, label="User")
PASS = eegf_read.setting("EEGF_PASS", required=True, secret=True, label=f"Password for {USER}")
RC_NR = eegf_read.setting("EEGF_RC_NR") or TENANT
basic = requests.Session()
basic.auth = (USER, PASS)
basic.headers.update({"X-Tenant": TENANT, "Accept": "application/json"})

state = {}


@check("1_scripted_login")
def _():
    t0 = time.time()
    data = eegf_auth.login_with_password(USER, PASS)
    state["login"] = data
    c = claims(data["access_token"])
    return {"seconds": round(time.time() - t0, 1), "answer_fields": sorted(data),
            "expires_in": data.get("expires_in"), "refresh_expires_in": data.get("refresh_expires_in"),
            "access_token_exp_minus_iat": c["exp"] - c["iat"], "claims": sorted(c),
            "tenant_claim_is_list": isinstance(c.get("tenant"), list), "groups": c.get("access_groups"),
            "refresh_token_typ": claims(data["refresh_token"]).get("typ")}


@check("2_refresh_grant")
def _():
    def refresh(rt):
        return requests.post(eegf_auth.TOKEN_URL, timeout=30, data={
            "grant_type": "refresh_token", "client_id": eegf_auth.CLIENT_ID, "refresh_token": rt})
    old = state["login"]["refresh_token"]
    r = refresh(old)
    out = {"status": r.status_code}
    if r.ok:
        d = r.json()
        state["login"] = d
        c = claims(d["access_token"])
        out.update(expires_in=d.get("expires_in"), refresh_expires_in=d.get("refresh_expires_in"),
                   access_token_exp_minus_iat=c["exp"] - c["iat"],
                   new_refresh_token_differs=d.get("refresh_token") != old)
        r2 = refresh(old)                                   # is the previous refresh token still accepted?
        out["old_refresh_token_again"] = r2.status_code
        if r2.ok:
            state["login"] = r2.json()
    return out


# one token provider for everything below: renews the 60-second token with the refresh token
PROVIDER = eegf_auth.TokenProvider(username=USER, password=PASS, refresh_file="/nonexistent-eegf-verify")
PROVIDER.access_token = state.get("login", {}).get("access_token")
PROVIDER._refresh_token = state.get("login", {}).get("refresh_token")
PROVIDER._logout_registered = True
import atexit
atexit.register(PROVIDER.logout)                           # safety net if the script stops early
eegf_read.Api.token_provider = lambda self: PROVIDER       # eegf_read.py commands share this login


def tok():
    return PROVIDER.token()


bearer = requests.Session()
bearer.auth = eegf_auth.BearerAuth(PROVIDER)
bearer.headers.update({"tenant": TENANT, "Accept": "application/json"})


def bget(path, **kw):
    return bearer.get(APP + path, timeout=120, **kw)


# --- Basic: master data -----------------------------------------------------------------------------------------
@check("3_basic_masterdata")
def _():
    r = basic.get(f"{APP}/api/master/masterdata", timeout=120)
    out = {"status": r.status_code}
    if r.ok:
        members = r.json()
        state["master"] = members
        meters = [m for p in members for m in p.get("meters") or []]
        out.update(members=len(members), metering_points=len(meters), member_fields=merged_keys(members),
                   meter_fields=merged_keys(meters), member_example_types=shape(members[0]) if members else None,
                   nulls=sum(1 for p in members for v in p.values() if v is None)
                   + sum(1 for m in meters for v in m.values() if v is None),
                   always_empty_meter_fields=[k for k in merged_keys(meters)
                                              if all(m.get(k) in ("", None, 0) for m in meters)],
                   member_status_values=sorted({str(p.get("status")) for p in members}),
                   meter_status_values=sorted({str(m.get("status")) for m in meters}),
                   directions=sorted({str(m.get("direction")) for m in meters}),
                   date_formats={k: ("".join("9" if ch.isdigit() else ch for ch in str(src[0].get(k)))
                                     if src else None)
                                 for k, src in (("participantSince", members), ("activeSince", meters),
                                                ("inactiveSince", meters), ("registeredSince", meters))},
                   has_email_anywhere="email" in json.dumps(members).lower())
    return out


# --- Bearer: members and EEG -------------------------------------------------------------------------------------
@check("4_bearer_participant")
def _():
    r = bget("/api/participant")
    out = {"status": r.status_code}
    if r.ok:
        ps = r.json()
        state["participants"] = ps
        meters = [m for p in ps for m in p.get("meters") or []]
        out.update(members=len(ps), member_fields=merged_keys(ps),
                   contact_fields=merged_keys([p.get("contact") or {} for p in ps]),
                   meter_fields=merged_keys(meters),
                   participantState_fields=merged_keys([m.get("participantState") or {} for m in meters]),
                   members_with_email=sum(1 for p in ps if (p.get("contact") or {}).get("email")),
                   members_with_gaps=sum(1 for m in meters if (m.get("participantState") or {}).get("gaps")),
                   same_count_as_masterdata=len(ps) == len(state.get("master", [])))
    return out


@check("5_bearer_tenant_header_variants")
def _():
    out = {}
    token = tok()
    h = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    for name, extra in [("X-Tenant_only", {"X-Tenant": TENANT}), ("no_tenant_header", {}),
                        ("wrong_tenant", {"tenant": "RC000000"})]:
        out[name] = requests.get(f"{APP}/api/participant", headers={**h, **extra}, timeout=60).status_code
    tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    out["invalid_signature"] = requests.get(f"{APP}/api/participant", timeout=60,
                                            headers={"Authorization": f"Bearer {tampered}", "tenant": TENANT}).status_code
    out["basic_on_participant"] = basic.get(f"{APP}/api/participant", timeout=60).status_code
    return out


@check("6_bearer_eeg")
def _():
    r = bget("/api/eeg")
    out = {"status": r.status_code}
    if r.ok:
        e = r.json()
        state["eeg"] = e
        out.update(fields=sorted(e), settlementInterval=e.get("settlementInterval"), online=e.get("online"),
                   rcNumber_equals_tenant=str(e.get("rcNumber", "")).upper() == TENANT.upper(),
                   communityId_length=len(e.get("communityId") or ""))
    return out


@check("7_bearer_other_reads")
def _():
    out = {}
    now = int(time.time() * 1000)
    for name, path in [("tariffs", "/api/eeg/tariff"), ("registration_window", "/api/meteringpoint/registration-window"),
                       ("gridoperators", "/api/eeg/gridoperators"), ("get_user", "/api/eeg/user/get-user"),
                       ("process_history_30d", f"/api/process/history?start={now - 30 * 86400000}&end={now}&ps=0"),
                       ("notifications", f"/api/eeg/notifications/{now - 30 * 86400000}")]:
        r = bget(path)
        body = r.json() if r.ok and r.headers.get("content-type", "").startswith("application/json") else None
        item = {"status": r.status_code}
        if isinstance(body, list):
            item.update(count=len(body), fields=merged_keys([b for b in body if isinstance(b, dict)])[:30])
        elif isinstance(body, dict):
            item.update(fields=sorted(body)[:30])
            if name == "registration_window":
                item["value"] = body          # two dates, not personal
        out[name] = item
    return out


# --- Energy -------------------------------------------------------------------------------------------------------
def pick_meter():
    """The first ACTIVE metering point that was active during the whole last month (consumer preferred)."""
    first, last, *_ = month_bounds()
    cands = [m for p in state.get("master", []) for m in p.get("meters") or [] if m.get("status") == "ACTIVE"
             and str(m.get("activeSince", ""))[:10] <= first.isoformat()]
    cands.sort(key=lambda m: m.get("direction") != "CONSUMPTION")
    return cands[0] if cands else None


METER = pick_meter()
EC_ID = state.get("eeg", {}).get("communityId", "")
RC = state.get("eeg", {}).get("rcNumber") or RC_NR
FIRST, LAST, YEAR, MONTH = month_bounds()


def series_shape(answer, mp):
    s = (answer or {}).get(mp) or {}
    data = s.get("data") or []
    return {"direction": s.get("direction"), "points": len(data), "value_lengths": sorted({len(d.get("value", [])) for d in data}),
            "qov_values": sorted({q for d in data for q in d.get("qov") or []}), "fields": merged_keys(data)}


@check("8_basic_energystore")
def _():
    if not METER:
        return {"skipped": "no metering point active during the whole last month"}
    mp = METER["meteringPoint"]
    h = {"X-Tenant": RC, "Content-Type": "application/json"}
    out = {"meter_direction": METER.get("direction")}
    r = basic.post(f"{APP}/energystore/query/{EC_ID}/metadata", headers=h, data="{}", timeout=120)
    meta = r.json() if r.ok else {}
    out["metadata"] = {"status": r.status_code, "entries": len(meta) if isinstance(meta, dict) else None,
                       "entry_fields": merged_keys([v for v in meta.values() if isinstance(v, dict)]) if isinstance(meta, dict) else None}
    body = {"ecId": EC_ID, "start": ms(FIRST), "end": ms(LAST, True), "cps": [{"meteringPoint": mp}]}
    r = basic.post(f"{APP}/energystore/query/rawdata", headers=h, json=body, params={"f": "agg(1d)"}, timeout=180)
    out["rawdata_month_agg_1d"] = {"status": r.status_code, **(series_shape(r.json(), mp) if r.ok else {}),
                                   "days_in_month": (LAST - FIRST).days + 1}
    one_day = {**body, "end": ms(FIRST, True)}
    r = basic.post(f"{APP}/energystore/query/rawdata", headers=h, json=one_day, timeout=180)
    out["rawdata_one_day_15min"] = {"status": r.status_code, **(series_shape(r.json(), mp) if r.ok else {})}
    r = basic.post(f"{APP}/energystore/query/rawdata", headers=h, json={**one_day, "format": "csv"}, timeout=180)
    lines = r.text.splitlines() if r.ok else []
    out["rawdata_csv"] = {"status": r.status_code, "content_type": r.headers.get("content-type"),
                          "lines": len(lines), "separator": ";" if lines and ";" in lines[0] else "," if lines else None,
                          "second_line": lines[1] if len(lines) > 1 else None}
    r = basic.post(f"{APP}/energystore/query/rawdata", json=one_day, timeout=60,
                   headers={"X-Tenant": RC, "tenant": TENANT})
    out["rawdata_with_both_headers"] = r.status_code
    return out


def eh():
    return {"Authorization": f"Bearer {tok()}", "X-Tenant": RC, "Content-Type": "application/json",
            "Accept": "application/json"}


@check("9_bearer_energystore")
def _():
    if not METER:
        return {"skipped": "no metering point active during the whole last month"}
    mp = METER["meteringPoint"]
    out = {}
    r = requests.post(f"{APP}/energystore/eeg/v2/{EC_ID}/raw", headers=eh(), params={"f": "agg(1d)"}, timeout=180,
                      json={"meters": [mp], "start": ms(FIRST), "end": ms(LAST, True)})
    out["v2_raw_month_agg_1d"] = {"status": r.status_code, **(series_shape(r.json(), mp) if r.ok else {})}
    r = requests.get(f"{APP}/energystore/eeg/{EC_ID}/lastRecordDate", headers=eh(), timeout=60)
    out["lastRecordDate"] = {"status": r.status_code, "body_type": type(r.json()).__name__ if r.ok else None}
    r = requests.post(f"{APP}/energystore/eeg/v2/{EC_ID}/summary", headers=eh(), timeout=180,
                      json={"type": "YM", "year": YEAR, "segment": MONTH})
    out["v2_summary_last_month"] = {"status": r.status_code, "shape": shape(r.json()) if r.ok else r.text[:150]}
    member = next((p for p in state.get("participants", []) for m in p.get("meters") or [] if m.get("meteringPoint") == mp), None)
    if member:
        m = next(m for m in member["meters"] if m["meteringPoint"] == mp)
        ps = m.get("participantState") or {}
        body = {"reportInterval": {"type": "YM", "year": YEAR, "segment": MONTH},
                "participants": [{"participantId": member["id"], "meters": [{
                    "meterId": mp, "meterDir": m["direction"],
                    "from": ms(date.fromisoformat(str(ps.get("activeSince"))[:10])),
                    "until": ms(date.fromisoformat(str(ps.get("inactiveSince"))[:10]))}]}]}
        r = requests.post(f"{APP}/energystore/eeg/v2/{EC_ID}/report", headers=eh(), json=body, timeout=180)
        out["v2_participant_report"] = {"status": r.status_code, "shape": shape(r.json()) if r.ok else r.text[:150]}
    r = requests.post(f"{APP}/energystore/eeg/v2/{EC_ID}/raw", timeout=60, json={"meters": [mp], "start": ms(FIRST), "end": ms(FIRST, True)},
                      headers={**eh(), "tenant": TENANT})
    out["v2_raw_with_both_headers"] = r.status_code
    return out


# --- Billing (GET only) ---------------------------------------------------------------------------------------------
@check("10_billing_reads")
def _():
    out = {}
    for name, path in [("settlementState", f"/cash/api/billingRuns/tenant/{TENANT}/settlementState"),
                       ("billingConfigs", f"/cash/api/billingConfigs/tenant/{TENANT}"),
                       ("documents_this_year", f"/cash/api/billingDocuments/tenant/{TENANT}/{date.today().year}"),
                       ("documents_last_year", f"/cash/api/billingDocuments/tenant/{TENANT}/{date.today().year - 1}"),
                       ("mailReports", f"/cash/api/billingRuns/tenant/{TENANT}/mailReports"),
                       ("joiningFeeState", f"/cash/api/billingDocuments/tenant/{TENANT}/joiningFeeState")]:
        r = bget(path)
        body = r.json() if r.ok and "json" in r.headers.get("content-type", "") else None
        item = {"status": r.status_code}
        if isinstance(body, list):
            item.update(count=len(body), fields=merged_keys([b for b in body if isinstance(b, dict)])[:40])
            state[name] = body
        elif isinstance(body, dict):
            item.update(fields=sorted(body)[:40])
        out[name] = item
    docs = state.get("documents_this_year") or state.get("documents_last_year") or []
    run_id = next((d.get("billingRunId") for d in docs if isinstance(d, dict) and d.get("billingRunId")), None)
    if run_id:
        for name, path in [("run", f"/cash/api/billingRuns/{run_id}"),
                           ("run_participantAmounts", f"/cash/api/billingRuns/{run_id}/participantAmounts")]:
            r = bget(path)
            body = r.json() if r.ok else None
            out[name] = {"status": r.status_code, "fields": (sorted(body) if isinstance(body, dict) else
                         merged_keys([b for b in body if isinstance(b, dict)]) if isinstance(body, list) else None)}
            if name == "run" and isinstance(body, dict):
                out[name].update(runStatus=body.get("runStatus"), clearingPeriodIdentifier=body.get("clearingPeriodIdentifier"))
    return out


# --- eegf_read.py commands ------------------------------------------------------------------------------------------
def run_cmd(cmd, bearer_mode, **kw):
    args = types.SimpleNamespace(bearer=bearer_mode, app=APP, tenant=TENANT, user=USER, password=PASS, ec_id=EC_ID,
                                 rc_nr=None, json=False, no_emails=False, **kw)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cmd(eegf_read.Api(args), args)
    lines = buf.getvalue().strip().splitlines()
    return {"ok": True, "output_lines": len(lines),
            "email_column": bool(lines) and "E-mail" in lines[0],
            "email_note": next((l[:60] for l in lines if l.startswith("E-mail addresses not shown")), None)}


@check("11_eegf_read_commands")
def _():
    out = {}
    number = next((p.get("participantNumber") for p in state.get("master", []) if p.get("participantNumber")), None)
    for label, fn in [
        ("members_basic", lambda: run_cmd(eegf_read.cmd_members, False)),
        ("members_bearer", lambda: run_cmd(eegf_read.cmd_members, True)),
        ("meters_basic", lambda: run_cmd(eegf_read.cmd_meters, False, member=number)),
        ("meters_bearer", lambda: run_cmd(eegf_read.cmd_meters, True, member=number)),
        ("energy_basic", lambda: run_cmd(eegf_read.cmd_energy, False, metering_point=METER["meteringPoint"],
                                         date_from=FIRST.isoformat(), date_to=LAST.isoformat(), agg="1d", csv=None)),
        ("energy_bearer", lambda: run_cmd(eegf_read.cmd_energy, True, metering_point=METER["meteringPoint"],
                                          date_from=FIRST.isoformat(), date_to=LAST.isoformat(), agg="1d", csv=None)),
    ]:
        try:
            out[label] = fn()
        except Exception as e:
            out[label] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:150]}"}
    return out


# --- logout ---------------------------------------------------------------------------------------------------------
@check("12_logout")
def _():
    rt = PROVIDER._refresh_token
    confirmed = PROVIDER.logout()
    r = requests.post(eegf_auth.TOKEN_URL, timeout=30, data={
        "grant_type": "refresh_token", "client_id": eegf_auth.CLIENT_ID, "refresh_token": rt})
    return {"logout_confirmed": confirmed, "refresh_after_logout": r.status_code,
            "refresh_error": r.json().get("error") if not r.ok else None}


# --- report ---------------------------------------------------------------------------------------------------------
text = json.dumps(report, indent=1, ensure_ascii=False)
for secret in filter(None, [TENANT, RC, USER, EC_ID, METER and METER.get("meteringPoint")]):
    text = text.replace(secret, "<hidden>")       # last safety net: no IDs in the report
with open("verify_report.json", "w") as f:
    f.write(text)
print(text)
print("\nSaved to verify_report.json. Please check it before sharing.")
