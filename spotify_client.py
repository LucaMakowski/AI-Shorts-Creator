"""
Spotify integration for the Pinterest Edit tool.

What it does
------------
1. Looks up a track by Spotify URL or search query.
2. Returns tempo (BPM), energy, and track metadata.
3. Downloads the 30-second preview MP3 if available.

Setup (one-time, free)
----------------------
1. Go to https://developer.spotify.com/dashboard and create an app.
2. Copy the Client ID and Client Secret.
3. Set them as environment variables:
       export SPOTIPY_CLIENT_ID="your_client_id"
       export SPOTIPY_CLIENT_SECRET="your_client_secret"
   Or pass them directly when constructing SpotifyClient.

Note on full tracks
-------------------
The Spotify API only provides 30-second preview clips.
To use a full song, export it from Spotify (if you own it) or provide
your own MP3 file via the --music flag.
"""

import os
import re
import logging
import requests
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

try:
    import spotipy
    from spotipy.oauth2 import SpotifyClientCredentials
    SPOTIPY_AVAILABLE = True
except ImportError:
    SPOTIPY_AVAILABLE = False


@dataclass
class TrackInfo:
    name: str
    artist: str
    bpm: float
    energy: float          # 0.0–1.0  (how intense/loud)
    danceability: float    # 0.0–1.0
    duration_ms: int
    preview_url: str | None   # 30-second MP3, may be None
    spotify_url: str

    @property
    def beats_per_second(self) -> float:
        return self.bpm / 60.0

    def seconds_per_beat(self) -> float:
        return 60.0 / self.bpm

    def label(self) -> str:
        return f"{self.artist} – {self.name} ({self.bpm:.0f} BPM)"


class SpotifyClient:
    def __init__(
        self,
        client_id: str | None = None,
        client_secret: str | None = None,
    ):
        """
        Args:
            client_id:     Spotify app Client ID.
                           Falls back to env var SPOTIPY_CLIENT_ID.
            client_secret: Spotify app Client Secret.
                           Falls back to env var SPOTIPY_CLIENT_SECRET.
        """
        if not SPOTIPY_AVAILABLE:
            raise ImportError(
                "spotipy is not installed. Run: pip install spotipy"
            )

        cid = client_id or os.getenv("SPOTIPY_CLIENT_ID")
        csecret = client_secret or os.getenv("SPOTIPY_CLIENT_SECRET")

        if not cid or not csecret:
            raise ValueError(
                "Spotify credentials missing.\n"
                "Set SPOTIPY_CLIENT_ID and SPOTIPY_CLIENT_SECRET env vars,\n"
                "or get free credentials at https://developer.spotify.com/dashboard"
            )

        self._sp = spotipy.Spotify(
            auth_manager=SpotifyClientCredentials(
                client_id=cid,
                client_secret=csecret,
            )
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_track(self, url_or_query: str) -> TrackInfo:
        """
        Resolve a Spotify track URL or a plain search query to a TrackInfo.

        Examples
        --------
        client.get_track("https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC")
        client.get_track("Kendrick Lamar HUMBLE")
        """
        track_id = self._resolve_id(url_or_query)
        track = self._sp.track(track_id)
        features = self._sp.audio_features(track_id)[0] or {}

        return TrackInfo(
            name=track["name"],
            artist=", ".join(a["name"] for a in track["artists"]),
            bpm=features.get("tempo", 120.0),
            energy=features.get("energy", 0.7),
            danceability=features.get("danceability", 0.7),
            duration_ms=track["duration_ms"],
            preview_url=track.get("preview_url"),
            spotify_url=track["external_urls"]["spotify"],
        )

    def download_preview(self, track: TrackInfo, output_dir: str = ".") -> str | None:
        """
        Download the 30-second preview MP3 for a track.

        Returns the local file path, or None if no preview is available.
        """
        if not track.preview_url:
            logger.warning("No 30s preview available for: %s", track.label())
            return None

        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        safe_name = re.sub(r'[^\w\-]', '_', f"{track.artist}_{track.name}")[:60]
        filepath = out_dir / f"{safe_name}_preview.mp3"

        try:
            r = requests.get(track.preview_url, timeout=30)
            r.raise_for_status()
            filepath.write_bytes(r.content)
            print(f"Preview downloaded → {filepath}")
            return str(filepath)
        except Exception as exc:
            logger.error("Preview download failed: %s", exc)
            return None

    def search_track(self, query: str) -> TrackInfo:
        """Search Spotify for a track by name/artist string."""
        results = self._sp.search(q=query, type="track", limit=1)
        items = results.get("tracks", {}).get("items", [])
        if not items:
            raise ValueError(f"No Spotify track found for: {query!r}")
        track_id = items[0]["id"]
        return self.get_track(f"https://open.spotify.com/track/{track_id}")

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _resolve_id(self, url_or_query: str) -> str:
        """Extract track ID from a Spotify URL, URI, or fall back to search."""
        # Spotify URI:  spotify:track:4uLU6hMCjMI75M1A2tKUQC
        m = re.search(r"spotify:track:([A-Za-z0-9]+)", url_or_query)
        if m:
            return m.group(1)

        # HTTP URL:  https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC
        m = re.search(r"open\.spotify\.com/track/([A-Za-z0-9]+)", url_or_query)
        if m:
            return m.group(1)

        # Plain text query → search
        results = self._sp.search(q=url_or_query, type="track", limit=1)
        items = results.get("tracks", {}).get("items", [])
        if not items:
            raise ValueError(f"No Spotify track found for: {url_or_query!r}")
        return items[0]["id"]
