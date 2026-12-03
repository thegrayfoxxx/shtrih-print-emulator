"""Operator keys and programmable shortcuts for SHRIKH-PRINT 4.5."""

import struct

from weighing import MAX_PRICE


HOTKEY_COUNT = 90
KEYBOARD_SETTINGS = {
    0x80: ("change_plu_price", 1, 1),
    0x82: ("store_plu_price", 0, 1),
    0x86: ("record_sales", 0, 1),
    0x88: ("forbid_free_price", 0, 1),
    0xB2: ("functional_keys", 0x18, 0x1F),
}
KEYBOARD_REQUEST_SIZES = {
    0x08: 6,   # Emulate physical key
    0xB0: 6,   # Read shortcut
    0xB1: 11,  # Program shortcut
    **dict.fromkeys(KEYBOARD_SETTINGS, 5),
    **{command + 1: 6 for command in KEYBOARD_SETTINGS},
}

HOTKEY_BOUNDS = {
    0x00: (0, MAX_PRICE), 0x02: (1, 999999), 0x03: (0, 1),
    0x27: (0, 2), 0x29: (0, 1), 0x47: (0, 15), 0x49: (0, 15),
    0x71: (0, 14), 0x79: (0, 1), 0x7B: (0, 1), 0x7D: (0, 2),
    0x85: (0, 1), 0x8B: (0, 1),
}
PARAMETERLESS_HOTKEYS = {0x04, 0x05, 0x06, 0x07, *range(0x09, 0x10), 0xFF}


class Keyboard:
    def __init__(self):
        self.upper = False
        self.total_mode = False
        self.quantity_mode = False
        self.lookup = None
        self.digits = ""
        self.programming_shortcut = False
        self.price_pending = False

    def clear_input(self):
        self.lookup = None
        self.quantity_mode = False
        self.digits = ""
        self.programming_shortcut = False
        self.price_pending = False

    @property
    def mode(self):
        return (int(self.programming_shortcut) | (self.total_mode << 4)
                | (self.price_pending << 13) | ((self.lookup is not None) << 15))

    def submode(self, weighing):
        return (self.quantity_mode and weighing.piece) << 5

    def configure(self, command, catalog, payload):
        if command in KEYBOARD_SETTINGS:
            name, default, _ = KEYBOARD_SETTINGS[command]
            return 0, bytes((catalog.get_setting(name, default),))
        if command - 1 in KEYBOARD_SETTINGS:
            name, _, maximum = KEYBOARD_SETTINGS[command - 1]
            if payload[0] > maximum:
                return 124, b""
            with catalog.db:
                catalog.set_setting(name, payload[0])
            return 0, b""
        number = payload[0]
        if not 1 <= number <= HOTKEY_COUNT:
            return 124, b""
        name = f"hotkey_{number}"
        if command == 0xB0:
            return 0, catalog.get_setting(name, 0xFF).to_bytes(5, "little")
        function, value = struct.unpack_from("<BI", payload, 1)
        bounds = (1, catalog.capacity[0]) if function == 1 else HOTKEY_BOUNDS.get(function)
        if function not in PARAMETERLESS_HOTKEYS and (bounds is None or not bounds[0] <= value <= bounds[1]):
            return 124, b""
        with catalog.db:
            catalog.set_setting(name, function | (value << 8))
        return 0, b""

    def press(self, code, scale):
        weight = scale.weighing
        if self.price_pending:
            if code not in (0x01, 0x05):
                return 123
            self.price_pending = False
            return scale.store_current_price() if code == 0x01 else 0
        if self.programming_shortcut:
            return self.program_shortcut(code, scale)
        if self.total_mode:
            if code == 0x0B:
                return scale.printer.print_total(scale)
            if code in (0x02, 0x05, 0x10):
                if code == 0x02:
                    scale.summator.clear()
                self.total_mode = False
                return 0
            return 123
        if 0x30 <= code <= 0x39 or code == 0x19:
            return self.enter_digits("00" if code == 0x19 else chr(code), scale)
        if 0x80 <= code < 0x80 + HOTKEY_COUNT:
            data = scale.catalog.get_setting(f"hotkey_{code - 0x7F}", 0xFF)
            return self.activate_shortcut(data & 0xFF, data >> 8, scale)
        if code in (0x01, 0x0C):
            return self.confirm_product(code, scale)
        if code == 0x09:
            self.upper = not self.upper
            return 0
        if code in (0x12, 0x13):
            self.digits = ""
            return weight.execute(0x30 if code == 0x12 else 0x31, b"")[0]
        if code == 0x05:
            if self.lookup is not None or self.quantity_mode:
                self.clear_input()
                return 0
            if scale.prepack_locked:
                return 145
            self.clear_input()
            weight.reset_product()
            return 0
        if code == 0x02:
            self.digits = ""
            if self.lookup is not None:
                return 0
            if self.quantity_mode and weight.piece:
                weight.quantity = 0
                return 0
            return self.change_price(0, scale)
        if code == 0x0F and weight.piece:
            self.quantity_mode = not self.quantity_mode
            self.digits = ""
            return 0
        if code in (0x10, 0x14, 0x15):
            return self.summator_key(code, scale)
        if code == 0x08:
            return scale.printer.feed()
        if code == 0x0B:
            return scale.printer.print_product(scale, operator=True)[0]
        if code == 0x16:
            if not scale.catalog.get_setting("functional_keys", 0x18) & 0x08:
                return 123
            if not self.upper:
                self.programming_shortcut = True
                return 0
            if not weight.plu or not scale.catalog.get_setting("store_plu_price") or scale.prepack_locked:
                return 123
            self.price_pending = True
            return 0
        return 123

    def program_shortcut(self, code, scale):
        if code == 0x05:
            self.programming_shortcut = False
            return 0
        if code == 0x09:
            self.upper = not self.upper
            return 0
        if not 0x80 <= code < 0x80 + HOTKEY_COUNT:
            return 123
        weight = scale.weighing
        function, value = (1, weight.plu) if weight.plu else (0, weight.price)
        payload = struct.pack("<BBI", code - 0x7F, function, value)
        error, _ = self.configure(0xB1, scale.catalog, payload)
        if not error:
            self.programming_shortcut = False
        return error

    def enter_digits(self, digits, scale):
        weight = scale.weighing
        quantity = self.quantity_mode and weight.piece
        limit = 2 if quantity else 6
        value = (self.digits + digits)[-limit:]
        self.digits = value
        if self.lookup is not None:
            return 0
        if quantity:
            weight.quantity = int(value)
            return 0
        # The same digits can still be used to look up a PLU if free pricing is disabled.
        if not weight.plu and scale.catalog.get_setting("forbid_free_price"):
            return 0
        return self.change_price(int(value), scale)

    def change_price(self, value, scale):
        if scale.prepack_locked:
            return 145
        if scale.weighing.plu and not scale.catalog.get_setting("change_plu_price", 1):
            return 123
        if not scale.weighing.plu and value and scale.catalog.get_setting("forbid_free_price"):
            return 123
        scale.weighing.price = value
        return 0

    def confirm_product(self, code, scale):
        if code == 0x01 and self.quantity_mode:
            self.clear_input()
            return 0
        if code == 0x01 and self.lookup is None:
            return 123
        lookup = scale.catalog.get_setting("plu_access") if self.lookup is None else self.lookup
        if not self.digits:
            self.lookup = lookup
            return 0
        return self.lookup_product(int(self.digits), lookup, scale)

    def lookup_product(self, value, lookup, scale):
        if not value:
            return 128
        if scale.prepack_locked:
            return 145
        plu = scale.catalog.find_product(value) if lookup else value
        if plu is None:
            return 156
        changed = scale.weighing.plu != plu
        error = scale.select_product(plu)
        if not error:
            self.clear_input()
            if changed:
                scale.printer.on_operator_selection(scale)
        return error

    def activate_shortcut(self, function, value, scale):
        if function == 0x00:
            self.digits = ""
            return self.change_price(value, scale)
        if function in (0x01, 0x02):
            return self.lookup_product(value, function == 0x02, scale)
        if function == 0x03:
            scale.weighing.currency_enabled = bool(value)
            return 0
        if function in (0x0E, 0x0F):
            self.clear_input()
            self.lookup = function == 0x0F
            return 0
        if function == 0x29:
            return scale.set_display_setting(0x29, value)[0]
        printer_commands = {0x27, 0x47, 0x49, 0x71, 0x79, 0x7B, 0x7D, 0x85, 0x8B}
        if function in printer_commands:
            return scale.printer.execute(function, scale, bytes((value,)))[0]
        return 0 if function == 0xFF else 123

    def summator_key(self, code, scale):
        if not scale.catalog.get_setting("functional_keys", 0x18) & 0x10:
            return 123
        self.digits = ""
        if code == 0x10:
            if not scale.summator.count:
                return 146
            self.total_mode = True
            return 0
        if code == 0x14:
            return scale.summator.execute(0xE2, scale.weighing, prepack=False)[0]
        return scale.operator_add()
