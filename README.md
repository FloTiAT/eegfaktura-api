# eegfaktura.at API – verified facts

Unofficial notes on the API of the SaaS version of [eegfaktura](https://github.com/eegfaktura) at
https://eegfaktura.at. Not affiliated with VFEEG or the eegfaktura project.

**Everything in this document was tested on eegfaktura.at on 2026-12-17**, with an account in the Keycloak
groups `EEG_ADMIN` and `EEG_OWNER` of one online energy community. Login behaviour that needs no account was
also checked directly. Anything known only from the source code or from other documentation is left out. Apart
from the four Basic auth routes (section 2), these are the internal routes of the web app: they are not a
published, versioned API and may change with any release.

Only reading was tested. Nothing in this document creates, changes or sends data.

## Contents

1. [Hosts and login server](#1-hosts-and-login-server)
2. [Basic auth: the external API](#2-basic-auth-the-external-api)
3. [Bearer token: logging in without a browser](#3-bearer-token-logging-in-without-a-browser)
4. [Members (Bearer)](#4-members-bearer)
5. [Community, tariffs and other reads (Bearer)](#5-community-tariffs-and-other-reads-bearer)
6. [Energy data and reports](#6-energy-data-and-reports)
7. [Billing, read only (Bearer)](#7-billing-read-only-bearer)
8. [Status codes](#8-status-codes)
9. [Not verified](#9-not-verified)
10. [Scripts in this repository](#10-scripts-in-this-repository)
11. [License and contributors](#11-license-and-contributors)

---

## 1. Hosts and login server

| | Value |
|---|---|
| App and API | `https://eegfaktura.at` |
| Keycloak | `https://login.eegfaktura.at`, realm `EEGFaktura` |
| Token endpoint | `https://login.eegfaktura.at/realms/EEGFaktura/protocol/openid-connect/token` |
| Web app client | `at.ourproject.vfeeg.app` (public client, no secret) |

The web app reads these values from `https://eegfaktura.at/config/keycloak-config.json`.

What Keycloak accepts:

| Request | Answer |
|---|---|
| Password grant, client `at.ourproject.vfeeg.app` | refused: "Client not allowed for direct access grants" |
| Password grant, client `at.ourproject.vfeeg.admin` | refused, same message |
| Password grant, client `at.ourproject.vfeeg.api` | refused: "Invalid client or Invalid client credentials" (needs a secret only the operator has) |
| `client_credentials`, client `at.ourproject.vfeeg.app` | refused: "Public client not allowed to retrieve service account" |
| Authorization code with PKCE, client `at.ourproject.vfeeg.app` | **works** (section 3) |
| `refresh_token`, client `at.ourproject.vfeeg.app` | **works** (section 3.2) |

There is no service account and no direct username/password → token request for API users.

---

## 2. Basic auth: the external API

Four routes accept `Authorization: Basic base64(user:password)` of an `EEG_ADMIN` user, with header `X-Tenant`.
Three of them were tested: they only read data. The fourth, `POST /api/master/updatepartfact`, sends a change
to the grid operator and was not tested.

```bash
EEGF_USER='api-user' # eegfaktura user; curl asks for the password
TENANT=RC100123      # tenant of the community, usually its RC number
EC_ID=AT00300000000RC100123000000000000   # community id, 33 characters (GET /api/eeg, section 5)
curl -s -u "$EEGF_USER" -H "X-Tenant: $TENANT" https://eegfaktura.at/api/master/masterdata
```

### 2.1 `GET /api/master/masterdata`

All members of the tenant with their metering points (same number of members as `GET /api/participant`).

```json
[{
  "participantNumber": "042", "firstname": "…", "lastname": "…", "titleBefore": "", "titleAfter": "",
  "participantSince": "2025-01-01T00:00:00+01:00", "status": "ACTIVE",
  "meters": [{
    "meteringPoint": "AT003…", "direction": "CONSUMPTION", "status": "ACTIVE", "partFact": 100,
    "registeredSince": "2025-01-15", "activeSince": "2025-02-01T00:00:00+01:00",
    "inactiveSince": "2999-12-31T00:00:00+01:00", "consentId": "…",
    "gridOperatorId": "…", "gridOperatorName": "…",
    "allocationFactor": 0, "activationMode": "", "processState": "", "transformer": "",
    "equipmentName": "", "equipmentNumber": "", "inverterid": ""
  }]
}]
```
- These are all the fields. **No e-mail address**, phone, address, bank data, tariff or member UUID: use
  `GET /api/participant` (section 4) for those.
- No `null` values: empty text is `""`, empty numbers `0`.
- Timestamps carry the UTC offset; `registeredSince` is a plain date. An open end is a date far in the future.
- Always empty in the tested community: `activationMode`, `processState`, `transformer`, `allocationFactor` (0),
  `equipmentName`, `equipmentNumber`, `inverterid`.
- Values seen: member `status` `ACTIVE`; metering point `status` `ACTIVE`, `INIT`; `direction` `CONSUMPTION`,
  `GENERATION`.

### 2.2 `POST /energystore/query/{ecId}/metadata`

```bash
curl -s -u "$EEGF_USER" -H "X-Tenant: $TENANT" -X POST -d '{}' \
  "https://eegfaktura.at/energystore/query/$EC_ID/metadata"
# → {"AT003…": {"periodBegin": <ms>, "periodEnd": <ms>}, …}
```
One entry per metering point that has energy data; metering points still in status `INIT` had none.

### 2.3 `POST /energystore/query/rawdata`

```bash
# one value per day for November 2025 (start and end in milliseconds, Vienna time)
curl -s -u "$EEGF_USER" -H "X-Tenant: $TENANT" -H "Content-Type: application/json" \
  -d '{"ecId": "'$EC_ID'", "start": 1761951600000, "end": 1764543599999,
       "cps": [{"meteringPoint": "AT003…"}]}' \
  "https://eegfaktura.at/energystore/query/rawdata?f=agg(1d)"
```
```json
{"AT003…": {"direction": "CONSUMPTION",
            "data": [{"ts": 1761951600000, "value": [0.0, 0.0, 0.0], "qov": [1, 1, 1]}]}}
```
- `start` and `end` in milliseconds; local midnight (Europe/Vienna) for whole days.
- Without `?f=`: 15-minute values, 96 per day. `?f=agg(1d)`: one value per day (30 for a 30-day month).
- A consumer metering point has 3 values per point, a producer 2; `qov` has one entry per value (`1` in all tested data).
  `qov` is the data quality (`1` = measured).
- The values, in kWh, in this order (names as in the grid operators' energy data; `eegf_read.py` uses the
  column names in the last column):

  | Direction | Index | Code | Meaning | `eegf_read.py` column |
  |---|---|---|---|---|
  | `CONSUMPTION` | 0 | G.01 | Gesamtverbrauch lt. Messung (bei Teilnahme gem. Erzeugung): total consumption measured | `consumption_G01` |
  | `CONSUMPTION` | 1 | G.02 | Anteil gemeinschaftliche Erzeugung: share of the community's production allocated to this point | `allocation_G02` |
  | `CONSUMPTION` | 2 | G.03 | Eigendeckung gemeinschaftliche Erzeugung: part of the consumption covered by the community | `utilization_G03` |
  | `GENERATION` | 0 | G.01 | Gesamte gemeinschaftliche Erzeugung: total production | `production_G01` |
  | `GENERATION` | 1 | P.01 | Gesamt/Überschusserzeugung, Gemeinschaftsüberschuss: production the community did not take | `surplus_P01` |

- Derived values (computed by `eegf_read.py`, not sent by the API):

  | Direction | Value | Formula |
  |---|---|---|
  | `CONSUMPTION` | Purchased from EVU (kWh) | G.01 − G.03 |
  | `CONSUMPTION` | REC coverage rate (%) | G.03 / G.01 × 100 |
  | `GENERATION` | Sold to EEG (kWh) | G.01 − P.01 |
  | `GENERATION` | REC feed-in share (%) | (G.01 − P.01) / G.01 × 100 |

  For a period, compute the rates from the sums, not as the average of the per-interval rates.
- `"format": "csv"` in the body returns `text/csv`, comma-separated: 3 header lines, then one line per time. Each
  value has its own column (3 per consumer), and a header line repeats the metering point ID per column.

---

## 3. Bearer token: logging in without a browser

All other routes need `Authorization: Bearer <access token>`. A script can get the token with the web app's
normal login flow (authorization code with PKCE) and the user's own username and password. This works only
for a user without two-factor authentication.

### 3.1 Login

1. Create a random `code_verifier` and `code_challenge = base64url(SHA-256(code_verifier))` without padding.
2. `GET https://login.eegfaktura.at/realms/EEGFaktura/protocol/openid-connect/auth` with
   `client_id=at.ourproject.vfeeg.app`, `redirect_uri=https://eegfaktura.at/`, `response_type=code`,
   `scope=openid`, a random `state` and `nonce`, `code_challenge` and `code_challenge_method=S256`.
   → `200` with Keycloak's login page: form `kc-form-login`, fields `username`, `password`, `credentialId`,
   `rememberMe`, plus session cookies.
3. `POST` `username`, `password` and an empty `credentialId` to the form's `action` URL (HTML-unescape `&amp;`),
   with the cookies and **without following redirects**.
4. Success: a `302` redirect to `https://eegfaktura.at/?state=…&session_state=…&code=…`. Check `state`, take
   `code`. The page itself is never opened.
5. `POST` to the token endpoint: `grant_type=authorization_code`, `code`, the same `redirect_uri`,
   `client_id=at.ourproject.vfeeg.app`, `code_verifier`.
   → `access_token`, `refresh_token`, `id_token`, `expires_in`, `refresh_expires_in`, `token_type`, `scope`,
   `session_state`, `not-before-policy`.

The whole login took 0.4 s. Behaviour seen:
- Only a `redirect_uri` on eegfaktura.at is accepted; another host gets `400` "Ungültiger Parameter: redirect_uri".
- A wrong username or password returns the login page again (no redirect) with the text
  "Ungültiger Benutzername oder Passwort." Do not retry automatically: repeated failed logins can lock the user.

`eegf_auth.py` in this repository implements these steps (section 10).

### 3.2 Lifetimes and renewal

| | Value |
|---|---|
| Access token | **60 seconds** (`expires_in` 60, `exp − iat` = 60) |
| Refresh token | **365 days** (`refresh_expires_in` 31536000), at login and after every refresh |

Renew the access token with the refresh token:
```bash
curl -s https://login.eegfaktura.at/realms/EEGFaktura/protocol/openid-connect/token \
  -d grant_type=refresh_token -d client_id=at.ourproject.vfeeg.app -d "refresh_token=$REFRESH_TOKEN"
```
- Every refresh returns a new refresh token. The previous one was still accepted afterwards.
- Keycloak reports the shorter of the idle limit and the remaining session length as `refresh_expires_in`, so
  a session on eegfaktura.at lasts at least a year unless it is logged out.
- Consequence: a refresh token is a long-lived credential with full admin rights. Store it like a password.
  Every login opens a new session, so log it out when done (3.3).

### 3.3 Logout

```bash
curl -s -o /dev/null -w '%{http_code}\n' \
  https://login.eegfaktura.at/realms/EEGFaktura/protocol/openid-connect/logout \
  -d client_id=at.ourproject.vfeeg.app -d "refresh_token=$REFRESH_TOKEN"
```
- Ends the session the refresh token belongs to. Afterwards a refresh with that token is refused (`400`,
  `invalid_grant`).
- An invalid refresh token gets `400` "Invalid refresh token". A request without `refresh_token` only returns
  Keycloak's "Abmelden" confirmation page.
- A refresh token copied from a browser (3.5) belongs to that browser's session: don't log it out unless you
  want to end that session.

### 3.4 Token contents

Claims of the access token: `access_groups` (e.g. `/EEG_ADMIN`), `tenant` (a list of tenants),
`preferred_username`, `email`, `name`, `given_name`, `family_name`, `sid`, `auth_time`, `realm_access`,
`resource_access`, `scope`, `aud`, `azp`, `iss`, `sub`, `jti`, `typ`, `iat`, `exp`. The payload is only base64:
anyone with the token can read the name and e-mail address in it.

### 3.5 Fallback: copying a token from the browser

For example for users with two-factor authentication. Log in at https://eegfaktura.at, open the developer
tools (F12) → Console and run one of these lines; the complete token is then in the clipboard:
```js
copy(JSON.parse(sessionStorage.getItem(Object.keys(sessionStorage).find(k => k.startsWith("oidc.user:")))).access_token)
copy(JSON.parse(sessionStorage.getItem(Object.keys(sessionStorage).find(k => k.startsWith("oidc.user:")))).refresh_token)
```
- **Access token:** valid 60 seconds, for one quick run.
- **Refresh token:** a token of the web app's client (`azp` `at.ourproject.vfeeg.app`, `typ` `Refresh`) with the
  same lifetime as after a scripted login: **365 days**. It can be renewed exactly as in 3.2; the renewed token
  belongs to the same session as the browser (`session_state` equals the copied token's `sid`). After renewing
  it from a script, the web app in the browser kept working without a new login.

Don't copy tokens by selecting them in the Network or Application tab: the developer tools shorten long values
with "…", and a shortened token fails.

---

## 4. Members (Bearer)

The examples in sections 4–7 use `TOKEN`, an access token. In the shell the simplest way is to copy it from the
browser (section 3.5); it is valid for 60 seconds. For longer work use `eegf_auth.py` from Python (section 10.3),
which renews it.

```bash
TOKEN='eyJhbGciOi…'  # access token, copied from the browser (3.5)
curl -s -H "Authorization: Bearer $TOKEN" -H "tenant: $TENANT" -H "Accept: application/json" \
  https://eegfaktura.at/api/participant | jq '.[] | {participantNumber, email: .contact.email}'
```
All members of the tenant with full data. The tenant can be sent as `tenant` or as `X-Tenant`.

| Level | Fields |
|---|---|
| Member | `id` (UUID), `participantNumber`, `firstname`, `lastname`, `titleBefore`, `titleAfter`, `businessRole`, `role`, `status`, `participantSince`, `tariffId`, `taxNumber`, `vatNumber`, `companyRegisterNumber`, `createdBy`, `version`, `contact`, `billingAddress`, `residentAddress`, `accountInfo`, `meters` |
| `contact` | `email`, `phone` |
| `meters[]` | `meteringPoint`, `direction`, `status`, `statusCode`, `processState`, `partFact`, `allocationFactor`, `tariff_id`, `consentId`, `registeredSince`, `gridOperatorId`, `gridOperatorName`, `equipmentName`, `equipmentNumber`, `inverterid`, `transformer`, `fuelCode`, `techCode`, `street`, `streetNumber`, `zip`, `city`, `participantId`, `modifiedAt`, `modifiedBy`, `participantState` |
| `participantState` | `activeSince`, `inactiveSince`, `gaps` |

To add e-mail addresses to the Basic master data (section 2.1), match the members by `participantNumber`.

---

## 5. Community, tariffs and other reads (Bearer)

Header `tenant` (or `X-Tenant`) as in section 4.

| Route | Answer |
|---|---|
| `GET /api/eeg` | the community: `id`, `name`, `description`, `rcNumber`, `communityId` (33 characters), `businessNr`, `providerBusinessNr`, `settlementInterval` (e.g. `QUARTER`), `online` (boolean), `allocationMode`, `area`, `ecZoneLevel`, `gridOperator`, `operatorName`, `legal`, `address`, `contact`, `contactPerson`, `accountInfo`, `taxNumber`, `vatNumber`, `optionals`, `createdAt` |
| `GET /api/eeg/tariff` | list of tariffs: `id`, `name`, `type`, `billingPeriod`, `centPerKWh`, `baseFee`, `participantFee`, `meteringPointFee`, `useMeteringPointFee`, `meteringPointVat`, `accountNetAmount`, `accountGrossAmount`, `businessNr`, the joining-fee fields (`joiningFee`, `joiningFeeText`, `joiningFeeUseVat`, `joiningFeeVatInPercent`), the time-of-use fields (`useTimeTariff`, `timeTariff1…`, `timeTariff2…`), `inactiveSince`, `createdAt` |
| `GET /api/meteringpoint/registration-window` | `{"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}`: the allowed "Aktiv ab" dates for new registrations. On 2026-12-17: from the next day to about 6½ weeks ahead |
| `GET /api/eeg/gridoperators` | an object with grid operator IDs (`AT000002`, …) as keys |
| `GET /api/eeg/user/get-user` | list of the user's communities: `name`, `tenant` |
| `GET /api/process/history?start=<ms>&end=<ms>&ps=0` | object with `History` and `data` |
| `GET /api/eeg/notifications/<start ms>` | list of notifications |

In the tested community `rcNumber` equals the tenant.

---

## 6. Energy data and reports

The energystore checks the community's **RC number** in `X-Tenant`. Sending `tenant` as well did no harm in a
community whose RC number equals its tenant. Communities where the two differ (GEA sub-communities) were not
tested.

### 6.1 Basic

`metadata` and `rawdata`, see sections 2.2 and 2.3.

### 6.2 Bearer

```bash
RC_NUMBER=RC100123   # RC number of the community (rcNumber in GET /api/eeg); usually equals the tenant
E=(-H "Authorization: Bearer $TOKEN" -H "X-Tenant: $RC_NUMBER" -H "Content-Type: application/json")

# energy data of one metering point, one value per day (November 2026, Vienna time)
curl -s "${E[@]}" -d '{"meters": ["AT003…"], "start": 1793487600000, "end": 1796079599999}' \
  "https://eegfaktura.at/energystore/eeg/v2/$EC_ID/raw?f=agg(1d)"
# date of the newest energy data
curl -s "${E[@]}" "https://eegfaktura.at/energystore/eeg/$EC_ID/lastRecordDate"
# community totals for November 2026
curl -s "${E[@]}" -d '{"type": "YM", "year": 2026, "segment": 11}' \
  "https://eegfaktura.at/energystore/eeg/v2/$EC_ID/summary"
```
`E` is a bash/zsh array with the three headers; `"${E[@]}"` inserts them into each call. `TOKEN` as in section 4,
`EC_ID` as in section 2. `-d` makes curl send a `POST`.

| Route | Body | Answer |
|---|---|---|
| `POST /energystore/eeg/v2/{ecId}/raw` | `{"meters": ["AT003…"], "start": <ms>, "end": <ms>}`, optional `?f=agg(1d)` | same format as Basic `rawdata` (2.3) |
| `GET /energystore/eeg/{ecId}/lastRecordDate` | – | an object |
| `POST /energystore/eeg/v2/{ecId}/summary` | `{"type": "YM", "year": 2026, "segment": 11}` | list with community totals: `consumed`, `distributed`, `allocated`, `produced`, `unused`, `cntConsumer`, `cntProducer`, `qoVConsumer`, `qoVProducer` |
| `POST /energystore/eeg/v2/{ecId}/report` | see below | `id`, `meta` (per metering point: `id`, `name`, `dir`, `count`, `period_start`, `period_end`, `sourceIdx`), `participantReports` (`participantId`, `meters`), `totalConsumption`, `totalProduction` |

**Report for one month and one metering point.** The request names the member (UUID) and, per metering
point, its direction and the period it belongs to the member: `participantState.activeSince` and
`inactiveSince` from `GET /api/participant` (section 4). Look them up first:
```bash
MP=AT0030000000000000000000000123456
curl -s -H "Authorization: Bearer $TOKEN" -H "tenant: $TENANT" https://eegfaktura.at/api/participant \
  | jq --arg mp "$MP" '.[] | .id as $id | .meters[] | select(.meteringPoint == $mp)
      | {participantId: $id, meterDir: .direction, activeSince: .participantState.activeSince,
         inactiveSince: .participantState.inactiveSince}'
```
`from` and `until` are those two dates as milliseconds of local midnight (Vienna). With GNU `date` (Linux):
`TZ=Europe/Vienna date -d 2025-03-01 +%s000` → `1740783600000`. A metering point that is still active has
a date far in the future as `inactiveSince`, e.g. 2999-12-31 → `32503590000000`.

```bash
curl -s "${E[@]}" "https://eegfaktura.at/energystore/eeg/v2/$EC_ID/report" -d @- <<'JSON'
{"reportInterval": {"type": "YM", "year": 2026, "segment": 11},
 "participants": [{"participantId": "3f1c2a9e-0000-0000-0000-000000000000",
   "meters": [{"meterId": "AT0030000000000000000000000123456", "meterDir": "CONSUMPTION",
               "from": 1740783600000, "until": 32503590000000}]}]}
JSON
```
`-d @-` reads the body from the lines up to `JSON`. For several metering points or members, add entries to
`meters` and `participants`. `reportInterval` takes the same `type`/`year`/`segment` as `summary`
(`YM` = month, `segment` = month number).

---

## 7. Billing, read only (Bearer)

Under `https://eegfaktura.at/cash/api`, header `tenant`.

| Route | Answer |
|---|---|
| `GET /billingRuns/tenant/{tenant}/settlementState` | `{finalPeriods, runningPeriods}` |
| `GET /billingConfigs/tenant/{tenant}` | document settings: number prefixes and starts, texts before/after the items and terms per document type, header/footer images, `ccToEeg`, `createCreditNotesForAllProducers`, … |
| `GET /billingDocuments/tenant/{tenant}/{year}` | list of invoices and credit notes: `id`, `billingRunId`, `billingDocumentType`, `documentNumber`, `documentDate`, `clearingPeriodType`, `clearingPeriodIdentifier`, `netAmountInEuro`, `grossAmountInEuro`, `participantId`, the recipient fields (`recipientName`, `recipientEmail`, `recipientParticipantNumber`, address, bank data, …) and the issuer fields |
| `GET /billingRuns/tenant/{tenant}/mailReports` | list of mail reports |
| `GET /billingDocuments/tenant/{tenant}/joiningFeeState` | per member: `participantId`, `joiningFee`, `requested`, `energyBilled`, `paidExternally` |
| `GET /billingRuns/{runId}` | `id`, `tenantId`, `runStatus` (e.g. `DONE`), `runStatusDateTime`, `clearingPeriodType`, `clearingPeriodIdentifier` (e.g. `Abr_YQ-2026-2`), `numberOfInvoices`, `numberOfCreditNotes`, `errorSummary`, `mailStatus`, `mailStatusDateTime`, `mailTemplateFallback`, `sendMailProtocol`, `sepaStatus`, `sepaStatusDateTime` |
| `GET /billingRuns/{runId}/participantAmounts` | per member: `id`, `amount`, `participantFee`, `meteringPointFeeSum`, `joiningFee`, `meteringPoints`, `billingDocumentFileDTOs` |

Billing period identifiers have the form `Abr_<type>-<year>-<segment>`, e.g. `Abr_YQ-2026-2` for the second
quarter.

---

## 8. Status codes

| Request | Status |
|---|---|
| Bearer route with a valid token and the right tenant (`tenant` or `X-Tenant`) | `200` |
| Bearer route without a tenant header | `403` |
| Bearer route with a tenant the user doesn't belong to | `403` |
| Bearer route with a token whose signature is invalid | `401` |
| Bearer route (`/api/participant`, also `POST`; `/api/eeg/export/masterdata`) with Basic auth | `403` |
| Wrong username or password in the login form (3.1) | login page again, no redirect |

---

## 9. Not verified

- Anything that changes data: creating or changing members and metering points, `updatepartfact`, starting
  billing runs, sending e-mails, EDA messages to the grid operator.
- Communities whose RC number differs from the tenant (GEA sub-communities).
- Users with two-factor authentication, and the effect of `rememberMe`.
- The remaining energystore reports (intra-day, load curve, combined, billing check, Excel export) and the
  billing document downloads.

---

## 10. Scripts in this repository

All scripts only read: they change no data and send nothing to the grid operator.

| Script | What it does |
|---|---|
| `eegf_auth.py` | Bearer token helper used by the other scripts. Logs in as in section 3.1, renews the access token, logs in again when the session has ended, and logs the session out when the script ends. |
| `eegf_read.py` | Command line tool: members, metering points, community id, energy data. |
| `verify_readonly.py` | Re-runs the checks behind this document (sections 2–8) and writes `verify_report.json`. |
| `verify_refresh_file.py` | Checks a refresh token copied from the browser (section 3.5) without logging the browser session out. |

### 10.1 Setup

Python 3.10 or newer, and `requests`:

```bash
git clone https://github.com/FloTiAT/eegfaktura-api.git
cd eegfaktura-api
python3 -m venv .venv && . .venv/bin/activate      # optional
pip install requests
```

The user needs the `EEG_ADMIN` group and must not use two-factor authentication (section 9).

### 10.2 Settings

Each value is taken from the first place that has it: command line option, environment variable, then the
`SETTINGS` block at the top of `eegf_read.py`.

| Variable | Option | Meaning |
|---|---|---|
| `EEGF_TENANT` | `--tenant` | tenant, usually the RC number. Required |
| `EEGF_USER` | `--user` | eegfaktura user (`EEG_ADMIN`). Required for Basic auth and for the login |
| `EEGF_PASS` | `--password` | password. Leave it unset to be asked at the prompt (not shown on screen) |
| `EEGF_EC_ID` | `--ec-id` | community id (`AT00…`, 33 characters) for energy data with Basic auth. Optional: if it is missing, `eegf_read.py` reads it from `GET /api/eeg` with a Bearer login (section 5) and prints it, so you can set it and skip that login next time |
| `EEGF_RC_NR` | `--rc-nr` | RC number for the energystore, only if it differs from the tenant |
| `EEGF_APP` | `--app` | host, default `https://eegfaktura.at` |
| `EEGF_TOKEN` | – | fallback: access token copied from the browser (section 3.5), used instead of the login |
| `EEGF_REFRESH_FILE` | – | fallback: path of a refresh token copied from the browser, default `.eegf_refresh_token` |

Linux and macOS:
```bash
export EEGF_TENANT=RC100123 EEGF_USER='api-user'
```
Windows PowerShell:
```powershell
$env:EEGF_TENANT = "RC100123"; $env:EEGF_USER = "api-user"
```

**Where tokens are kept.** With `EEGF_USER`/`EEGF_PASS`, access and refresh token stay in memory only, and the
session is logged out when the script ends. Only the browser fallback uses a file: `.eegf_refresh_token`,
rewritten with each renewed token and readable only by the owner. It is valid for up to a year (section 3.2):
treat it like a password. `.gitignore` excludes it, `verify_report.json` and `*.csv`.

### 10.3 `eegf_auth.py`: test the login

```bash
python3 eegf_auth.py
```
Prints which way was used (login, `EEGF_TOKEN` or refresh token file), the user, the tenants, the groups and
how long the access token is valid, then logs out. Run this first when something doesn't work. A refused
password is never retried, because repeated failed logins lock the user.

In your own code:
```python
import requests
from eegf_auth import TokenProvider, BearerAuth

provider = TokenProvider(username="api-user", password="…")
# TokenProvider() alone reads EEGF_TOKEN, else EEGF_USER/EEGF_PASS, else the refresh token file
s = requests.Session()
s.auth = BearerAuth(provider)          # sets a fresh "Authorization: Bearer …" on every request
s.headers["tenant"] = "RC100123"
print(s.get("https://eegfaktura.at/api/eeg").json()["communityId"])
# the session is logged out automatically when the script ends
```

### 10.4 `eegf_read.py`: members, metering points, energy data

Basic auth (section 2) is the default. `--bearer` uses the web app's routes (sections 4–6) for everything.
Both use the same user and password.

| Command | Basic (default) | `--bearer` |
|---|---|---|
| `members` | `GET /api/master/masterdata`; e-mail addresses from `GET /api/participant` with a Bearer login (`--no-emails` skips it) | `GET /api/participant` |
| `meters <member>` | `GET /api/master/masterdata` | `GET /api/participant` |
| `community` | `GET /api/eeg` with a Bearer login | `GET /api/eeg` |
| `energy <metering point>` | `POST /energystore/query/rawdata`; community id from `EEGF_EC_ID`, else from `GET /api/eeg` with a Bearer login | `POST /energystore/eeg/v2/{ecId}/raw`, community id from `GET /api/eeg` |

Global options go **before** the command: `python3 eegf_read.py --bearer --json members`.

**Members**
```bash
python3 eegf_read.py members                  # table: number, name, status, member since, e-mail, metering points
python3 eegf_read.py members --no-emails      # Basic only, without the Bearer login
python3 eegf_read.py --bearer members         # full member data from the web app's route
python3 eegf_read.py --json members > members.json
```

**Metering points of one member**, found by participant number, UUID (`--bearer`), e-mail address or part
of the name:
```bash
python3 eegf_read.py meters 042
python3 eegf_read.py meters anna@example.com
python3 eegf_read.py meters "Huber"           # must match exactly one member
python3 eegf_read.py --bearer meters 042      # adds process state and supply gaps
```

**Community id**, to put into `EEGF_EC_ID`:
```bash
python3 eegf_read.py community
```

**Energy data** of one metering point, days in Vienna time, `--to` included:
```bash
python3 eegf_read.py energy AT0030000000000000000000000123456 --from 2026-11-01 --to 2026-11-30 --agg 1d
python3 eegf_read.py energy AT0030000000000000000000000123456 --from 2026-11-15 --to 2026-11-15   # 96 quarter hours
python3 eegf_read.py energy AT0030000000000000000000000123456 --from 2026-01-01 --to 2026-12-31 --agg 1m --csv 2026.csv
python3 eegf_read.py --json energy AT0030000000000000000000000123456 --from 2026-11-01 --to 2026-11-30
```
`--agg` sums per `1h`, `1d`, `1w` or `1m`; without it you get 15-minute values. The table shows at most 60
rows (first and last 30) and the totals; `--csv` writes all rows (separator `;`). Values in kWh;
the meaning of each column is in section 2.3:

- consumer: `consumption_G01`, `allocation_G02`, `utilization_G03`, plus `purchased_from_EVU`
  (= `consumption_G01` − `utilization_G03`) and `REC_coverage_%` (= `utilization_G03` / `consumption_G01`)
- producer: `production_G01`, `surplus_P01`, plus `sold_to_EEG` (= `production_G01` − `surplus_P01`) and
  `REC_feed_in_%` (= `sold_to_EEG` / `production_G01`)

The percentages are empty where the denominator is 0 (no consumption or production in that interval). Below
the table the script prints the totals and the rates for the whole period, computed from the totals:
```
Totals: consumption_G01 312.480 kWh, allocation_G02 118.020 kWh, utilization_G03 97.355 kWh
Purchased from EVU: 215.125 kWh, REC coverage rate: 31.2 % (of consumption)
```
```
Totals: production_G01 845.100 kWh, surplus_P01 402.660 kWh
Sold to EEG: 442.440 kWh, REC feed-in share: 52.4 % (of production)
```
(example values)

`Quality` lists the `qov` per value (`1` = measured, the only value seen in the tests); the script prints a
note when a higher value occurs.

**Several metering points or members** in a shell loop:
```bash
for mp in AT003…01 AT003…02; do
  python3 eegf_read.py energy "$mp" --from 2026-11-01 --to 2026-11-30 --agg 1m --csv "$mp.csv"
done
```
Each run logs in again if it needs a Bearer token. To fetch a lot, set `EEGF_EC_ID` (no login for energy
data in Basic mode) or write your own loop with `TokenProvider` (10.3), which keeps one session.

**Errors**

| Message | Cause |
|---|---|
| `Tenant is not set` / `User is not set` | set `EEGF_TENANT` / `EEGF_USER` |
| `403 … check user/password, the EEG_ADMIN group and the tenant` | wrong password for Basic auth, user without `EEG_ADMIN`, or wrong tenant |
| `Login refused …` | wrong password in the Bearer login; not retried |
| `Energy data with Basic auth needs the community id …` | `EEGF_EC_ID` is missing and the Bearer login failed: set `EEGF_EC_ID` |
| `E-mail addresses not shown: …` | the member list is shown without e-mail; the reason follows |
| `No energy data for …` | metering point not active in that period, or no data delivered for it yet |

### 10.5 Verification scripts

```bash
python3 verify_readonly.py                    # sections 2–8, writes verify_report.json
EEGF_TENANT=RC100123 python3 verify_refresh_file.py   # needs .eegf_refresh_token, see section 3.5
```
`verify_report.json` contains status codes, field names, counts and lifetimes, but no names, e-mail
addresses, IDs or tokens, so it can be shared to report changes in the API.

### 10.6 If the login page changes

The login in section 3.1 uses Keycloak's login page, which is not an official API. If the operator changes
it, `eegf_auth.py` reports which step failed; the Basic routes keep working, and the browser fallback
(section 3.5) still gives a Bearer token.

---

## 11. License and contributors

[MIT No Attribution](LICENSE) (MIT-0), Copyright (c) 2026 Florian Tischler. You may use, copy and change the
documentation and the scripts without giving credit.

Contributors:
- Florian Tischler: tests on eegfaktura.at, maintainer
- [Claude](https://claude.ai) (Anthropic): research in the eegfaktura source code, scripts and documentation

