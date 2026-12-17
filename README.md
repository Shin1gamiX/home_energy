# Home Energy

A mobile-first dashboard for a solar inverter and battery monitored through Home Assistant and EyeBond Local. Overview and History show public readings. [Management](docs/MANAGEMENT.md) lets one authenticated owner review and change selected inverter settings. A separate password-protected service can restart the monitoring dongle. All three pages support English, Greek and Russian.

This repository contains application code and generic deployment examples, **not a backup of Home Assistant or a running installation**. It contains no production readings, credentials, certificates or device serial numbers. Existing public project branding is retained.

The optional reporting launchers and guarded deployment helpers are installation-specific: they include fixed paths, a public SSH host-key pin and reviewed source hashes. They are not portable installers. Private reporting credentials, authorizations and run evidence are kept outside Git.

## What it does

- Displays solar, estimated grid import, house consumption, battery charge percentage and signed battery power, with available voltage/current readings.
- Includes measured battery voltage in Overview and History's **Voltage** view (English, Greek and Russian). It reads the `battery_voltage` entity in volts, never estimates it from power/current. Recording starts after exporter activation; older history remains unavailable for this metric, with no backfill or change to kWh totals.
- Shows inverter mode and translated connection status with retained, timestamped readings. Optional bounded health checks distinguish VPN reachability, the monitoring listener, a dongle TCP connection and delayed inverter readings; uncertain causes remain unknown. See [connection status and its limits](docs/CONNECTION_STATUS.md).
- Records fresh readings into minute aggregates, with daily, weekly and monthly history, plus all-time kWh totals and a monthly breakdown.
- Supports metric filters, averaging intervals, drag-to-zoom, synchronized inspection and optional minimum/maximum indicators.
- Clicking an Overview source box opens its last 12 elapsed hours of power (Solar total, Grid, House or signed Battery power), with minute averages, gaps, zoom and keyboard/touch inspection. It loads only on demand through the shared history cache; this is recorded history, not a live power stream. `power-history.js` and `power-history.css` implement this view. Deploy their exact asset routes before the updated Overview HTML; no backend or device changes are needed.
- Offers a shared light/dark toggle on Overview, History, Management and the 404 page. It follows the device preference until a choice is saved in this browser.
- Protects Management with a password and an authenticator code. The optional editing mode supports 16 controls with live safety checks, confirmation and a shared 60-second cooldown. Four settings always remain read-only.
- Supports separate seasonal themes on Overview. Christmas is scheduled annually for 1–31 December in Athens time, with automatic removal on 1 January; History and reporting/data logic are unaffected. See [seasonal themes and adding another theme](docs/SEASONAL_THEMES.md).
- Publishes a deliberately public, no-login view. It does not change inverter settings.
- Offers an optional **Restart dongle** password dialog: two wrong passwords lock out the client network for five minutes; a five-minute restart cooldown is global. It remains unavailable until privately configured. See [Collector restart setup and security](docs/CONTROL.md).
- Records credential-free restart security events in the private system journal, accessible to server administrators over SSH; see [log access and event meanings](docs/CONTROL.md#private-security-event-log).
- Includes **Energy insights**: public, newest-first reviews with severity labels, expandable evidence, and complete English, Greek and Russian translations. **Manual reporting is active as of 17/10/2026.** It supports a requested review period (1–168 hours) and comparison period (1–90 days), with chat-only analysis by default and publication only when requested. It uses the current conversation, not a separate pinned model/runtime or renewable runner grant. The old scheduled task and recurring runner have been removed after backup; existing reports, automation evidence and staging access are retained. See [manual reporting and the cleanup record](docs/MANUAL_REPORTS.md).

## How it works

```text
Inverter / battery -> EyeBond collector -> Home Assistant + EyeBond Local
                                           |
                                  Recorder SQLite (read-only)
                                           |
                                    Python exporter
                                     /           \
                            energy.json      history SQLite + JSON
                                     \           /
                                      Nginx HTTPS
                                           |
                                    Browser dashboard
```

The exporter reads an allowlist of Home Assistant entities directly from Recorder SQLite. **The exporter uses no Home Assistant REST/WebSocket API or access token.** The optional collector-control service is separate: it uses a private server-side Home Assistant token for one fixed button action. The browser never receives that token or database access. A remote installation needs an independently configured network path between the collector and Home Assistant.

See [Architecture and maintenance](docs/ARCHITECTURE.md) for the file map, entity mapping, calculations, limitations and future-work guidance.

## Installation hardware

The original installation uses an **ANENJI ANJ-HHS-11KW-48V-WIFI** inverter and an
**ANENJI ANJ-314AH-S** LiFePO₄ battery (51.2 V, 314 Ah, 16.07 kWh), with solar
connected to **PV1 and PV2**.

See [Hardware reference](docs/HARDWARE.md) for the photographed label
specifications, previously reported charge/BMS settings, monitoring equipment
and the panel/string details still to be confirmed. This reference records known
installation information; it does not verify current device settings.

## Requirements

- Python 3.9+ with SQLite and the `Europe/Athens` timezone available. Standard library only; no Python package installation is required on a Linux system with timezone data.
- Home Assistant Recorder using SQLite and matching EyeBond entities. MariaDB/PostgreSQL Recorder installations are not supported by this exporter.
- Nginx, an existing TLS certificate and a suitable hostname for production.
- A modern browser. Frontend is plain HTML/CSS/JavaScript: no npm dependencies or build step.

The default entity prefix reflects the original ANENJI inverter integration. It is configurable, but other models may also need changes to suffixes, units or sign conventions. Verify readings before relying on them.

## Local preview

From the repository root:

```sh
python3 -B -m http.server 8766 --bind 127.0.0.1
```

Open `http://127.0.0.1:8766/` for the overview's built-in demo. Demo readings are not live measurements.

For synthetic history:

```sh
python3 -B server/preview_history.py
```

Open `http://127.0.0.1:8766/history.html` and select **All time**. Run only one of these preview servers at a time. The history helper supplies three calendar months of simulated readings, including gaps, and uses the same cumulative-energy calculations as the exporter. It is not a production server or complete hardware simulator; none of its readings are real.

The same helper provides synthetic Energy insights on Overview. These are design
fixtures, not real observations or a running AI service.

To preview grid routing from signed inverter power, run
`python3 -B server/preview_connection.py --bridge --port 8777`. Open
`http://127.0.0.1:8777/` to switch between power-flow scenarios.
`/bridge-history` shows the same scenarios as four consecutive half-hours.
`/previous-method` shows an older sample recorded using EyeBond's destination estimates.

For the charging-status preview, run `python3 -B server/preview_connection.py --charging --port 8780`.
Open `http://127.0.0.1:8780/` to compare PV-only charging, simultaneous charging, a brief or sustained discrepancy, and an unavailable status. The History link opens the same five scenarios as consecutive six-minute blocks. Both pages use synthetic Recorder observations.

## Checks

```sh
python3 -B -m unittest discover -s server -p 'test_*.py' -v
node --check app.js
node --check history.js
node --check history-calendar.js
node --check history-cache.js
node --check theme.js
node --check insights.js
node server/test_insights_ui.cjs
node server/test_overview.cjs
node server/test_comets.cjs
node server/test_theme.cjs
node server/test_history_theme.cjs
node server/test_history_ui.cjs
node server/test_history_cache.cjs
node server/test_history_performance.cjs
node server/test_history_calendar.cjs
node server/test_language_picker.cjs
node server/test_not_found_ui.cjs
python3 -B -m unittest discover -s server -p 'test_not_found_nginx.py' -v
```

Node is needed only for these optional JavaScript syntax checks. Tests use synthetic in-memory/temporary databases, never a live Home Assistant database. Tests do not certify hardware accuracy or compatibility with every Home Assistant version.

The intended backend target is Linux. On Windows, Python may lack IANA timezone data, and history tests can encounter temporary-file cleanup errors because SQLite connections are not explicitly closed by the current history code. The initial publication passed all eight Python tests on Linux and both JavaScript syntax checks; Windows backend portability remains unverified.

## Deployment

These are manual preparation steps, not an automated installer. Review examples for your host before applying them.

1. Place `index.html`, `styles.css`, `app.js`, `history.html`, `history.css`, `history.js`, `history-cache.js`, `history-calendar.js`, `404.html`, `404.css`, `404.js`, `theme.js` and `theme.css` in `/var/www/homeenergy/public/`. The optional restart dialog has separate [deployment instructions](docs/CONTROL.md).
2. Place `server/export_energy.py`, `server/history_store.py` and `server/energy_summary.py` in `/var/www/homeenergy/server/`.
3. Create `/var/www/homeenergy/runtime/`, writable by a dedicated exporter account, e.g. `homeenergy`. Keep scripts and public source non-writable by that account where practical.
4. Set the environment values below and verify the entity suffixes in `FIELDS`, plus `inverter_time` and `operating_mode`. For grid destinations, check that Home Assistant Recorder receives `grid_power`, signed **Inverter Power** (`inverter_power`) in watts, and the numeric **Power Flow Status** (`power_flow_status`). On this ANENJI model EyeBond prefers register 344 for Inverter Power. **Inverter Charging Power** (`inverter_charging_power`, watts) helps estimate the split when both chargers are active. See the [collector's charging rules](docs/ARCHITECTURE.md#charging-source-estimates).
5. Give the exporter read/traverse access to the Recorder database and required SQLite WAL/shared-memory files and directories. Keep the source database private. Read-only WAL access can require existing readable sidecar files; test under the service account rather than granting broad write access or copying only a live `.db` file.
6. Adapt [the systemd example](deploy/homeenergy.service.example), install it as `homeenergy.service`, reload systemd and start it. Inspect service logs and generated JSON before enabling public access.
7. Adapt [the Nginx example](deploy/nginx.conf.example) for your hostname and existing certificate. Validate with `nginx -t` before reloading. If using a CDN/proxy, ensure HTTPS to the origin and bypass caching for live/history JSON.
8. Verify HTTPS, overview/history, each language, freshness warnings and mobile layouts. Confirm database, scripts and private configuration cannot be requested through Nginx. Enable the exporter at boot once validated.

When upgrading an existing strict-allowlist Nginx deployment, enable the exact
`/theme.js` and `/theme.css` routes from the example before activating the new
HTML. Keep the existing security headers and private API restrictions unchanged.
The theme files are shared by all three pages, including nested 404 URLs.

### History performance and browser caching

History draws the same line through every averaged reading, with dots only for
sparse views, isolated samples, inspection and peaks. It reuses computed numeric
averages and energy totals when changing appearance or filters. Raw readings,
gaps, mode timestamps, calculations and zoom precision are unchanged.

The browser keeps up to 32 daily payloads with a 32 MiB JSON-size budget in
IndexedDB (actual storage has additional overhead). Entries expire after 60 days
without use and are evicted least-recently-used first when inserting new data.
This contains **public history only**, not passwords, tokens, live telemetry or
restart status. Clear this site's browser storage to remove it. Each origin
(hostname/port) has its own cache; browsers may evict it or refuse storage.
History still works normally when persistence is unavailable.

On each new page visit and explicit Refresh, the index is fetched fresh and days
are validated using `If-None-Match` / `ETag`. Unchanged days receive HTTP 304 with
no body; changed days are replaced, including corrected older files. A failed
validation displays the existing unavailable state, not unchecked cached readings.
Within one page, navigation reuses its loaded snapshot as before. Refresh still
requires five minutes and is never automatic. All time still uses the small index
summary without downloading daily files.

For a future production rollout, enable the exact `/history-cache.js` route before
publishing the updated History HTML. The Nginx example's `map` belongs in `http {}`
and sets a one-year immutable cache only for successful versioned public JS/CSS.
**Every changed asset must receive a new `?v=` value in all referencing HTML.**
HTML, JSON, errors and control routes remain `no-store`; security headers stay at
server scope. Merge this into the existing configuration, validate with `nginx -t`
and check response headers on both hostnames; do not overwrite private controls.
The local history helper simulates asset caching and conditional daily responses,
but is not proof of Nginx/CDN behaviour. No service worker or dependency is added.

| Variable | Default | Purpose |
| --- | --- | --- |
| `HA_DATABASE` | `/srv/homeassistant/config/home-assistant_v2.db` | Absolute path to Recorder SQLite |
| `ENERGY_OUTPUT` | `/var/www/homeenergy/runtime/energy.json` | Snapshot path; parent must already exist |
| `ENERGY_ENTITY_PREFIX` | `sensor.anenji_anj_11kw_48v_wifi_p_` | Prefix prepended to entity suffixes |

The supplied service restricts writes to runtime and network socket families to local Unix sockets. Adjust its paths/account deliberately; copying the repository alone does not deploy anything.

### Custom not-found page

Missing URLs use a small branded page with Overview/History links and English,
Russian and Greek translations. It uses the saved `homeenergy-language` preference,
defaults to English and remains navigable without JavaScript. It does not load
telemetry or restart controls, or display the requested path or query string.
The styled language menu supports pointer/touch, arrow keys, Home/End, initial-letter
navigation and Escape; Tab leaves the menu without trapping focus. Its semantics follow
the [WAI-ARIA menu-button pattern](https://www.w3.org/WAI/ARIA/apg/patterns/menu-button/).
Menu animation is disabled when the browser requests reduced motion.

Deploy all three `404.*` files before enabling the **Home Energy not found** block
in the Nginx example. Merge that block into the existing HTTPS server; do not replace
an installed vhost or its collector-control configuration with the generic example.
Root-absolute asset URLs work even for missing nested paths. Keep `error_page 404
/404.html;` without `=200`: the original request must remain HTTP 404. The exact
HTML location is internal, and the existing public-file allowlist stays intact.

All responses using this error page have access logging disabled, including the
blocked collector-status route. This intentionally sacrifices missing-page access
statistics to preserve the control route's privacy after Nginx's internal redirect.
Private control-service security events are unaffected. See Nginx's
[error-page](https://nginx.org/en/docs/http/ngx_http_core_module.html#error_page) and
[access-log](https://nginx.org/en/docs/http/ngx_http_log_module.html#access_log) semantics.

The Node test checks translations and isolated browser logic. The Python integration
test starts an installed Nginx on an ephemeral loopback port with synthetic control
routes; it never contacts Home Assistant or requests a real restart. It skips when
Nginx is unavailable. A plain Python static server can preview `/404.html`, but does
not reproduce production error routing: verify missing/deep URLs and the blocked
status route against Nginx before considering deployment complete.

## Privacy and operational limits

Management requires sign-in. Public live readings and history can reveal household activity. Add access control at the proxy if this is not acceptable. Never publish the Recorder database, history SQLite database, Management credentials or session databases, `.env`, SSH keys or TLS keys.

Grid import and some derived readings are estimates, not billing-grade measurements. Battery current is **A (average)**, not remaining **Ah**. History begins when recording starts and does not recover missing outage periods. Keep runtime backups separately from Git; there is currently no automatic retention limit.

## Working on this project later

Start with this README and [ARCHITECTURE.md](docs/ARCHITECTURE.md), then inspect current code and deployment settings. Do not assume repository defaults describe an existing server. Production updates and inverter-setting changes are separate operations requiring explicit approval. This initial publication intentionally leaves the deployed installation untouched.

## All-time energy

History's **All time** option shows recorded Solar generated, Grid consumed,
House usage, Battery supplied, Battery charged and Solar to house in kWh.
Grid → House and Grid → Battery show the portions of import that can be attributed to each destination. Their sum can be smaller than Grid consumed. Signed inverter power indicates the direction of net conversion. During charging, the estimator attributes power to grid charging only to the extent that measured solar generation falls short of battery charging demand.
Each destination has its own recording duration, beginning when that reading
became available. Earlier dates have no destination breakdown. The view includes the recording
date span, coverage for each reading, monthly totals and a grand total. Select a
month to open its existing graphs; Today returns to the current day.
Recorded duration uses days plus remaining hours (for example, `5 d - 21.2 h`),
or just hours below one day. Hours are rounded to one decimal for display only;
one recorded day represents 24 hours of data, not a calendar day.

These are totals **since this project began recording**, not inverter lifetime
counters. Outages are excluded, not filled with zeros. Totals use unrounded minute
averages; displayed monthly values may differ from the displayed grand total by
a rounding fraction. Monthly rows include completely missing months and mark the
current month as in progress. The solar aggregate is counted once; PV1 and PV2
are not added on top of it.

**Battery charged** counts positive recorded battery power; **Battery supplied**
counts negative power as positive discharge energy. Neither offsets the other.
Charging can come from solar or grid; this card is not remaining battery capacity
and does not measure losses. Both use minute averages, so reversals within a minute
can undercount charge/discharge throughput. Daily, weekly and monthly summaries
calculate both from existing history; all-time totals use the derived cache.

On the first fresh report after installing the backend update, the exporter
builds a derived daily cache from existing private history SQLite rows and adds
compact monthly totals to the existing public `history/index.json`. All time does
not fetch every daily history file. No additional service, route or dependency is
required. Until that summary exists, the UI explains that it is unavailable;
Day, Week and Month continue to work. With a version-1 summary, existing totals
still work and Battery charged is shown as unavailable rather than zero. The
version-2 backend rebuilds old derived caches from saved readings on the next
fresh report, without altering raw history. Deploy the compatible frontend first
and reload older browser tabs after the backend update. See
[the cache contract](docs/ARCHITECTURE.md#cumulative-energy-cache).

## Supply-mode history

The History **House supply** toggle shows estimated house supply (Grid, Solar, Battery,
or Mixed), not the inverter's reported operating mode. It follows the selected
day/week/month and visible chart range, independently of the averaging selector.
Hover, tap, or focus an interval for observed timestamps and duration.
Drag across the timeline or use Zoom in to inspect short intervals; Reset zoom
restores the selected period. Zoom is shared with the numeric charts. Dense
consecutive intervals appear as striped groups that can be selected to zoom.
Grouping is visual only: totals and Previous/Next interval navigation retain
the individual recorded transitions. Future hours are shaded as Upcoming.

Fresh reports are compressed into `supply_intervals` in the existing history
SQLite database and exported as `modes` in daily JSON. Changes are timestamped
at the first observed report; precision is limited by polling. A report remains
valid for at most 90 seconds, then the timeline shows No data. Older history is
labelled Mode not recorded rather than reconstructed as exact transitions.

New timeline intervals use the signed inverter power and estimated house-bound
flows. For example, when the grid supplies the house and the available PV can
cover the battery charging demand, grid import alone does not start a Grid → Battery
animation or mark the house as solar-powered. House usage comes from the inverter's load reading.
Sources count as active above the larger of 20 W and 2% of house load.
Multiple active sources mean Mixed. A missing house grid reading makes the
source unknown. Previously recorded intervals retain their original labels.
