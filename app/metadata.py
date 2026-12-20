"""Disc identification and metadata lookup for DVDs and Audio CDs."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

import httpx
import musicbrainzngs

musicbrainzngs.set_useragent("DiscVault", "0.1.0", "https://github.com/qwer8qaz8/umbrel-discvault")

NOISE_TOKENS = {
    "WS", "FS", "FS_WS", "DVD", "DVD_VIDEO", "DISC", "DISC1", "DISC2",
    "D1", "D2", "NTSC", "PAL", "R1", "R2", "SPECIAL", "EDITION",
    "WIDESCREEN", "FULLSCREEN", "UNRATED", "EXTENDED", "COLLECTORS",
    "16X9", "AC3", "DTS", "VOL", "VOLUME",
}


@dataclass
class TrackMeta:
    number: int
    title: str


@dataclass
class DiscMetadata:
    kind: str  # "movie" | "tv" | "audio_cd"
    title: str
    year: Optional[str] = None
    artist: Optional[str] = None
    season: Optional[int] = None
    tracks: list[TrackMeta] = field(default_factory=list)
    source: str = "disc_label"

    @property
    def safe_title(self) -> str:
        cleaned = re.sub(r'[\\/:*?"<>|]', "", self.title).strip()
        return cleaned or "Unknown Disc"

    @property
    def folder_name(self) -> str:
        if self.kind == "movie":
            return f"{self.safe_title} ({self.year})" if self.year else self.safe_title
        if self.kind == "tv":
            return self.safe_title
        artist = re.sub(r'[\\/:*?"<>|]', "", self.artist or "Unknown Artist").strip()
        return f"{artist}/{self.safe_title}"


def clean_dvd_label(raw_label: str) -> tuple[str, Optional[str], Optional[int]]:
    """Parse an ISO9660 DVD volume label into (title_query, year, season)."""
    if not raw_label:
        return ("Unknown DVD", None, None)

    text = raw_label.strip().replace("_", " ").replace(".", " ")
    year_match = re.search(r"\b(19\d{2}|20\d{2})\b", text)
    year = year_match.group(1) if year_match else None

    season = None
    season_match = re.search(r"\bS(?:EASON)?\s*0?(\d{1,2})\b", text, re.IGNORECASE)
    if season_match:
        season = int(season_match.group(1))
        text = text[:season_match.start()] + " " + text[season_match.end():]

    # Remove trailing disc indicators like D1, DISC 1, and shorthand prefixes like HP7
    text = re.sub(r"\bD(?:ISC)?\s*\d+\b", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\bHP\s*\d+\b", "", text, flags=re.IGNORECASE)
    if year:
        text = text.replace(year, "")

    tokens = [t for t in text.split() if t.upper() not in NOISE_TOKENS]
    query = " ".join(tokens).strip().title() or raw_label.strip()
    return (query, year, season)


def classify_dvd_titles(durations_seconds: list[int], min_seconds: int = 600) -> str:
    """Classify a DVD as 'tv' or 'movie' based on title duration distribution."""
    feature_titles = [d for d in durations_seconds if d >= min_seconds]
    if not feature_titles:
        return "movie"
    episode_like = [d for d in feature_titles if 900 <= d <= 3900]
    long_movies = [d for d in feature_titles if d >= 4200]
    if len(episode_like) >= 3 and not long_movies:
        return "tv"
    return "movie"


def identify_dvd(
    raw_label: str,
    title_durations: list[int],
    tmdb_api_key: str = "",
    min_title_seconds: int = 600,
) -> DiscMetadata:
    """Identify a DVD using volume label, title lengths, and optional TMDb lookup."""
    query, year, season = clean_dvd_label(raw_label)
    kind = "tv" if season is not None else classify_dvd_titles(title_durations, min_title_seconds)

    if tmdb_api_key and query and query != "Unknown DVD":
        endpoint = "tv" if kind == "tv" else "movie"
        params = {"api_key": tmdb_api_key, "query": query}
        if year and kind == "movie":
            params["year"] = year
        try:
            resp = httpx.get(
                f"https://api.themoviedb.org/3/search/{endpoint}",
                params=params,
                timeout=8.0,
            )
            if resp.status_code == 200:
                results = resp.json().get("results") or []
                if results:
                    top = results[0]
                    title = top.get("title") or top.get("name") or query
                    date_str = top.get("release_date") or top.get("first_air_date") or ""
                    resolved_year = date_str[:4] if len(date_str) >= 4 else year
                    return DiscMetadata(
                        kind=kind,
                        title=title,
                        year=resolved_year,
                        season=season or (1 if kind == "tv" else None),
                        source="tmdb",
                    )
        except Exception:
            pass

    # Fallback 2: TVMaze (free, no API key) for TV series
    if kind == "tv" and query and query != "Unknown DVD":
        try:
            resp = httpx.get(
                "https://api.tvmaze.com/singlesearch/shows",
                params={"q": query},
                timeout=6.0,
            )
            if resp.status_code == 200:
                show = resp.json()
                premiered = show.get("premiered") or ""
                return DiscMetadata(
                    kind="tv",
                    title=show.get("name") or query,
                    year=premiered[:4] if len(premiered) >= 4 else year,
                    season=season or 1,
                    source="tvmaze",
                )
        except Exception:
            pass

    # Fallback 3: iTunes Search API (free, no API key) for Movies & TV
    if query and query != "Unknown DVD":
        try:
            media_type = "tvShow" if kind == "tv" else "movie"
            resp = httpx.get(
                "https://itunes.apple.com/search",
                params={"term": query, "media": media_type, "limit": 3},
                timeout=6.0,
            )
            if resp.status_code == 200:
                results = resp.json().get("results") or []
                if results:
                    top = results[0]
                    title = top.get("collectionName") or top.get("trackName") or query
                    rel_date = top.get("releaseDate") or ""
                    resolved_year = rel_date[:4] if len(rel_date) >= 4 else year
                    return DiscMetadata(
                        kind=kind,
                        title=title,
                        year=resolved_year,
                        season=season or (1 if kind == "tv" else None),
                        source="itunes",
                    )
        except Exception:
            pass

    return DiscMetadata(
        kind=kind,
        title=query,
        year=year,
        season=season or (1 if kind == "tv" else None),
        source="disc_label",
    )


def _lookup_gnudb_cd(disc_id: str, track_count: int) -> Optional[DiscMetadata]:
    """Fallback CDDB lookup on gnudb.org when MusicBrainz has no match."""
    if not disc_id:
        return None
    try:
        query_url = f"https://gnudb.gnudb.org/~cddb/cddb.cgi?cmd=cddb+query+{disc_id}+{track_count}&hello=discvault+umbrel.local+DiscVault+0.3&proto=6"
        resp = httpx.get(query_url, timeout=8.0)
        if resp.status_code != 200:
            return None
        lines = [l.strip() for l in resp.text.splitlines() if l.strip()]
        if not lines:
            return None
        category = None
        matched_id = disc_id
        for line in lines:
            parts = line.split(" ", 3)
            if line.startswith("200 ") and len(parts) >= 3:
                category, matched_id = parts[1], parts[2]
                break
            if len(parts) >= 2 and parts[0] in ("rock", "pop", "jazz", "classical", "soundtrack", "misc", "folk", "country", "blues", "data"):
                category, matched_id = parts[0], parts[1]
                break
        if not category:
            return None

        read_url = f"https://gnudb.gnudb.org/~cddb/cddb.cgi?cmd=cddb+read+{category}+{matched_id}&hello=discvault+umbrel.local+DiscVault+0.3&proto=6"
        read_resp = httpx.get(read_url, timeout=8.0)
        if read_resp.status_code != 200:
            return None
        dtitle = ""
        dyear = None
        tracks: list[TrackMeta] = []
        for raw in read_resp.text.splitlines():
            if raw.startswith("DTITLE="):
                dtitle += raw.split("=", 1)[1]
            elif raw.startswith("DYEAR="):
                y = raw.split("=", 1)[1].strip()
                if len(y) == 4 and y.isdigit():
                    dyear = y
            elif raw.startswith("TTITLE"):
                k, v = raw.split("=", 1)
                idx = int(k.replace("TTITLE", "")) + 1
                tracks.append(TrackMeta(number=idx, title=v.strip()))
        if "/" in dtitle:
            artist, album = [p.strip() for p in dtitle.split("/", 1)]
        else:
            artist, album = "Unknown Artist", dtitle.strip() or "Unknown Album"
        if tracks or dtitle:
            return DiscMetadata(
                kind="audio_cd",
                title=album,
                artist=artist,
                year=dyear,
                tracks=tracks or [TrackMeta(number=i, title=f"Track {i:02d}") for i in range(1, track_count + 1)],
                source="gnudb",
            )
    except Exception:
        pass
    return None


def identify_audio_cd(disc_id: str, track_count: int) -> DiscMetadata:
    """Look up an audio CD across MusicBrainz -> GnuDB (CDDB) -> fallback."""
    if disc_id:
        try:
            result = musicbrainzngs.get_releases_by_discid(
                disc_id, includes=["artists", "recordings"]
            )
            disc = result.get("disc") or {}
            releases = disc.get("release-list") or []
            if releases:
                rel = releases[0]
                album = rel.get("title", "Unknown Album")
                artist_credit = rel.get("artist-credit") or []
                artist = (
                    artist_credit[0].get("artist", {}).get("name", "Unknown Artist")
                    if artist_credit and isinstance(artist_credit[0], dict)
                    else "Unknown Artist"
                )
                date = rel.get("date", "")
                year = date[:4] if len(date) >= 4 else None
                tracks: list[TrackMeta] = []
                for medium in rel.get("medium-list") or []:
                    for trk in medium.get("track-list") or []:
                        num = int(trk.get("position", len(tracks) + 1))
                        rec = trk.get("recording") or {}
                        tracks.append(TrackMeta(number=num, title=rec.get("title", f"Track {num:02d}")))
                    if tracks:
                        break
                return DiscMetadata(
                    kind="audio_cd",
                    title=album,
                    artist=artist,
                    year=year,
                    tracks=tracks,
                    source="musicbrainz",
                )
        except Exception:
            pass

        gnudb_meta = _lookup_gnudb_cd(disc_id, track_count)
        if gnudb_meta:
            return gnudb_meta

    return DiscMetadata(
        kind="audio_cd",
        title=f"Audio CD ({disc_id[:8]})" if disc_id else "Unknown Audio CD",
        artist="Unknown Artist",
        tracks=[TrackMeta(number=i, title=f"Track {i:02d}") for i in range(1, track_count + 1)],
        source="fallback",
    )
