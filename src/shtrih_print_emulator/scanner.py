"""Scanner input over a separate serial port while UDP remains the host transport."""

import logging

logger = logging.getLogger(__name__)


class BarcodeScanner:
    def __init__(self, scale):
        self.scale = scale
        self.digits = bytearray()
        self.invalid = False

    def feed(self, received):
        for value in received:
            if value in (0x0D, 0x0A):
                if not self.invalid and len(self.digits) == 13:
                    digits = self.digits.decode("ascii")
                    result = self.scale.scan_ean13(digits)
                    logger.info("Scanner %s: result %d", digits, result)
                self.digits.clear()
                self.invalid = False
            elif not self.invalid:
                if len(self.digits) == 13 or not 0x30 <= value <= 0x39:
                    self.invalid = True
                else:
                    self.digits.append(value)
