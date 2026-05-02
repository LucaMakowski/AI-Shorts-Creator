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

try:
    import librosa
    LIBROSA_AVAILABLE = True
except ImportError:
    LIBROSA_AVAILABLE = False

TARGET_W, TARGET_H = 1080, 1920
FPS = 30
MAX_DURATION = 30.0   # edits are always ≤ 30 seconds


# ---------------------------------------------------------------------------
# Image utility
# ---------------------------------------------------------------------------

def load_and_fill(image_path: str, width: int = TARGET_W, height: int = TARGET_H) -> np.ndarray:
    """Scale-to-fill + center-crop to (width × height). Returns RGB ndarray."""
    img = Image.open(image_path).convert("RGB")
    img_ratio = img.width / img.height
    target_ratio = width / height
    if img_ratio > target_ratio:
        new_h, new_w = height, int(height * img_ratio)
    else:
        new_w, new_h = width, int(width / img_ratio)
    img = img.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - width) // 2
    top  = (new_h - height) // 2
    return np.array(img.crop((left, top, left + width, top + height)))


# ---------------------------------------------------------------------------
# Beat detection
# ---------------------------------------------------------------------------

def detect_beats(audio_path: str, max_duration: float = MAX_DURATION) -> tuple[float, list[float]]:
    """
    Analyse audio and return (bpm, [beat_timestamps_in_seconds]).
    Only beats within the first `max_duration` seconds are returned.
    Falls back to a synthetic 120-BPM grid if librosa is not installed.
    """
    if LIBROSA_AVAILABLE:
        y, sr = librosa.load(audio_path, duration=max_duration, mono=True)
        tempo, beat_frames = librosa.beat.beat_track(y=y, sr=sr)
        beat_times = librosa.frames_to_time(beat_frames, sr=sr).tolist()
        bpm = float(tempo)
        logger.info("librosa detected %.1f BPM, %d beats in %.1fs", bpm, len(beat_times), max_duration)
        return bpm, beat_times

    # Fallback: synthetic grid from BPM (requires moviepy to read duration)
    bpm = 120.0
    if MOVIEPY_AVAILABLE:
        try:
            dur = min(AudioFileClip(audio_path).duration, max_duration)
        except Exception:
            dur = max_duration
    else:
        dur = max_duration

    spb = 60.0 / bpm
    beat_times = [i * spb for i in range(int(dur / spb) + 1)]
    return bpm, beat_times


def build_cut_durations(
    beat_times: list[float],
    beats_per_image: int,
    n_images: int,
    max_duration: float = MAX_DURATION,
) -> list[float]:
    """
    Turn a list of beat timestamps into per-image display durations.

    Images change every `beats_per_image` beats. The sequence is capped at
    `max_duration` seconds and at `n_images` images, whichever runs out first.
    The final image always holds until exactly `max_duration`.
    """
    # Cut points: every beats_per_image-th beat
    cut_times = [beat_times[i] for i in range(0, len(beat_times), beats_per_image)]
    cut_times = [t for t in cut_times if t < max_duration]

    # How many images fit?
    n = min(n_images, len(cut_times))
    if n == 0:
        return []

    durations: list[float] = []
    for i in range(n):
        start = cut_times[i]
        end   = cut_times[i + 1] if i + 1 < len(cut_times) else max_duration
        end   = min(end, max_duration)
        durations.append(round(end - start, 4))

    # Make sure total is exactly max_duration
    total = sum(durations)
    if total < max_duration:
        durations[-1] += max_duration - total

    return durations


def bpm_to_durations(
    bpm: float,
    beats_per_image: int,
    n_images: int,
    max_duration: float = MAX_DURATION,
) -> list[float]:
    """Fallback when no audio file is given: equal durations from BPM."""
    spb = (60.0 / bpm) * beats_per_image
    n = min(n_images, int(max_duration / spb))
    if n == 0:
        n = 1
    durations = [spb] * n
    total = sum(durations)
    if total < max_duration:
        durations[-1] += max_duration - total
    return durations


# ---------------------------------------------------------------------------
# Ken Burns clip (moviepy)
# ---------------------------------------------------------------------------

def _make_ken_burns_clip(image_path: str, duration: float, zoom_in: bool = True) -> "ImageClip":
    frame = load_and_fill(image_path, int(TARGET_W * 1.15), int(TARGET_H * 1.15))
    clip  = ImageClip(frame).set_duration(duration)
    start_s = 1.0 if zoom_in else 1.12
    end_s   = 1.12 if zoom_in else 1.0
    clip = clip.resize(lambda t: start_s + (end_s - start_s) * (t / duration))
    clip = clip.crop(
        x_center=frame.shape[1] // 2,
        y_center=frame.shape[0] // 2,
        width=TARGET_W, height=TARGET_H,
    )
    return clip


# ---------------------------------------------------------------------------
# OpenCV fallback
# ---------------------------------------------------------------------------

def _create_edit_cv2(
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
        hold  = max(0, int(dur * FPS) - 2 * fade_frames)

        for j in range(fade_frames):
            out.write((frame * (j / fade_frames)).astype(np.uint8))
        for _ in range(hold):
            out.write(frame)
        for j in range(fade_frames):
            out.write((frame * (1 - j / fade_frames)).astype(np.uint8))

    out.release()

    if music_path and os.path.exists(music_path):
        _ffmpeg_merge(str(tmp), music_path, str(output_file))
        tmp.unlink(missing_ok=True)
    else:
        tmp.rename(output_file)

    return str(output_file)


def _ffmpeg_merge(video: str, audio: str, output: str) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-i", video, "-i", audio,
         "-t", str(MAX_DURATION),
         "-c:v", "copy", "-c:a", "aac", output],
        check=True, capture_output=True,
    )


# ---------------------------------------------------------------------------
# Main editor
# ---------------------------------------------------------------------------

class PinterestEditor:
    def __init__(self, output_dir: str = "output_edits"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        if not MOVIEPY_AVAILABLE and not CV2_AVAILABLE:
            raise ImportError("Install moviepy or opencv-python")

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    def create_edit(
        self,
        image_paths: list[str],
        output_file: str | None = None,
        bpm: float = 120.0,
        beats_per_image: int = 2,
        music_path: str | None = None,
        title: str | None = None,
        transition: str = "fade",
        ken_burns: bool = True,
        max_duration: float = MAX_DURATION,
    ) -> str:
        """
        Create a beat-synced vertical (1080×1920) edit, max 30 seconds.

        If music_path is provided and librosa is installed, actual beat
        timestamps are detected from the audio for frame-perfect cuts.
        Otherwise falls back to a BPM-based grid.

        Args:
            image_paths:      Local image files (order matters).
            output_file:      Destination MP4. Auto-generated if None.
            bpm:              BPM used when no audio is available.
            beats_per_image:  Images change every N beats.
            music_path:       Audio file — also used for beat detection.
            title:            Text overlay at the start.
            transition:       "fade" or "cut".
            ken_burns:        Slow zoom/pan on each image.
            max_duration:     Hard cap in seconds (default 30).
        """
        if not image_paths:
            raise ValueError("No images provided")

        out = Path(output_file) if output_file else self.output_dir / "edit.mp4"

        # --- Beat / duration calculation ---
        if music_path and os.path.exists(music_path):
            detected_bpm, beat_times = detect_beats(music_path, max_duration)
            bpm = detected_bpm  # use actual tempo from the track
            durations = build_cut_durations(beat_times, beats_per_image, len(image_paths), max_duration)
        else:
            durations = bpm_to_durations(bpm, beats_per_image, len(image_paths), max_duration)

        # Only use as many images as there are durations
        image_paths = image_paths[: len(durations)]

        print(
            f"Creating edit: {len(image_paths)} images @ {bpm:.0f} BPM, "
            f"{beats_per_image} beats/image → {sum(durations):.1f}s → {out}"
        )
        if not LIBROSA_AVAILABLE and music_path:
            print("  tip: pip install librosa  for frame-perfect beat detection")

        if not MOVIEPY_AVAILABLE:
            return _create_edit_cv2(image_paths, out, durations,
                                    fade_frames=int(0.25 * FPS),
                                    music_path=music_path)

        return self._render_moviepy(image_paths, out, durations,
                                    transition, music_path, title, ken_burns, max_duration)

    # Alias
    def create_slideshow(self, image_paths, output_file=None, duration_per_image=3.0,
                         transition="fade", music_path=None, title=None, ken_burns=True):
        bpm = 60.0 / duration_per_image
        return self.create_edit(image_paths, output_file, bpm=bpm, beats_per_image=1,
                                music_path=music_path, title=title,
                                transition=transition, ken_burns=ken_burns)

    # ------------------------------------------------------------------
    # moviepy render
    # ------------------------------------------------------------------

    def _render_moviepy(self, image_paths, output_file, durations, transition,
                        music_path, title, ken_burns, max_duration):
        fade_dur = 0.25 if transition == "fade" else 0.0
        clips = []

        for i, (img_path, dur) in enumerate(zip(image_paths, durations)):
            print(f"  [{i+1}/{len(image_paths)}] {Path(img_path).name}  ({dur:.2f}s)")
            if ken_burns:
                clip = _make_ken_burns_clip(img_path, dur, zoom_in=(i % 2 == 0))
            else:
                clip = ImageClip(load_and_fill(img_path)).set_duration(dur)

            if fade_dur > 0 and i > 0:
                clip = clip.crossfadein(fade_dur)
            clips.append(clip)

        method = "compose" if transition == "fade" else "chain"
        video  = concatenate_videoclips(clips, method=method)

        # Hard cap
        video = video.subclip(0, min(video.duration, max_duration))

        # Title overlay
        if title:
            try:
                txt = (
                    TextClip(title, fontsize=64, color="white", font="Arial-Bold",
                             stroke_color="black", stroke_width=2)
                    .set_position(("center", 140))
                    .set_duration(min(2.5, video.duration))
                )
                video = CompositeVideoClip([video, txt])
            except Exception as exc:
                logger.warning("TextClip skipped: %s", exc)

        # Audio — always trim to video length (≤ 30 s)
        if music_path and os.path.exists(music_path):
            audio = AudioFileClip(music_path).subclip(0, video.duration)
            video = video.set_audio(audio)

        video.write_videofile(
            str(output_file), fps=FPS,
            codec="libx264", audio_codec="aac",
            preset="medium", verbose=False, logger=None,
        )
        print(f"Edit saved → {output_file}  ({video.duration:.1f}s)")
        return str(output_file)

    # ------------------------------------------------------------------
    # Contact-sheet preview
    # ------------------------------------------------------------------

    def make_preview_grid(self, image_paths, output_file=None,
                          cols=3, thumb_size=(300, 400)) -> str:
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
