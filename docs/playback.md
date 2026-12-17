# Client control and browse-to-play

Reviewed on December 17, 2026 against the installed PlexAPI implementation and
Plex's published Companion documentation and app release notes.

The integration uses `plexapi.client.PlexClient`, including when it obtains a
player from `PlexSession.player`. The previous import through `plexapi.server`
was a re-export of that same class. PlexAPI implements Plex Companion's HTTP
`/player/` commands, target client identifier header, command IDs, server routing,
play queues, and Android response-format workarounds. See the
[PlexAPI client documentation](https://python-plexapi.readthedocs.io/en/latest/modules/client.html)
and [Plex's protocol documentation](https://github.com/plexinc/plex-media-player/wiki/Remote-control-API).

Companion remains the appropriate shared protocol for this integration. Replacing
PlexAPI with hand-written HTTP would still require the receiving app to implement
Companion. Android TV key injection or app deep links would need a separate,
platform-specific integration and cannot provide a general Plex client fallback.
Chromecast uses a different receiver protocol and would require separate discovery
and control support; it is not a transparent replacement for Companion.

## Playback path

The Remote's media browser/search exposes movies, episodes, and tracks as playable
items. Their `media_id` is a Plex library rating key. Selecting Play sends
`media_player.play_media` to the entity, which validates that key and calls the
device's `async_play_media()`.

The device queries the server's advertised `clients()` and selects the configured
machine identifier, so an idle app can receive playback without an active session.
It prefers that direct Companion endpoint and falls back to the current session's
server-proxied player when discovery returns no matching client or fails with a
PlexAPI/request error. The app need not already be playing after setup; initial
setup discovery still requires active playback. A stale direct endpoint is not
reused after refreshed discovery. Products are not rejected by name: actual
endpoint behavior determines whether the request works.

PlexAPI fetches the selected item and `PlexClient.playMedia(item, offset=0)` creates
one queue and sends its container key. The old implementation created a queue
explicitly and also supplied `playQueue=queue`; the installed PlexAPI ignores that
as a queue override, creates another queue, and forwards the object as an HTTP
parameter. The extra queue and parameter have been removed.

Normal media-player commands share client resolution, cache the selected route,
and execute HTTP work through the device's tracked executor boundary. Unsupported
operations return NOT_IMPLEMENTED, connection/request failures return
SERVICE_UNAVAILABLE, and other failures return SERVER_ERROR. No failed playback
command is automatically retried on a second route: a timeout can occur after a
player has already started playback. Success means the HTTP command completed;
WebSocket session notifications remain the source of actual playback state.

## Modern Android TV

Plex's official **2027.0.0 Beta 1** notes, published December 15, 2026, announce
restored local-network discovery and playback control for Android TV, Fire TV,
and tvOS, controlled by **Settings > Advanced > Allow Remote Control**. See
[the release notes](https://forums.plex.tv/t/plex-for-mobile-tvs-android-ios-android-tv-tvos-beta-release-notes/912796/118).
This is evidence for that beta; it does not establish availability in every stable
build. Earlier new-experience builds may lack a receiving Companion endpoint.
Server session visibility alone does not establish that the app accepts controls.

For hardware validation, open Plex on the TV, enable remote control where offered,
and ensure the integration can reach the player's advertised LAN endpoint. After
configuring the client, leave Plex idle and select a movie, episode, and track from
the Remote's browser. Check playback and subsequent play/pause, seeking, and stop.
Repeat after app restart and Remote standby/wake. Check the app version first if
browsing works but no player is discoverable or commands return 404. There is no
client-agnostic way to force playback on an app without a supported receiving API.

## Lifecycle and validation

The device remains an `ExternalClientDevice` under `ucapi-framework==1.12.5`.
Initialization still waits for the WebSocket and initial session snapshot; player
discovery is command-time work and is not a readiness requirement. Default driver
standby, wake, subscription, removal, and shutdown behavior is retained. A server
can remain connected while an idle player reports OFF. See
[the lifecycle review](code_guidelines.md#device-lifecycle).

Discovery and commands use `run_blocking()` so disconnect rejects new work and
drains outstanding HTTP jobs before closing sessions. Cancellation propagates;
it does not stop an already running thread or undo a delivered playback request.
Discovery results are checked against the current server generation before they
are cached. Resources and player references are cleared by existing cleanup hooks.

Regression tests use the real installed `PlexClient.playMedia` implementation
with mocked HTTP boundaries to verify browse IDs, single-queue playback, video
and music types, idle client selection, proxy fallback, error status codes,
executor use, and cancellation/cleanup. No live Plex server, Android TV, or physical
Remote was used. Stable app support, advertised endpoint reachability, and actual
playback require hardware validation.
