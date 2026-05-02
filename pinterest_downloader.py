import os
import re
import json
import time
import logging
import requests
import subprocess
from pathlib import Path
from urllib.parse import urlparse, quote_plus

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
IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif"}


class PinterestDownloader:
    def __init__(
        self,
        output_dir: str = "pinterest_images",
        cookies_file: str | None = None,
        cookies: dict | None = None,
    ):
        """
        Args:
            output_dir:   Where downloaded images are saved.
            cookies_file: Path to a Netscape-format cookies.txt
                          (export from browser via "Get cookies.txt" extension).
            cookies:      Dict of cookies for the requests session, e.g.
                          {"_auth": "...", "_pinterest_sess": "..."}.
        """
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.cookies_file = cookies_file

        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        if cookies:
            self.session.cookies.update(cookies)

    # ------------------------------------------------------------------
    # Internal helpers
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
        return raw if raw in IMAGE_EXTS else "jpg"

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

    # ------------------------------------------------------------------
    # gallery-dl (primary method — handles auth via cookies file)
    # ------------------------------------------------------------------

    def _run_gallery_dl(self, url: str, extra_args: list[str] | None = None) -> list[str]:
        """
        Run gallery-dl and return paths of all images found in output_dir.
        Automatically passes cookies_file if provided.
        """
        cmd = ["gallery-dl", "--dest", str(self.output_dir), "--no-mtime"]

        if self.cookies_file and Path(self.cookies_file).exists():
            cmd += ["--cookies", self.cookies_file]

        if extra_args:
            cmd += extra_args

        cmd.append(url)

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if result.returncode == 0:
                found = []
                for ext in ("*.jpg", "*.jpeg", "*.png", "*.webp", "*.gif"):
                    found.extend(self.output_dir.rglob(ext))
                logger.info("gallery-dl fetched %d images", len(found))
                return [str(p) for p in sorted(found)]
            logger.warning("gallery-dl code %d: %s", result.returncode, result.stderr[:300])
        except FileNotFoundError:
            logger.info("gallery-dl not installed; using API fallback")
        except subprocess.TimeoutExpired:
            logger.warning("gallery-dl timed out")

        return []

    # ------------------------------------------------------------------
    # Pinterest internal API fallback
    # ------------------------------------------------------------------

    def _api_get(self, endpoint: str, options: dict) -> dict:
        """Call a Pinterest resource endpoint and return the response dict."""
        params = {
            "source_url": "/",
            "data": json.dumps({"options": options, "context": {}}),
        }
        r = self.session.get(
            f"https://www.pinterest.com/resource/{endpoint}/get/",
            params=params,
            timeout=15,
        )
        r.raise_for_status()
        return r.json()

    def _fetch_board_feed(self, username: str, board_name: str, max_images: int) -> list[str]:
        urls: list[str] = []
        bookmark = None

        while len(urls) < max_images:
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

            try:
                data = self._api_get("BoardFeedResource", options)
            except Exception as exc:
                logger.error("BoardFeedResource error: %s", exc)
                break

            pins = data.get("resource_response", {}).get("data", [])
            if not pins:
                break

            for pin in pins:
                url = self._best_image_url(pin.get("images", {}))
                if url:
                    urls.append(url)

            bookmark = data.get("resource_response", {}).get("bookmark")
            if not bookmark:
                break
            time.sleep(0.5)

        return urls[:max_images]

    def _fetch_search_pins(self, query: str, max_images: int) -> list[str]:
        """Fetch image URLs from Pinterest search results via internal API."""
        urls: list[str] = []
        bookmark = None

        while len(urls) < max_images:
            options: dict = {
                "query": query,
                "scope": "pins",
                "page_size": 25,
                "redux_normalize_feed": True,
            }
            if bookmark:
                options["bookmarks"] = [bookmark]

            try:
                data = self._api_get("BaseSearchResource", options)
            except Exception as exc:
                logger.error("BaseSearchResource error: %s", exc)
                break

            results = data.get("resource_response", {}).get("data", {})
            pins = results.get("results", [])
            if not pins:
                break

            for pin in pins:
                img_url = self._best_image_url(pin.get("images", {}))
                if img_url:
                    urls.append(img_url)

            bookmark = data.get("resource_response", {}).get("bookmark")
            if not bookmark:
                break
            time.sleep(0.5)

        return urls[:max_images]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def download_search(self, query: str, max_images: int = 40) -> list[str]:
        """
        Search Pinterest for a keyword/genre and download matching images.

        Args:
            query:      Search term, e.g. "dark aesthetic", "basketball edit".
            max_images: How many images to fetch (default 40).
        Returns:
            List of local file paths.
        """
        print(f'Searching Pinterest for "{query}" ({max_images} images)…')

        search_url = f"https://www.pinterest.com/search/pins/?q={quote_plus(query)}"

        # Primary: gallery-dl
        paths = self._run_gallery_dl(search_url, extra_args=["--range", f"1-{max_images}"])
        if paths:
            print(f"Downloaded {len(paths)} images via gallery-dl")
            return paths[:max_images]

        # Fallback: internal search API
        print("Falling back to Pinterest search API…")
        image_urls = self._fetch_search_pins(query, max_images)
        if not image_urls:
            print("No images found. Try a different query or add a cookies.txt file.")
            return []

        return self._bulk_download(image_urls, prefix="search")

    def download_board(self, board_url: str, max_images: int = 50) -> list[str]:
        """Download images from a Pinterest board URL."""
        print(f"Downloading board: {board_url}")

        paths = self._run_gallery_dl(board_url, extra_args=["--range", f"1-{max_images}"])
        if paths:
            print(f"Downloaded {len(paths)} images via gallery-dl")
            return paths[:max_images]

        print("Falling back to Pinterest board API…")
        parts = urlparse(board_url).path.strip("/").split("/")
        if len(parts) < 2:
            raise ValueError(f"Invalid board URL: {board_url}")
        username, board_name = parts[0], parts[1]

        image_urls = self._fetch_board_feed(username, board_name, max_images)
        return self._bulk_download(image_urls, prefix="pin")

    def download_pin(self, pin_url: str) -> str | None:
        """Download a single Pinterest pin image."""
        print(f"Downloading pin: {pin_url}")

        paths = self._run_gallery_dl(pin_url)
        if paths:
            return paths[0]

        try:
            r = self.session.get(pin_url, timeout=15)
            r.raise_for_status()
            match = re.search(r'<script id="__PWS_DATA__"[^>]*>(.*?)</script>', r.text, re.DOTALL)
            if match:
                data = json.loads(match.group(1))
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
            logger.error("Pin scrape error: %s", exc)

        return None

    def download_from_urls(self, image_urls: list[str], prefix: str = "image") -> list[str]:
        """Download images from a list of direct image URLs."""
        return self._bulk_download(image_urls, prefix=prefix)
