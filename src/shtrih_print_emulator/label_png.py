"""Optional 8 dots/mm, monochrome PNG output for the virtual printer."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from .barcodes import ean5_pattern, ean13_pattern
from .label_layout import FONT_DIMENSIONS, Frame, PositionedImage, PositionedText


class PngRenderer:
    def __init__(self, directory, font_path=None):
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError as error:
            raise ValueError(
                "PNG labels require Pillow (python -m pip install Pillow)"
            ) from error
        if font_path is None:
            candidates = (
                Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf",
                Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                Path("/usr/share/fonts/TTF/DejaVuSans.ttf"),
            )
            font_path = next((path for path in candidates if path.is_file()), None)
            if font_path is None:
                raise ValueError(
                    "No font found; pass --label-font with a Cyrillic TrueType font"
                )
        self.Image = Image
        self.ImageDraw = ImageDraw
        self.heading = ImageFont.truetype(str(font_path), 22)
        self.body = ImageFont.truetype(str(font_path), 17)
        self.digits = ImageFont.truetype(str(font_path), 14)
        self.glyph_font = ImageFont.truetype(str(font_path), 24)
        self.glyph_cache = {}
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def write(self, label, serial_number, *, rotate, offset, incomplete):
        width, height = 58 * 8, label.length_mm * 8
        image = self.Image.new("L", (width, height), 255)
        draw = self.ImageDraw.Draw(image)
        if label.barcode_at is None:
            self.draw_standard_text(draw, label, width, height)
        self.draw_elements(image, draw, label.elements)
        if label.ean13:
            if label.barcode_at is None:
                x, y, bar_height = 30, height - 79, 52
            else:
                x, y, bar_height = (value * 8 for value in label.barcode_at)
                x += 18  # Quiet zone inside the configured EAN element.
            self.draw_barcode(draw, label, x, y, bar_height)

        if rotate:
            image = image.transpose(self.Image.Transpose.ROTATE_180)
        if offset:
            shifted = self.Image.new("L", image.size, 255)
            shifted.paste(image, (0, offset))
            image = shifted
        if incomplete:
            self.ImageDraw.Draw(image).rectangle(
                (0, height // 2, width - 1, height - 1), fill=255
            )
        image = image.convert("1", dither=self.Image.Dither.NONE)

        destination = (
            self.directory
            / f"{serial_number}-{label.number:04d}-{label.kind}-{uuid4().hex[:12]}.png"
        )
        # Publish only a complete file and do not overwrite another process's label.
        temporary = None
        try:
            with NamedTemporaryFile(
                dir=self.directory, suffix=".tmp", delete=False
            ) as handle:
                temporary = Path(handle.name)
                image.save(handle, format="PNG")
            temporary.replace(destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return destination

    def draw_standard_text(self, draw, label, width, height):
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

    def draw_elements(self, image, draw, elements):
        for element in elements:
            if isinstance(element, PositionedText):
                x, y = (value * 8 for value in element.position)
                self.draw_text_cells(image, x, y, element.lines, element.font)
                if element.currency:
                    cell_width, cell_height = FONT_DIMENSIONS[element.font]
                    left = x + len(element.lines[0]) * cell_width
                    top = y + cell_height - 24
                    self.paste_bitmap(image, left, top, 16, 24, element.currency)
            elif isinstance(element, PositionedImage):
                x, y = (value * 8 for value in element.position)
                width, height = (value * 8 for value in element.size_mm)
                self.paste_bitmap(image, x, y, width, height, element.pixels)
                if element.caption:
                    self.draw_text_cells(image, x, y + height, (element.caption,), 2)
            elif isinstance(element, Frame):
                x, y = (value * 8 for value in element.start)
                right, bottom = (value * 8 for value in element.end)
                draw.rectangle((x, y, right, bottom), outline=0, width=3)

    def paste_bitmap(self, image, x, y, width, height, pixels):
        mask = self.Image.frombytes("1", (width, height), pixels)
        image.paste(0, (x, y, x + width, y + height), mask)

    def draw_text_cells(self, image, x, y, lines, font):
        width, height = FONT_DIMENSIONS[font]
        for row, line in enumerate(lines):
            top = y + row * height
            if top >= image.height:
                break
            for column, character in enumerate(line):
                left = x + column * width
                if left >= image.width:
                    break
                image.paste(self.glyph(character, font), (left, top))

    def glyph(self, character, font):
        key = (character, font)
        if key not in self.glyph_cache:
            width, height = FONT_DIMENSIONS[font]
            canvas = self.Image.new("L", (26, 30), 255)
            self.ImageDraw.Draw(canvas).text(
                (1, 0), character, font=self.glyph_font, fill=0
            )
            self.glyph_cache[key] = canvas.resize(
                (width, height), self.Image.Resampling.LANCZOS
            )
        return self.glyph_cache[key]

    def draw_barcode(self, draw, label, x, y, height):
        self.draw_bars(draw, x, y, ean13_pattern(label.ean13), height)
        draw.text((x + 28, y + height), label.ean13, fill=0, font=self.digits)
        if label.ean5:
            addon_x = x + 2 * 95 + 16
            inset = min(18, height // 2)
            draw.text((addon_x, y), label.ean5, fill=0, font=self.digits)
            self.draw_bars(
                draw, addon_x, y + inset, ean5_pattern(label.ean5), height - inset
            )
        if label.test_line and height > 40:
            draw.rectangle((x, y, x + 2 * 95 - 1, y + 15), fill=0)

    @staticmethod
    def draw_bars(draw, x, y, pattern, height):
        for index, bit in enumerate(pattern):
            if bit == "1":
                left = x + index * 2
                draw.rectangle((left, y, left + 1, y + height - 1), fill=0)
