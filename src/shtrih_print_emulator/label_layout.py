"""Wire layouts and stored elements for configurable labels."""

from dataclasses import dataclass

FORMAT_LENGTHS = (30, 40, 50, 60, 40, 60, 80, 90, 100, 120)
BASIC_POSITIONS = (
    "name",
    "shop",
    "date",
    "time",
    "expires",
    "amount",
    "tare",
    "price",
    "number",
    "scale",
    "group",
    "message",
    "cost",
    "barcode",
    "packed_title",
    "expires_title",
    "amount_title",
    "price_title",
    "cost_title",
    "image1",
    "image2",
    "frame_start",
    "frame_end",
    "plu",
    "code",
    "purchases",
)
EXTRA_POSITIONS = (
    "image3",
    "image4",
    "shelf_days",
    "manufactured",
    "gross",
    "calculated_net",
    "equivalent",
    "shelf_title",
    "manufactured_title",
    "gross_title",
    "text1",
    "text2",
    "text3",
    "text4",
    "text5",
)
PICTURE_FIELDS = ("image1", "image2", "image3", "image4")
FONT_FIELDS = tuple(
    field
    for field in BASIC_POSITIONS + EXTRA_POSITIONS
    if field not in (*PICTURE_FIELDS, "barcode", "frame_start", "frame_end")
)
TEXT_ORDER = (
    "name",
    "shop",
    "date",
    "time",
    "expires",
    "manufactured",
    "shelf_days",
    "amount",
    "calculated_net",
    "gross",
    "tare",
    "price",
    "number",
    "scale",
    "group",
    "message",
    "cost",
    "equivalent",
    "packed_title",
    "expires_title",
    "amount_title",
    "price_title",
    "cost_title",
    "shelf_title",
    "manufactured_title",
    "gross_title",
    "text1",
    "text2",
    "text3",
    "text4",
    "text5",
    "code",
    "plu",
    "purchases",
)
FONT_DIMENSIONS = ((8, 8), (8, 24), (8, 16), (8, 32), (16, 64), (12, 24), (12, 48))
LINE_LENGTHS = bytes(
    (
        8,
        8,
        8,
        6,
        6,
        7,
        4,
        2,
        4,
        7,
        9,
        8,
        6,
        12,
        9,
        5,
        6,
        3,
        4,
        8,
        6,
        6,
        7,
        12,
        16,
        12,
        0,
        0,
        0,
        0,
        0,
    )
)
LINE_FIELDS = (
    "date",
    "time",
    "expires",
    "amount",
    "tare",
    "price",
    "number",
    "scale",
    "group",
    "cost",
    "packed_title",
    "expires_title",
    "amount_title",
    "price_title",
    "cost_title",
    "plu",
    "code",
    "purchases",
    "shelf_days",
    "manufactured",
    "gross",
    "calculated_net",
    "equivalent",
    "shelf_title",
    "manufactured_title",
    "gross_title",
)
NUMERIC_FIELDS = {
    field: width
    for field, width in zip(LINE_FIELDS, LINE_LENGTHS)
    if not field.endswith("_title")
}
LAYOUT_WIDTHS = {0xA0: 54, 0xA2: 40, 0xA4: 39}
TEXT_WIDTHS = {0x90: 28, 0x92: 28, 0x94: 28, 0x99: 30}
INDEXED_TEXT_LIMITS = {0x94: 2, 0x99: 5}
ASSET_REQUEST_SIZES = {
    **{code: 6 for code in LAYOUT_WIDTHS},
    **{code + 1: 6 + width for code, width in LAYOUT_WIDTHS.items()},
    **{code: 5 + int(code in INDEXED_TEXT_LIMITS) for code in TEXT_WIDTHS},
    **{
        code + 1: 5 + int(code in INDEXED_TEXT_LIMITS) + width
        for code, width in TEXT_WIDTHS.items()
    },
    0xA6: 5,
    0xA7: 5,
    0xC0: 109,
    0xC1: 7,
    0xC2: 7,
    0xC3: 8,
    0xC4: 6,
    0xC5: 6,
}


@dataclass(frozen=True)
class PositionedText:
    position: tuple[int, int]
    lines: tuple[str, ...]
    font: int
    currency: bytes = b""


@dataclass(frozen=True)
class PositionedImage:
    position: tuple[int, int]
    size_mm: tuple[int, int]
    pixels: bytes
    caption: str = ""


@dataclass(frozen=True)
class Frame:
    start: tuple[int, int]
    end: tuple[int, int]


def decode_text(data):
    return data.split(b"\0", 1)[0].rstrip(b" ").decode("cp1251", errors="replace")


def valid_position(x, y):
    return y == 0 or (x <= 53 and y <= 120)


def positions(data, fields):
    offset = 0
    for field in fields:
        width = 3 if field == "barcode" else 2
        yield field, tuple(data[offset : offset + width])
        offset += width


def builtin_layout(number):
    """Positions for the emulator's built-in preview, not a firmware dump."""
    length = FORMAT_LENGTHS[number]
    coordinates = {
        "name": (1, 2),
        "price": (1, 6),
        "cost": (25, 6),
        "amount": (1, 9),
        "barcode": (3, length - 10, 7),
    }
    return bytes((length,)) + b"".join(
        bytes(coordinates.get(field, (0, 0, 0) if field == "barcode" else (0, 0)))
        for field in BASIC_POSITIONS
    )


@dataclass(frozen=True)
class Layout:
    length: int
    coords: dict
    fonts: dict
    test_line: bool

    def elements(self, values, images, currencies=None):
        result = []
        for field in TEXT_ORDER:
            position, lines = self.coords[field], values.get(field)
            if position[1] and lines and any(lines):
                if field in NUMERIC_FIELDS:
                    lines = tuple(line.rjust(NUMERIC_FIELDS[field]) for line in lines)
                font = self.fonts[field]
                currency = (
                    currencies.get(field, b"")
                    if currencies and FONT_DIMENSIONS[font][1] >= 24
                    else b""
                )
                result.append(PositionedText(position, lines, font, currency))
        for name, image in images.items():
            override, size, pixels, caption = image
            position = override if override[1] else self.coords[name]
            if position[1]:
                result.append(PositionedImage(position, size, pixels, caption))
        start, end = self.coords["frame_start"], self.coords["frame_end"]
        if start[1] and end[1] and start[0] < end[0] and start[1] < end[1]:
            result.append(Frame(start, end))
        return tuple(result)


class LabelAssets:
    def __init__(self, catalog):
        self.catalog = catalog
        self.pending_images = {}

    def execute(self, command, payload):
        if command in LAYOUT_WIDTHS or command - 1 in LAYOUT_WIDTHS:
            return self.layout_command(command, payload)
        if command in TEXT_WIDTHS or command - 1 in TEXT_WIDTHS:
            return self.text_command(command, payload)
        if command == 0xA6:
            return 0, b"\x7f\0"
        if command == 0xA7:
            return 0, LINE_LENGTHS
        if command == 0xC0:
            return self.load_image(payload), b""
        if command in (0xC1, 0xC2):
            number, size = payload[:2]
            if not 1 <= number <= 2:
                return 162, b""
            expected_size = 7 if command == 0xC1 else 48
            if size != expected_size:
                return 163, b""
            target = "screen" if command == 0xC1 else "print"
            self.save(f"{target}-currency-{number}", payload[2:])
            return 0, b""
        number = payload[0]
        if not 1 <= number <= 4:
            return 136, b""
        if command == 0xC3:
            if not valid_position(*payload[1:]):
                return 124, b""
            self.save(f"image-pos-{number}", payload[1:])
            return 0, b""
        name = "image-pos" if command == 0xC4 else "image"
        return 0, self.catalog.label_data(f"{name}-{number}", bytes(2))[:2]

    def save(self, name, data):
        with self.catalog.db:
            self.catalog.set_label_data(name, data)

    def layout_bytes(self, code, number):
        default = bytes(LAYOUT_WIDTHS[code])
        if number < len(FORMAT_LENGTHS):
            if code == 0xA0:
                return builtin_layout(number)
            if code == 0xA4:
                return bytes((2,)) * len(FONT_FIELDS) + bytes(5)
        return self.catalog.label_data(f"layout-{code}-{number}", default)

    def layout_command(self, command, payload):
        number = payload[0]
        if number > 14:
            return 113, b""
        if command in LAYOUT_WIDTHS:
            return 0, self.layout_bytes(command, number)
        if number < len(FORMAT_LENGTHS):
            return 126, b""
        data = payload[1:]
        if command == 0xA1:
            if data[0] > 120 or not self.validate_coords(data[1:], BASIC_POSITIONS):
                return 124, b""
        elif command == 0xA3:
            if data[30] > 1 or not self.validate_coords(data, EXTRA_POSITIONS):
                return 124, b""
        elif any(font >= len(FONT_DIMENSIONS) for font in data[: len(FONT_FIELDS)]):
            return 124, b""
        self.save(f"layout-{command - 1}-{number}", data)
        return 0, b""

    @staticmethod
    def validate_coords(data, fields):
        return all(
            valid_position(*values[:2]) and (len(values) == 2 or values[2] <= 120)
            for _, values in positions(data, fields)
        )

    def text_command(self, command, payload):
        code = command if command in TEXT_WIDTHS else command - 1
        limit = INDEXED_TEXT_LIMITS.get(code)
        number = payload[0] if limit else 0
        if limit and not 1 <= number <= limit:
            return 124, b""
        name = f"text-{code}-{number}"
        if code == command:
            return 0, self.catalog.label_data(name, bytes(TEXT_WIDTHS[code]))
        self.save(name, payload[1:] if limit else payload)
        return 0, b""

    def text(self, code, number=0):
        return decode_text(self.catalog.label_data(f"text-{code}-{number}"))

    def decode_message(self, number, line):
        return decode_text(self.catalog.read_message(number, line))

    def currencies(self):
        return {
            field: self.catalog.label_data(f"print-currency-{index}")
            for index, field in enumerate(("cost", "equivalent"), start=1)
        }

    def layout(self, number):
        basic = self.layout_bytes(0xA0, number)
        extra = self.layout_bytes(0xA2, number)
        fonts = dict(zip(FONT_FIELDS, self.layout_bytes(0xA4, number)))
        coordinates = dict(positions(basic[1:], BASIC_POSITIONS))
        coordinates.update(positions(extra, EXTRA_POSITIONS))
        return Layout(basic[0], coordinates, fonts, bool(extra[30]))

    def load_image(self, payload):
        width, height, number, block = payload[:4]
        size = width * height * 8  # 8 dots/mm, one byte per mm per row.
        if not 1 <= number <= 4:
            return 136
        if not 0 < width <= 54 or not 0 < height <= 120 or size > 400:
            return 161
        if not 1 <= block <= (size + 99) // 100:
            return 164
        dimensions = bytes((width, height))
        offset = (block - 1) * 100
        chunk = payload[4 : 4 + min(100, size - offset)]
        if block == 1:
            assembled = chunk
        else:
            previous_dimensions, previous = self.pending_images.get(number, (b"", b""))
            if dimensions == previous_dimensions and offset == len(previous):
                assembled = previous + chunk
            else:
                completed = self.catalog.label_data(f"image-{number}")
                if (
                    dimensions == previous_dimensions
                    and previous[offset : offset + len(chunk)] == chunk
                ):
                    return 0
                if (
                    completed[:2] == dimensions
                    and completed[2 + offset : 2 + offset + len(chunk)] == chunk
                ):
                    return 0
                return 164
        if len(assembled) == size:
            self.save(f"image-{number}", dimensions + assembled)
            self.pending_images.pop(number, None)
        else:
            self.pending_images[number] = dimensions, assembled
        return 0

    def images(self, mask, certificate):
        result = {}
        for index, name in enumerate(PICTURE_FIELDS):
            if not mask & (1 << index):
                continue
            number = index + 1
            data = self.catalog.label_data(f"image-{number}")
            if data:
                override = tuple(
                    self.catalog.label_data(f"image-pos-{number}", bytes(2))
                )
                result[name] = (
                    override,
                    tuple(data[:2]),
                    data[2:],
                    certificate if index == 0 else "",
                )
        return result
