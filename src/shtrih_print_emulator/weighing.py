"""Virtual weighing platform and the current sale shown on the display."""

import struct

MAX_GRAMS = 15000
MIN_GRAMS = 100
DIVISION_GRAMS = 5
MAX_TARE_GRAMS = 7500
MAX_PRICE = 999999
ZERO_RANGE_GRAMS = 300

WEIGHING_REQUEST_SIZES = {
    0x30: 5,  # Zero
    0x31: 5,  # Weigh tare
    0x32: 7,  # Preset tare
    0x33: 9,  # Set price
    0x34: 6,  # Set quantity
    0x35: 6,  # Set product type
    0x36: 6,  # Enable currency equivalent
    0x37: 7,  # Select or reset PLU
    0x38: 5,  # Read fixed weight
    0x39: 5,  # Read weight/quantity, price and cost
    0x3A: 5,  # Read weighing state
}

SPECIAL_PASSWORD_COMMANDS = {0x30, 0x31, 0x32, 0x37}
SUMMATOR_REQUEST_SIZES = {0xE0: 5, 0xE1: 5, 0xE2: 5, 0xE3: 5}


def round_ratio(numerator, denominator):
    """Round a nonnegative fraction to the nearest integer, with halves rounded up."""
    return (numerator + denominator // 2) // denominator


class Summator:
    def __init__(self):
        self.clear()

    def clear(self):
        self.total = 0
        self.amount = 0
        self.count = 0
        self.previous = None

    def encode(self):
        return struct.pack("<IHB", self.total, self.amount, self.count)

    def execute(self, command, weighing, *, prepack):
        if command == 0xE0:
            return 0, self.encode()
        if command == 0xE3:
            self.clear()
            return 0, b""
        if command == 0xE2:
            if self.previous is None:
                return 148, b""
            self.total, self.amount, self.count = self.previous
            self.previous = None
            return 0, b""

        error, cost = weighing.cost()
        if error:
            return error, b""
        amount = weighing.amount if prepack else 0
        if (prepack and not amount) or (not prepack and not cost):
            return 147, b""
        total_limit = 9999 if weighing.piece else 65535
        if (
            self.total + cost > MAX_PRICE
            or self.amount + amount > total_limit
            or self.count >= 255
        ):
            return 147, b""
        self.previous = (self.total, self.amount, self.count)
        self.total += cost
        self.amount += amount
        self.count += 1
        return 0, b""


class Weighing:
    def __init__(self, maximum=MAX_GRAMS):
        self.maximum = maximum
        self.grams = 0
        self.stable = True
        self.zero = 0
        self.currency_enabled = False
        self.tare = 0
        self.manual_tare = False
        self.reset_product()

    def reset_product(self):
        self.select_product(0, 0, 0, False)

    def select_product(self, plu, price, tare, piece):
        self.plu = plu
        self.price = price
        if not self.manual_tare:
            self.tare = tare
        self.piece = piece
        self.quantity = 1 if piece else 0

    def set_mass(self, grams, stable):
        self.grams = round_ratio(grams, DIVISION_GRAMS) * DIVISION_GRAMS
        self.stable = stable

    @property
    def gross(self):
        return self.grams - self.zero

    @property
    def overloaded(self):
        return self.gross > self.maximum

    @property
    def net(self):
        return max(0, min(self.gross - self.tare, self.maximum))

    @property
    def fixed(self):
        return self.stable and not self.overloaded and self.net >= MIN_GRAMS

    @property
    def flags(self):
        return (
            self.fixed
            | ((self.stable and self.gross == 0) << 1)
            | (1 << 2)  # Initial zero acquisition succeeded.
            | (bool(self.tare) << 3)
            | (self.stable << 4)
            | (self.overloaded << 6)
        )

    @property
    def amount(self):
        return self.quantity if self.piece else self.net

    def cost(self):
        if not self.piece and not self.fixed:
            return 152, 0
        value = self.price * self.amount
        if not self.piece:
            value = round_ratio(value, 1000)
        if value > MAX_PRICE:
            return 153, 0
        return 0, value

    def execute(self, command, payload):
        if command == 0x38:
            if self.piece:
                return 123, b""
            return (0, struct.pack("<h", self.net)) if self.fixed else (152, b"")
        if command == 0x39:
            error, cost = self.cost()
            return error, struct.pack(
                "<hIIB", self.amount, self.price, cost, self.piece
            )
        if command == 0x3A:
            return 0, struct.pack(
                "<BhhB", self.flags, self.amount, self.tare, self.piece
            )
        if command == 0x30:
            if not self.stable or self.grams > ZERO_RANGE_GRAMS:
                return 150, b""
            self.zero = self.grams
            self.tare = 0
            self.manual_tare = False
        elif command == 0x31:
            if not self.stable or not 0 < self.gross <= MAX_TARE_GRAMS:
                return 151, b""
            self.tare = self.gross
            self.manual_tare = True
        elif command == 0x32:
            tare = int.from_bytes(payload, "little", signed=True)
            if not 0 <= tare <= MAX_TARE_GRAMS:
                return 151, b""
            self.tare = tare
            self.manual_tare = bool(tare)
        elif command == 0x33:
            price = int.from_bytes(payload, "little")
            if price > MAX_PRICE:
                return 131, b""
            self.price = price
        elif command == 0x34:
            if not self.piece:
                return 123, b""
            if payload[0] > 99:
                return 124, b""
            self.quantity = payload[0]
        elif command == 0x35:
            if payload[0] > 1:
                return 124, b""
            if self.piece != bool(payload[0]):
                self.piece = bool(payload[0])
                self.quantity = 1 if self.piece else 0
        elif command == 0x36:
            if payload[0] > 1:
                return 124, b""
            self.currency_enabled = bool(payload[0])
        return 0, b""
