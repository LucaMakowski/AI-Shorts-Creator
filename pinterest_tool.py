#!/usr/bin/env python3
"""
Pinterest Edit Creator
======================
Automatically search Pinterest for images matching a genre/theme,
sync them to a track's BPM, and render a vertical short-form edit
ready to upload to Instagram Reels, TikTok, or YouTube Shorts.

Quick start
-----------
# Full automated pipeline: genre → images → beat-synced edit
python pinterest_tool.py create "dark aesthetic" \\
    --spotify "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC"

# Provide your own MP3 instead of Spotify (BPM auto-detected or set manually)
python pinterest_tool.py create "basketball edit" --music song.mp3 --bpm 140

# Download a specific board then make an edit
python pinterest_tool.py board https://www.pinterest.com/user/myboard/ \\
    --spotify "Kendrick Lamar HUMBLE"

# Create an edit from images you already downloaded
python pinterest_tool.py edit ./pinterest_images --music song.mp3

Environment variables (for Spotify)
------------------------------------
SPOTIPY_CLIENT_ID      → from https://developer.spotify.com/dashboard
SPOTIPY_CLIENT_SECRET  → same app
"""

import argparse
import logging
import sys
from pathlib import Path

from pinterest_downloader import PinterestDownloader
from pinterest_editor import PinterestEditor

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def collect_images(directory: str) -> list[str]:
    return sorted(
        str(p) for p in Path(directory).rglob("*") if p.suffix.lower() in IMAGE_EXTS
    )


def resolve_spotify(spotify_arg: str | None, bpm_arg: float | None):
    """
    Returns (track_info | None, bpm: float, music_path: str | None).
    Tries Spotify if --spotify given; falls back to --bpm.
    """
    if not spotify_arg:
        return None, bpm_arg or 120.0, None

    try:
        from spotify_client import SpotifyClient
        client = SpotifyClient()
        track = client.get_track(spotify_arg)
        print(f"Track: {track.label()}")

        # Download 30s preview as the audio source
        preview_path = client.download_preview(track, output_dir="music_previews")
        bpm = bpm_arg or track.bpm   # --bpm overrides Spotify tempo if set

        return track, bpm, preview_path

    except ImportError:
        print("spotipy not installed (pip install spotipy). Falling back to --bpm.")
        return None, bpm_arg or 120.0, None
    except ValueError as exc:
        print(f"Spotify error: {exc}")
        sys.exit(1)


# ---------------------------------------------------------------------------
# Sub-commands
# ---------------------------------------------------------------------------

def cmd_create(args: argparse.Namespace) -> None:
    """Main pipeline: genre → Pinterest search → Spotify BPM → edit."""

    # 1. Resolve Spotify / BPM
    track, bpm, preview_path = resolve_spotify(args.spotify, args.bpm)

    # Use --music if provided, otherwise use Spotify preview
    music_path = args.music or preview_path
    if not music_path:
        print("No audio source. Use --music <file> or --spotify <url/query>.")

    # 2. Download images from Pinterest
    dl = PinterestDownloader(
        output_dir=args.output_dir,
        cookies_file=args.cookies,
    )
    images = dl.download_search(args.genre, max_images=args.max)

    if not images:
        print("No images downloaded. Check your query or add a cookies.txt file.")
        sys.exit(1)

    # 3. Optional preview grid
    if args.preview:
        ed = PinterestEditor(output_dir=args.edit_dir)
        ed.make_preview_grid(images)

    # 4. Render edit
    title = args.title or args.genre.title()
    ed = PinterestEditor(output_dir=args.edit_dir)
    out = ed.create_edit(
        images,
        bpm=bpm,
        beats_per_image=args.beats,
        music_path=music_path,
        title=title if not args.no_title else None,
        transition=args.transition,
        ken_burns=not args.no_ken_burns,
    )
    print(f"\nDone! Edit saved to: {out}")
    if track:
        print(f"Track: {track.label()}")


def cmd_board(args: argparse.Namespace) -> None:
    """Download a board then optionally render an edit."""
    dl = PinterestDownloader(output_dir=args.output_dir, cookies_file=args.cookies)
    images = dl.download_board(args.url, max_images=args.max)

    if not images:
        print("No images downloaded.")
        sys.exit(1)

    if args.edit or args.spotify:
        track, bpm, preview_path = resolve_spotify(args.spotify, args.bpm)
        music_path = args.music or preview_path
        ed = PinterestEditor(output_dir=args.edit_dir)
        ed.create_edit(
            images,
            bpm=bpm,
            beats_per_image=args.beats,
            music_path=music_path,
            transition=args.transition,
            ken_burns=not args.no_ken_burns,
        )

    if args.preview:
        PinterestEditor(output_dir=args.edit_dir).make_preview_grid(images)


def cmd_pin(args: argparse.Namespace) -> None:
    dl = PinterestDownloader(output_dir=args.output_dir, cookies_file=args.cookies)
    path = dl.download_pin(args.url)
    print(f"Saved: {path}" if path else "Could not download pin.")


def cmd_edit(args: argparse.Namespace) -> None:
    """Render an edit from an existing folder of images."""
    images = collect_images(args.images_dir)
    if not images:
        print(f"No images found in: {args.images_dir}")
        sys.exit(1)

    print(f"Found {len(images)} images in {args.images_dir}")
    track, bpm, preview_path = resolve_spotify(args.spotify, args.bpm)
    music_path = args.music or preview_path

    ed = PinterestEditor(output_dir=args.edit_dir)
    out = ed.create_edit(
        images,
        bpm=bpm,
        beats_per_image=args.beats,
        music_path=music_path,
        title=args.title,
        transition=args.transition,
        ken_burns=not args.no_ken_burns,
    )
    print(f"\nEdit saved to: {out}")


def cmd_preview(args: argparse.Namespace) -> None:
    images = collect_images(args.images_dir)
    if not images:
        print(f"No images found in: {args.images_dir}")
        sys.exit(1)
    PinterestEditor(output_dir=args.edit_dir).make_preview_grid(images, cols=args.cols)


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def _add_spotify_flags(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("Spotify / audio")
    g.add_argument("--spotify", metavar="URL_OR_QUERY",
                   help="Spotify track URL or search query (e.g. 'Drake God's Plan'). "
                        "Fetches BPM and downloads the 30s preview. "
                        "Requires SPOTIPY_CLIENT_ID + SPOTIPY_CLIENT_SECRET env vars.")
    g.add_argument("--music", metavar="FILE",
                   help="Local audio file to use instead of / in addition to Spotify preview.")
    g.add_argument("--bpm", type=float,
                   help="Override BPM (default: read from Spotify, or 120 if no Spotify).")
    g.add_argument("--beats", type=int, default=2, metavar="N",
                   help="Beats per image (default: 2).")


def _add_edit_flags(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("Edit options")
    g.add_argument("--transition", choices=["fade", "cut"], default="fade")
    g.add_argument("--no-ken-burns", action="store_true",
                   help="Disable zoom/pan effect.")
    g.add_argument("--no-title", action="store_true",
                   help="Don't show title text overlay.")
    g.add_argument("--title", metavar="TEXT",
                   help="Custom title overlay (default: the genre/search query).")


def _add_common_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--output-dir", default="pinterest_images",
                   help="Where to save downloaded images.")
    p.add_argument("--edit-dir", default="output_edits",
                   help="Where to save rendered videos.")
    p.add_argument("--cookies", metavar="FILE",
                   help="Path to a Netscape cookies.txt for Pinterest login. "
                        "Export from your browser with the 'Get cookies.txt' extension.")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Pinterest Edit Creator — genre → images → beat-synced video",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = p.add_subparsers(dest="command", required=True)

    # ---- create (main command) ----
    create = sub.add_parser(
        "create",
        help="Full pipeline: search Pinterest → download → render edit",
    )
    create.add_argument("genre", help='Theme to search on Pinterest, e.g. "dark aesthetic"')
    create.add_argument("--max", type=int, default=40, metavar="N",
                        help="Max images to download (default: 40).")
    create.add_argument("--preview", action="store_true",
                        help="Also save a contact-sheet preview grid.")
    _add_common_flags(create)
    _add_spotify_flags(create)
    _add_edit_flags(create)
    create.set_defaults(func=cmd_create)

    # ---- board ----
    board = sub.add_parser("board", help="Download a Pinterest board + optionally edit")
    board.add_argument("url", help="Pinterest board URL")
    board.add_argument("--max", type=int, default=50)
    board.add_argument("--edit", action="store_true", help="Render an edit after downloading.")
    board.add_argument("--preview", action="store_true")
    _add_common_flags(board)
    _add_spotify_flags(board)
    _add_edit_flags(board)
    board.set_defaults(func=cmd_board)

    # ---- pin ----
    pin = sub.add_parser("pin", help="Download a single Pinterest pin")
    pin.add_argument("url")
    _add_common_flags(pin)
    pin.set_defaults(func=cmd_pin)

    # ---- edit ----
    edit = sub.add_parser("edit", help="Render a video from an existing image folder")
    edit.add_argument("images_dir", help="Folder with images")
    _add_common_flags(edit)
    _add_spotify_flags(edit)
    _add_edit_flags(edit)
    edit.set_defaults(func=cmd_edit)

    # ---- preview ----
    preview = sub.add_parser("preview", help="Generate a contact-sheet grid")
    preview.add_argument("images_dir")
    preview.add_argument("--cols", type=int, default=3)
    _add_common_flags(preview)
    preview.set_defaults(func=cmd_preview)

    return p


def main() -> None:
    build_parser().parse_args().func(build_parser().parse_args())


if __name__ == "__main__":
    main()
