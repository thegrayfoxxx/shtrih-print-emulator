import struct
import unittest

from shtrih_print_emulator.scale import Scale
from shtrih_print_emulator.scanner import BarcodeScanner
from shtrih_print_emulator.serial_transport import SerialProtocol, serial_frame
from shtrih_print_emulator.wire import ACK, ENQ, NAK
from tests.test_emulator import extended_product, printed_label, product


class SerialTests(unittest.TestCase):
    def setUp(self):
        self.time = 0.0
        self.scale = Scale(clock=lambda: self.time)
        self.addCleanup(self.scale.close)
        self.protocol = SerialProtocol(self.scale, clock=lambda: self.time)

    def advance(self, seconds):
        self.time += seconds
        return self.protocol.step()

    def ask_for_answer(self):
        self.assertEqual(self.protocol.step(ENQ), [])
        self.assertEqual(self.advance(self.protocol.byte_wait + 0.001), [ACK])
        self.assertEqual(self.advance(self.protocol.byte_wait), [])
        (answer,) = self.advance(self.protocol.byte_wait + 0.001)
        return answer

    def request(self, body, *, variable=False):
        self.assertEqual(self.protocol.step(serial_frame(body, variable=variable)), [])
        self.assertEqual(self.advance(self.protocol.byte_wait + 0.001), [ACK])
        answer = self.ask_for_answer()
        self.assertEqual(self.protocol.step(ACK), [])
        return answer

    def test_idle_control_bytes_and_inter_byte_timeout(self):
        self.assertEqual(self.protocol.step(ENQ), [])
        self.assertEqual(self.advance(0.101), [NAK])
        self.assertEqual(self.protocol.step(b"\x02\x05\x15"), [])
        self.assertEqual(self.advance(0.101), [NAK])
        self.assertEqual(self.protocol.step(b"\x02\x01\xfc\0"), [])
        self.assertEqual(self.advance(0.101), [NAK])
        identity = self.request(b"\xfc")
        self.assertEqual(identity[2:10], b"\xfc\0\x01\x01\x01\x06\0\0")

    def test_split_command_replay_after_nak_or_lost_ack(self):
        self.scale.set_mass(1000)
        self.assertEqual(
            self.request(b"\x330030" + struct.pack("<I", 800)), serial_frame(b"\x33\0")
        )
        packet = serial_frame(b"\xe10030")
        self.assertEqual(self.protocol.step(packet[:4]), [])
        self.assertEqual(self.advance(0.04), [])
        self.assertEqual(self.protocol.step(packet[4:]), [])
        self.assertEqual(self.advance(0.101), [ACK])
        answer = self.ask_for_answer()
        self.assertEqual(answer, serial_frame(b"\xe1\0"))
        self.assertEqual(self.protocol.step(NAK), [])
        self.assertEqual(self.ask_for_answer(), answer)
        self.assertEqual(self.advance(0.3), [])
        self.assertEqual(self.ask_for_answer(), answer)
        self.assertEqual(self.protocol.step(ACK), [])
        subtotal = self.request(b"\xe00030")
        self.assertEqual(
            subtotal, serial_frame(b"\xe0\0" + struct.pack("<IHB", 800, 0, 1))
        )

    def test_product_and_large_variable_frame_over_serial(self):
        self.assertEqual(
            self.request(b"\x500030\x01\0" + product(12990)), serial_frame(b"\x50\0")
        )
        self.assertEqual(
            self.request(b"\x510030\x01\0"), serial_frame(b"\x51\0" + product(12990))
        )
        fields = extended_product(13500)
        batch = b"\x550030\x06" + b"".join(
            struct.pack("<H", index) + fields for index in range(1, 7)
        )
        self.assertEqual(
            self.request(batch, variable=True), serial_frame(b"\x55\0\0\0")
        )
        self.assertEqual(
            self.request(b"\x580030\x06\0"), serial_frame(b"\x58\0" + fields)
        )

    def test_exchange_changes_after_confirmed_response_and_restores_defaults(self):
        self.assertEqual(self.request(b"\x150030\x00"), serial_frame(b"\x15\0\x02\x64"))
        self.assertEqual(self.request(b"\x150030\x01"), serial_frame(b"\x15\x7d"))
        self.assertEqual(self.request(b"\x0a0030"), serial_frame(b"\x0a\xa7"))
        self.assertEqual(self.scale.execute(0x15, b"\x150030\x00"), (167, b""))
        self.assertEqual(self.request(b"\x140030\x00\x04\x00"), serial_frame(b"\x14\0"))
        self.assertEqual(self.protocol.baud, 38400)
        self.assertEqual(self.protocol.byte_wait, 0.256)
        self.assertEqual(self.request(b"\x1600300042"), serial_frame(b"\x16\0"))
        self.assertEqual(self.request(b"\x170042"), serial_frame(b"\x17\0"))
        self.assertEqual(self.protocol.baud, 9600)
        self.assertEqual(self.request(b"\x150030\x00"), serial_frame(b"\x15\0\x02\x64"))

    def test_scanner_selects_product_from_fragmented_ean13(self):
        scanner = BarcodeScanner(self.scale)
        self.assertEqual(
            self.scale.execute(0x50, b"\x500030\x01\0" + product(800)), (0, b"")
        )
        scanner.feed(b"0" * 20 + b"\r\n0101234012508\n")
        self.assertEqual(self.scale.weighing.plu, 0)
        scanner.feed(b"0101234")
        scanner.feed(b"012507\n\r")
        self.assertEqual(self.scale.weighing.plu, 1)

    def test_scanner_supplies_custom_barcode_until_product_reset(self):
        scanner = BarcodeScanner(self.scale)
        self.scale.set_mass(1250)
        self.assertEqual(
            self.scale.execute(0x50, b"\x500030\x01\0" + product(800)), (0, b"")
        )
        self.assertEqual(self.scale.select_product(1), 0)
        shortcut = b"\xb10030\x01\x0c" + bytes(4)
        self.assertEqual(self.scale.execute(0xB1, shortcut), (0, b""))
        self.assertEqual(self.scale.press_key(0x80), 0)
        scanner.feed(b"4006381333931\r")
        self.assertEqual(self.scale.keyboard.digits, "400638133393")
        self.assertEqual(self.scale.press_key(0x01), 0)
        self.assertEqual(self.scale.execute(0x41, b"\x410000")[0], 0)
        self.assertEqual(printed_label(self.scale).ean13, "4006381333931")
        self.assertEqual(self.scale.select_product(0), 0)
        self.assertEqual(self.scale.select_product(1), 0)
        self.assertEqual(self.scale.execute(0x41, b"\x410000")[0], 0)
        self.assertEqual(printed_label(self.scale).ean13, "0101234012507")
