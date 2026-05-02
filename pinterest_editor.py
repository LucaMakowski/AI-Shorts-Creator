import os
import random
import logging
import subprocess
import numpy as np
from pathlib import Path
from PIL import Image

logger = logging.getLogger(__name__)

# Optional: moviepy (preferred)
try:
    from moviepy.editor import (
        ImageClip,
        AudioFileClip,
        concatenate_videoclips,
        CompositeVideoClip,
        TextClip,
    )
    MOVIEPY_AVAILABLE = True
except ImportError:
    MOVIEPY_AVAILABLE = False

# Optional: opencv fallback
try:
    import cv2
    CV2_AVAILABLE = True
except ImportError:
    CV2_AVAILABLE = False

TARGET_W, TARGET_H = 1080, 1920
FPS = 30


# ---------------------------------------------------------------------------
# Image utilities
# ---------------------------------------------------------------------------

def load_and_fill(image_path: str, width: int = TARGET_W, height: int = TARGET_H) -> np.ndarray:
    """Load image, scale-to-fill, center-crop to (width × height). Returns RGB ndarray."""
    img = Image.open(image_path).convert("RGB")
    img_ratio = img.width / img.height
    target_ratio = width / height

    if img_ratio > target_ratio:
        new_h = height
        new_w = int(new_h * img_ratio)
    else:
        new_w = width
        new_h = int(new_w / img_ratio)

    img = img.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - width) // 2
    top = (new_h - height) // 2
    img = img.crop((left, top, left + width, top + height))
    return np.array(img)


# ---------------------------------------------------------------------------
# Ken Burns effect (moviepy)
# ---------------------------------------------------------------------------

def _make_ken_burns_clip(image_path: str, duration: float, zoom_in: bool = True) -> "ImageClip":
    """Return a moviepy ImageClip with a smooth zoom (Ken Burns) effect."""
    # Load slightly oversized so zoom never reveals black bars
    frame = load_and_fill(image_path, int(TARGET_W * 1.15), int(TARGET_H * 1.15))
    clip = ImageClip(frame).set_duration(duration)

    start_scale = 1.0 if zoom_in else 1.12
    end_scale = 1.12 if zoom_in else 1.0

    clip = clip.resize(lambda t: start_scale + (end_scale - start_scale) * (t / duration))
    clip = clip.crop(
        x_center=frame.shape[1] // 2,
        y_center=frame.shape[0] // 2,
        width=TARGET_W,
        height=TARGET_H,
    )
    return clip


# ---------------------------------------------------------------------------
# OpenCV fallback
# ---------------------------------------------------------------------------

def _create_slideshow_cv2(
    image_paths: list[str],
    output_file: Path,
    duration_per_image: float,
    fade_frames: int,
    music_path: str | None,
) -> str:
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    tmp_file = output_file.with_suffix(".tmp.mp4")
    out = cv2.VideoWriter(str(tmp_file), fourcc, FPS, (TARGET_W, TARGET_H))

    for i, img_path in enumerate(image_paths):
        print(f"  [{i+1}/{len(image_paths)}] {Path(img_path).name}")
        frame_rgb = load_and_fill(img_path)
        frame = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2BGR)
        hold_frames = max(0, int(duration_per_image * FPS) - 2 * fade_frames)

        for j in range(fade_frames):
            out.write((frame * (j / fade_frames)).astype(np.uint8))
        for _ in range(hold_frames):
            out.write(frame)
        for j in range(fade_frames):
            out.write((frame * (1 - j / fade_frames)).astype(np.uint8))

    out.release()

    if music_path and os.path.exists(music_path):
        _merge_audio(str(tmp_file), music_path, str(output_file))
        tmp_file.unlink(missing_ok=True)
    else:
        tmp_file.rename(output_file)

    return str(output_file)


def _merge_audio(video_path: str, audio_path: str, output_path: str) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-i", video_path,
            "-i", audio_path,
            "-shortest",
            "-c:v", "copy",
            "-c:a", "aac",
            output_path,
        ],
        check=True,
        capture_output=True,
    )


# ---------------------------------------------------------------------------
# Main editor class
# ---------------------------------------------------------------------------

class PinterestEditor:
    def __init__(self, output_dir: str = "output_edits"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

        if not MOVIEPY_AVAILABLE and not CV2_AVAILABLE:
            raise ImportError(
                "Install at least one of: moviepy, opencv-python"
            )

    # ------------------------------------------------------------------
    # Public: create slideshow
    # ------------------------------------------------------------------

    def create_slideshow(
        self,
        image_paths: list[str],
        output_file: str | None = None,
        duration_per_image: float = 3.0,
        transition: str = "fade",      # "fade" | "cut"
        music_path: str | None = None,
        title: str | None = None,
        ken_burns: bool = True,
    ) -> str:
        """
        Create a vertical (1080×1920) slideshow video from a list of images.

        Args:
            image_paths:        Local paths to image files.
            output_file:        Destination MP4 path (auto-generated if None).
            duration_per_image: Seconds each image is visible.
            transition:         "fade" (crossfade) or "cut" (hard cut).
            music_path:         Optional background audio file.
            title:              Optional text overlay on the first clip.
            ken_burns:          Apply zoom/pan effect to each image.
        Returns:
            Path to the rendered MP4.
        """
        if not image_paths:
            raise ValueError("No images provided")

        out = Path(output_file) if output_file else self.output_dir / "slideshow.mp4"
        print(f"Creating slideshow from {len(image_paths)} images → {out}")

        if not MOVIEPY_AVAILABLE:
            logger.info("moviepy unavailable; using OpenCV fallback")
            return _create_slideshow_cv2(
                image_paths, out, duration_per_image,
                fade_frames=int(0.4 * FPS), music_path=music_path,
            )

        return self._create_slideshow_moviepy(
            image_paths, out, duration_per_image, transition,
            music_path, title, ken_burns,
        )

    # ------------------------------------------------------------------
    # Public: create reel (beat-synced)
    # ------------------------------------------------------------------

    def create_reel(
        self,
        image_paths: list[str],
        output_file: str | None = None,
        music_path: str | None = None,
        bpm: float = 120.0,
        beats_per_image: int = 2,
    ) -> str:
        """
        Create a TikTok / Reels style video, changing images on the beat.

        Args:
            bpm:              Beats per minute of the background track.
            beats_per_image:  How many beats each image stays on screen.
        """
        out = Path(output_file) if output_file else self.output_dir / "reel.mp4"
        duration_per_image = (60.0 / bpm) * beats_per_image

        return self.create_slideshow(
            image_paths,
            str(out),
            duration_per_image=duration_per_image,
            transition="fade",
            music_path=music_path,
            ken_burns=True,
        )

    # ------------------------------------------------------------------
    # Internal: moviepy pipeline
    # ------------------------------------------------------------------

    def _create_slideshow_moviepy(
        self,
        image_paths: list[str],
        output_file: Path,
        duration: float,
        transition: str,
        music_path: str | None,
        title: str | None,
        ken_burns: bool,
    ) -> str:
        clips = []

        for i, img_path in enumerate(image_paths):
            print(f"  [{i+1}/{len(image_paths)}] {Path(img_path).name}")

            if ken_burns:
                clip = _make_ken_burns_clip(img_path, duration, zoom_in=(i % 2 == 0))
            else:
                frame = load_and_fill(img_path)
                clip = ImageClip(frame).set_duration(duration)

            if transition == "fade" and i > 0:
                clip = clip.crossfadein(0.5)

            clips.append(clip)

        method = "compose" if transition == "fade" else "chain"
        video = concatenate_videoclips(clips, method=method)

        if title:
            try:
                txt = (
                    TextClip(title, fontsize=60, color="white", font="Arial-Bold",
                              stroke_color="black", stroke_width=2)
                    .set_position(("center", 120))
                    .set_duration(min(3.0, video.duration))
                )
                video = CompositeVideoClip([video, txt])
            except Exception as exc:
                logger.warning("TextClip failed (ImageMagick missing?): %s", exc)

        if music_path and os.path.exists(music_path):
            audio = AudioFileClip(music_path).subclip(0, video.duration)
            video = video.set_audio(audio)

        video.write_videofile(
            str(output_file),
            fps=FPS,
            codec="libx264",
            audio_codec="aac",
            preset="medium",
            verbose=False,
            logger=None,
        )
        print(f"Slideshow saved → {output_file}")
        return str(output_file)

    # ------------------------------------------------------------------
    # Utility: quick preview grid
    # ------------------------------------------------------------------

    def make_preview_grid(
        self,
        image_paths: list[str],
        output_file: str | None = None,
        cols: int = 3,
        thumb_size: tuple[int, int] = (300, 400),
    ) -> str:
        """Save a JPEG contact sheet of downloaded images."""
        out = Path(output_file) if output_file else self.output_dir / "preview_grid.jpg"
        rows = (len(image_paths) + cols - 1) // cols
        grid_w = cols * thumb_size[0]
        grid_h = rows * thumb_size[1]
        grid = Image.new("RGB", (grid_w, grid_h), (20, 20, 20))

        for idx, img_path in enumerate(image_paths):
            try:
                frame = load_and_fill(img_path, *thumb_size)
                thumb = Image.fromarray(frame)
                x = (idx % cols) * thumb_size[0]
                y = (idx // cols) * thumb_size[1]
                grid.paste(thumb, (x, y))
            except Exception:
                pass

        grid.save(str(out), quality=85)
        print(f"Preview grid saved → {out}")
        return str(out)
