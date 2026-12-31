# Plex Integration for Unfolded Circle Remote — Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## v1.7.0

### Added
- Play artists, albums, and saved music playlists from the media browser and search results.
- Play Next, Add to Queue, and Clear Playlist for the configured player's temporary play queue, including playback started in the Plex app. Clearing stops playback and leaves saved playlists intact.
- Shuffle and repeat controls with music-aware Companion commands and reported state.

### Fixed
- Next/Previous now skip playback items, Fast Forward/Rewind seek within the current item, and directional commands navigate the client UI.
- Stop, seek, volume, mute, and skip commands target the active media type instead of always targeting video.
- Starting a track retains its album or browsed playlist order, using a single play queue.
- Music search queries artists, albums, and tracks explicitly, removes the 200-result cap, and preserves library scope on errors.
- Show track artists for compilations in browse and search results, matching now playing.

## v1.6.1

### Changed
- Updated and pinned dependencies, with improved connection lifecycle reliability.

## v1.6.0

### Added
- A **Local / MyPlex** connection choice with separate setup screens. Local setup accepts a server address or `plex.direct` URL and auth token.
- **Sign in with Plex** for MyPlex: approve access on Plex's website, then choose a server and player without entering your Plex password in the integration. MyPlex discovers server addresses and ports automatically; use Local setup for a custom URL. Supports retrying or restarting sign-in. Existing username/password configurations remain supported.
- Support for Plex Media Server with **Secure connections: Required**. Enable **Require secure server connections (HTTPS only)** during setup. MyPlex finds a secure server address automatically; direct setup accepts an HTTPS address matching your server's certificate. Certificate verification remains enabled.

### Changed
- Playback and media controls use Plex's Companion player API, preferring a direct connection to the configured player and falling back to control through the server when available. Supported commands depend on the Plex app and version.
- Media controls no longer block other integration activity while waiting for a player to respond.

### Fixed
- Fixed setup treating an unchecked secure-connections option as enabled, which could cause unexpected certificate errors when connecting to a local IP address.
- Start movies, episodes, and tracks directly from the Remote's media browser or search results while the configured Plex player is idle. Keep Plex open with remote control enabled; initial setup still requires active playback to find the player.
- Fixed playback requests creating duplicate play queues, improving reliability when starting an item from the Remote.
- Fixed connections and reconnects when a server address already includes a port, including HTTPS addresses.
- Fixed artwork URLs for secure servers and servers discovered through MyPlex.
- Unsupported commands, unavailable players, and failed playback requests now report an error to the Remote instead of appearing successful.

### Compatibility
- Plex's modern Android TV app restores discovery and playback control through the Companion player API in **2027.0.0 Beta 1**, with support expected in the next stable release. Enable **Settings > Advanced > Allow Remote Control** to use playback from the Remote's media browser. Earlier app versions may show now-playing information without accepting player API commands. See [Plex's beta release notes](https://forums.plex.tv/t/plex-for-mobile-tvs-android-ios-android-tv-tvos-beta-release-notes/912796/118). Live-device playback has not been validated by this integration update.
- The secure connection option applies to Plex Media Server. Direct control connections to Plex players may still use HTTP, depending on the player's API.

## v1.4.4 - 2026-11-28

### Changed
- Updated ucapi-framework to 1.9.11.

### Fixed
- Fixed startup and reconnect after standby hanging due to a connection lock collision in ucapi-framework 1.9.10. The framework update resolves the issue without changes to Plex connection handling.

## v1.4.3 - 2026-11-27

### Changed
- Updated ucapi-framework to 1.9.10 for improved connection recovery and exponential retry backoff.
- Reduced the initial reconnect delay from 5 seconds to 0.5 seconds.

### Fixed
- Retry failed initial connections when the network is unavailable at startup or after wake, and cancel pending retries when entering standby.
- Treat Plex WebSocket connection timeouts as failed connections so the framework can retry.

## v1.4.1 - 2026-10-10

### Fixed
- Improved play/pause reliability, including after reconnecting and during music playback.
- Smoother playback progress updates and corrected progress tracking after reconnecting or switching media.

## v1.4.0 - 2026-10-08

### Added
- Media-specific placeholder artwork for TV, movies, and music when no image is available, plus a "Nothing playing on Plex" image when idle.
- A **Show Placeholder Artwork** setup option to enable or disable missing-artwork placeholders and the idle image. Enabled by default for new and existing configurations.
- Track artist and album information in now playing, with album artist used when the track artist is unavailable.
- Small (60 pixel), medium (100 pixel), and large (420 pixel) now-playing artwork variants for the remote UI.

### Changed
- Artwork now falls back to the next available image when the selected TV or movie artwork is missing, including programme images from Live TV guides.
- TV and movie artwork preferences now apply consistently to now playing, media browsing, and search results. Music uses track or album cover artwork.
- Now-playing default images and browse thumbnails are resized to a 480 pixel bounding box, preserving aspect ratio. Plex artwork uses the server's image transcoder; embedded placeholders are resized locally.
- Idle artwork appears after a short delay when playback stops, avoiding flashes between playlist items, and clears the previous item's details.

### Fixed
- Correctly track the active item when Plex lists multiple sessions for the same player, ignoring late pause/stop events from previous sessions and outdated metadata responses.
- Handle buffering notifications as active playback and tolerate playback notifications without a position.
- Clear stale artist, album, and episode labels when switching media, and report the correct content types for music, TV episodes, movies, and clips.
- Display season/episode labels without extra Plex requests or missing-number text.
- Preserve saved TV and movie artwork choices when reopening setup.
- Handle absolute artwork URLs, including external Live TV guide images, without prefixing the Plex server address or attaching its authentication token.

## v1.2.3 - 2026-04-10

### Changed
- Updated ucapi to 0.6.0, ucapi-framework to 1.9.1, and plexapi to 4.18.1.

---

## v1.2.2 - 2026-03-21

### Changed
- Applied a temporary workaround that results in the browse media icon displaying properly. Will be addressed properly with next firmware release.

---

## v1.2.1 - 2026-03-20

### Added
- Media browsing support with a structured library hierarchy (Movies, TV Shows, Music).
- On Deck section at the top of the browse tree, showing in-progress content across all libraries.
- Media search support across all library sections.
- Play media command, allowing items selected from the browser to be queued and played on the active client.

### Changed
- Playback now prefers a direct client connection over the server-proxied session, improving compatibility and reducing 404 errors on devices such as the Nvidia Shield.
- Plex Web clients are filtered out as a playback target, as they do not support the required playback API.

---

## v1.1.3 - 2026-03-09

These were all under the hood changes to ease future development.

### Changed
- Updated internal framework dependency to improve stability.

---

## v0.1.0 - 2025-01-22

### Added
- First release. Control Plex clients on your local network from your Unfolded Circle Remote.
