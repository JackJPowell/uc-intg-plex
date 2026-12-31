[![Discord](https://badgen.net/discord/online-members/zGVYf58)](https://discord.gg/zGVYf58)
![GitHub Release](https://img.shields.io/github/v/release/jackjpowell/uc-intg-plex)
![GitHub Downloads (all assets, all releases)](https://img.shields.io/github/downloads/jackjpowell/uc-intg-plex/total)
<a href="#"><img src="https://img.shields.io/maintenance/yes/2026.svg"></a>
[![Buy Me A Coffee](https://img.shields.io/badge/Buy_Me_A_Coffee&nbsp;☕-FFDD00?logo=buy-me-a-coffee&logoColor=white&labelColor=grey)](https://buymeacoffee.com/jackpowell)

# Plex integration for Unfolded Circle Remotes

Using [uc-integration-api](https://github.com/aitatoi/integration-python-library)

The driver lets you control your Plex clients with the Unfolded Circle Remote Two. The capabilities are limited due to API support of the clients but works well for controlling media playback and makes great use of the media widget. 

This integration pairs great with Android devices like the Nvidia Shield as they do not provide a way to populate the media widget with poster, title, or position information. This has been tested with iOS and Android clients.

The integration supports movie, TV, and music libraries. Music browsing includes
artists, albums, tracks, and saved music playlists, with playback on a configured
Plex client that accepts Companion remote control.

The setup flow should guide you through the process but the only thing I'll point out is that the plex client must be actively playing for it to be seen during setup. 

## Connecting to Plex

Setup first asks how you would like to connect:

- **Local:** enter your server address and auth token. The address can be a local
  hostname/IP or a full HTTPS `plex.direct` URL. Enable **Require secure server
  connections** when needed.
- **MyPlex — sign in with Plex:** open the sign-in link on your phone or computer,
  sign in on Plex's website, and approve **Unfolded Circle Plex**. Return to setup
  and choose **Continue**. Your Plex password is never entered in the integration.
  Choose a server from your account, then select the player. MyPlex discovers the
  server address and port automatically. Secure server connections default to
  enabled on this path. Use Local setup if you want to supply a custom URL.

If approval is still pending, finish it on Plex's page and continue again. Choose
**Restart sign-in** if the link expires or cannot be checked. If no servers are
listed, check that you signed in to the right account and continue to scan again.
The Plex player must be actively playing during initial setup so it can be found.

MyPlex authorization is saved as a token for reconnects; it does not require
storing your Plex password. Existing username/password configurations continue to
work. If access is revoked in Plex, reconfigure the player and sign in again.

## Media Player
Supported attributes:
 - Playback controls (availability depends on the Plex client):
   - Play
   - Pause
   - Stop
   - Seeking
   - Fast Forward and Rewind
   - Next and Previous
   - Shuffle and repeat (off, one, all)
   - Play now, play next, add to queue, and clear the playback queue

## Browse and start playback

Browse or search the Plex library from the Remote's media player and select a
movie, episode, artist, album, music playlist, or track to play on the configured client. The Plex app can be
idle, but must be open and accept Companion remote control. Initial setup still
requires active playback to discover the client.

Music libraries offer **All Artists** and **Recently Added** albums. Open an
artist to browse albums, then tracks; artists and albums can also be played
directly. **Music Playlists** at the browse root lists the account's saved audio
playlists. Selecting a track starts its album at that track; selecting a track
inside a playlist preserves that playlist's order. Compilation tracks display
the track artist when Plex provides one.

Search includes artist, album, and track titles, plus music playlists in global
or playlist searches. A library-scoped search stays within that library, and
matching results remain available through pagination beyond the first 200 items.

Use **Play Next** or **Add to Queue** to insert tracks, albums, artists, or playlists
into the player's existing queue. If the player is idle and reports no queue,
these actions start a new queue. Queue editing requires the player to report a
queue belonging to the configured server, with the same media type. **Clear
Playlist** stops playback and empties this temporary queue; saved Plex playlists
are retained. Next/Previous skip tracks; Fast Forward/Rewind seek within a track.

These changes cover standard Plex music libraries and Companion controls.
Plexamp-specific discovery, features, and compatibility validation are deferred.

For the modern Android TV app, Plex's 2027.0.0 Beta 1 notes announce restored
remote control under **Settings > Advanced > Allow Remote Control**. Availability
depends on the installed app version. See [client control and troubleshooting](docs/playback.md)
for the implementation, sources, and hardware validation steps.

## Secure Plex server connections

Enable **Require secure server connections (HTTPS only)** during setup to use a
server configured with **Secure connections: Required**.

- **MyPlex:** sign in on Plex's website and choose your server. PlexAPI discovers
  certificate-compatible HTTPS endpoints; HTTP endpoints are excluded when the
  secure option is enabled.
- **Direct connection:** enter a certificate-matching URL such as
  `https://192-168-1-10.SERVER-CERTIFICATE-ID.plex.direct:32400` and an auth token,
  or your own HTTPS hostname with a valid certificate. Use your server's actual
  published hostname. An embedded port takes precedence over the separate port
  field; otherwise the port defaults to 32400. Specify port 443 for a proxy using
  the standard HTTPS port.

For an existing configuration, set `"require_secure": true` and supply the HTTPS
address when using a direct token connection, then restart the integration. Old
configurations default to allowing HTTP. An explicit HTTPS URL is preserved even
when the secure option is off.

Certificate verification stays enabled for HTTPS and WSS. Plex's certificate
usually does not match a raw IP address; MyPlex discovery supplies the appropriate
`plex.direct` hostname. DNS rebinding protection may need a `plex.direct` exception
on your network. See [Plex's secure connection guide](https://support.plex.tv/articles/206225077-how-to-use-secure-server-connections/).

API requests, WebSocket notifications, and server-generated artwork URLs use the
connected server endpoint. Companion commands sent directly to a player are a
separate connection and may still use HTTP; this setting requires HTTPS for the
media server, rather than changing the player's supported protocol. The player
must also be able to reach the server's HTTPS endpoint for browse-to-play to work.

## Artwork settings

Setup lets you choose series, season, or episode posters or series background art for TV,
and posters or background art for movies. These choices apply to now playing, browse
results, and search results. Missing artwork falls back to the next available image.

The **Show Placeholder Artwork** checkbox controls both missing-artwork placeholders and
the idle image. It defaults to enabled, including for existing configurations without
the `show_placeholders` field. Disable it in setup or set `"show_placeholders": false`
in the device configuration to leave missing artwork blank.

Now playing provides small (60), medium (100), and large (420 pixel) image variants for
the UI, plus a 480 pixel default image. Plex artwork uses its image transcoder with
aspect ratio preserved; embedded placeholders are resized locally. Browse thumbnails
use a 480 pixel bounding box.

## Usage
The simpliest way to get started is by uploading this integration to your unfolded circle remote. You'll find the option on the integration tab in the web configurator. Simply upload the .tar.gz file attached to the release. This option is nice and doesn't require a separate docker instance to host the package. However, upgrading is a fully manual process. To help with this, a docker image is also provided that allows you to run it externally from the remote and easily upgrade when new versions are released. 

### Docker
```
docker run -d --name=uc-intg-plex --network host -v </local/path>:/config --restart unless-stopped ghcr.io/jackjpowell/uc-intg-plex:latest
```

### Docker Compose
```
services:
  uc-intg-plex:
    image: ghcr.io/jackjpowell/uc-intg-plex:latest
    container_name: uc-intg-plex
    network_mode: host
    volumes:
      - </local/path>:/config
    environment:
      - UC_INTEGRATION_HTTP_PORT=9090
    restart: unless-stopped
```

### Upgrading existing containers

Dependencies are installed in `/opt/venv` during the image build. Startup uses
`/opt/venv/bin/python -u intg-plex/driver.py` explicitly. If an existing deployment
preserves a custom command, remove that override or replace it with this command.
Recreate the container with the existing `/config` volume to retain configuration.

### Development and releases

Use Python 3.14 and uv:

```shell
uv sync --locked
uv run --locked python intg-plex/driver.py
```

See [development instructions](docs/code_guidelines.md) and
[release instructions](docs/releasing.md). Dependencies are declared in
`pyproject.toml` and locked in `uv.lock` for local development, CI, and Docker.
