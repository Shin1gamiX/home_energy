# Management

Management reads 20 settings through Home Assistant. The service starts **read-only**.
Enabling editing requires a separate release. To try the interface locally, run
`python -B server/preview_management.py` and open
`http://127.0.0.1:8776/management.html`. This preview uses synthetic data. Never enter real
credentials there. The deployable HTML does not include the demo script or simulation controls.

## Set up the owner after the server files are installed

1. Open a private SSH terminal you control on Shini-server. Avoid session recording, shared
   terminals, and screen sharing. Verify that the server and phone clocks are synchronized.
2. Run the following in that terminal. You choose the single username and password. Neither
   goes on the command line. The username accepts 1–64 ASCII letters, numbers, dots,
   underscores, hyphens or @. Choose a unique password of 15–128 characters.

   ```sh
   sudo /usr/bin/python3 -I -B /opt/homeenergy-management/management_auth.py setup /etc/homeenergy-management/owner.json
   ```

3. On your phone, open Google Authenticator → **+** → **Enter a setup key**.
   Use **Home Energy** for the account name, enter the displayed key and select **Time based**.
   Enter the current six-digit code at the terminal prompt. The command creates the owner
   file only after verification. Wait for the next code before logging in. Clear terminal
   scrollback. Keep the key, codes and password out of chat, screenshots and Git.
4. Use a dedicated, minimally privileged Home Assistant account for the integration.
   Under **Profile → Security → Long-lived access tokens**, create a new token for
   this service and paste it into the hidden prompt below. It must be able to read the
   required entities. A token can confer more permissions than this page offers.
   Never reuse the collector restart token. See the [Home Assistant authentication guide](https://contributors.home-assistant.io/core/internals/auth-api/).

   ```sh
   sudo /usr/bin/python3 -I -B /opt/homeenergy-management/management_auth.py token /etc/homeenergy-management/ha.token
   ```

5. Check connectivity and the entity mapping without sending any service actions.

   ```sh
   sudo /usr/bin/python3 -I -B /opt/homeenergy-management/management_control.py check
   ```

   Expect 20 settings and a count of temporary restrictions. A failure means the service
   cannot confirm credentials, permissions, the local data feed or the expected equipment.
   Investigate before continuing. The check cannot establish permission to write.
6. After the approved read-only rollout, use the HTTPS Management page. Confirm that
   the values agree with Home Assistant and that Save is disabled. Login requires a
   fresh authenticator code. No action is sent at login, refresh or sign-out.

There is no public registration or password reset. To recover a lost authenticator or
change your password, stop only the Management service in an approved maintenance window,
repeat step 2 with `--rotate`, pair the replacement entry, and start Management again.
The credential fingerprint change invalidates prior sessions. To replace only the HA
token, append `--rotate` to step 4, repeat the check, restart Management and revoke the
old HA token. Stop Management immediately if a factor or token is compromised.
Linux administrators can read the stored authenticator secret and HA token. Protect
the server, its backups, and your SSH access accordingly.

## Service and deployment boundary

The deployment helper targets the installation paths below.

- Use a verified root-owned release. Install only `management_control.py`,
  `management_ha.py` and `management_auth.py` as root-owned, non-writable service code
  under `/opt/homeenergy-management/`. Prepare `/etc/homeenergy-management/` as
  root-owned mode 0700. The private setup commands create mode 0600 files there.
- Install `deploy/homeenergy-management.service.example` as
  `/etc/systemd/system/homeenergy-management.service`. systemd supplies private
  credential copies and a private state directory at `/var/lib/homeenergy-management/`
  for hashed sessions, throttling, consumed codes and the shared save deadline.
  Management needs read access to `/var/www/homeenergy/runtime/energy.json` and HTTP
  access to Home Assistant at `127.0.0.1:8123`. It listens only on `127.0.0.1:8778`.
- Expose only the four Management frontend files and the five exact API actions through
  the HTTPS virtual hosts. Use `deploy/management.nginx.example` with the existing site
  security headers, private no-store policy and trusted client-IP handling. In the Nginx
  HTTP context, define both rate zones once.

  ```nginx
  limit_req_zone $binary_remote_addr zone=management_per_ip:1m rate=4r/s;
  limit_req_zone $server_name zone=management_global:1m rate=12r/s;
  ```

- Publish the matching `index.html`, `history.html`, `app.js` and `interface.css` to
  pick up navigation and its cache versions. Keep service code, demo, credentials, tests
  and state outside the public directory. Never proxy Home Assistant directly. Exclude
  the management paths from edge caching, request-body logging and request replay.
  HTTPS terminators, including a proxying CDN, can see credentials. Restrict access to
  a private network if the TLS terminator is outside your trust boundary.
- Verify config, paths, cookies, headers, login, read-only status, logout, and
  telemetry on both domains before enabling writes. A production rollout also needs
  a private rollback backup of affected files. No Home Assistant restart is required.
  Revert the web files and routes and stop the Management service to withdraw the page.
  This cannot undo changes already accepted by the inverter.
- The two hostnames have separate host-only cookies and share the same owner, consumed
  codes and cooldown. Each start in editing mode signs out existing sessions. Use a
  fresh authenticator code to sign back in. Restarting Management preserves the cooldown.

### Enabling editing and reverting to read-only

`deploy/activate-management-readonly.py --build` emits a self-contained release on stdout.
Build from reviewed source and verify the exact bytes against a separately obtained SHA-256
before running them as root. The helper is specific to this installation. A changed baseline
requires review. Do not execute an unverified file from the staging directory with sudo.

1. Run `--check-edit` against the working read-only site. Check both HTTPS hosts and
   the installed service definition. Keep the existing owner and Home Assistant token.
2. The checksum-verifying bootstrap passes the verified bytes to `--promote-edit`.
   Run the promoted root-owned `activate.py --enable-editing` with sudo. It backs up
   the affected code, unit, assets and Nginx configuration. It restarts Management with
   `--enable-writes` and checks live settings under the service identity before opening
   the save route and reloading Nginx. The checks send no device commands.
3. Verify both public login pages, the signed-out session response and all 20 readings.
   The service must be active and enabled. A GET to the save route returns the API's
   JSON 404 in editing mode. Nginx returns 403 in read-only mode.

The helper automatically attempts to restore the previous read-only files if activation
fails after backup. For a later rollback, set `release` to the verified editing release
directory and `backup` to the private directory printed by that activation. Run
`sudo /usr/bin/python3 -I -B "$release/activate.py" --restore-readonly "$backup"`.
This restores the Management software and proxy. It cannot reverse any accepted inverter commands.

## What a save can do

The 16 controls cover two source selectors, three battery thresholds, two charging
limits, two secondary priorities, four schedule times, a buzzer selector and two display
toggles. Battery type, AC input mode, overload restart and overtemperature restart are
always read-only. The browser cannot select a Home Assistant entity, register, service or URL.

| Setting | Allowed new value | Additional restriction |
|---|---|---|
| Charging source | Four supported EyeBond modes | Review required while charging |
| Maximum charging current | 10–160 A | Must exceed the AC limit |
| Maximum AC charging current | 10–100 A | Must stay strictly below the total, including between commands |
| Low battery cutoff | 5–30% | Standby only, below the switch-to-grid threshold |

These are whole-number limits on submitted changes. The UI preserves existing measured
values. Both current entities expose a generic 200 A range. The [inverter label](HARDWARE.md)
and [ANENJI specifications](https://anenji.com/products/11kw-48v-hybrid-solar-inverter-off-grid-on-grid-2mppt-with-wifi)
give 160 A as the maximum combined charging current for the ANJ-HHS-11KW-48V-WIFI.
The appropriate operating setting depends on the battery bank and installation.
At 10 A AC, the lowest whole-amp total is 11 A. At 100 A AC it is 101 A.
Management validates the pair before sending any changes and lowers AC first or
raises the total first when both limits change in the same direction.

Charging source and both current limits require confirmation. During charging the
review also explains EyeBond's recommendation to stop charging first. A change can
take effect immediately. Manufacturer approval for remote mid-charge changes on
this firmware remains unverified. Waiting for charging to finish avoids that uncertainty.
The server checks the charging acknowledgement against fresh readings before
dispatch and again before each affected command. If the state changes, review
the remaining edits again. Completed commands can still take effect.

Every save rechecks the exporter and four health indicators, the changing inverter clock,
expected entity and register pairings, configuration restrictions and previous values.
Unavailable or stale data stops dispatch. A stable setting alone does not mean stale data.
Changing active schedule times requires selecting Off first or in the same save.
The grid threshold must stay above cutoff and below the return threshold.
Active protections always block edits. The only advisories eligible for review are
the exact operating-mode warning on the five routing settings and the exact
charging warning on the three charging settings. Additional warnings block the edit.
The app will not stop the inverter, disable charging or clear protections to unlock it.
Never enable grid-tied operation without confirming the installation is approved for it.

The page shows an old-to-new confirmation before the first action. Commands use fixed
[Home Assistant service actions](https://contributors.home-assistant.io/core/internals/rest-api/)
and check state after each. A matching HA state is not independent hardware verification.
Multi-setting saves are sequential. A disconnect can leave some changes applied. Review
the confirmed subset, reconnect, and compare with the device before another attempt.
Management never automatically retries writes or sends a compensating write. EyeBond's
own internal retries are outside Management. A dispatched batch locks further saves for
60 seconds after completion, including uncertain results. A crash can extend the lock.
Direct changes in Home Assistant or on the inverter are outside this cooldown.

Allow 30 seconds for an HA write response and up to 20 seconds for its state to
appear. A timeout ends the sequence, with one final read-only check if possible.
The result distinguishes confirmed, unconfirmed and unsent settings. If the browser
loses the entire response, it cannot identify unsent commands. Check again reads
the latest state without submitting changes.

Keep the 9-second preflight and 96-second batch inside the Management proxy's
112-second read timeout and the browser's 115-second deadline. Update the existing
proxy location when deploying this change. A new command requires at least 30
seconds left in the batch. Larger drafts may require a separate reviewed save.

## Verification and maintenance

Authentication uses salted PBKDF2-HMAC-SHA256 with 600,000 iterations and
[time-based one-time codes](https://www.rfc-editor.org/rfc/rfc6238.html#section-5.2).
A code is consumed once across both hosts. Repeated failures are limited per address
and globally. The HTTPS session uses a Secure, HttpOnly, SameSite=Strict cookie.
Sessions expire after 15 minutes idle or 8 hours total. No passwords or HA tokens
are kept in browser storage. There is no recovery code or login bypass.

Run the isolated tests from the checkout with Python 3.12 or later and local Athens
timezone data. Tests use synthetic settings and in-memory credentials.

```sh
python -B -m unittest discover -s server -p 'test_management*.py' -b
python -B -m unittest discover -s server -p 'test_preview_management.py' -b
node server/test_management_form.cjs
node server/test_page_navigation.cjs
node server/test_language_picker.cjs
```
