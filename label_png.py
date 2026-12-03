"""Optional 8 dots/mm, monochrome PNG output for the virtual printer."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from barcodes import ean5_pattern, ean13_pattern


class PngRenderer:
    def __init__(self, directory, font_path=None):
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError as error:
            raise ValueError("PNG labels require Pillow (python -m pip install Pillow)") from error
        if font_path is None:
            candidates = (
                Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf",
                Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                Path("/usr/share/fonts/TTF/DejaVuSans.ttf"),
            )
            font_path = next((path for path in candidates if path.is_file()), None)
            if font_path is None:
                raise ValueError("No font found; pass --label-font with a Cyrillic TrueType font")
        self.Image = Image
        self.ImageDraw = ImageDraw
        self.heading = ImageFont.truetype(str(font_path), 22)
        self.body = ImageFont.truetype(str(font_path), 17)
        self.digits = ImageFont.truetype(str(font_path), 14)
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def write(self, label, serial_number, *, rotate, offset, incomplete):
        width, height = 58 * 8, label.length_mm * 8
        image = self.Image.new("L", (width, height), 255)
        draw = self.ImageDraw.Draw(image)
        top = 10
        text_end = height - (83 if label.ean13 else 10)
        for index, line in enumerate(label.lines):
            font, step = (self.heading, 27) if index == 0 else (self.body, 20)
            if top + step > text_end:
                break
            while line and draw.textlength(line, font=font) > width - 24:
                line = line[:-1]
            draw.text((12, top), line, font=font, fill=0)
            top += step
        if label.ean13:
            x = 30
            y = height - 79
            self.draw_bars(draw, x, y, ean13_pattern(label.ean13), height=52)
            draw.text((x + 28, y + 52), label.ean13, fill=0, font=self.digits)
            if label.ean5:
                addon_x = x + 2 * 95 + 16
                draw.text((addon_x, y), label.ean5, fill=0, font=self.digits)
                self.draw_bars(draw, addon_x, y + 18, ean5_pattern(label.ean5), height=34)

        if rotate:
            image = image.transpose(self.Image.Transpose.ROTATE_180)
        if offset:
            shifted = self.Image.new("L", image.size, 255)
            shifted.paste(image, (0, offset))
            image = shifted
        if incomplete:
            self.ImageDraw.Draw(image).rectangle((0, height // 2, width - 1, height - 1), fill=255)
        image = image.convert("1", dither=self.Image.Dither.NONE)

        destination = self.directory / f"{serial_number}-{label.number:04d}-{label.kind}-{uuid4().hex[:12]}.png"
        # Publish only a complete file and do not overwrite another process's label.
        handle = NamedTemporaryFile(dir=self.directory, suffix=".tmp", delete=False)
        temporary = Path(handle.name)
        try:
            with handle:
                image.save(handle, format="PNG")
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
        return destination

    @staticmethod
    def draw_bars(draw, x, y, pattern, height):
        for index, bit in enumerate(pattern):
            if bit == "1":
                left = x + index * 2
                draw.rectangle((left, y, left + 1, y + height - 1), fill=0)
