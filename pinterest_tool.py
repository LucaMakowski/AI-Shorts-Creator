#!/usr/bin/env python3
"""
Pinterest Downloader & Editor CLI
----------------------------------
Download images from Pinterest and turn them into vertical short-form videos.

Usage examples:

  # Download a board and create a slideshow
  python pinterest_tool.py board https://www.pinterest.com/user/board/ --max 30

  # Download a board and auto-create a reel at 120 BPM
  python pinterest_tool.py board https://www.pinterest.com/user/board/ --reel --bpm 120 --music song.mp3

  # Download a single pin
  python pinterest_tool.py pin https://www.pinterest.com/pin/123456789/

  # Create a slideshow from already-downloaded images
  python pinterest_tool.py edit ./pinterest_images --music song.mp3 --title "My Edit"

  # Create a preview contact sheet
  python pinterest_tool.py preview ./pinterest_images
"""

import argparse
import logging
import sys
from pathlib import Path

from pinterest_downloader import PinterestDownloader
from pinterest_editor import PinterestEditor

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def collect_images(directory: str) -> list[str]:
    return sorted(
        str(p) for p in Path(directory).rglob("*") if p.suffix.lower() in IMAGE_EXTS
    )


def cmd_board(args: argparse.Namespace) -> None:
    dl = PinterestDownloader(output_dir=args.output_dir)
    paths = dl.download_board(args.url, max_images=args.max)

    if not paths:
        print("No images downloaded. Check the URL or install gallery-dl.")
        sys.exit(1)

    if args.reel or args.slideshow:
        ed = PinterestEditor(output_dir=args.edit_dir)
        if args.reel:
            ed.create_reel(
                paths,
                music_path=args.music,
                bpm=args.bpm,
                beats_per_image=args.beats,
            )
        else:
            ed.create_slideshow(
                paths,
                duration_per_image=args.duration,
                transition=args.transition,
                music_path=args.music,
                title=args.title,
                ken_burns=not args.no_ken_burns,
            )

    if args.preview:
        ed = PinterestEditor(output_dir=args.edit_dir)
        ed.make_preview_grid(paths)


def cmd_pin(args: argparse.Namespace) -> None:
    dl = PinterestDownloader(output_dir=args.output_dir)
    path = dl.download_pin(args.url)
    if path:
        print(f"Saved: {path}")
    else:
        print("Could not download pin.")
        sys.exit(1)


def cmd_edit(args: argparse.Namespace) -> None:
    paths = collect_images(args.images_dir)
    if not paths:
        print(f"No images found in: {args.images_dir}")
        sys.exit(1)

    print(f"Found {len(paths)} images in {args.images_dir}")
    ed = PinterestEditor(output_dir=args.edit_dir)

    if args.reel:
        ed.create_reel(
            paths,
            music_path=args.music,
            bpm=args.bpm,
            beats_per_image=args.beats,
        )
    else:
        ed.create_slideshow(
            paths,
            duration_per_image=args.duration,
            transition=args.transition,
            music_path=args.music,
            title=args.title,
            ken_burns=not args.no_ken_burns,
        )


def cmd_preview(args: argparse.Namespace) -> None:
    paths = collect_images(args.images_dir)
    if not paths:
        print(f"No images found in: {args.images_dir}")
        sys.exit(1)
    ed = PinterestEditor(output_dir=args.edit_dir)
    ed.make_preview_grid(paths, cols=args.cols)


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Pinterest Downloader & Editor",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--output-dir", default="pinterest_images",
                   help="Directory for downloaded images (default: pinterest_images)")
    p.add_argument("--edit-dir", default="output_edits",
                   help="Directory for rendered videos (default: output_edits)")

    sub = p.add_subparsers(dest="command", required=True)

    # --- board ---
    board = sub.add_parser("board", help="Download a Pinterest board")
    board.add_argument("url", help="Pinterest board URL")
    board.add_argument("--max", type=int, default=50, metavar="N",
                       help="Maximum number of images to download (default: 50)")
    _add_edit_flags(board)
    board.add_argument("--preview", action="store_true",
                       help="Save a contact-sheet preview grid after downloading")
    board.set_defaults(func=cmd_board)

    # --- pin ---
    pin = sub.add_parser("pin", help="Download a single Pinterest pin")
    pin.add_argument("url", help="Pinterest pin URL")
    pin.set_defaults(func=cmd_pin)

    # --- edit ---
    edit = sub.add_parser("edit", help="Create a video from a local image folder")
    edit.add_argument("images_dir", help="Folder containing images")
    _add_edit_flags(edit)
    edit.set_defaults(func=cmd_edit)

    # --- preview ---
    preview = sub.add_parser("preview", help="Make a contact-sheet grid from images")
    preview.add_argument("images_dir", help="Folder containing images")
    preview.add_argument("--cols", type=int, default=3, help="Grid columns (default: 3)")
    preview.set_defaults(func=cmd_preview)

    return p


def _add_edit_flags(parser: argparse.ArgumentParser) -> None:
    grp = parser.add_argument_group("Edit options")
    grp.add_argument("--slideshow", action="store_true",
                     help="Render a slideshow after download")
    grp.add_argument("--reel", action="store_true",
                     help="Render a beat-synced reel after download")
    grp.add_argument("--duration", type=float, default=3.0, metavar="SEC",
                     help="Seconds per image for slideshow (default: 3)")
    grp.add_argument("--transition", choices=["fade", "cut"], default="fade",
                     help="Transition style (default: fade)")
    grp.add_argument("--music", metavar="FILE",
                     help="Background audio file (MP3, WAV, …)")
    grp.add_argument("--title", metavar="TEXT",
                     help="Text overlay on the first clip")
    grp.add_argument("--bpm", type=float, default=120.0,
                     help="BPM for reel mode (default: 120)")
    grp.add_argument("--beats", type=int, default=2, metavar="N",
                     help="Beats per image for reel mode (default: 2)")
    grp.add_argument("--no-ken-burns", action="store_true",
                     help="Disable the Ken Burns zoom/pan effect")


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
