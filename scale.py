"""ШТРИХ-ПРИНТ 4.5 commands and device state."""

from datetime import date, datetime
import logging
import struct
from time import monotonic

from catalog import Catalog, LAYOUTS


DEVICE_NAME = "ШТРИХ-ПРИНТ".encode("cp1251")
BASIC_PRODUCT = struct.Struct("<I28s28sIHHHHB4s")
EXTENDED_PRODUCT = struct.Struct("<I28s28s3sBHHHHB4s3s")
BATCH_RECORDS = {0x55: (82, 6), 0x59: (53, 8)}
FAST_LOAD_MODE = 1 << 14
CLEAR_DURATION = 0.05
UNAVAILABLE_DURING_FAST_LOAD = {
    0x09, 0x0A, 0x13, 0x18, 0x19, 0x1A, 0x5A, 0x5B, 0x8C, 0x8D, 0xD0, 0xD1, 0xD2,
    0xD3, 0xD4, 0xD5,
}

REQUEST_SIZES = {
    0x09: 6,  # Lock/unlock keyboard
    0x0A: 5,  # Enable Ethernet broadcast
    0x0B: 5,  # End Ethernet broadcast
    0xFC: 1,  # Device identification
    0x11: 1,  # Scale status
    0x12: 1,  # Current mode
    0x13: 1,  # Beep
    0x18: 5,  # Clear products and messages
    0x19: 5,  # Clear sales totals
    0x1A: 5,  # Serial number
    0x50: 84,  # Write basic PLU
    0x51: 7,  # Read basic PLU
    0x52: 58,  # Write message line
    0x53: 8,  # Read message line
    0x54: 7,  # Clear PLU
    0x56: 6,  # Fast load mode
    0x57: 87,  # Write extended PLU
    0x58: 7,  # Read extended PLU
    0x5A: 9,  # Find PLU by item code
    0x5B: 5,  # Find first free PLU
    0x8C: 5,  # Read group code purpose
    0x8D: 6,  # Write group code purpose
    0xD0: 5,  # PLU capacity
    0xD1: 5,  # Message capacity
    0xD2: 5,  # Lines per message
    0xD3: 5,  # Read number of product name lines
    0xD4: 6,  # Write number of product name lines
    0xD5: 6,  # Set catalog layout
}


def scale_status(capacity, mode, submode, keyboard, now):
    products, messages, lines = capacity
    return (
        struct.pack("<2sH3BHH", b"45", 0, 20, 11, 17, products, messages)
        + struct.pack("<4BHH2B", lines, 15, 4, 1, 0, mode, submode, keyboard)
        + bytes((now.day, now.month, now.year % 100, now.hour, now.minute, now.second))
        + struct.pack("<7BH2B", 0, 1, 0, 2, 0, 1, 1, 0, 0b101, 0b10110)
        + struct.pack("<hhIIHBB", 0, 0, 0, 0, 0, 0, 0)
        + struct.pack("<IIIH4B", 100, 0, 0, 0, 0, 0, 0, 1)
    )


def to_extended(data):
    code, name, name2, price, shelf_life, tare, group, message, image, certificate = (
        BASIC_PRODUCT.unpack(data)
    )
    return EXTENDED_PRODUCT.pack(
        code, name, name2, price.to_bytes(3, "little"), 0,
        shelf_life, tare, group, message, image, certificate, b"\0" * 3,
    )


def to_basic(data):
    code, name, name2, price, _, shelf_life, tare, group, message, flags, certificate, _ = (
        EXTENDED_PRODUCT.unpack(data)
    )
    images = flags & 0b11
    first_image = images & -images
    return BASIC_PRODUCT.pack(
        code, name, name2, int.from_bytes(price, "little"),
        shelf_life, tare, group, message, first_image, certificate,
    )


def valid_date(day, month, year):
    if (day, month, year) == (0, 0, 0):
        return True
    if year > 99:
        return False
    try:
        date(2000 + year, month, day)
    except ValueError:
        return False
    return True


class Scale:
    def __init__(self, password="0030", *, database=":memory:", serial_number=1,
                 clock=monotonic, now=datetime.now):
        self.password = password.encode("ascii")
        self.serial_number = serial_number
        self.catalog = Catalog(database)
        self.failed_attempts = 0
        self.clock = clock
        self.now = now
        self.fast_load = False
        self.clear_until = 0
        self.clear_submode = 0
        self.keyboard_locked = False
        self.broadcast_enabled = False
        self.broadcast_received = 0
        self.broadcast_success = 0

    def close(self):
        self.catalog.close()

    def execute(self, command, request, *, broadcast=False):
        if command in BATCH_RECORDS:
            width, maximum = BATCH_RECORDS[command]
            if len(request) < 6:
                return 121, b""
            count = request[5]
            if len(request) != 6 + width * count:
                return 121, b""
            if not 1 <= count <= maximum:
                return 124, b""
        elif command not in REQUEST_SIZES:
            return 120, b""
        elif len(request) != REQUEST_SIZES[command]:
            return 121, b""

        clearing = self.clock() < self.clear_until
        submode = self.clear_submode if clearing else 0
        if self.broadcast_enabled:
            submode |= 1 << 6
        mode = FAST_LOAD_MODE if self.fast_load else 0
        if command == 0x12:
            return 0, struct.pack("<HB", mode, submode)
        if clearing or (self.fast_load and command in UNAVAILABLE_DURING_FAST_LOAD):
            return 123, b""
        if command == 0xFC:
            return 0, bytes((1, 1, 1, 6, 0, 0)) + DEVICE_NAME
        if command == 0x11:
            keyboard = 1 << 3 if self.keyboard_locked else 0
            return 0, scale_status(self.catalog.capacity, mode, submode, keyboard, self.now())
        if command == 0x13:
            return 0, b""

        if not broadcast:
            if self.failed_attempts >= 5:
                return 170, b""
            if request[1:5] != self.password:
                self.failed_attempts += 1
                return 122, b""
            self.failed_attempts = 0

        if command == 0x09:
            if request[5] > 1:
                return 124, b""
            self.keyboard_locked = bool(request[5])
            return 0, b""
        if command == 0x0A:
            if self.broadcast_enabled:
                return 123, b""
            self.broadcast_enabled = True
            self.broadcast_received = self.broadcast_success = 0
            return 0, b""
        if command == 0x0B:
            self.broadcast_enabled = False
            result = struct.pack("<HH", self.broadcast_received, self.broadcast_success)
            self.broadcast_received = self.broadcast_success = 0
            return 0, result
        if command in (0x18, 0x19):
            if command == 0x18:
                with self.catalog.db:
                    self.catalog.clear()
            # There are no sales writers yet, so clearing totals only changes the submode.
            self.clear_until = self.clock() + CLEAR_DURATION
            self.clear_submode = 1 if command == 0x18 else 2
            return 0, b""
        if command == 0x1A:
            return 0, struct.pack("<H", self.serial_number)
        max_plu, max_messages, message_lines = self.catalog.capacity
        if command == 0xD0:
            return 0, struct.pack("<H", max_plu)
        if command == 0xD1:
            return 0, struct.pack("<H", max_messages)
        if command == 0xD2:
            return 0, bytes((message_lines,))
        if command == 0xD5:
            layout = request[5]
            if layout >= len(LAYOUTS):
                return 124, b""
            return (0 if self.catalog.set_layout_if_empty(layout) else 155), b""
        if command in (0x8C, 0xD3):
            name, default = ("group_purpose", 0) if command == 0x8C else ("name_lines", 2)
            return 0, bytes((self.catalog.get_setting(name, default),))
        if command in (0x8D, 0xD4):
            name, maximum = ("group_purpose", 1) if command == 0x8D else ("name_lines", 2)
            if request[5] > maximum:
                return 124, b""
            with self.catalog.db:
                self.catalog.set_setting(name, request[5])
            return 0, b""
        if command == 0x56:
            if request[5] > 1:
                return 124, b""
            self.fast_load = bool(request[5])
            return 0, b""
        if command == 0x5A:
            code = int.from_bytes(request[5:9], "little")
            if not 1 <= code <= 999999:
                return 130, b""
            plu = self.catalog.find_product(code)
            return (156, b"") if plu is None else (0, struct.pack("<H", plu))
        if command == 0x5B:
            plu = self.catalog.first_free()
            return (156, b"") if plu > max_plu else (0, struct.pack("<H", plu))
        if command in BATCH_RECORDS:
            return self.write_batch(command, request[6:])
        if command in (0x52, 0x53):
            number, line = struct.unpack_from("<HB", request, 5)
            error = self.message_error(number, line)
            if error:
                return error, b""
            if command == 0x53:
                return 0, self.catalog.read_message(number, line)
            with self.catalog.db:
                self.catalog.write_message(number, line, request[8:])
            return 0, b""

        plu = int.from_bytes(request[5:7], "little")
        if not 1 <= plu <= max_plu:
            return 128, b""
        if command in (0x50, 0x57):
            with self.catalog.db:
                return self.write_product(plu, request[7:], basic=command == 0x50), b""
        if command == 0x54:
            with self.catalog.db:
                self.catalog.clear_product(plu)
            return 0, b""

        product = self.catalog.read_product(plu)
        if product is None:
            return (139 if self.catalog.get_setting("products_cleared") else 140), b""
        return 0, to_basic(product) if command == 0x51 else product

    def message_error(self, number, line):
        _, max_messages, lines = self.catalog.capacity
        if not 1 <= number <= max_messages:
            return 135
        if not 1 <= line <= lines:
            return 129
        return 0

    def write_batch(self, command, payload):
        width, _ = BATCH_RECORDS[command]
        with self.catalog.db:
            for offset in range(0, len(payload), width):
                record = payload[offset:offset + width]
                if command == 0x55:
                    plu = int.from_bytes(record[:2], "little")
                    error = self.write_product(plu, record[2:], basic=False)
                    if error:
                        return error, record[:2]
                else:
                    number, line = struct.unpack_from("<HB", record)
                    error = self.message_error(number, line)
                    if error:
                        return error, record[:3]
                    self.catalog.write_message(number, line, record[3:])
        return 0, b"\0\0" if command == 0x55 else b"\0\0\0"

    def write_product(self, plu, data, *, basic):
        max_plu, max_messages, _ = self.catalog.capacity
        if not 1 <= plu <= max_plu:
            return 128
        if basic:
            fields = BASIC_PRODUCT.unpack(data)
            if fields[3] > 999999:
                return 131
            if fields[8] > 2:
                return 136
            data = to_extended(data)

        code, name, name2, price, priority, shelf_life, tare, group, message, flags, _, expiry = (
            EXTENDED_PRODUCT.unpack(data)
        )
        price_cents = int.from_bytes(price, "little")
        group_is_date = self.catalog.get_setting("group_purpose")
        production_day, production_month, production_year = group >> 11, (group >> 7) & 15, group & 127
        invalid_fields = (
            (not 1 <= code <= 999999, 130),
            (price_cents > 999999, 131),
            (shelf_life > 9999, 132),
            (tare > 7500, 133),
            (not group_is_date and group > 9999, 134),
            (message > max_messages, 135),
            (not valid_date(*expiry), 142),
            (group_is_date and not valid_date(production_day, production_month, production_year), 143),
            (((flags >> 4) & 7) > 4, 144),
            ((priority >> 4) > 14, 154),
        )
        for invalid, error in invalid_fields:
            if invalid:
                return error

        self.catalog.write_product(plu, code, data)
        name_lines = " ".join(
            part.rstrip(b"\0 ").decode("cp1251", errors="replace")
            for part in (name, name2)
        ).strip()
        rubles, kopecks = divmod(price_cents, 100)
        logging.debug("PLU %d: code %d, %s, %d.%02d RUB", plu, code, name_lines, rubles, kopecks)
        return 0
