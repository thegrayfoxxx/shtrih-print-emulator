"""ШТРИХ-ПРИНТ 4.5 commands and device state."""

import logging
import struct
from datetime import date, datetime
from queue import Empty
from time import monotonic

from .barcodes import STRUCTURES, ean13_check_digit
from .catalog import LAYOUTS, Catalog
from .display import DISPLAY_REQUEST_SIZES, Display
from .keyboard import KEYBOARD_REQUEST_SIZES, Keyboard
from .printer import PRINT_REQUEST_SIZES, LabelProduct, Printer
from .profiles import PROFILES
from .weighing import (
    MAX_GRAMS,
    MAX_PRICE,
    MAX_TARE_GRAMS,
    SPECIAL_PASSWORD_COMMANDS,
    SUMMATOR_REQUEST_SIZES,
    WEIGHING_REQUEST_SIZES,
    Summator,
    Weighing,
    round_ratio,
)
from .wire import BAUD_RATES

logger = logging.getLogger(__name__)

DEVICE_NAME = "ШТРИХ-ПРИНТ".encode("cp1251")
PACK_DEVICE_NAME = "Штрих-ПАК110".encode("cp1251")
BASIC_PRODUCT = struct.Struct("<I28s28sIHHHHB4s")
EXTENDED_PRODUCT = struct.Struct("<I28s28s3sBHHHHB4s3s")
BATCH_RECORDS = {0x55: (82, 6), 0x59: (53, 8)}
FAST_LOAD_MODE = 1 << 14
CLEAR_DURATION = 0.05
# Mode 15 in Appendix 6 freezes weighing and printing, but permits catalog/configuration reads.
UNAVAILABLE_DURING_FAST_LOAD = {
    0x18,
    0x19,
    0x40,
    0x41,
    0x42,
    0x44,
    0x45,
    0xB3,
    *WEIGHING_REQUEST_SIZES,
    *SUMMATOR_REQUEST_SIZES,
}
BLOCKED_WHILE_PREPACKING = {0x33, 0x35, 0x37}

REQUEST_SIZES = {
    0x09: 6,  # Lock/unlock keyboard
    0x0A: 5,  # Enable Ethernet broadcast
    0x0B: 5,  # End Ethernet broadcast
    0xFC: 1,  # Device identification
    0x11: 1,  # Scale status
    0x12: 1,  # Current mode
    0x13: 1,  # Beep
    0x14: 8,  # Set serial exchange parameters
    0x15: 6,  # Read serial exchange parameters
    0x16: 9,  # Change administrator password
    0x17: 5,  # Restore configuration
    0x18: 5,  # Clear products and messages
    0x19: 5,  # Clear sales totals
    0x1A: 5,  # Serial number
    0x20: 6,  # Decimal point
    0x29: 6,  # Prepacking
    0x2B: 9,  # Currency exchange rate
    0x2C: 5,  # Read PLU access setting
    0x2F: 6,  # Write PLU access setting
    **WEIGHING_REQUEST_SIZES,
    **SUMMATOR_REQUEST_SIZES,
    **KEYBOARD_REQUEST_SIZES,
    **PRINT_REQUEST_SIZES,
    **DISPLAY_REQUEST_SIZES,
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
    0x60: 7,  # Sales totals for a PLU
    0x61: 5,  # Overall sales totals
    0x8C: 5,  # Read group code purpose
    0x8D: 6,  # Write group code purpose
    0xD0: 5,  # PLU capacity
    0xD1: 5,  # Message capacity
    0xD2: 5,  # Lines per message
    0xD3: 5,  # Read number of product name lines
    0xD4: 6,  # Write number of product name lines
    0xD5: 6,  # Set catalog layout
}


def to_extended(data):
    code, name, name2, price, shelf_life, tare, group, message, image, certificate = (
        BASIC_PRODUCT.unpack(data)
    )
    return EXTENDED_PRODUCT.pack(
        code,
        name,
        name2,
        price.to_bytes(3, "little"),
        0,
        shelf_life,
        tare,
        group,
        message,
        image,
        certificate,
        b"\0" * 3,
    )


def to_basic(data):
    (
        code,
        name,
        name2,
        price,
        _,
        shelf_life,
        tare,
        group,
        message,
        flags,
        certificate,
        _,
    ) = EXTENDED_PRODUCT.unpack(data)
    images = flags & 0b11
    first_image = images & -images
    return BASIC_PRODUCT.pack(
        code,
        name,
        name2,
        int.from_bytes(price, "little"),
        shelf_life,
        tare,
        group,
        message,
        first_image,
        certificate,
    )


def unpack_group_date(group):
    return group >> 11, (group >> 7) & 15, group & 127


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
    def __init__(
        self,
        password="0030",
        *,
        database=":memory:",
        serial_number=1,
        special_password="0000",
        clock=monotonic,
        now=datetime.now,
        renderer=None,
        model="standard",
        pack_max_kg=None,
        ignore_plu_message=False,
    ):
        self.initial_password = password
        self.special_password = special_password.encode("ascii")
        self.serial_number = serial_number
        self.profile = PROFILES[model]
        self.catalog = Catalog(database)
        self.ignore_plu_message = ignore_plu_message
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
        self.weighing = Weighing(
            pack_max_kg * 1000
            if self.profile.pack_printer and pack_max_kg
            else MAX_GRAMS
        )
        self.summator = Summator()
        self.keyboard = Keyboard(self.profile)
        self.display = Display(self.catalog, self.clock)
        self.printer = Printer(self.catalog, renderer)
        self.pending_mass = None

    @property
    def password(self):
        value = self.catalog.get_setting("admin_password", int(self.initial_password))
        return f"{value:04d}".encode("ascii")

    def exchange_settings(self):
        return self.catalog.get_setting("baud_code", 2), self.catalog.get_setting(
            "byte_timeout", 100
        )

    def current_time(self):
        return self.display.current_time(self.now())

    def close(self):
        self.catalog.close()

    def status(self, mode, submode):
        products, messages, lines = self.catalog.capacity
        keyboard = int(self.keyboard.upper) | (self.keyboard_locked << 3)
        point = self.catalog.get_setting("point", 2)
        prepack = self.catalog.get_setting("prepack")
        exchange_rate = self.catalog.get_setting("exchange_rate", 100)
        logical_number = self.catalog.get_setting("scale_number", 1)
        label_number = self.catalog.get_setting("label_number")
        print_mode = self.catalog.get_setting("print_mode", 1)
        print_threshold = self.catalog.get_setting("print_threshold")
        weight = self.weighing
        maximum_kg = weight.maximum // 1000
        division = 0 if self.profile.pack_printer else 4
        status_amount = weight.amount if weight.amount <= 32767 else 0
        _, cost = weight.cost()
        equivalent = 0
        if weight.currency_enabled and exchange_rate:
            equivalent = round_ratio(cost * 10**point, exchange_rate)
        now = self.current_time()
        date_format = self.catalog.get_setting("date_format")
        time_format = self.catalog.get_setting("time_format", 1)
        sound = self.catalog.get_setting("sound", 1)
        return (
            struct.pack(
                "<2sH3BHH",
                b"45",
                self.profile.construction,
                20,
                11,
                17,
                products,
                messages,
            )
            + struct.pack(
                "<4BHH2B",
                lines,
                maximum_kg if maximum_kg < 255 else 0,
                division,
                logical_number,
                label_number,
                mode,
                submode,
                keyboard,
            )
            + bytes(
                (now.day, now.month, now.year % 100, now.hour, now.minute, now.second)
            )
            + struct.pack(
                "<7BH2B",
                date_format,
                time_format,
                0,
                point,
                prepack,
                sound,
                print_mode,
                print_threshold,
                self.printer.flags,
                weight.flags,
            )
            + struct.pack(
                "<hhIIHBB",
                status_amount,
                weight.tare,
                weight.price,
                cost,
                weight.plu,
                weight.piece,
                weight.currency_enabled,
            )
            + struct.pack("<II", exchange_rate, equivalent)
            + self.summator.encode()
            + b"\0\0\x01"
        )

    def execute(
        self,
        command,
        request,
        *,
        broadcast=False,
        serial=False,
        batch_applied: list[int] | None = None,
    ):
        if command in BATCH_RECORDS:
            width, maximum = BATCH_RECORDS[command]
            if len(request) < 6:
                return 121, b""
            count = request[5]
            if len(request) != 6 + width * count:
                return 121, b""
            if not 1 <= count <= maximum:
                return 124, b""
        elif command in (0xC1, 0xC2):
            header_size = REQUEST_SIZES[command]
            if len(request) < header_size or len(request) != header_size + request[6]:
                return 121, b""
        elif command not in REQUEST_SIZES:
            return 120, b""
        elif len(request) != REQUEST_SIZES[command]:
            return 121, b""

        if (serial and command in (0x0A, 0x0B)) or (
            not serial and command in (0x14, 0x15, 0x17)
        ):
            return 167, b""
        self.expire_operator_plu()
        clearing = self.clock() < self.clear_until
        submode = self.keyboard.submode(self.weighing)
        if self.display.urgent:
            submode |= 1 << 2
        if clearing:
            submode |= self.clear_submode
        if self.broadcast_enabled:
            submode |= 1 << 6
        mode = FAST_LOAD_MODE if self.fast_load else self.keyboard.mode
        if not (mode or submode) and self.display.advertisement:
            mode = 1 << 9
        if command == 0x12:
            return 0, struct.pack("<HB", mode, submode)
        if clearing or (self.fast_load and command in UNAVAILABLE_DURING_FAST_LOAD):
            return 123, b""
        if command == 0xFC:
            if self.profile.pack_printer:
                return 0, bytes((1, 1, 1, 4, 1, 0)) + PACK_DEVICE_NAME
            return 0, bytes((1, 1, 1, 6, 0, 0)) + DEVICE_NAME
        if command == 0x11:
            return 0, self.status(mode, submode)
        if command == 0x13:
            logger.debug("Beeper")
            return 0, b""

        if not broadcast:
            if self.failed_attempts >= 5:
                return 170, b""
            requires_special = (
                command in (0x08, 0x41) or command in SPECIAL_PASSWORD_COMMANDS
            )
            password = self.special_password if requires_special else self.password
            if request[1:5] != password:
                self.failed_attempts += 1
                return 122, b""
            self.failed_attempts = 0

        if (
            self.profile.pack_printer
            and self.weighing.maximum >= 60000
            and command in (0x38, 0x39, 0x3A, 0x41)
        ):
            return 123, b""
        if command == 0x08:
            return self.press_key(request[5]), b""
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
        if command in (0x14, 0x15):
            return self.serial_exchange(command, request[5:])
        if command == 0x16:
            new_password = request[5:]
            if not new_password.isdigit():
                return 124, b""
            with self.catalog.db:
                self.catalog.set_setting("admin_password", int(new_password))
            return 0, b""
        if command == 0x17:
            self.catalog.restore_settings()
            self.printer.assets.pending_images.clear()
            self.keyboard = Keyboard(self.profile)
            self.display = Display(self.catalog, self.clock)
            self.keyboard_locked = False
            self.set_fast_load(False)
            return 0, b""
        if command in (0x18, 0x19):
            with self.catalog.db:
                if command == 0x18:
                    self.catalog.clear()
                    self.reset_product()
                else:
                    self.catalog.clear_sales()
            self.clear_until = self.clock() + CLEAR_DURATION
            self.clear_submode = 1 if command == 0x18 else 2
            return 0, b""
        if command == 0x1A:
            return 0, struct.pack("<H", self.serial_number)
        if command == 0x2C:
            return 0, bytes((self.catalog.get_setting("plu_access"),))
        if command in (0x20, 0x29, 0x2B, 0x2F):
            return self.set_display_setting(
                command, int.from_bytes(request[5:], "little")
            )
        if command in DISPLAY_REQUEST_SIZES:
            return self.display.execute(command, request[5:], self.now())
        if command in PRINT_REQUEST_SIZES:
            return self.printer.execute(command, self, request[5:])
        if command in KEYBOARD_REQUEST_SIZES:
            return self.keyboard.configure(command, self.catalog, request[5:])
        if command in WEIGHING_REQUEST_SIZES:
            if command in BLOCKED_WHILE_PREPACKING and self.prepack_locked:
                return 145, b""
            if command == 0x37:
                error = self.select_product(int.from_bytes(request[5:], "little"))
                if not error:
                    self.keyboard.clear_input()
                return error, b""
            return self.weighing.execute(command, request[5:])
        if command in SUMMATOR_REQUEST_SIZES:
            return self.summator.execute(
                command, self.weighing, prepack=self.catalog.get_setting("prepack")
            )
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
            name, default = (
                ("group_purpose", 0) if command == 0x8C else ("name_lines", 2)
            )
            return 0, bytes((self.catalog.get_setting(name, default),))
        if command in (0x8D, 0xD4):
            name, maximum = (
                ("group_purpose", 1) if command == 0x8D else ("name_lines", 2)
            )
            if request[5] > maximum:
                return 124, b""
            with self.catalog.db:
                self.catalog.set_setting(name, request[5])
            return 0, b""
        if command == 0x56:
            if request[5] > 1:
                return 124, b""
            self.set_fast_load(bool(request[5]))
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
        if command == 0x61:
            return 0, struct.pack("<III", *self.catalog.sales_totals())
        if command in BATCH_RECORDS:
            return self.write_batch(command, request[6:], batch_applied=batch_applied)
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
        if command == 0x60:
            return 0, struct.pack("<IIH", *self.catalog.product_totals(plu))
        if command in (0x50, 0x57):
            with self.catalog.db:
                return self.write_product(plu, request[7:], basic=command == 0x50), b""
        if command == 0x54:
            with self.catalog.db:
                self.catalog.clear_product(plu)
            if self.weighing.plu == plu:
                self.reset_product()
            return 0, b""

        return self.read_product(plu, basic=command == 0x51)

    def read_product(self, plu, *, basic=False):
        product = self.catalog.read_product(plu)
        if product is None:
            return (139 if self.catalog.get_setting("products_cleared") else 140), b""
        return 0, to_basic(product) if basic else product

    def set_mass(self, grams, stable=True):
        self.expire_operator_plu()
        if self.fast_load:
            self.pending_mass = (grams, stable)
        else:
            previous_mass = self.weighing.grams
            self.weighing.set_mass(grams, stable)
            if self.weighing.grams != previous_mass:
                self.display.activity()
            if self.clock() >= self.clear_until:
                self.printer.consider_auto_print(self)

    def set_fast_load(self, enabled):
        self.fast_load = enabled
        if not enabled and self.pending_mass is not None:
            self.set_mass(*self.pending_mass)
            self.pending_mass = None

    @property
    def prepack_locked(self):
        return self.summator.count and self.catalog.get_setting("prepack")

    def press_key(self, code):
        self.expire_operator_plu()
        if self.keyboard_locked or self.clock() < self.clear_until:
            return 123
        self.display.activity()
        if self.display.urgent:
            self.display.urgent = ""
            return 0
        if self.fast_load:
            if code != 0x05:
                return 123
            self.set_fast_load(False)
            return 0
        return self.keyboard.press(code, self)

    def serial_exchange(self, command, data):
        if data[0] != 0:
            return 125, b""
        if command == 0x15:
            return 0, bytes(self.exchange_settings())
        _, baud_code, timeout = data
        if baud_code >= len(BAUD_RATES):
            return 124, b""
        with self.catalog.db:
            self.catalog.set_setting("baud_code", baud_code)
            self.catalog.set_setting("byte_timeout", timeout)
        return 0, b""

    def drain_console(self, inputs):
        if inputs is not None:
            for _ in range(64):
                try:
                    action, value = inputs.get_nowait()
                except Empty:
                    break
                self.console_input(action, value)

    def console_input(self, action, value):
        if action == "mass":
            self.set_mass(*value)
            grams, stable = value
            logger.info(
                "Virtual mass: %d g (%s)", grams, "stable" if stable else "unstable"
            )
        elif action == "key":
            logger.info("Key 0x%02X: result %d", value, self.press_key(value))
        elif action == "printer":
            self.printer.set_fault(value)
            logger.info("Printer: %s", value)
        else:
            self.expire_operator_plu()
            message = self.display.urgent or self.display.advertisement
            if message:
                logger.info("Display message: %s", message)
                return
            weight = self.weighing
            error, cost = weight.cost()
            logger.info(
                "Display: PLU %d, %d %s, price %d, cost %d (result %d); subtotal %d, purchases %d",
                weight.plu,
                weight.amount,
                "pcs" if weight.piece else "g",
                weight.price,
                cost,
                error,
                self.summator.total,
                self.summator.count,
            )
            for index in (1, 2):
                glyph = self.catalog.label_data(f"screen-currency-{index}")
                if glyph and (index == 1 or weight.currency_enabled):
                    rows = [
                        "".join("#" if row & (1 << bit) else "." for bit in range(3, 8))
                        for row in glyph
                    ]
                    logger.info("Display currency %d:\n%s", index, "\n".join(rows))

    def operator_add(self):
        weight = self.weighing
        if not weight.plu and self.catalog.get_setting("forbid_free_price"):
            return 123
        error, _ = self.summator.execute(
            0xE1, weight, prepack=self.catalog.get_setting("prepack")
        )
        if not error and self.catalog.get_setting("record_sales"):
            _, cost = weight.cost()
            with self.catalog.db:
                self.catalog.record_sale(weight.plu, weight.piece, cost, weight.amount)
        if not error and self.catalog.get_setting("print_on_add"):
            self.printer.print_product(self, operator=True, account_sale=False)
        return error

    def store_current_price(self):
        weight = self.weighing
        error, data = self.read_product(weight.plu)
        if not error:
            fields = list(EXTENDED_PRODUCT.unpack(data))
            fields[3] = weight.price.to_bytes(3, "little")
            with self.catalog.db:
                self.catalog.write_product(
                    weight.plu, fields[0], EXTENDED_PRODUCT.pack(*fields)
                )
        return error

    def label_product(self):
        data = self.catalog.read_product(self.weighing.plu)
        if data is None:
            return LabelProduct()
        (
            code,
            name,
            second,
            _,
            priorities,
            shelf_days,
            _,
            group,
            message,
            flags,
            certificate,
            expires,
        ) = EXTENDED_PRODUCT.unpack(data)
        names = tuple(
            text.rstrip(b" \0").decode("cp1251", errors="replace")
            for text in (name, second)
            if text.rstrip(b" \0")
        )
        manufactured = None
        if self.catalog.get_setting("group_purpose"):
            day, month, year = unpack_group_date(group)
            if group and valid_date(day, month, year):
                manufactured = self.current_time().replace(
                    year=2000 + year, month=month, day=day
                )
            group = 0
        expiry = None
        if any(expires):
            day, month, year = expires
            expiry = self.current_time().replace(year=2000 + year, month=month, day=day)
        return LabelProduct(
            code=code,
            names=names or ("Товар",),
            group=group,
            shelf_days=shelf_days,
            expires=expiry,
            manufactured=manufactured,
            format_override=priorities & 15,
            structure_override=priorities >> 4,
            prefix_override=(flags >> 4) & 7,
            message=message,
            image_mask=flags & 15,
            certificate=certificate.rstrip(b" \0").decode("ascii", "replace"),
        )

    def select_product(self, plu):
        if plu == 0:
            self.reset_product()
            return 0
        if plu > self.catalog.capacity[0]:
            return 128
        if plu == self.weighing.plu:
            return 0
        if self.weighing.plu:
            return 141
        error, data = self.read_product(plu)
        if error:
            return error
        _, _, _, price, _, _, tare, _, _, flags, _, _ = EXTENDED_PRODUCT.unpack(data)
        self.weighing.select_product(
            plu, int.from_bytes(price, "little"), tare, bool(flags & 0x80)
        )
        return 0

    def reset_product(self):
        self.weighing.reset_product()
        self.keyboard.clear_input()
        self.keyboard.barcode_value = ""
        self.display.plu_period = 0

    def expire_operator_plu(self):
        if self.display.plu_expired and not self.fast_load and not self.prepack_locked:
            self.reset_product()

    def scan_ean13(self, barcode):
        self.expire_operator_plu()
        if self.fast_load or self.keyboard_locked or self.clock() < self.clear_until:
            return 123
        if len(barcode) != 13 or not barcode.isascii() or not barcode.isdecimal():
            return 14
        if ean13_check_digit(barcode[:12]) != barcode[-1]:
            return 14
        self.display.activity()
        if self.keyboard.barcode_entry:
            self.keyboard.digits = barcode[:12]
            return 0
        if self.keyboard.mode:
            return 123
        structure = STRUCTURES[self.catalog.get_setting("barcode_structure", 7)]
        if not structure:
            return 14
        code = int(barcode[structure.index("C") : structure.rindex("C") + 1])
        return self.keyboard.lookup_product(code, True, self)

    def set_display_setting(self, command, value):
        if command == 0x20:
            if value not in (0, 2):
                return 124, b""
            name = "point"
        elif command == 0x2B:
            if value > MAX_PRICE:
                return 124, b""
            name = "exchange_rate"
        elif command == 0x29:
            if value > 1:
                return 124, b""
            name = "prepack"
            if self.summator.count and value != self.catalog.get_setting(name):
                return 145, b""
        else:
            if value > 1:
                return 124, b""
            name = "plu_access"
        with self.catalog.db:
            self.catalog.set_setting(name, value)
        return 0, b""

    def message_error(self, number, line):
        _, max_messages, lines = self.catalog.capacity
        if not 1 <= number <= max_messages:
            return 135
        if not 1 <= line <= lines:
            return 129
        return 0

    def write_batch(self, command, payload, *, batch_applied: list[int] | None = None):
        width, _ = BATCH_RECORDS[command]
        saved = 0
        result = (0, b"\0\0" if command == 0x55 else b"\0\0\0")
        with self.catalog.db:
            for offset in range(0, len(payload), width):
                record = payload[offset : offset + width]
                if command == 0x55:
                    plu = int.from_bytes(record[:2], "little")
                    error = self.write_product(plu, record[2:], basic=False)
                    if error:
                        result = error, record[:2]
                        break
                else:
                    number, line = struct.unpack_from("<HB", record)
                    error = self.message_error(number, line)
                    if error:
                        result = error, record[:3]
                        break
                    self.catalog.write_message(number, line, record[3:])
                saved += 1
        if batch_applied is not None:
            batch_applied.append(saved)
        return result

    def write_product(self, plu, data, *, basic):
        max_plu, max_messages, _ = self.catalog.capacity
        if not 1 <= plu <= max_plu:
            return 128
        if basic:
            fields = BASIC_PRODUCT.unpack(data)
            if fields[3] > MAX_PRICE:
                return 131
            if fields[8] > 2:
                return 136
            data = to_extended(data)

        (
            code,
            name,
            name2,
            price,
            priority,
            shelf_life,
            tare,
            group,
            message,
            flags,
            certificate,
            expiry,
        ) = EXTENDED_PRODUCT.unpack(data)
        price_cents = int.from_bytes(price, "little")
        group_is_date = self.catalog.get_setting("group_purpose")
        drop_message = self.ignore_plu_message and max_messages == 0 and message != 0
        invalid_fields = (
            (not 1 <= code <= 999999, 130),
            (price_cents > MAX_PRICE, 131),
            (shelf_life > 9999, 132),
            (tare > MAX_TARE_GRAMS, 133),
            (not group_is_date and group > 9999, 134),
            (message > max_messages and not drop_message, 135),
            (not valid_date(*expiry), 142),
            (group_is_date and not valid_date(*unpack_group_date(group)), 143),
            (((flags >> 4) & 7) > 4, 144),
            ((priority >> 4) > 14, 154),
        )
        for invalid, error in invalid_fields:
            if invalid:
                return error

        if drop_message:
            data = EXTENDED_PRODUCT.pack(
                code,
                name,
                name2,
                price,
                priority,
                shelf_life,
                tare,
                group,
                0,
                flags,
                certificate,
                expiry,
            )
            logger.info(
                "PLU %d: ignored message reference %d in layout 0", plu, message
            )
        self.catalog.write_product(plu, code, data)
        if self.weighing.plu == plu:
            weight = self.weighing
            piece = bool(flags & 0x80)
            quantity = weight.quantity if piece and weight.piece else None
            weight.select_product(plu, price_cents, tare, piece)
            if quantity is not None:
                weight.quantity = quantity
            self.keyboard.clear_input()
        return 0
