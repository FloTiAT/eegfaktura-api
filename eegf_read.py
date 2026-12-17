#!/usr/bin/env python3
"""
Read-only examples for the eegfaktura API (eegfaktura.at): list members, list the metering points of a member,
fetch the energy data of a metering point. Nothing is changed and nothing is sent to the grid operator.

Commands
  python3 eegf_read.py members                         # all members, with e-mail addresses (see below)
  python3 eegf_read.py meters 042                      # metering points of a member (number, UUID, e-mail or name)
  python3 eegf_read.py community                       # community id (AT00…), RC number, name
  python3 eegf_read.py energy AT003...123456 --from 2026-11-01 --to 2026-11-30
        [--agg 1d]          sums per hour/day/week/month: 1h, 1d, 1w, 1m (default: 15-minute values)
        [--csv out.csv]     also write the values to a CSV file
        consumer: adds purchased from EVU (G01-G03) and REC coverage % (G03/G01); producer: sold to EEG (G01-P01) and REC feed-in % (sold/G01)
  add --json to any command for the raw API answer

Login: one EEG_ADMIN user and password for everything (see README.md, sections 2 and 3).
  Basic (default)    the official "external API":
                       members/meters -> GET /api/master/masterdata (no e-mail, phone, address, bank data or UUID)
                       energy         -> POST /energystore/query/rawdata; it needs the community id: EEGF_EC_ID,
                                         or read once from GET /api/eeg with a Bearer login (same user/password)
                     The e-mail addresses are added from GET /api/participant with a Bearer token, which
                     eegf_auth.py gets by logging in with the same user and password like the web app.
                     --no-emails skips that; a copied browser token (EEGF_TOKEN) is used instead if set.
  --bearer           everything through the web app's routes (/api/participant, /api/eeg, energystore v2):
                     full member data, and the community id is read automatically.

Settings: each value is taken from the first place that has it
  1. command line   --tenant, --user, --password, --ec-id, --rc-nr, --app
  2. environment    EEGF_TENANT, EEGF_USER, EEGF_PASS, EEGF_EC_ID, EEGF_RC_NR, EEGF_APP
  3. SETTINGS block below in this file
  A missing password is asked for at the prompt (not shown on screen).
  EEGF_EC_ID = community id ("AT00…") for energy data with Basic auth; if missing, it is read with a Bearer
               login (same user/password), which costs one extra login per run;
  EEGF_RC_NR only if your RC number differs from the tenant (GEA sub-communities).
"""
import argparse
import csv
import json
import os
import sys
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import requests  # pip install requests

# --- SETTINGS: fill in to avoid typing them every time (command line and environment variables win) ------------
SETTINGS = {
    "EEGF_APP":    "https://eegfaktura.at",
    "EEGF_TENANT": "",      # your tenant, usually the RC number, e.g. "RC100123"
    "EEGF_USER":   "",      # eegfaktura login of an EEG_ADMIN user (without two-factor authentication)
    "EEGF_PASS":   "",      # leave empty to be asked at the prompt; if you fill it in, protect this file
    "EEGF_EC_ID":  "",      # community id ("AT00…") for energy data with Basic auth; empty: read via Bearer
    "EEGF_RC_NR":  "",      # only if the RC number differs from the tenant (GEA sub-communities)
}
# -----------------------------------------------------------------------------------------------------------------

VIENNA = ZoneInfo("Europe/Vienna")
CONSUMER_COLUMNS = ["consumption_G01", "allocation_G02", "utilization_G03"]   # kWh per interval
PRODUCER_COLUMNS = ["production_G01", "surplus_P01"]
# computed from them (see README section 2.3): consumer purchased from EVU = G01 - G03, REC coverage = G03 / G01;
# producer sold to EEG = G01 - P01, REC feed-in share = sold / G01


def percent(part: float, whole: float) -> str:
    return f"{100 * part / whole:.1f}" if whole > 0 else ""


def computed(values: list, producer: bool) -> list:
    """Derived values for one row (or the totals): producer [sold to EEG, feed-in %],
    consumer [purchased from EVU, coverage %]."""
    if producer:
        sold = values[0] - values[1]
        return [f"{sold:.3f}", percent(sold, values[0])]
    return [f"{values[0] - values[2]:.3f}", percent(values[2], values[0])]


class EegFakturaError(Exception):
    pass


def setting(name: str, cli_value=None, required=False, secret=False, label=None) -> str:
    """Command line, then environment, then SETTINGS; a missing secret is asked for at the prompt."""
    value = cli_value or os.environ.get(name) or SETTINGS.get(name) or ""
    if not value and secret and sys.stdin.isatty():
        import getpass
        value = getpass.getpass(f"{label or name}: ")
    if not value and required:
        raise EegFakturaError(f"{label or name} is not set: use the command line option, the environment variable "
                              f"{name}, or the SETTINGS block in {os.path.basename(__file__)}.")
    return value


# --- API access ----------------------------------------------------------------------------------------------------

class Api:
    def __init__(self, args):
        self.app = setting("EEGF_APP", args.app, required=True, label="App URL").rstrip("/")
        self.tenant = setting("EEGF_TENANT", args.tenant, required=True, label="Tenant")
        self.ec_id = setting("EEGF_EC_ID", args.ec_id)
        self.rc_nr_set = setting("EEGF_RC_NR", args.rc_nr)
        self.rc_nr = self.rc_nr_set or self.tenant
        self.basic = not args.bearer
        self.s = requests.Session()
        self.s.headers["Accept"] = "application/json"
        self._provider = None
        if self.basic:
            self.user = setting("EEGF_USER", args.user, required=True, label="User")
            self.password = setting("EEGF_PASS", args.password, required=True, secret=True,
                                    label=f"Password for {self.user}")
            # requests encodes standard base64 (RFC 7617), which is what both services expect
            self.s.auth = (self.user, self.password)
            self.s.headers["X-Tenant"] = self.tenant
        else:
            # Bearer: logs in with user/password if set (eegf_auth.py), else refresh token file or EEGF_TOKEN
            self.user = setting("EEGF_USER", args.user)
            self.password = setting("EEGF_PASS", args.password)
            from eegf_auth import BearerAuth
            self.s.auth = BearerAuth(self.token_provider())
            self.s.headers["tenant"] = self.tenant
        self._eeg = None

    def _call(self, method, url, headers=None, **kw):
        r = self.s.request(method, url, headers=headers, timeout=180, **kw)
        if r.status_code in (401, 403):
            hint = ("check user/password, the EEG_ADMIN group and the tenant" if self.basic else
                    "check the token, the EEG_ADMIN group and the tenant")
            raise EegFakturaError(f"{r.status_code} for {url}: {hint}. {r.text.strip()[:200]}")
        if not r.ok:
            raise EegFakturaError(f"{method} {url} -> {r.status_code}: {r.text.strip()[:300]}")
        return r.json()

    def token_provider(self):
        """One TokenProvider per run: logs in with the same user/password as Basic auth (eegf_auth.py)."""
        if self._provider is None:
            from eegf_auth import TokenProvider
            self._provider = TokenProvider(username=self.user or None, password=self.password or None)
        return self._provider

    def bearer_get(self, path: str, what: str):
        """GET a web app route with a Bearer token, from Basic mode. The token comes from a login with the same
        user/password (eegf_auth.py), or from EEGF_TOKEN / the refresh token file."""
        from eegf_auth import BearerAuth
        provider = self.token_provider()
        provider.token()  # fails early with a clear AuthError when there is no token
        r = requests.get(f"{self.app}{path}", timeout=180, auth=BearerAuth(provider),
                         headers={"tenant": self.tenant, "Accept": "application/json"})
        if r.status_code in (401, 403):
            raise EegFakturaError(f"{r.status_code} reading {what}: check the token, the EEG_ADMIN group "
                                  f"and the tenant.")
        r.raise_for_status()
        return r.json()

    def bearer_emails(self) -> dict:
        """E-mail per participant number from GET /api/participant (Basic mode only: the master data API has
        no e-mail addresses)."""
        return {str(p.get("participantNumber") or ""): (p.get("contact") or {}).get("email") or ""
                for p in self.bearer_get("/api/participant", "e-mail addresses") if p.get("participantNumber")}

    def eeg(self):
        """Community id and RC number for the energy data.
        Basic: EEGF_EC_ID if set; otherwise read once from GET /api/eeg with a Bearer token (same user/password).
        Bearer: always from GET /api/eeg."""
        if self._eeg is None:
            if self.basic and self.ec_id:
                self._eeg = {"communityId": self.ec_id, "rcNumber": self.rc_nr}
            elif self.basic:
                try:
                    eeg = self.bearer_get("/api/eeg", "the community id")
                except Exception as e:  # login refused, 2FA, network error, no token
                    raise EegFakturaError(
                        f"Energy data with Basic auth needs the community id (AT00…), and reading it with a "
                        f"Bearer token failed: {e}\nSet it with --ec-id, EEGF_EC_ID or the SETTINGS block "
                        f"(eegf_read.py community shows it once a Bearer login works).") from None
                self._eeg = {"communityId": eeg.get("communityId"), "rcNumber": self.rc_nr_set or
                             eeg.get("rcNumber") or self.tenant}
                print(f"Community id {self._eeg['communityId']} read via Bearer. Set EEGF_EC_ID to it to skip "
                      f"this login next time.", file=sys.stderr)
            else:
                self._eeg = self._call("GET", f"{self.app}/api/eeg")
                if self.rc_nr_set:
                    self._eeg = {**self._eeg, "rcNumber": self.rc_nr_set}
        return self._eeg

    def members(self):
        """All members with their metering points, normalized to one shape for both login ways."""
        if self.basic:
            raw = self._call("GET", f"{self.app}/api/master/masterdata")
            return raw, [{
                "id": None,
                "number": p.get("participantNumber"),
                "name": " ".join(x for x in (p.get("titleBefore"), p.get("firstname"), p.get("lastname"),
                                             p.get("titleAfter")) if x),
                "email": None,
                "status": p.get("status"),
                "since": (p.get("participantSince") or "")[:10],
                "meters": [{
                    "meteringPoint": m.get("meteringPoint"),
                    "direction": m.get("direction"),
                    "status": m.get("status"),
                    "partFact": m.get("partFact"),
                    "activeSince": (m.get("activeSince") or "")[:10],
                    "inactiveSince": (m.get("inactiveSince") or "")[:10],
                    "equipment": m.get("equipmentName"),
                    "gridOperator": m.get("gridOperatorName") or m.get("gridOperatorId"),
                } for m in p.get("meters") or []],
            } for p in raw]

        raw = self._call("GET", f"{self.app}/api/participant")
        return raw, [{
            "id": p.get("id"),
            "number": p.get("participantNumber"),
            "name": " ".join(x for x in (p.get("titleBefore"), p.get("firstname"), p.get("lastname"),
                                         p.get("titleAfter")) if x),
            "email": (p.get("contact") or {}).get("email"),
            "status": p.get("status"),
            "since": str(p.get("participantSince") or "")[:10],
            "meters": [{
                "meteringPoint": m.get("meteringPoint"),
                "direction": m.get("direction"),
                "status": m.get("status"),
                "processState": m.get("processState"),
                "partFact": m.get("partFact"),
                "activeSince": str((m.get("participantState") or {}).get("activeSince") or "")[:10],
                "inactiveSince": str((m.get("participantState") or {}).get("inactiveSince") or "")[:10],
                "gaps": (m.get("participantState") or {}).get("gaps") or [],
                "equipment": m.get("equipmentName"),
                "gridOperator": m.get("gridOperatorName") or m.get("gridOperatorId"),
            } for m in p.get("meters") or []],
        } for p in raw]

    def raw_energy(self, metering_point: str, start_ms: int, end_ms: int, agg: str | None):
        eeg = self.eeg()
        ec_id, rc_nr = eeg["communityId"], eeg["rcNumber"]
        params = {"f": f"agg({agg})"} if agg else None
        # energystore checks the RC number, not the tenant; it reads "tenant" before "X-Tenant", so drop the
        # session's "tenant" header for these calls (None removes it in requests)
        energy_headers = {"X-Tenant": rc_nr, "tenant": None}
        if self.basic:
            return self._call("POST", f"{self.app}/energystore/query/rawdata", params=params, headers=energy_headers,
                              json={"ecId": ec_id, "start": start_ms, "end": end_ms,
                                    "cps": [{"meteringPoint": metering_point}]})
        return self._call("POST", f"{self.app}/energystore/eeg/v2/{ec_id}/raw", params=params, headers=energy_headers,
                          json={"meters": [metering_point], "start": start_ms, "end": end_ms})


# --- e-mail addresses ----------------------------------------------------------------------------------------

def add_emails(api, args, members):
    """Basic mode: fill in p["email"] from GET /api/participant (Bearer login with the same user/password).
    Returns a note for the user, or None. If that fails the e-mails stay None and the column is hidden."""
    if not api.basic or getattr(args, "no_emails", False):
        return None
    try:
        emails = api.bearer_emails()
    except Exception as e:  # login refused, page changed, network error: show the list without e-mails
        return (f"E-mail addresses not shown: {e}\n"
                f"Fallback: copy an access token from the browser into EEGF_TOKEN (see eegf_auth.py), "
                f"or use --no-emails.")
    for p in members:
        p["email"] = emails.get(str(p["number"] or ""), "")
    missing = sum(1 for p in members if not p["email"])
    return f"{missing} member(s) without an e-mail address (or without a participant number)." if missing else None


# --- helpers -------------------------------------------------------------------------------------------------------

def find_member(members, key: str):
    k = key.strip().lower()
    exact = [p for p in members if k in {str(p["number"] or "").lower(), str(p["id"] or "").lower(),
                                         *(e.strip().lower() for e in str(p["email"] or "").split(";"))}]
    if exact:
        return exact[0]
    by_name = [p for p in members if k in p["name"].lower()]
    if len(by_name) == 1:
        return by_name[0]
    if not by_name:
        raise EegFakturaError(f"No member matches {key!r}.")
    raise EegFakturaError(f"{key!r} matches several members: " +
                          ", ".join(f"{p['number']} {p['name']}" for p in by_name[:10]))


def local_ms(day: date, end_of_day=False) -> int:
    t = time.max if end_of_day else time.min
    return int(datetime.combine(day, t, tzinfo=VIENNA).timestamp() * 1000)


def print_table(rows, headers):
    widths = [max(len(str(h)), *(len(str(r[i])) for r in rows)) if rows else len(str(h))
              for i, h in enumerate(headers)]
    print("  ".join(str(h).ljust(w) for h, w in zip(headers, widths)))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print("  ".join(str(v).ljust(w) for v, w in zip(r, widths)))


# --- commands ------------------------------------------------------------------------------------------------------

def cmd_members(api: Api, args):
    raw, members = api.members()
    if args.json:
        print(json.dumps(raw, indent=2, ensure_ascii=False))
        return
    members.sort(key=lambda p: (str(p["number"] or "").zfill(10), p["name"]))

    # Basic mode: the master data API has no e-mail addresses -> export file, else Bearer token
    email_note = add_emails(api, args, members)
    show_email = any(p["email"] is not None for p in members)

    rows, headers = [], ["No.", "Name", "Status", "Member since", "Active MPs", "All MPs"]
    for p in members:
        row = [p["number"] or "", p["name"], p["status"] or "", p["since"],
               sum(1 for m in p["meters"] if m["status"] == "ACTIVE"), len(p["meters"])]
        if show_email:
            row.insert(4, p["email"] or "")
        rows.append(row)
    if show_email:
        headers.insert(4, "E-mail")
    print_table(rows, headers)
    print(f"\n{len(members)} members, "
          f"{sum(1 for p in members if p['status'] == 'ACTIVE')} active")
    if email_note:
        print(email_note)


def cmd_meters(api: Api, args):
    raw, members = api.members()
    if api.basic and "@" in args.member:
        add_emails(api, args, members)   # master data has no e-mail addresses: look them up to find the member
    member = find_member(members, args.member)
    if args.json:
        key = "id" if member["id"] else "participantNumber"
        value = member["id"] or member["number"]
        print(json.dumps(next(p for p in raw if p.get(key) == value).get("meters"), indent=2, ensure_ascii=False))
        return
    print(f"Member {member['number']} {member['name']} ({member['status']})"
          + (f", id {member['id']}" if member["id"] else "") + "\n")
    rows = []
    for m in member["meters"]:
        gaps = ", ".join(f"{g['from']}–{g['to']}" for g in m.get("gaps") or [])
        until = "" if m["inactiveSince"].startswith(("2999", "9999")) else m["inactiveSince"]
        rows.append((m["meteringPoint"], m["direction"], m["status"] or "", m.get("processState") or "",
                     m["partFact"], m["activeSince"], until, m["equipment"] or "", gaps))
    print_table(rows, ["Metering point", "Direction", "Status", "Process", "Factor %", "Active since",
                       "Inactive since", "Equipment", "Supply gaps"])


def cmd_community(api: Api, args):
    eeg = api.bearer_get("/api/eeg", "the community") if api.basic else api._call("GET", f"{api.app}/api/eeg")
    if args.json:
        print(json.dumps(eeg, indent=2, ensure_ascii=False))
        return
    for label, key in (("Name", "name"), ("Community id (EEGF_EC_ID)", "communityId"),
                       ("RC number", "rcNumber"), ("Settlement interval", "settlementInterval")):
        print(f"{label + ':':28}{eeg.get(key) or ''}")


def cmd_energy(api: Api, args):
    start, end = date.fromisoformat(args.date_from), date.fromisoformat(args.date_to)
    if end < start:
        raise EegFakturaError("--to is before --from.")
    mp = args.metering_point.strip().upper()
    result = api.raw_energy(mp, local_ms(start), local_ms(end, end_of_day=True), args.agg)
    if args.json:
        print(json.dumps(result, indent=2))
        return

    series = result.get(mp)
    if not series or not series.get("data"):
        print(f"No energy data for {mp} between {start} and {end}. "
              f"(Is it active in that period, and has the grid operator delivered the data yet?)")
        return
    data = series["data"]
    producer = len(data[0]["value"]) == 2
    columns = PRODUCER_COLUMNS if producer else CONSUMER_COLUMNS
    extra = ["sold_to_EEG", "REC_feed_in_%"] if producer else ["purchased_from_EVU", "REC_coverage_%"]
    rows = []
    for d in data:
        ts = datetime.fromtimestamp(d["ts"] / 1000, VIENNA).strftime("%Y-%m-%d %H:%M")
        rows.append((ts, *(f"{v:.3f}" for v in d["value"]), *computed(d["value"], producer),
                     ",".join(str(q) for q in d.get("qov") or [])))
    headers = ["Time (Vienna)", *columns, *extra, "Quality"]

    shown = rows if len(rows) <= 60 else rows[:30] + [("...",) * len(headers)] + rows[-30:]
    print(f"{mp} ({series.get('direction')}), {start} – {end}, "
          f"{'sum per ' + args.agg if args.agg else '15-minute values'} in kWh\n")
    print_table(shown, headers)

    totals = [sum(d["value"][i] for d in data) for i in range(len(columns))]
    print("\nTotals: " + ", ".join(f"{c} {t:.3f} kWh" for c, t in zip(columns, totals)))
    derived = computed(totals, producer)
    if producer:
        print(f"Sold to EEG: {derived[0]} kWh, REC feed-in share: {derived[1] or '–'} % (of production)")
    else:
        print(f"Purchased from EVU: {derived[0]} kWh, REC coverage rate: {derived[1] or '–'} % (of consumption)")
    worst = max((q for d in data for q in d.get("qov") or [] if q), default=0)
    if worst >= 2:
        print(f"Note: some values have quality L{worst} (estimated/replacement values), not only L1 (measured).")

    if args.csv:
        with open(args.csv, "w", newline="") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(headers)
            w.writerows(rows)
        print(f"Written to {args.csv}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bearer", action="store_true",
                    help="use a Bearer token (eegf_auth.py) instead of Basic auth: full member data")
    ap.add_argument("--app", help="API host (EEGF_APP), default https://eegfaktura.at")
    ap.add_argument("--tenant", help="tenant, usually the RC number (EEGF_TENANT)")
    ap.add_argument("--user", help="eegfaktura user for Basic auth (EEGF_USER)")
    ap.add_argument("--password", help="password (EEGF_PASS); better leave it out and type it at the prompt")
    ap.add_argument("--ec-id", help="community id AT00… (EEGF_EC_ID), for energy data with Basic auth; "
                                       "if missing it is read via a Bearer login")
    ap.add_argument("--rc-nr", help="RC number if it differs from the tenant (EEGF_RC_NR)")
    ap.add_argument("--json", action="store_true", help="print the raw API answer")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("members", help="list all members")
    p.add_argument("--no-emails", action="store_true",
                   help="Basic mode: do not add e-mail addresses (saves the Bearer login)")
    p = sub.add_parser("meters", help="list the metering points of a member")
    p.add_argument("member", help="participant number, UUID, e-mail or (part of the) name")
    sub.add_parser("community", help="community id, RC number and name (GET /api/eeg, Bearer)")
    p = sub.add_parser("energy", help="energy data of a metering point")
    p.add_argument("metering_point")
    p.add_argument("--from", dest="date_from", required=True, help="first day, YYYY-MM-DD")
    p.add_argument("--to", dest="date_to", required=True, help="last day (included), YYYY-MM-DD")
    p.add_argument("--agg", choices=["1h", "1d", "1w", "1m"], help="sum per hour/day/week/month")
    p.add_argument("--csv", help="also write the values to this CSV file")
    args = ap.parse_args()

    api = Api(args)
    {"members": cmd_members, "meters": cmd_meters, "community": cmd_community,
     "energy": cmd_energy}[args.cmd](api, args)


if __name__ == "__main__":
    try:
        main()
    except EegFakturaError as e:
        sys.exit(f"Error: {e}")
    except KeyError as e:
        sys.exit(f"Missing environment variable {e}")
    except Exception as e:  # AuthError from eegf_auth and network errors
        if type(e).__name__ == "AuthError" or isinstance(e, requests.RequestException):
            sys.exit(f"Error: {e}")
        raise
