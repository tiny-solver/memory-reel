"""Render a local storyboard with one FFmpeg process and no intermediate media."""

from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import tempfile

from PIL import Image, ImageCms, ImageDraw, ImageFilter, ImageFont, ImageOps


def font(size, explicit=None):
    if explicit:
        return ImageFont.truetype(explicit, size)
    choices = [
        "/System/Library/Fonts/AppleSDGothicNeo.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "C:/Windows/Fonts/malgun.ttf",
        "DejaVuSans.ttf",
    ]
    for choice in choices:
        try:
            return ImageFont.truetype(choice, size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


def open_photo(path, maximum):
    with Image.open(path) as image:
        image.draft("RGB", (maximum, maximum))
        photo = ImageOps.exif_transpose(image)
        photo.thumbnail((maximum, maximum), Image.Resampling.LANCZOS)
        photo = photo.convert("RGB")
        if maximum >= 3840 and (icc := image.info.get("icc_profile")):
            try:
                profile = ImageCms.ImageCmsProfile(BytesIO(icc))
                photo = ImageCms.profileToProfile(photo, profile, ImageCms.createProfile("sRGB"), outputMode="RGB")
            except (OSError, ImageCms.PyCMSError):
                pass
        return photo


def contact_sheet(shots, output):
    if not shots:
        raise ValueError("The storyboard is empty.")
    if len(shots) > 60:
        raise ValueError("Contact sheets support up to 60 photos.")
    columns = min(len(shots), 5)
    cell_width, cell_height = 240, 188
    rows = (len(shots) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * cell_width, rows * cell_height), "#231f20")
    draw = ImageDraw.Draw(sheet)
    caption = font(15)
    for i, shot in enumerate(shots):
        x, y = (i % columns) * cell_width, (i // columns) * cell_height
        photo = open_photo(shot["path"], cell_width)
        photo.thumbnail((cell_width - 14, cell_height - 33), Image.Resampling.LANCZOS)
        sheet.paste(photo, (x + (cell_width - photo.width) // 2, y + (cell_height - 29 - photo.height) // 2))
        label = shot.get("review_code", f"{i+1:02}")
        day = shot["day"] or "Date unknown"
        draw.text((x + 11, y + cell_height - 24), f'{label}  {day}  {shot["id"][:6]}',
                  font=caption, fill="#f6ebe8")
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output)


class Slide:
    def __init__(self, shot, size, title, is_cover, font_path):
        self.size = size
        width, height = size
        self.is_cover = is_cover
        photo = open_photo(shot["path"], width)
        paper = Image.new("RGB", size, "#231e21")
        ambient = ImageOps.fit(photo, (64, 36)).filter(ImageFilter.GaussianBlur(4))
        self.background = Image.blend(paper, ambient.resize(size), 0.17)
        draw = ImageDraw.Draw(self.background)
        if is_cover:
            title_font = font(max(18, width // 21), font_path)
            max_width = width * 0.26
            lines = []
            for paragraph in title.splitlines():
                rest = paragraph.strip()
                while title_font.getlength(rest) > max_width:
                    fit = next(i for i in range(1, len(rest) + 1)
                               if title_font.getlength(rest[:i]) > max_width) - 1
                    split = rest.rfind(" ", 0, fit + 1)
                    split = split if split > 0 else max(1, fit)
                    lines.append(rest[:split].strip())
                    rest = rest[split:].strip()
                if rest:
                    lines.append(rest)
            if len(lines) > 5:
                raise ValueError("The title is too long for the cover.")
            draw.multiline_text((width * .055, height * .45), "\n".join(lines), font=title_font,
                                fill="#fcf2e8", anchor="lm", spacing=height // 65)
        else:
            day = shot["day"]
            draw.text((width * .055, height * .37), shot.get("display_year", day[:4]),
                      font=font(width // 17, font_path), fill="#fcf2e8")
            date_label = day[5:].replace("-", ".") if day else "Date unknown"
            if day and shot["date_source"] != "exif":
                date_label += " ~"
            draw.text((width * .057, height * .52), shot.get("display_day", date_label),
                      font=font(width // 45, font_path), fill="#e8b790")
            if capture_time := shot.get("capture_time"):
                draw.text((width * .057, height * .59), capture_time,
                          font=font(width // 62, font_path), fill="#ede2dd")
        left = round(width * .33 if is_cover else width * .27)
        area = (round(width * .94) - left, round(height * .84))
        contained = ImageOps.contain(photo, area, Image.Resampling.LANCZOS)
        self.photo_size = contained.size
        self.photo = contained.resize(tuple(round(value * 1.1) for value in contained.size),
                                      Image.Resampling.BICUBIC)
        self.position = (left + (area[0] - contained.width) // 2, (height - contained.height) // 2)
        x, y = self.position
        draw.rectangle((x - 2, y - 2, x + contained.width + 1, y + contained.height + 1), outline="#7b6d6b")

    def frame(self, progress):
        # Keep the photograph inside its frame and slowly move the crop toward the image center.
        eased = progress * progress * (3 - 2 * progress)
        zoom = 1.005 + 0.034 * eased
        w, h = self.photo.size
        x, y = (w - w / zoom) / 2, (h - h / zoom) / 2
        photo = self.photo.resize(self.photo_size, Image.Resampling.BILINEAR, box=(x, y, w - x, h - y))
        frame = self.background.copy()
        frame.paste(photo, self.position)
        return frame


def render(plan, output, *, width=1280, seconds=2.6, audio=None, font_path=None, force=False):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ValueError("Install FFmpeg and make it available on PATH.")
    if width < 320 or width > 3840 or width % 32:
        raise ValueError("Width must be a multiple of 32 between 320 and 3840.")
    if not .75 <= seconds <= 15:
        raise ValueError("Seconds per photo must be between 0.75 and 15.")
    output = Path(output)
    if output.suffix.lower() != ".mp4":
        raise ValueError("Output must be an .mp4 file.")
    if output.exists() and not force:
        raise FileExistsError(f"Output exists: {output}. Pass --force to replace it.")
    output.parent.mkdir(parents=True, exist_ok=True)
    fps, height = 24, width * 9 // 16
    frames_per_shot = round(seconds * fps)
    shots = plan["shots"]
    if not shots or len(shots) > 200:
        raise ValueError("Select between 1 and 200 pictures.")
    title = plan["title"].strip() or "Memory Reel"

    with tempfile.TemporaryDirectory(prefix=".reel-", dir=output.parent) as scratch:
        temp = Path(scratch) / "video.mp4"
        args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", f"{width}x{height}",
                "-framerate", str(fps), "-i", "pipe:0"]
        if audio:
            args.extend(["-stream_loop", "-1", "-i", str(Path(audio).resolve()), "-map", "0:v",
                         "-map", "1:a", "-c:a", "aac", "-b:a", "160k", "-shortest"])
        else:
            args.append("-an")
        if width >= 3840:
            args.extend(["-vf", "scale=in_range=full:out_range=tv:out_color_matrix=bt709",
                         "-colorspace", "bt709", "-color_trc", "bt709", "-color_primaries", "bt709",
                         "-color_range", "tv", "-threads", "8"])
        preset, crf = ("fast", "14") if width >= 3840 else ("veryfast", "19")
        args.extend(["-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p",
                     "-map_metadata", "-1", "-movflags", "+faststart", str(temp)])
        encoder = subprocess.Popen(args, stdin=subprocess.PIPE)
        try:
            previous = None
            for i, shot in enumerate([plan.get("cover") or shots[0], *shots]):
                cover = i == 0
                slide = Slide(shot, (width, height), title, cover, font_path)
                duration = max(62, frames_per_shot) if cover else frames_per_shot
                for frame_index in range(duration):
                    frame = slide.frame(frame_index / (duration - 1))
                    if previous is not None and frame_index < 7:
                        t = (frame_index + 1) / 8
                        frame = Image.blend(previous, frame, t * t * (3 - 2 * t))
                    encoder.stdin.write(frame.tobytes())
                previous = frame
        except BaseException:
            encoder.kill()
            encoder.wait()
            raise
        finally:
            encoder.stdin.close()
        if encoder.wait():
            raise RuntimeError("FFmpeg could not render the video.")
        if output.exists() and not force:
            raise FileExistsError(f"Output appeared during rendering: {output}")
        temp.replace(output)
    return {"output": str(output), "photos": len(shots), "size": [width, height],
            "duration": (max(62, frames_per_shot) + len(shots) * frames_per_shot) / fps}
