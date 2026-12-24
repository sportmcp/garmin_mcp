# Strava browser MCP

## Coolify / MCP Fitness

### Coolify with the Dockerfile build pack

Keep the existing MCP Fitness application, HTTPS domain, database and /data
mount. Use one replica of each service. Both use the same Git branch.

1. Generate a dedicated secret locally with `openssl rand -hex 32`. Set it as
   **STRAVA_SERVICE_TOKEN** on both applications at runtime only. Never reuse
   the MCP bearer token, store this secret in Git or forward it to a browser.
2. Create a separate private Coolify application from **Dockerfile.strava**
   in the repository root. Clear any generated public domain. Use internal
   port 8090, no host port mapping, and a new persistent volume at **/profile**
   writable by UID 10002. Do not mount /data, host directories or docker.sock.
   Use custom Docker options `--shm-size=256m --cap-drop=ALL --security-opt=no-new-privileges:true`.
   Give it a stable internal network alias such as **strava-browser**.
3. Put both applications on the same trusted private Docker network. On the
   existing **Dockerfile.web** application set **STRAVA_SERVICE_URL** to
   `http://strava-browser:8090` using the actual private DNS name. Deploy the
   browser first, then redeploy the web app. Only the web app needs a public
   domain. The private link carries activity data and screen contents. Keep
   it on a trusted host network. Never publish port 8090.
4. Sign in again in **Strava** at /strava as the original administrator
   (ID 1). Complete Google sign-in then click **Fermer et vérifier la session**.
   Old /data/strava sessions are not imported. Keep the old profile private.
   The new profile can retain Google and Strava sessions, so protect the
   volume and revoke sessions with the providers when decommissioning.

For Compose, set MCP_FITNESS_PUBLIC_URL and STRAVA_SERVICE_TOKEN and deploy
docker-compose.web.yml. It provisions the profile and service DNS automatically.
Do not switch an existing Dockerfile deployment to Compose without migrating
its data volume. Test the web health endpoint and the Strava tab after updates.

Chromium runs without its internal sandbox only inside the dedicated browser
service. Treat that container as sensitive. Compromise could expose the whole
Strava profile. Use Docker isolation, default seccomp and no privileged mode.
The interactive desktop stops after ten minutes at most. Headless Chromium
closes after ten minutes without calls. The web service stays available if
the browser is stopped or unconfigured.

## Standalone mode

Local, single-user stdio server, independent of Garmin. Requires Python 3.10+,
uv and either a graphical desktop or Xpra HTML5. Run as an ordinary user.
From the repository root:

```sh
cd strava
uv sync --locked
uv run playwright install chromium
uv run strava-web
```

Choose **Continue with Google** yourself, complete MFA and confirm that your
Strava dashboard opens. Close all windows of this dedicated browser before
starting the MCP server. Google may decline sign-in in some browsers. To use
an installed Chrome or Chromium instead, set STRAVA_CHROMIUM to its absolute
executable path for both login and the server. Use the same machine and OS user.

Example MCP client configuration (replace the absolute path):

```json
{
  "mcpServers": {
    "strava": {
      "command": "/absolute/path/garmin_mcp/strava/.venv/bin/strava-mcp"
    }
  }
}
```

Only run one server per profile. Chromium starts headless on demand, serializes
requests and closes after 600 idle seconds. The private browser profile at
~/.local/share/strava-browser-mcp/profile can contain both Google and Strava
sessions. Keep it private and outside version control. Do not share it or send
credentials to the MCP client. On expiry, stop the server and repeat the web login.
To forget the session, remove the dedicated profile after shutdown and revoke
the sessions in the accounts if necessary.

Use the numeric string from /activities/123456789. First try
get_strava_activity with {"activity_id":"123456789"} on a test activity.
It returns private notes to the client. Only use trusted local clients.
Then call update_strava_activity with e.g.
{"activity_id":"123456789","title":"Morning ride","notes":"Easy","visibility":"only_me"}.
Visibility accepts everyone, followers or only_me. Notes are private.
Description is visible to the activity audience. Omit fields to preserve them.
An empty string clears notes or description.

The editor assumes English or French labels and a select or radio group.
Strava can change its forms or restrict features. No live account was used in
tests. Verify uncertain writes in Strava before retrying. Use only where
permitted by the service.

Run the offline Chromium test with
`uv run python -m unittest discover -s tests`. It uses a temporary profile,
mocked pages and a shortened idle timeout.

## Web sign-in

Stop the Strava MCP before running the console. Open the private URL printed
by strava-web (including its fragment), click **Se connecter à Strava**, sign in
and close the dedicated Chromium window. The console checks whether Strava
returns the profile settings page. This is a heuristic, not proof of account
identity. Check the account in Chromium. Stop the console with Ctrl+C after
verification, then start the MCP. The original strava-login CLI remains available.

For a headless Linux server, install Xpra with its HTML5 client, Xvfb and
Chromium dependencies. Run **uv run strava-web --remote** on the server.
On your own computer forward both loopback ports through SSH:

```sh
ssh -N -L 8765:127.0.0.1:8765 -L 8766:127.0.0.1:8766 user@server
```

Open the printed private URL on your computer. Start login, then click
**Ouvrir le navigateur distant** and enter the temporary Xpra code. Allow a
few seconds for Xpra to start. Only enter Google credentials on Google's site
inside that desktop. Close Chromium inside Xpra to trigger verification.
Closing the client tab alone leaves a 10-minute login deadline. Keep both
ports private, use a trusted single-user server and never share the URL or code.
Remote mode requires Xpra support for per-bind file authentication and has
not been tested against a live deployment.

## List recent Strava activities

Use the read-only MCP tool `list_strava_activities` with `{}` to list up to 10
of your latest activities, or pass `{"limit": 20}` to choose another limit
between 1 and 50. It uses the saved Strava session and returns activity IDs,
links, titles, sports, start times and available distance and duration values.
The list comes from up to six pages of your own training log. In MCP Fitness,
the tool is reserved for the original administrator.

## Find a Strava activity from Garmin in MCP Fitness

Refresh the MCP client's tool list after both services deploy. The read-only
tool `find_strava_activity` supports three forms:

- `{}` uses the latest Garmin activity.
- `{"date":"2026-01-03"}` uses that local calendar day.
- `{"garmin_activity_id":123456789}` targets a Garmin activity directly.

Multisport comparisons use original FIT session indices, skipping transitions.
The browser reads up to six recent pages of the signed-in athlete's training
log. A missing result may mean the activity is outside that window. The
matcher compares sport, start time, distance and duration. Times must agree
within 10 seconds for a match, with at least one corroborating metric and no
conflicting metric. A candidate within two minutes may be returned for review.

Use only a unique matched Strava ID for the requested sport and leg. If the
result is ambiguous, ask which leg or candidate to use. Check get_strava_activity
before updating. Keep private notes separate from public text. Preserve existing
reports by prepending the new paragraph and a blank line to the complete current
description. If description is unavailable, do not overwrite it. Confirm the
saved values with a read and never repeat an uncertain write automatically.
