import os
import logging
import subprocess
import numpy as np
from pathlib import Path
from PIL import Image

logger = logging.getLogger(__name__)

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

try:
    import cv2
    CV2_AVAILABLE = True
except ImportError:
    CV2_AVAILABLE = False

TARGET_W, TARGET_H = 1080, 1920
FPS = 30


# ---------------------------------------------------------------------------
# Image utility
# ---------------------------------------------------------------------------

def load_and_fill(image_path: str, width: int = TARGET_W, height: int = TARGET_H) -> np.ndarray:
    """Scale-to-fill + center-crop an image to (width × height). Returns RGB ndarray."""
    img = Image.open(image_path).convert("RGB")
    img_ratio = img.width / img.height
    target_ratio = width / height

    if img_ratio > target_ratio:
        new_h, new_w = height, int(height * img_ratio)
    else:
        new_w, new_h = width, int(width / img_ratio)

    img = img.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - width) // 2
    top = (new_h - height) // 2
    return np.array(img.crop((left, top, left + width, top + height)))


# ---------------------------------------------------------------------------
# Ken Burns clip (moviepy)
# ---------------------------------------------------------------------------

def _make_ken_burns_clip(image_path: str, duration: float, zoom_in: bool = True) -> "ImageClip":
    frame = load_and_fill(image_path, int(TARGET_W * 1.15), int(TARGET_H * 1.15))
    clip = ImageClip(frame).set_duration(duration)

    start_s = 1.0 if zoom_in else 1.12
    end_s   = 1.12 if zoom_in else 1.0
    clip = clip.resize(lambda t: start_s + (end_s - start_s) * (t / duration))
    clip = clip.crop(
        x_center=frame.shape[1] // 2,
        y_center=frame.shape[0] // 2,
        width=TARGET_W,
        height=TARGET_H,
    )
    return clip


# ---------------------------------------------------------------------------
# Beat timestamps → per-image durations
# ---------------------------------------------------------------------------

def durations_from_bpm(
    n_images: int,
    bpm: float,
    beats_per_image: int = 2,
    audio_duration: float | None = None,
) -> list[float]:
    """
    Distribute images evenly across audio beats.

    If audio_duration is provided the last image stretches/trims to fill
    exactly to the end of the track.
    """
    spb = (60.0 / bpm) * beats_per_image          # seconds per image
    durations = [spb] * n_images

    if audio_duration is not None:
        total = spb * n_images
        if total > audio_duration:
            # Trim: shorten every clip proportionally
            factor = audio_duration / total
            durations = [spb * factor] * n_images
        else:
            # Pad: make last image hold until audio ends
            durations[-1] += audio_duration - total

    return durations


# ---------------------------------------------------------------------------
# OpenCV fallback
# ---------------------------------------------------------------------------

def _create_slideshow_cv2(
    image_paths: list[str],
    output_file: Path,
    durations: list[float],
    fade_frames: int,
    music_path: str | None,
) -> str:
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    tmp = output_file.with_suffix(".tmp.mp4")
    out = cv2.VideoWriter(str(tmp), fourcc, FPS, (TARGET_W, TARGET_H))

    for i, (img_path, dur) in enumerate(zip(image_paths, durations)):
        print(f"  [{i+1}/{len(image_paths)}] {Path(img_path).name}")
        frame = cv2.cvtColor(load_and_fill(img_path), cv2.COLOR_RGB2BGR)
        hold = max(0, int(dur * FPS) - 2 * fade_frames)

        for j in range(fade_frames):
            out.write((frame * (j / fade_frames)).astype(np.uint8))
        for _ in range(hold):
            out.write(frame)
        for j in range(fade_frames):
            out.write((frame * (1 - j / fade_frames)).astype(np.uint8))

    out.release()

    if music_path and os.path.exists(music_path):
        _ffmpeg_merge_audio(str(tmp), music_path, str(output_file))
        tmp.unlink(missing_ok=True)
    else:
        tmp.rename(output_file)

    return str(output_file)


def _ffmpeg_merge_audio(video: str, audio: str, output: str) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-i", video, "-i", audio,
         "-shortest", "-c:v", "copy", "-c:a", "aac", output],
        check=True, capture_output=True,
    )


# ---------------------------------------------------------------------------
# Main editor class
# ---------------------------------------------------------------------------

class PinterestEditor:
    def __init__(self, output_dir: str = "output_edits"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

        if not MOVIEPY_AVAILABLE and not CV2_AVAILABLE:
            raise ImportError("Install moviepy or opencv-python")

    # ------------------------------------------------------------------
    # Public: create edit
    # ------------------------------------------------------------------

    def create_edit(
        self,
        image_paths: list[str],
        output_file: str | None = None,
        bpm: float = 120.0,
        beats_per_image: int = 2,
        music_path: str | None = None,
        title: str | None = None,
        transition: str = "fade",     # "fade" | "cut"
        ken_burns: bool = True,
    ) -> str:
        """
        Create a beat-synced vertical (1080×1920) edit from images.

        Each image stays on screen for `beats_per_image` beats at the given BPM.
        If music_path is supplied the video is exactly as long as the audio.

        Args:
            image_paths:      Local image files (in desired order).
            output_file:      Output MP4 path. Auto-generated if None.
            bpm:              Beats per minute of the track.
            beats_per_image:  How many beats each image is shown.
            music_path:       Background audio file to embed.
            title:            Optional text overlay shown at the start.
            transition:       "fade" (crossfade 0.3 s) or "cut".
            ken_burns:        Apply slow zoom/pan effect on each image.
        Returns:
            Path to rendered MP4.
        """
        if not image_paths:
            raise ValueError("No images provided")

        out = Path(output_file) if output_file else self.output_dir / "edit.mp4"

        # Determine audio duration so last clip fills to end of song
        audio_dur = None
        if music_path and os.path.exists(music_path) and MOVIEPY_AVAILABLE:
            try:
                audio_dur = AudioFileClip(music_path).duration
            except Exception:
                pass

        durations = durations_from_bpm(len(image_paths), bpm, beats_per_image, audio_dur)
        print(
            f"Creating edit: {len(image_paths)} images × "
            f"{beats_per_image} beats @ {bpm:.0f} BPM "
            f"({sum(durations):.1f}s total) → {out}"
        )

        if not MOVIEPY_AVAILABLE:
            logger.info("moviepy unavailable; using OpenCV fallback")
            return _create_slideshow_cv2(
                image_paths, out, durations,
                fade_frames=int(0.3 * FPS),
                music_path=music_path,
            )

        return self._render_moviepy(
            image_paths, out, durations, transition,
            music_path, title, ken_burns,
        )

    # Convenience alias kept for compatibility
    def create_slideshow(self, image_paths, output_file=None, duration_per_image=3.0,
                         transition="fade", music_path=None, title=None, ken_burns=True):
        bpm = 60.0 / duration_per_image * 1   # treat duration as 1 beat
        return self.create_edit(image_paths, output_file, bpm=bpm, beats_per_image=1,
                                music_path=music_path, title=title,
                                transition=transition, ken_burns=ken_burns)

    # ------------------------------------------------------------------
    # Internal: moviepy render
    # ------------------------------------------------------------------

    def _render_moviepy(
        self,
        image_paths: list[str],
        output_file: Path,
        durations: list[float],
        transition: str,
        music_path: str | None,
        title: str | None,
        ken_burns: bool,
    ) -> str:
        fade_dur = 0.3 if transition == "fade" else 0.0
        clips = []

        for i, (img_path, dur) in enumerate(zip(image_paths, durations)):
            print(f"  [{i+1}/{len(image_paths)}] {Path(img_path).name}")

            if ken_burns:
                clip = _make_ken_burns_clip(img_path, dur, zoom_in=(i % 2 == 0))
            else:
                frame = load_and_fill(img_path)
                clip = ImageClip(frame).set_duration(dur)

            if fade_dur > 0 and i > 0:
                clip = clip.crossfadein(fade_dur)

            clips.append(clip)

        method = "compose" if transition == "fade" else "chain"
        video = concatenate_videoclips(clips, method=method)

        # Title overlay
        if title:
            try:
                txt = (
                    TextClip(
                        title, fontsize=64, color="white", font="Arial-Bold",
                        stroke_color="black", stroke_width=2,
                    )
                    .set_position(("center", 140))
                    .set_duration(min(3.0, video.duration))
                )
                video = CompositeVideoClip([video, txt])
            except Exception as exc:
                logger.warning("TextClip skipped (ImageMagick missing?): %s", exc)

        # Audio
        if music_path and os.path.exists(music_path):
            audio = AudioFileClip(music_path).subclip(0, video.duration)
            video = video.set_audio(audio)

        video.write_videofile(
            str(output_file), fps=FPS,
            codec="libx264", audio_codec="aac",
            preset="medium", verbose=False, logger=None,
        )
        print(f"Edit saved → {output_file}")
        return str(output_file)

    # ------------------------------------------------------------------
    # Utility: contact-sheet preview
    # ------------------------------------------------------------------

    def make_preview_grid(
        self,
        image_paths: list[str],
        output_file: str | None = None,
        cols: int = 3,
        thumb_size: tuple[int, int] = (300, 400),
    ) -> str:
        out = Path(output_file) if output_file else self.output_dir / "preview_grid.jpg"
        rows = (len(image_paths) + cols - 1) // cols
        grid = Image.new("RGB", (cols * thumb_size[0], rows * thumb_size[1]), (20, 20, 20))

        for idx, img_path in enumerate(image_paths):
            try:
                thumb = Image.fromarray(load_and_fill(img_path, *thumb_size))
                grid.paste(thumb, ((idx % cols) * thumb_size[0], (idx // cols) * thumb_size[1]))
            except Exception:
                pass

        grid.save(str(out), quality=85)
        print(f"Preview grid → {out}")
        return str(out)
