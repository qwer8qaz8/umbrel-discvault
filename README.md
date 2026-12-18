# DiscVault — Custom Umbrel App Store & Auto-Ripper

**DiscVault** is a custom Umbrel App Store & Docker application that watches your optical drive (`/dev/sr0`) and automatically rips, identifies, and compresses DVDs and Audio CDs.

## Features
- **Audio CDs**: Rips via `cdparanoia`, looks up track/album/artist metadata from **MusicBrainz** (free, no key needed), tags with `mutagen`, and encodes to **FLAC** or **MP3** in `/media/Music/<Artist>/<Album>/`.
- **DVDs (Movies & TV Series)**: Decrypts via `libdvdcss2` (or `makemkvcon` if mounted), identifies Movie vs. TV Series from disc label + title durations + optional **TMDb** lookup, compresses with **HandBrakeCLI** to `.mp4`/`.mkv`, and **automatically deletes raw staging files** so it never hoards storage.
- **Web Dashboard** (Port `8383`): Live rip/encode progress, library browser, settings, and activity logs.
- **Cloud Storage Ready**: Built-in `rclone` sync hook (optional, disabled by default).
- **Private GitHub Updates**: Multi-arch (`linux/amd64`, `linux/arm64`) GitHub Actions workflow publishes to GHCR on every push to `main`.

## Installing on UmbrelOS
1. In UmbrelOS, open **App Store** -> **... (Community App Stores)**.
2. Add your private GitHub repository URL (`https://github.com/qwer8qaz8/umbrel-discvault`). *(Note: for a private repo, ensure Umbrel has a GitHub PAT or SSH key configured if required, or use a fine-grained read-only token in the clone URL.)*
3. Install **DiscVault** from the store.

## Remote Access Without Tailscale (Cloudflare Tunnel)
To expose your Umbrel MCP endpoint or DiscVault remotely without connecting to Tailscale:
1. Install the **Cloudflare Tunnel (`cloudflared`)** app on Umbrel (or run `cloudflared` on the Umbrel host).
2. Create a tunnel in the Cloudflare Zero Trust dashboard and point a subdomain (e.g., `umbrel-mcp.yourdomain.com`) to your Umbrel's local MCP port (e.g., `http://localhost:<MCP_PORT>`).
3. Put a **Cloudflare Access** policy (Service Token or email allowlist) in front of it so only authorized clients/agents can reach it.
