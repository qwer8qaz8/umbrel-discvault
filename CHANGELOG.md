# Changelog

## v0.4.8
- Added local system timestamps (`YYYY-MM-DD HH:MM:SS` with `tzdata` and `TZ=America/Chicago`).
- Persisted logs to `/config/discvault.log` (with automatic size rotation and tail preload on startup).
- Tracked per-stage and total rip/encode/sync durations in logs, `/config/ripped_history.json`, and Discord completion embeds.
- Added adaptive historical ETA estimation that learns from past rip durations (`duration_seconds` / `source_duration_seconds` or track count) to improve completion estimates over time.

## v0.4.4
- Added Blu-ray (`UDF`) disc detection & ripping support via `HandBrakeCLI --scan`, `libbluray-bin`, `libaacs0`, and `libbdplus0` (with `/config/aacs/KEYDB.cfg` support for encrypted Blu-rays).

## v0.4.3
- Added persistent rip history (`/config/ripped_history.json`) so discs remain tracked even after moving ripped files out of DiscVault's media folder into Jellyfin.
- Automatically skips re-ripping discs already recorded in history (with `POST /api/scan?force=true`, `GET /api/history`, and `DELETE /api/history` endpoints).

## v0.4.2
- Added live HandBrake Pass (`1/2`, `2/2`), ETA, and encode speed (`fps`) telemetry on the dashboard and `/api/status`.
- Expanded the activity log buffer to 250 lines with 10% milestone progress entries and output file sizes.

## v0.4.1
- Added live **Edit Title** override button so you can fix or set a movie/show title while a disc is actively ripping.

## v0.4.0
- Fixed `0xff` UTF-8 decode crash in `HandBrakeCLI` output (fixed Year 7 Part 1).
- Added `lsdvd` disc-title fallback when `blkid` returns an empty label (`Unknown DVD` fix) and stripped `HP1`–`HP8` shorthand prefixes.
- Added zero-storage **Re-Identify** button on Movies/TV library items.
- Switched default DVD container option to MKV for toggleable Jellyfin subtitles (while keeping existing MP4 settings intact).

## v0.3.3 - v0.3.4
- Added **Test Discord** button (`/api/test-discord`, `discvault_test_discord` MCP tool) and increased `HandBrakeCLI --scan` timeout to 120s.

## v0.3.0 - v0.3.2
- Modernized dashboard UI with Auto Mode default, multi-source metadata fallbacks (MusicBrainz, GnuDB, TMDb, TVMaze, iTunes), Discord webhooks, and `lsdvd` parser fix.
