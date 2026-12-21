# Strava browser MCP

## Coolify / MCP Fitness

Use the web branch's docker-compose.web.yml build with one replica, an HTTPS
MCP_FITNESS_PUBLIC_URL, WebSocket forwarding on the existing domain and the
persistent /data volume. Use the Strava tab at /strava as the original
administrator (user ID 1). Select Google in the remote Strava window, complete
sign-in, then select **Fermer et vérifier la session**. No separate web
command, Xpra, SSH or extra public port is needed in this deployment.
Only use the remote desktop on a server you trust. It runs with the application
user's privileges. Protect the admin account and the entire /data volume,
including /data/strava which may retain Google and Strava sessions. The profile
is excluded from Garmin/database exports. Stop the service before removing
this directory to forget the profile. Revoke sessions at each provider too.

The compose file uses the [Playwright seccomp profile](https://github.com/microsoft/playwright/blob/main/utils/docker/seccomp_profile.json)
to support Chromium's sandbox. The host must support unprivileged user
namespaces. Dockerfile-only deployments need to set the same security option
at runtime. Use the existing /mcp endpoint and permissions for both tools.
Check on a test activity before editing any other activity.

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
