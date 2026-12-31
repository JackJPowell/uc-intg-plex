# Development

Use Python 3.14 and uv. From the repository root:

```shell
uv sync --locked
uv run --locked python intg-plex/driver.py
```

`pyproject.toml` declares dependencies; commit it with `uv.lock`. Add runtime libraries
with `uv add LIBRARY` and developer tools with `uv add --dev TOOL`. Do not maintain
separate requirements files. Use `uv lock --upgrade-package PACKAGE` for selective
updates, then test imports and behavior on Python 3.14.

The `test`, `lint`, and `typing` groups mirror uc-intg-demo and are included in `dev`,
using Ruff for lint, import sorting, and formatting, and ty for type checks. Packaging tools stay in the
separate `build` group so normal development and production omit them.

# Code style and checks

Keep lines within 120 characters and use double quotes. Ruff, ty, and pytest
settings live in `pyproject.toml`, adapted from uc-intg-demo to the Plex source tree.
The Python 3.11 analysis target matches the declared minimum supported version.

```shell
uv run --locked pytest
uv run --locked ruff check intg-plex tests
uv run --locked ruff format --check intg-plex tests
uv run --locked ty check
```

For editor integration, select `.venv/bin/python`. Apply formatting only to files
being changed; adopting the tool defaults does not require reformatting the project.

# Development containers

```shell
docker compose -f dev/docker-compose.yml up --build
```

The Plex service watches Python and JSON files with nodemon. It runs
`/opt/venv/bin/python` explicitly, and `/opt/venv` remains available when source is
mounted at `/app`. Rebuild after dependency changes. When changing Python versions,
update `.python-version` and both Docker base images together.

See [release instructions](releasing.md) for native builds and acceptance checks.

# Device lifecycle

Reviewed against installed `ucapi-framework==1.14.2` / `ucapi==0.8.0` using
`ucapi_framework/device.py`, `driver.py`, their hook documentation, the bundled
README in distribution metadata, `plexwebsocket.py`, and PlexAPI's server, client,
account/resource, and threaded connection implementations.

`PlexServer` is the only device and selects `ExternalClientDevice`: PlexWebsocket
manages its socket, callbacks, state, and internal retries. `PlexMediaPlayer` and
the optional, currently unregistered `PlexRemote` are entities. A polling base or
raw WebSocket base would assign transport ownership incorrectly.

`ExternalClientDevice.connect()` completes creation and initialization before
returning success and emitting CONNECTED. By comparison, the reconnecting
`WebSocketDevice` and `PersistentConnectionDevice` return when their background
connection worker starts. Plex relies on the initialization-completes contract.

| Override | Required behavior |
| --- | --- |
| `create_client()` | Create owned HTTP/aiohttp sessions; obtain the server in tracked executor work; return a wrapper using the supplied aiohttp session. Release resources and re-raise on failure or cancellation before ownership transfers to the framework. Log cleanup failures separately so they cannot replace the original exception or cancellation. |
| `connect_client()` | Start one listener, await its connected callback or early termination, fetch the required initial session snapshot, and verify the listener remains live before returning. Snapshot errors must propagate. |
| `disconnect_client()` | Reject new work and late callbacks; stop and await listener, metadata and idle tasks before closing sessions; reset player state even if transport cleanup fails. |
| `check_client_connected()` | Require current library connection state and a live listener. Player power and cached lifecycle success alone are insufficient. |
| `cleanup_resources()` | Drain executor futures, close aiohttp and requests sessions independently, and clear references. Tolerate partial initialization and repeated cleanup. |

Public connect, disconnect, shutdown, and recovery are inherited. The framework
shares overlapping connects, serializes explicit startup with recovery, cancels
startup on disconnect, shields cleanup, and makes reconnect wait for cleanup.
The integration's older connection locks and stale-client reuse are removed.
These implementation hooks do not need super calls; the base resource hook is
empty. No new private framework coordination helpers are used. Commands and
integration tasks do not call lifecycle hooks directly.

The 1.14.2 watchdog owns bounded exponential recovery: Plex starts with a
0.5-second retry delay, inherits the factor of two and 30-second cap, and allows
ten attempts per recovery sequence. Explicit connect during recovery shares the
framework lifecycle lock; a transport flag becoming connected does not let it
bypass an in-progress required snapshot. During a pending retry, connect may
return false while the watchdog continues working; callers must use connection
events and `is_connected` to observe eventual recovery. Standby and full disconnect
stop both the watchdog and the library listener, including their pending retry
waits. No integration-owned recovery loop or additional coordination is needed.

Static entity capabilities and definitions exist before connection. The initial
session query is required; an empty successful response represents an idle
player. Subsequent metadata enrichment and delayed idle artwork are optional,
with revision checks rejecting outdated results. Metadata failures are logged
without tearing down a healthy WebSocket; startup snapshot failures fail the
connection. A disconnected transport or dead listener makes availability false
immediately. The framework watchdog handles lifecycle events and recovery on its
next check, normally within ten seconds.

## Resource ownership

Plex owns one requests session and supplies it to PlexAPI server/account objects;
server-derived players share it. Plex also supplies one aiohttp session to
PlexWebsocket: this library version neither closes its session on listener exit
nor cleans it up if construction fails. The framework owns the wrapper reference
and watchdog. Plex owns its listener, metadata tasks, and delayed idle tasks.
Disconnect disables callbacks and cancels/awaits consumers before resource
cleanup closes their sessions. Device removal and framework shutdown also use
this path, including devices already detached from the driver's instance map.

`run_blocking()` tracks shielded executor futures through caller cancellation.
Cleanup drains them before closing the HTTP session or allowing another
connection generation. It rejects new jobs during cleanup. Browse, search,
play-media, startup, metadata refresh, and play/pause requests use this boundary.
Registered media-player and optional unregistered remote commands also use this
boundary. The event loop owns
its shared executor; Plex does not shut it down. There
is no integration-owned poller or additional recovery loop.

Transport commands poll the Companion timeline for the active media type, with a
short timeout and a cached session fallback. Play/pause, next/previous, relative
seek, absolute seek, stop, volume, shuffle, and repeat explicitly target music or
video. Directional commands remain client navigation. Repeat/shuffle attributes
refresh from successful timeline reads and successful parameter changes.

Queue mutations use a worker-side lock so cancellation does not let a later edit
overtake an in-flight request. Queue edits require a fresh player timeline and
reject a different server or media type; they do not retry failed mutations.
Clear Playlist stops playback and clears only the temporary play queue. Track
playback creates one queue from the album or browsed playlist with `startItem`,
then passes that queue to PlexAPI. Playlist track browse IDs encode positive
playlist and track keys as `playlist:<playlist_key>:<track_key>`; ordinary library
IDs remain numeric rating keys, and playlist containers use the `playlist` media
type to select Plex's `/playlists` endpoint.

Music search queries artists, albums, and tracks explicitly and retrieves all
matching items before merging, deduplicating, and paginating. This removes the
old 200-result cutoff at the cost of more work for broad searches on large
libraries. Global and playlist searches also include audio playlists. Scoped
search errors stay scoped rather than falling back to the entire server.

Cancelling an executor await or timing out a timeline request does not stop the
thread. Cleanup deliberately waits for it. Python cannot forcibly stop these
threads; request timeouts are not a total deadline for all work or DNS. Runtime
account startup uses public `preferred_connections()` and tries endpoints
sequentially in one tracked job, using the owned session. This retains endpoint
preference and avoids PlexAPI fast-connect threads surviving a returned result,
at the cost of longer startup if preferred endpoints are unreachable. Individual
connection and account requests have five-second timeouts.

Setup uses the same sequential resource selection with a separate short-lived HTTP
session, closed after the client scan on both success and failure. The optional
`require_secure` policy uses PlexAPI's `preferred_connections(ssl=True)` and rejects
direct HTTP URLs; it is preserved through setup retries and saved configuration.
HTTP certificate verification and the WebSocket library's default TLS verification
remain enabled. Relative artwork URLs use the connected server's URL builder so
discovered HTTPS endpoints and resource tokens survive URL generation. See the
[secure connection setup instructions](../README.md#secure-plex-server-connections).

## Browser sign-in

Setup uses the public pre-discovery hooks to select Local or MyPlex, then the
ordinary manual-entry and additional-configuration hooks for server/player and
artwork selection. `PlexSignIn` wraps the installed PlexAPI `MyPlexPinLogin(oauth=True)`:
create a strong PIN and browser URL, then check once when the user chooses Continue.
The integration has a five-minute setup deadline and offers restart; it does not
start PlexAPI polling threads. No account password is collected by the browser branch.
The approved account token is saved only with the completed player configuration;
runtime obtains the selected server's resource token and discovers its current
endpoints again. Saved server selection uses a machine identifier, so duplicate
server names and renames do not change the selected server. MyPlex setup exposes
only server selection and the secure-connection option; custom addresses and ports
belong to Local setup. Existing password configurations still load.

The installed framework's OAuth listener/relay handles authorization-code
callbacks. Plex's provider-specific PIN approval returns the token through a PIN
check, so the integration continues to use its pre-discovery setup hooks on
framework 1.14.2 and does not opt into that listener. The framework now validates
the final selected device identity before persistence; setup keeps that duplicate
check intact. See
[Plex authentication](https://developer.plex.tv/pms/#section/API-Info/Authenticating-with-Plex)
and [PlexAPI's login helper](https://python-plexapi.readthedocs.io/en/latest/modules/myplex.html#plexapi.myplex.MyPlexPinLogin).

Sign-in calls use requests' per-call session ownership; server scans own a
short-lived shared session. Setup HTTP work runs in an executor and cancellation
drains the submitted job before propagating. There is no session or background
poller waiting between form submissions. Setup submissions are serialized; restart,
abort, errors, and completion clear temporary sign-in state. Tokens and passwords
are excluded from configuration reprs. Tests mock the HTTP boundary and exercise
the real PlexAPI PIN helper, routing, expiry, retry, abort, token persistence,
server-token selection, and reconnects. Live browser/Remote validation is still
required. This flow uses PlexAPI's existing access-token login, rather than its
separate JWT login with device keys and token refresh.

## Intentional policy retained

There are no custom driver handlers for connect, disconnect, standby, wake,
subscriptions, unsubscribe, or client disconnection. The default policy applies
integration-wide: standby/disconnect stop all devices and retain subscription
intent and entity definitions; wake/connect replay valid requests and share work
with subscription processing. Unsubscribe withdraws intent and cleans up unused
devices under the default rules. Client disconnection withdraws that client's
requests; device removal removes entities and awaits full device shutdown.
There is no partial-disconnect mode or poller surviving standby.

A connected server with no active player session intentionally reports player
power OFF while remaining available. Session selection, revision checks, artwork
placeholders, delayed idle transitions, and timeline-based play/pause are retained.
The entry point awaits `driver.run()` and guarantees `driver.shutdown()` when
initialization fails or the run task exits/cancels. Forced process termination
still depends on operating-system resource reclamation.

## Regression coverage and limits

Controlled callbacks, events, and mocked HTTP boundaries test the actual installed
base class and driver: shared startup, readiness/events, creation and snapshot
failure, startup cancellation, disconnect during threaded creation, cancelled
cleanup callers, reconnect during cleanup, dead-listener and initial-failure
recovery, standby during retry delay, cleanup failure isolation, task ordering,
runtime request cancellation, endpoint preference, wake/subscription overlap,
retained definitions, unsubscribe, per-client disconnection, removal, and shutdown.
Additional 1.14.2 regression tests cover cancellation and original-error
preservation when pre-return cleanup also fails, explicit connect overlapping
watchdog initialization, capped recovery delays, and final setup identity
collisions. Setup test doubles explicitly implement `contains()` so an empty
configuration manager does not accidentally report a duplicate. The existing
setup and media tests also run. No missing framework guarantee was found in these
scenarios requiring a private-helper workaround or minimal framework reproducer.

Live Plex playback, real socket loss/authentication, physical Remote standby/wake,
physical-device shutdown, hosted CI, and native packaging were not validated in
this review.
