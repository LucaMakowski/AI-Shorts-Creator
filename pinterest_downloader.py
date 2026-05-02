import os
import re
import json
import time
import logging
import requests
import subprocess
from pathlib import Path
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Language": "en-US,en;q=0.9",
    "X-Requested-With": "XMLHttpRequest",
}

IMAGE_QUALITY_ORDER = ["orig", "736x", "564x", "474x", "236x", "170x"]


class PinterestDownloader:
    def __init__(self, output_dir="pinterest_images"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.session = requests.Session()
        self.session.headers.update(HEADERS)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _best_image_url(self, images: dict) -> str | None:
        for quality in IMAGE_QUALITY_ORDER:
            if quality in images:
                return images[quality]["url"]
        if images:
            return next(iter(images.values())).get("url")
        return None

    def _download_image(self, url: str, filepath: Path) -> bool:
        try:
            r = self.session.get(url, timeout=30)
            r.raise_for_status()
            filepath.write_bytes(r.content)
            return True
        except Exception as exc:
            logger.warning("Failed to download %s: %s", url, exc)
            return False

    def _image_ext(self, url: str) -> str:
        raw = url.split("?")[0].rsplit(".", 1)[-1].lower()
        return raw if raw in {"jpg", "jpeg", "png", "webp", "gif"} else "jpg"

    # ------------------------------------------------------------------
    # gallery-dl (primary method)
    # ------------------------------------------------------------------

    def _download_with_gallery_dl(self, url: str) -> list[str]:
        """Try gallery-dl first; returns list of downloaded file paths."""
        try:
            result = subprocess.run(
                ["gallery-dl", "--dest", str(self.output_dir), "--no-mtime", url],
                capture_output=True,
                text=True,
                timeout=300,
            )
            if result.returncode == 0:
                # Collect images that now exist in output_dir
                found = []
                for ext in ("*.jpg", "*.jpeg", "*.png", "*.webp", "*.gif"):
                    found.extend(self.output_dir.rglob(ext))
                logger.info("gallery-dl fetched %d images", len(found))
                return [str(p) for p in found]
            logger.warning("gallery-dl returned code %d: %s", result.returncode, result.stderr[:200])
        except FileNotFoundError:
            logger.info("gallery-dl not installed; falling back to direct scrape")
        except subprocess.TimeoutExpired:
            logger.warning("gallery-dl timed out")
        return []

    # ------------------------------------------------------------------
    # Pinterest API fallback
    # ------------------------------------------------------------------

    def _parse_pws_data(self, html: str) -> dict | None:
        """Extract embedded JSON data from Pinterest HTML."""
        for pattern in (
            r'<script id="__PWS_DATA__"[^>]*>(.*?)</script>',
            r'window\.__reduxState__\s*=\s*(\{.*?\})\s*;',
            r'P\.start\.start\(\s*(\{.*?\})\s*\)',
        ):
            match = re.search(pattern, html, re.DOTALL)
            if match:
                try:
                    return json.loads(match.group(1))
                except json.JSONDecodeError:
                    continue
        return None

    def _fetch_board_feed(self, username: str, board_name: str, max_images: int) -> list[str]:
        """Call Pinterest's internal BoardFeedResource endpoint."""
        image_urls: list[str] = []
        bookmark = None

        while len(image_urls) < max_images:
            options: dict = {
                "board_url": f"/{username}/{board_name}/",
                "field_set_key": "react_grid_pin",
                "filter_section_pins": True,
                "layout": "default",
                "page_size": 25,
                "redux_normalize_feed": True,
            }
            if bookmark:
                options["bookmarks"] = [bookmark]

            params = {
                "source_url": f"/{username}/{board_name}/",
                "data": json.dumps({"options": options, "context": {}}),
            }

            try:
                r = self.session.get(
                    "https://www.pinterest.com/resource/BoardFeedResource/get/",
                    params=params,
                    timeout=15,
                )
                r.raise_for_status()
                data = r.json()
            except Exception as exc:
                logger.error("BoardFeedResource error: %s", exc)
                break

            pins = data.get("resource_response", {}).get("data", [])
            if not pins:
                break

            for pin in pins:
                url = self._best_image_url(pin.get("images", {}))
                if url:
                    image_urls.append(url)

            bookmark = data.get("resource_response", {}).get("bookmark")
            if not bookmark:
                break

            time.sleep(0.5)

        return image_urls[:max_images]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def download_board(self, board_url: str, max_images: int = 50) -> list[str]:
        """Download images from a Pinterest board URL."""
        print(f"Downloading board: {board_url}")

        # Primary: gallery-dl
        paths = self._download_with_gallery_dl(board_url)
        if paths:
            print(f"Downloaded {len(paths)} images via gallery-dl")
            return paths

        # Fallback: direct API
        print("Falling back to Pinterest API scrape…")
        parts = urlparse(board_url).path.strip("/").split("/")
        if len(parts) < 2:
            raise ValueError(f"Invalid board URL: {board_url}")
        username, board_name = parts[0], parts[1]

        image_urls = self._fetch_board_feed(username, board_name, max_images)
        return self._bulk_download(image_urls, prefix="pin")

    def download_pin(self, pin_url: str) -> str | None:
        """Download a single Pinterest pin."""
        print(f"Downloading pin: {pin_url}")

        paths = self._download_with_gallery_dl(pin_url)
        if paths:
            return paths[0]

        # Fallback: parse page HTML
        try:
            r = self.session.get(pin_url, timeout=15)
            r.raise_for_status()
            data = self._parse_pws_data(r.text)
            if data:
                pins = (
                    data.get("props", {})
                    .get("initialReduxState", {})
                    .get("pins", {})
                )
                for pin_id, pin in pins.items():
                    url = self._best_image_url(pin.get("images", {}))
                    if url:
                        ext = self._image_ext(url)
                        filepath = self.output_dir / f"pin_{pin_id}.{ext}"
                        if self._download_image(url, filepath):
                            return str(filepath)
        except Exception as exc:
            logger.error("Pin download error: %s", exc)

        return None

    def download_from_urls(self, image_urls: list[str], prefix: str = "image") -> list[str]:
        """Download images from a list of direct image URLs."""
        return self._bulk_download(image_urls, prefix=prefix)

    def _bulk_download(self, urls: list[str], prefix: str) -> list[str]:
        downloaded = []
        for i, url in enumerate(urls):
            ext = self._image_ext(url)
            filepath = self.output_dir / f"{prefix}_{i:04d}.{ext}"
            if self._download_image(url, filepath):
                downloaded.append(str(filepath))
                print(f"  [{i+1}/{len(urls)}] {filepath.name}")
            time.sleep(0.4)
        print(f"Downloaded {len(downloaded)} images → {self.output_dir}")
        return downloaded
