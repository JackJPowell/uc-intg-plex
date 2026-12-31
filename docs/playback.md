# Playback and music

The integration browses Plex Media Server and sends playback commands to the
configured Plex app through Companion. The app must be open and support remote
control. Enable its remote-control setting where available. Initial setup finds
players from active local sessions; start something in the app before scanning.
After setup, advertised Companion endpoints can start playback while the app is
idle. Server-proxied commands remain a fallback when available.

See [Plex's Companion overview](https://support.plex.tv/articles/203082707-supported-plex-companion-apps/)
for the distinction between controllers and receivers. Command availability
depends on the receiver app and version. Server HTTPS settings do not change
the player's supported control protocol.

## Music behavior

- Browse artists, albums, tracks, recently added albums, and audio playlists.
- Play an artist, album, or playlist directly, or select a track. Track playback
  starts its album at the selected track. Tracks browsed inside a playlist retain
  the playlist as their playback context, including smart playlists.
- Next/Previous skip items. Fast Forward/Rewind move within the current item.
  Seek uses seconds in the Remote API and milliseconds in Plex Companion.
- Transport controls, volume, mute, shuffle, and repeat target the active media
  type reported by the player. If a short timeline poll fails, transport controls
  fall back to the last known session's media type.
- Play Next and Add to Queue edit the configured player's current server queue.
  They require a successful timeline response and reject a different server or
  media type. An idle player with no reported queue starts a new queue.
- Clear Playlist stops playback and empties the temporary queue, including its
  current item. It does not delete or edit saved Plex playlists. An idle player
  without a reported queue has nothing to clear.
- Global search includes music playlists. Music library searches query artists,
  albums, and tracks independently. Results are deduplicated and paginated
  without a fixed result cutoff. Broad searches can take longer on large libraries.

Plexamp-specific discovery, APIs, and compatibility validation are deferred.

## Validation on a Plex client

Automated tests use mocked network boundaries with the installed PlexAPI queue
and Companion command implementations. They verify request types, queue IDs,
single-queue creation, error handling, and cancellation ordering. A physical
Plex client and Remote are still needed to verify client-specific behavior:

1. Discover the client while it plays music, then leave it idle with Plex open.
2. Start an album from the Remote. Check title, track artist, album, artwork,
   duration, position, and transition to the next track.
3. Start a middle album track, then a middle playlist track. Verify the respective
   album/playlist order continues and only one play queue is created per start.
4. Test play/pause, next/previous, relative and absolute seeking, stop, volume,
   mute, shuffle, and each repeat mode.
5. Start playback in the Plex app, then enqueue a track and an album from the
   Remote. Verify Play Next precedes other queued additions and Add to Queue
   appends within Plex's Up Next region.
6. Clear the queue and confirm playback stops while the saved playlist remains.
7. Search for artists, albums, tracks, and playlists; check library scope and
   pagination. Confirm movies and episodes still browse and play normally.

If metadata updates but commands fail, check the app's Companion setting,
player reachability, and client support. If queue editing fails while basic
controls work, check whether its timeline reports a play queue ID and the
expected server. Failed mutations are not automatically retried because a
timeout may occur after the player or server has already acted.
