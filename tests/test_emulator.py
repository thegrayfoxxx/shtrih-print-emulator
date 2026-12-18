import struct
import sys
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from shtrih_print_emulator import cli
from shtrih_print_emulator.barcodes import build_ean13
from shtrih_print_emulator.label_layout import PositionedImage, PositionedText
from shtrih_print_emulator.printer import Label
from shtrih_print_emulator.scale import Scale
from shtrih_print_emulator.udp import UdpProtocol

HOST = ("127.0.0.1", 2111)


def frame(body):
    return bytes((2, len(body))) + body


def request(command, data=b""):
    return frame(bytes((command,)) + data)


def product(price):
    return (
        bytes.fromhex("d2040000")
        + "Яблоки".encode("cp1251").ljust(28, b"\0")
        + b"\0" * 28
        + price.to_bytes(4, "little")
        + b"\0" * 13
    )


def extended_product(price, *, code=1234, message=0):
    basic = product(price)
    return (
        struct.pack("<I", code)
        + basic[4:70]
        + struct.pack("<H", message)
        + basic[72:]
        + b"\0" * 3
    )


def batch(command, *records):
    return (
        bytes((2, 255, command)) + b"0030" + bytes((len(records),)) + b"".join(records)
    )


def printed_label(scale: Scale) -> Label:
    label = scale.printer.last_label
    assert label is not None, "Expected the scale to print a label"
    return label


class CatalogStartupTests(unittest.TestCase):
    def test_layout_flag_persists_and_rejects_changes_to_populated_database(self):
        with (
            TemporaryDirectory() as directory,
            mock.patch.object(cli, "serve") as serve,
            mock.patch.object(cli.logging, "basicConfig"),
        ):
            path = Path(directory) / "scale.sqlite"
            args = ["shtrih-print-emulator", "--database", str(path), "--layout"]
            with mock.patch.object(sys, "argv", args + ["1"]):
                cli.main()
            serve.assert_called_once()

            body = b"\x570030\x01\0" + extended_product(12990, message=102)
            with closing(Scale(database=path)) as scale:
                self.assertEqual(scale.catalog.capacity, (13700, 4000, 4))
                self.assertEqual(scale.execute(0x57, body), (0, b""))

            serve.reset_mock()
            with mock.patch.object(sys, "argv", args + ["1"]):
                cli.main()
            serve.assert_called_once()

            serve.reset_mock()
            with (
                mock.patch.object(sys, "argv", args + ["0"]),
                self.assertLogs(cli.logger, level="ERROR") as log,
                self.assertRaises(SystemExit) as exit_status,
            ):
                cli.main()
            self.assertEqual(exit_status.exception.code, 1)
            self.assertIn("uses layout 1", log.output[0])
            serve.assert_not_called()
            with closing(Scale(database=path)) as scale:
                self.assertEqual(scale.catalog.capacity, (13700, 4000, 4))
                self.assertEqual(scale.execute(0x58, b"\x580030\x01\0"), (0, body[7:]))


class ScaleTests(unittest.TestCase):
    def setUp(self):
        self.time = 0
        self.scale = Scale(clock=lambda: self.time)
        self.protocol = UdpProtocol(self.scale, clock=lambda: self.time)
        self.addCleanup(self.scale.close)
        self.first_plu = b"0030\x01\x00"

    def reply(self, packet):
        return self.protocol.reply(packet, HOST)

    def command(self, code, payload=b""):
        return self.reply(request(code, b"0030" + payload))[3:]

    def special(self, code, payload=b""):
        return self.reply(request(code, b"0000" + payload))[3:]

    def key(self, code):
        return self.special(0x08, bytes((code,)))

    def test_identification_and_status(self):
        self.assertEqual(self.reply(b"\x05"), b"\x06")
        identity = self.reply(bytes.fromhex("0201fc"))
        self.assertEqual(identity[1], len(identity) - 2)
        self.assertEqual(identity[2:10], bytes.fromhex("fc00010101060000"))
        self.assertEqual(identity[10:].decode("cp1251"), "ШТРИХ-ПРИНТ")

        status = self.reply(bytes.fromhex("020111"))
        self.assertEqual(len(status), 76)
        self.assertEqual(status[:6], b"\x02\x4a\x11\x0045")
        self.assertEqual(int.from_bytes(status[11:13], "little"), 22700)
        self.assertEqual(
            self.reply(bytes.fromhex("020112")), bytes.fromhex("02051200000000")
        )

    def test_write_read_and_update_basic_product(self):
        self.assertEqual(self.reply(request(0x51, self.first_plu)), b"\x02\x02\x51\x8c")
        for price in (12990, 13450):
            fields = product(price)
            self.assertEqual(
                self.reply(request(0x50, self.first_plu + fields)), b"\x02\x02\x50\x00"
            )
            self.assertEqual(
                self.reply(request(0x51, self.first_plu)), frame(b"\x51\x00" + fields)
            )
        self.assertEqual(self.command(0x5B), b"\0\x02\0")

    def test_basic_and_extended_reads_share_a_table(self):
        basic = product(12990)
        extended = basic[:63] + b"\x76" + basic[64:] + b"\x03\x06\x1a"
        self.assertEqual(
            self.reply(request(0x57, self.first_plu + extended)), b"\x02\x02\x57\x00"
        )
        self.assertEqual(
            self.reply(request(0x58, self.first_plu)), frame(b"\x58\x00" + extended)
        )
        self.assertEqual(
            self.reply(request(0x51, self.first_plu)), frame(b"\x51\x00" + basic)
        )

    def test_invalid_frames_and_writes_do_not_modify_table(self):
        self.assertEqual(self.reply(b"\x02\x06\x11"), b"\x15")
        self.assertEqual(self.reply(request(0x50, self.first_plu)), b"\x02\x02\x50\x79")
        self.assertEqual(
            self.reply(request(0x50, b"9999\x01\x00" + product(12990))),
            b"\x02\x02\x50\x7a",
        )
        self.assertEqual(
            self.reply(request(0x50, b"0030\x00\x00" + product(12990))),
            b"\x02\x02\x50\x80",
        )
        self.assertEqual(
            self.reply(request(0x50, self.first_plu + product(1000000))),
            b"\x02\x02\x50\x83",
        )
        self.assertEqual(self.command(0x5B), b"\0\x01\0")

    def test_layout_capacity_status_and_clear(self):
        capacities = (
            (22700, 0, 0),
            (13700, 4000, 4),
            (4900, 4000, 8),
            (2900, 2900, 12),
            (1800, 1800, 20),
            (1200, 1200, 30),
        )
        for layout, capacity in enumerate(capacities):
            with self.subTest(layout=layout):
                self.assertEqual(self.command(0xD5, bytes((layout,))), b"\0")
                self.assertEqual(
                    self.command(0xD0), b"\0" + struct.pack("<H", capacity[0])
                )
                self.assertEqual(
                    self.command(0xD1), b"\0" + struct.pack("<H", capacity[1])
                )
                self.assertEqual(self.command(0xD2), bytes((0, capacity[2])))
                self.assertEqual(
                    struct.unpack_from("<HHB", self.reply(request(0x11)), 11), capacity
                )
        self.assertEqual(
            self.command(0x57, b"\x01\0" + extended_product(12990, message=1)), b"\0"
        )
        self.assertEqual(self.command(0xD5, b"\0"), bytes((155,)))
        self.assertEqual(self.command(0x18), b"\0")
        self.assertEqual(self.reply(request(0x12))[3:], b"\0\0\0\x01")
        self.assertEqual(self.command(0xD5, b"\0"), bytes((123,)))
        self.time += 1
        self.assertEqual(self.command(0x19), b"\0")
        self.assertEqual(self.reply(request(0x12))[3:], b"\0\0\0\x02")
        self.time += 1
        self.assertEqual(self.command(0xD5, b"\0"), b"\0")
        self.assertEqual(self.command(0x58, b"\x01\0"), bytes((139,)))
        self.assertEqual(self.command(0x57, b"\x02\0" + extended_product(199)), b"\0")
        self.assertEqual(self.command(0x58, b"\x01\0"), bytes((140,)))

    def test_fast_load_and_extended_batch(self):
        records = [
            struct.pack("<H", plu) + extended_product(plu * 100) for plu in range(1, 7)
        ]
        packet = batch(0x55, *records)
        self.assertGreater(len(packet), 255)
        self.assertEqual(self.command(0x56, b"\x01"), b"\0")
        self.assertEqual(self.reply(request(0x12))[3:], b"\0\0\x40\0")
        self.assertEqual(self.command(0x5B), b"\0\x01\0")
        self.assertEqual(self.command(0x38), bytes((123,)))
        self.assertEqual(self.reply(packet[:-1])[3:], bytes((121,)))
        self.assertEqual(self.command(0x58, b"\x01\0"), bytes((140,)))
        self.assertEqual(self.reply(packet)[3:], b"\0\0\0")
        self.assertEqual(self.command(0x58, b"\x06\0"), b"\0" + extended_product(600))
        self.assertEqual(self.command(0x56, b"\0"), b"\0")
        self.assertEqual(self.command(0x5B), b"\0\x07\0")
        self.assertEqual(self.command(0x5A, struct.pack("<I", 1234)), b"\0\x01\0")
        self.assertEqual(self.command(0x54, b"\x01\0"), b"\0")
        self.assertEqual(self.command(0x5A, struct.pack("<I", 1234)), b"\0\x02\0")

    def test_ignore_plu_message_strips_only_references_in_layout_zero(self):
        basic = product(12990)
        with_message = basic[:70] + struct.pack("<H", 102) + basic[72:]
        extended = extended_product(12990, message=102)
        self.assertEqual(self.command(0x50, b"\x01\0" + with_message), bytes((135,)))

        with closing(Scale(ignore_plu_message=True)) as scale:
            protocol = UdpProtocol(scale)
            with self.assertLogs("shtrih_print_emulator.scale", level="INFO") as log:
                for code, packet, expected in (
                    (0x50, request(0x50, self.first_plu + with_message), b"\0"),
                    (0x57, request(0x57, self.first_plu + extended), b"\0"),
                    (0x55, batch(0x55, b"\x01\0" + extended), b"\0\0\0"),
                ):
                    with self.subTest(command=code):
                        self.assertEqual(protocol.reply(packet, HOST)[3:], expected)
                        self.assertEqual(
                            protocol.reply(request(0x51, self.first_plu), HOST)[3:],
                            b"\0" + basic,
                        )
            self.assertEqual(len(log.output), 3)
            self.assertIn("PLU 1: ignored message reference 102", log.output[0])
            message = batch(0x59, b"\x66\0\x01" + b" " * 50)
            self.assertEqual(protocol.reply(message, HOST)[3:], b"\x87\x66\0\x01")

        with closing(Scale(ignore_plu_message=True)) as scale:
            protocol = UdpProtocol(scale)
            self.assertEqual(
                protocol.reply(request(0xD5, b"0030\x01"), HOST)[3:], b"\0"
            )
            self.assertEqual(
                protocol.reply(request(0x57, self.first_plu + extended), HOST)[3:],
                b"\0",
            )
            self.assertEqual(
                protocol.reply(request(0x58, self.first_plu), HOST)[3:],
                b"\0" + extended,
            )
            invalid = extended_product(12990, message=4001)
            self.assertEqual(
                protocol.reply(request(0x57, self.first_plu + invalid), HOST)[3:],
                bytes((135,)),
            )

    def test_message_batch_reports_bad_line_and_keeps_preceding_lines(self):
        self.assertEqual(self.command(0xD5, b"\x01"), b"\0")
        text = "Состав".encode("cp1251").ljust(50)
        first, invalid, later = b"\x01\0\x04", b"\x01\0\x05", b"\x02\0\x01"
        packet = batch(0x59, first + text, invalid + text, later + text)
        self.assertEqual(self.reply(packet)[3:], bytes((129,)) + invalid)
        self.assertEqual(self.command(0x53, first), b"\0" + text)
        self.assertEqual(self.command(0x53, later), b"\0" + b" " * 50)
        self.assertEqual(self.command(0x52, later + text), b"\0")
        self.assertEqual(self.command(0x53, later), b"\0" + text)

    def test_plu_batch_reports_bad_product_and_keeps_preceding_products(self):
        first, invalid, later = b"\x01\0", b"\x02\0", b"\x03\0"
        fields = extended_product(12990)
        packet = batch(
            0x55,
            first + fields,
            invalid + extended_product(100, code=0),
            later + fields,
        )
        self.assertEqual(self.reply(packet)[3:], bytes((130,)) + invalid)
        self.assertEqual(self.command(0x58, first), b"\0" + fields)
        self.assertEqual(self.command(0x58, invalid), bytes((140,)))
        self.assertEqual(self.command(0x58, later), bytes((140,)))

    def test_sqlite_catalog_survives_reopen(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "scale.sqlite"
            with closing(Scale(database=path)) as scale:
                protocol = UdpProtocol(scale)
                self.assertEqual(
                    protocol.reply(request(0xD5, b"0030\x01"), HOST)[3:], b"\0"
                )
                fields = extended_product(199, message=1)
                self.assertEqual(
                    protocol.reply(request(0x57, self.first_plu + fields), HOST)[3:],
                    b"\0",
                )
                line = b"0030\x01\0\x01"
                self.assertEqual(
                    protocol.reply(request(0x52, line + b"X" * 50), HOST)[3:], b"\0"
                )
            with closing(Scale(database=path)) as scale:
                protocol = UdpProtocol(scale)
                self.assertEqual(
                    protocol.reply(request(0xD2, b"0030"), HOST)[3:], b"\0\x04"
                )
                self.assertEqual(
                    protocol.reply(request(0x58, self.first_plu), HOST)[3:],
                    b"\0" + fields,
                )
                self.assertEqual(
                    protocol.reply(request(0x53, line), HOST)[3:], b"\0" + b"X" * 50
                )

    def test_synchronized_reply_repeats_without_clearing_again(self):
        self.assertEqual(self.command(0x50, b"\x01\0" + product(100)), b"\0")
        clear = b"\x03\x05\x180030"
        response = b"\x03\x02\x18\0"
        self.assertEqual(self.reply(clear), response)
        self.assertEqual(self.reply(clear), b"\x15")
        self.assertEqual(self.reply(b"\x05"), b"\x15")
        second_host = ("127.0.0.1", 2112)
        busy = b"\x0b\0\x7f\x01\0" + struct.pack("<H", HOST[1])
        self.assertEqual(self.protocol.reply(b"\x05", second_host), busy)
        self.time += 1
        self.assertEqual(self.reply(b"\x05"), response)
        self.assertIsNone(self.reply(b"\x15"))
        self.assertEqual(self.reply(b"\x05"), response)
        self.assertIsNone(self.reply(b"\x06"))
        self.assertEqual(self.protocol.reply(b"\x05", second_host), b"\x06")
        self.assertEqual(self.reply(request(0x12))[3:], b"\0\0\0\0")
        self.assertEqual(self.command(0x51, b"\x01\0"), bytes((139,)))

    def test_broadcast_counts_advertised_commands_and_never_replies(self):
        record = request(0x50, b"9999\x01\0" + product(199))
        invalid = request(0x50, b"9999\x02\0" + product(1000000))
        ignored = request(0x51, self.first_plu)
        self.assertIsNone(self.protocol.reply(record, HOST, broadcast=True))
        self.assertEqual(self.command(0x51, b"\x01\0"), bytes((140,)))
        self.assertEqual(self.command(0x0A), b"\0")
        self.assertEqual(self.reply(request(0x12))[3:], b"\0\0\0\x40")
        self.assertEqual(self.reply(b"\x03\x05\x180030"), b"\x15")
        for packet in (record, invalid, ignored):
            self.assertIsNone(self.protocol.reply(packet, HOST, broadcast=True))
        self.assertEqual(self.command(0x0B), b"\0\x02\0\x01\0")
        self.assertEqual(self.command(0x51, b"\x01\0"), b"\0" + product(199))
        self.assertEqual(self.command(0x51, b"\x02\0"), bytes((140,)))

    def test_virtual_weight_zero_tare_and_rounding(self):
        self.assertEqual(self.command(0x30), bytes((122,)))
        self.scale.set_mass(50)
        self.assertEqual(self.special(0x30), b"\0")
        self.scale.set_mass(250)
        self.assertEqual(self.special(0x31), b"\0")
        self.assertEqual(self.special(0x32, struct.pack("<h", -1)), bytes((151,)))
        self.scale.set_mass(1374)
        self.assertEqual(self.command(0x33, struct.pack("<I", 199)), b"\0")
        self.assertEqual(self.command(0x38), b"\0" + struct.pack("<h", 1125))
        self.assertEqual(
            self.command(0x39), b"\0" + struct.pack("<hIIB", 1125, 199, 224, 0)
        )
        self.assertEqual(
            self.command(0x3A), b"\0" + struct.pack("<BhhB", 0x1D, 1125, 200, 0)
        )
        status = self.reply(request(0x11))
        self.assertEqual(status[41], 0x1D)
        self.assertEqual(
            struct.unpack_from("<hhIIHBB", status, 42), (1125, 200, 199, 224, 0, 0, 0)
        )
        self.assertEqual(self.command(0x56, b"\x01"), b"\0")
        self.scale.set_mass(1500)
        self.assertEqual(
            struct.unpack_from("<h", self.reply(request(0x11)), 42), (1125,)
        )
        self.assertEqual(self.command(0x56, b"\0"), b"\0")
        self.assertEqual(self.command(0x38), b"\0" + struct.pack("<h", 1250))

    def test_unstable_weight_and_overflow_return_display_data(self):
        self.assertEqual(self.command(0x33, struct.pack("<I", 999999)), b"\0")
        self.scale.set_mass(1500, False)
        self.assertEqual(self.command(0x38), bytes((152,)))
        self.assertEqual(
            self.command(0x39), bytes((152,)) + struct.pack("<hIIB", 1500, 999999, 0, 0)
        )
        self.scale.set_mass(1500)
        self.assertEqual(
            self.command(0x39), bytes((153,)) + struct.pack("<hIIB", 1500, 999999, 0, 0)
        )
        self.scale.set_mass(16000)
        state = self.command(0x3A)
        self.assertTrue(state[1] & 0x40)
        self.assertFalse(state[1] & 1)
        self.assertEqual(self.special(0x30), bytes((150,)))

    def test_piece_plu_selection_and_currency_equivalent(self):
        fields = bytearray(extended_product(250))
        fields[72] = 0x80
        self.assertEqual(self.command(0x57, b"\x01\0" + fields), b"\0")
        self.assertEqual(self.command(0x57, b"\x02\0" + fields), b"\0")
        self.assertEqual(self.special(0x37, b"\x01\0"), b"\0")
        self.assertEqual(self.special(0x37, b"\x02\0"), bytes((141,)))
        self.assertEqual(self.command(0x38), bytes((123,)))
        self.assertEqual(self.command(0x34, b"\x03"), b"\0")
        self.assertEqual(
            self.command(0x39), b"\0" + struct.pack("<hIIB", 3, 250, 750, 1)
        )
        self.assertEqual(self.command(0x2B, struct.pack("<I", 200)), b"\0")
        self.assertEqual(self.command(0x36, b"\x01"), b"\0")
        status = self.reply(request(0x11))
        self.assertEqual(
            struct.unpack_from("<hhIIHBB", status, 42), (3, 0, 250, 750, 1, 1, 1)
        )
        self.assertEqual(struct.unpack_from("<II", status, 58), (200, 375))
        self.assertEqual(self.special(0x37, b"\0\0"), b"\0")
        self.assertEqual(self.command(0x34, b"\x03"), bytes((123,)))
        self.assertEqual(self.command(0x58, b"\x01\0"), b"\0" + fields)

    def test_summator_undo_prepack_and_sync_replay(self):
        self.scale.set_mass(1250)
        self.assertEqual(self.command(0x33, struct.pack("<I", 280)), b"\0")
        self.assertEqual(self.command(0xE1), b"\0")
        self.assertEqual(self.command(0xE0), b"\0" + struct.pack("<IHB", 350, 0, 1))
        self.assertEqual(self.command(0xE3), b"\0")
        self.assertEqual(self.command(0x29, b"\x01"), b"\0")
        self.assertEqual(self.command(0xE1), b"\0")
        self.scale.set_mass(500)
        sync_add = b"\x03\x05\xe10030"
        response = b"\x03\x02\xe1\0"
        self.assertEqual(self.reply(sync_add), response)
        self.time += 1
        self.assertEqual(self.reply(b"\x05"), response)
        self.assertIsNone(self.reply(b"\x06"))
        subtotal = struct.pack("<IHB", 490, 1750, 2)
        self.assertEqual(self.command(0xE0), b"\0" + subtotal)
        self.assertEqual(self.reply(request(0x11))[66:73], subtotal)
        self.assertEqual(self.command(0x33, struct.pack("<I", 400)), bytes((145,)))
        self.assertEqual(self.command(0xE2), b"\0")
        self.assertEqual(self.command(0xE2), bytes((148,)))
        self.assertEqual(self.command(0xE0), b"\0" + struct.pack("<IHB", 350, 1250, 1))

    def test_hotkeys_and_keyboard_lock(self):
        self.assertEqual(self.command(0xB0, b"\x01"), b"\0\xff" + b"\0" * 4)
        price_shortcut = struct.pack("<BI", 0, 2350)
        self.assertEqual(self.command(0xB1, b"\x01" + price_shortcut), b"\0")
        self.assertEqual(self.command(0xB0, b"\x01"), b"\0" + price_shortcut)
        self.assertEqual(self.command(0xB1, b"\x5b" + price_shortcut), bytes((124,)))
        self.assertEqual(self.command(0x09, b"\x01"), b"\0")
        self.assertEqual(self.key(0x80), bytes((123,)))
        self.assertEqual(self.command(0x09, b"\0"), b"\0")
        self.assertEqual(self.key(0x80), b"\0")
        self.assertEqual(self.command(0x2F, b"\x01"), b"\0")
        self.assertEqual(self.command(0x50, b"\x01\0" + product(399)), b"\0")
        self.assertEqual(self.key(0x0C), b"\0")
        self.assertEqual(self.reply(request(0x12))[3:], b"\0\0\x80\0")
        for digit in b"1234":
            self.assertEqual(self.key(digit), b"\0")
        self.assertEqual(self.key(0x01), b"\0")
        self.assertEqual(self.reply(request(0x12))[3:], b"\0\0\0\0")
        self.assertEqual(
            struct.unpack_from("<I", self.reply(request(0x11)), 46), (399,)
        )
        self.assertEqual(self.command(0x81, b"\0"), b"\0")
        self.assertEqual(self.key(ord("8")), bytes((123,)))
        self.assertEqual(self.command(0x81, b"\x01"), b"\0")
        self.assertEqual(self.command(0x83, b"\x01"), b"\0")
        self.assertEqual(self.key(0x02), b"\0")
        self.assertEqual(self.key(ord("8")), b"\0")
        self.assertEqual(self.key(0x16), b"\0")
        self.assertEqual(self.key(0x81), b"\0")
        self.assertEqual(self.command(0xB0, b"\x02"), b"\0" + struct.pack("<BI", 1, 1))
        self.assertEqual(self.key(0x09), b"\0")
        self.assertEqual(self.key(0x16), b"\0")
        self.assertEqual(self.command(0x51, b"\x01\0"), b"\0" + product(399))
        self.assertEqual(self.key(0x01), b"\0")
        self.assertEqual(self.command(0x51, b"\x01\0"), b"\0" + product(8))

    def test_operator_add_records_sale_but_host_add_does_not(self):
        self.scale.set_mass(1250)
        self.assertEqual(self.command(0x87, b"\x01"), b"\0")
        self.assertEqual(self.command(0x50, b"\x01\0" + product(800)), b"\0")
        self.assertEqual(self.special(0x37, b"\x01\0"), b"\0")
        self.assertEqual(self.command(0xE1), b"\0")
        self.assertEqual(self.command(0x60, b"\x01\0"), b"\0" * 11)
        self.assertEqual(self.reply(b"\x03\x06\x080000\x15"), b"\x03\x02\x08\0")
        self.time += 1
        self.assertEqual(self.reply(b"\x05"), b"\x03\x02\x08\0")
        self.assertIsNone(self.reply(b"\x06"))
        self.assertEqual(
            self.command(0x60, b"\x01\0"), b"\0" + struct.pack("<IIH", 1000, 1250, 1)
        )
        self.assertEqual(self.command(0x61), b"\0" + struct.pack("<III", 0, 0, 1000))
        self.assertEqual(self.key(0x10), b"\0")
        self.assertEqual(self.reply(request(0x12))[3:], b"\0\x10\0\0")
        self.assertEqual(self.key(0x05), b"\0")
        self.assertEqual(self.command(0xE0), b"\0" + struct.pack("<IHB", 2000, 0, 2))

    def test_sales_persist_and_clear_independently_of_catalog(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "scale.sqlite"
            with closing(Scale(database=path)) as scale:
                scale.set_mass(1000)
                self.assertEqual(scale.execute(0x87, b"\x870030\x01"), (0, b""))
                self.assertEqual(
                    scale.execute(0x33, b"\x330030" + struct.pack("<I", 800)), (0, b"")
                )
                self.assertEqual(scale.press_key(0x15), 0)
                self.assertEqual(scale.execute(0x35, b"\x350030\x01"), (0, b""))
                self.assertEqual(scale.press_key(0x15), 0)
            with closing(Scale(database=path, clock=lambda: self.time)) as scale:
                self.assertEqual(
                    scale.execute(0x61, b"\x610030"),
                    (0, struct.pack("<III", 800, 800, 0)),
                )
                self.assertEqual(scale.execute(0x18, b"\x180030"), (0, b""))
                self.time += 1
                self.assertEqual(scale.execute(0xD5, b"\xd50030\x01"), (155, b""))
                self.assertEqual(scale.execute(0x19, b"\x190030"), (0, b""))
                self.assertEqual(scale.execute(0x12, b"\x12"), (0, b"\0\0\x02"))
                self.time += 1
                self.assertEqual(scale.execute(0x61, b"\x610030"), (0, b"\0" * 12))
                self.assertEqual(scale.execute(0xD5, b"\xd50030\x01"), (0, b""))

    def test_reloading_selected_product_refreshes_operator_price(self):
        self.scale.set_mass(1000)
        self.assertEqual(self.command(0x50, b"\x01\0" + product(800)), b"\0")
        self.assertEqual(self.special(0x37, b"\x01\0"), b"\0")
        self.assertEqual(self.command(0x56, b"\x01"), b"\0")
        self.assertEqual(self.command(0x50, b"\x01\0" + product(900)), b"\0")
        self.assertEqual(self.key(0x15), bytes((123,)))
        self.assertEqual(self.key(0x05), b"\0")
        self.assertEqual(
            self.command(0x39), b"\0" + struct.pack("<hIIB", 1000, 900, 900, 0)
        )
        self.assertEqual(self.command(0x54, b"\x01\0"), b"\0")
        self.assertEqual(struct.unpack_from("<H", self.reply(request(0x11)), 54), (0,))

    def test_label_command_returns_sale_details_but_only_operator_print_records_sale(
        self,
    ):
        self.scale.set_mass(1250)
        self.assertEqual(self.command(0x87, b"\x01"), b"\0")
        self.assertEqual(self.command(0x85, b"\x01"), b"\0")
        self.assertEqual(self.command(0x3D, b"\x02"), b"\0")
        self.assertEqual(self.command(0x50, b"\x01\0" + product(800)), b"\0")
        self.assertEqual(self.special(0x37, b"\x01\0"), b"\0")
        self.assertEqual(self.special(0x41), b"\0" + struct.pack("<IhB", 1000, 1250, 0))
        label = printed_label(self.scale)
        self.assertEqual(
            (label.kind, label.number, label.length_mm), ("product", 0, 30)
        )
        self.assertEqual((label.ean13, label.ean5), ("0101234012507", "01250"))
        self.assertIn("Яблоки", label.lines)
        self.assertEqual(self.command(0x60, b"\x01\0"), b"\0" * 11)
        self.assertEqual(self.key(0x0B), b"\0")
        self.assertEqual(
            self.command(0x60, b"\x01\0"), b"\0" + struct.pack("<IIH", 1000, 1250, 1)
        )
        status = self.reply(request(0x11))
        self.assertEqual(struct.unpack_from("<H", status, 19), (2,))
        self.assertEqual(struct.unpack_from("<H", status, 54), (0,))

    def test_printer_faults_feed_and_partial_print(self):
        self.scale.set_mass(1000)
        self.assertEqual(self.command(0x33, struct.pack("<I", 200)), b"\0")
        for fault, code in (
            ("paper-out", 1),
            ("not-positioned", 2),
            ("head-open", 3),
            ("overheat", 5),
            ("overheat-during", 6),
        ):
            self.scale.printer.set_fault(fault)
            self.assertEqual(self.special(0x41), bytes((code,)))
            self.assertIsNone(self.scale.printer.last_label)
        self.scale.printer.set_fault("not-positioned")
        self.assertEqual(self.command(0x40), b"\0")
        self.assertEqual(self.command(0x4A), b"\0\x05")
        self.assertEqual(self.command(0x7D, b"\x01"), b"\0")
        self.scale.printer.set_fault("incomplete")
        self.assertEqual(
            self.special(0x41), b"\x09" + struct.pack("<IhB", 200, 1000, 0)
        )
        self.assertEqual(self.command(0x4A), b"\0\x07")
        self.assertEqual(self.special(0x41), bytes((4,)))
        self.scale.printer.set_fault("remove")
        self.scale.printer.set_fault("ready")
        self.assertEqual(self.command(0x44), b"\0")
        self.assertEqual(printed_label(self.scale).kind, "test")

    def test_synchronized_print_replay_does_not_consume_a_second_label(self):
        self.scale.set_mass(1000)
        self.assertEqual(self.command(0x33, struct.pack("<I", 800)), b"\0")
        command = b"\x03\x05\x410000"
        expected = b"\x03\x09\x41\0" + struct.pack("<IhB", 800, 1000, 0)
        self.assertEqual(self.reply(command), expected)
        self.time += 1
        self.assertEqual(self.reply(b"\x05"), expected)
        self.assertIsNone(self.reply(b"\x06"))
        self.assertEqual(printed_label(self.scale).number, 0)
        self.assertEqual(struct.unpack_from("<H", self.reply(request(0x11)), 19), (1,))

    def test_printer_formats_and_sales_report(self):
        self.scale.now = lambda: datetime(2026, 3, 1, 10, 34)
        self.scale.set_mass(1000)
        fields = bytearray(extended_product(800))
        fields[63] = 0x72  # Override device structure with 7 and use 58x40.
        fields[64:66] = struct.pack("<H", 5)
        fields[72] = 0x30  # Override prefix type with fixed weighted/piece prefixes.
        self.assertEqual(self.command(0x77, b"\0\x17"), b"\0")
        self.assertEqual(self.command(0x75, b"\0"), b"\0")
        self.assertEqual(self.command(0x70), b"\0\0")
        self.assertEqual(self.command(0x3D, b"\x01"), b"\0")
        self.assertEqual(self.command(0x57, b"\x01\0" + fields), b"\0")
        self.assertEqual(self.special(0x37, b"\x01\0"), b"\0")
        self.assertEqual(self.special(0x41)[0], 0)
        label = printed_label(self.scale)
        self.assertEqual((label.length_mm, label.ean5), (40, "06526"))
        self.assertTrue(label.ean13.startswith("23"))
        self.assertEqual(self.command(0x42), bytes((146,)))
        self.assertEqual(self.command(0xE1), b"\0")
        self.assertEqual(self.command(0x42), b"\0")
        self.assertEqual(printed_label(self.scale).kind, "total")
        self.assertEqual(self.command(0xE0), bytes(8))
        self.assertEqual(self.command(0x45, b"\x01\0"), b"\0")
        self.assertEqual(printed_label(self.scale).kind, "report")

    def test_ean13_structure_checks_item_digit_and_field_width(self):
        self.assertEqual(
            build_ean13(1, prefix=1, item=34, cost=1250, amount=0, enterprise=0),
            "0100034712501",
        )
        self.assertEqual(
            build_ean13(10, prefix=1, item=34, cost=0, amount=0, enterprise=12345),
            "0010012345341",
        )
        with self.assertRaises(ValueError):
            build_ean13(6, prefix=1, item=34, cost=0, amount=10000, enterprise=0)

    def test_auto_print_rearms_after_unloading_and_add_prints_without_double_accounting(
        self,
    ):
        self.assertEqual(self.command(0x87, b"\x01"), b"\0")
        self.assertEqual(self.command(0x27, b"\x02"), b"\0")
        self.assertEqual(self.command(0x28, struct.pack("<H", 800)), b"\0")
        self.assertEqual(self.command(0x33, struct.pack("<I", 800)), b"\0")
        self.scale.set_mass(750)
        self.assertIsNone(self.scale.printer.last_label)
        self.scale.set_mass(950, False)
        self.assertIsNone(self.scale.printer.last_label)
        self.scale.set_mass(1000)
        self.assertEqual(printed_label(self.scale).number, 0)
        self.scale.set_mass(1100)
        self.assertEqual(printed_label(self.scale).number, 0)
        self.scale.set_mass(0)
        self.scale.set_mass(1250)
        self.assertEqual(printed_label(self.scale).number, 1)
        self.assertEqual(self.command(0x79, b"\x01"), b"\0")
        self.assertEqual(self.key(0x15), b"\0")
        self.assertEqual(printed_label(self.scale).number, 2)
        self.assertEqual(self.command(0x61), b"\0" + struct.pack("<III", 2800, 0, 0))

    def test_custom_layout_uses_protocol_coordinates_fonts_and_graphics(self):
        layout = bytearray(54)
        layout[0] = 45
        layout[1:3] = bytes((2, 4))
        layout[25:27] = bytes((30, 8))
        layout[27:30] = bytes((3, 31, 8))
        layout[40:42] = bytes((8, 20))
        self.assertEqual(self.command(0xA1, b"\x09" + layout), bytes((126,)))
        self.assertEqual(self.command(0xA1, b"\x0a" + layout), b"\0")
        self.assertEqual(self.command(0xA0, b"\x0a"), b"\0" + layout)
        extra = bytearray(40)
        extra[20:22] = bytes((12, 15))
        extra[30], extra[39] = 1, 0xAB
        self.assertEqual(self.command(0xA3, b"\x0a" + extra), b"\0")
        self.assertEqual(self.command(0xA2, b"\x0a"), b"\0" + extra)
        fonts = bytearray(39)
        fonts[0] = fonts[12] = 5
        self.assertEqual(self.command(0xA5, b"\x0a" + fonts), b"\0")
        self.assertEqual(self.command(0xA4, b"\x0a"), b"\0" + fonts)
        self.assertEqual(self.command(0xA6), b"\0\x7f\0")
        self.assertEqual(len(self.command(0xA7)), 32)
        user_text = "Состав".encode("cp1251").ljust(30, b"\0")
        self.assertEqual(self.command(0x9A, b"\x01" + user_text), b"\0")
        self.assertEqual(self.command(0x99, b"\x01"), b"\0" + user_text)
        currency = b"\xff\xf0" * 24
        self.assertEqual(self.command(0xC2, b"\x01\x30" + currency[:-1]), bytes((121,)))
        self.assertEqual(self.command(0xC2, b"\x01\x01\x80"), bytes((163,)))
        self.assertEqual(self.command(0xC2, b"\x01\x30" + currency), b"\0")
        logo = b"\x80" * 8
        self.assertEqual(
            self.command(0xC0, b"\x01\x01\x01\x01" + logo.ljust(100, b"\0")), b"\0"
        )
        self.assertEqual(self.command(0xC3, b"\x01\x0b\x15"), b"\0")
        fields = bytearray(extended_product(800))
        fields[72] = 1
        fields[73:77] = b"AB12"
        self.assertEqual(self.command(0x57, b"\x01\0" + fields), b"\0")
        self.assertEqual(self.special(0x37, b"\x01\0"), b"\0")
        self.assertEqual(self.command(0x71, b"\x0a"), b"\0")
        self.scale.set_mass(1250)
        self.assertEqual(self.special(0x41)[0], 0)
        label = printed_label(self.scale)
        self.assertEqual(
            (label.length_mm, label.barcode_at, label.test_line), (45, (3, 31, 8), True)
        )
        self.assertEqual(
            label.elements,
            (
                PositionedText((2, 4), ("Яблоки",), 5),
                PositionedText((30, 8), ("  10,00",), 5, currency),
                PositionedText((12, 15), ("Состав",), 0),
                PositionedImage((11, 21), (1, 1), logo, "AB12"),
            ),
        )

    def test_graphic_upload_is_atomic_and_label_settings_persist(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "scale.sqlite"
            with closing(Scale(database=path)) as scale:
                protocol = UdpProtocol(scale)

                def send(code, payload):
                    return protocol.reply(request(code, b"0030" + payload), HOST)[3:]

                layout = bytes((43, 0, 2)) + bytes(51)
                self.assertEqual(send(0xA1, b"\x0a" + layout), b"\0")
                chunk1 = b"\x02\x0a\x01\x01" + b"\x55" * 100
                chunk2 = b"\x02\x0a\x01\x02" + b"\xaa" * 100
                self.assertEqual(send(0xC0, chunk2), bytes((164,)))
                self.assertEqual(send(0xC0, chunk1), b"\0")
                self.assertEqual(send(0xC5, b"\x01"), bytes(3))
                self.assertEqual(send(0xC0, chunk2), b"\0")
                self.assertEqual(send(0xC0, chunk2), b"\0")
                self.assertEqual(send(0xC0, chunk1), b"\0")
            with closing(Scale(database=path)) as scale:
                self.assertEqual(scale.execute(0xA0, b"\xa00030\x0a"), (0, layout))
                self.assertEqual(scale.execute(0xC5, b"\xc50030\x01"), (0, b"\x02\x0a"))
                dimensions, pixels = scale.printer.assets.images(1, "")["image1"][1:3]
                self.assertEqual(dimensions, (2, 10))
                self.assertEqual(pixels, b"\x55" * 100 + b"\xaa" * 60)

    def test_virtual_clock_settings_drive_status_and_label_text(self):
        self.scale.now = lambda: datetime(2026, 1, 1, 8, 0, 0)
        self.assertEqual(self.command(0x22, bytes((29, 2, 26))), bytes((124,)))
        self.assertEqual(self.command(0x22, bytes((29, 2, 28))), b"\0")
        self.assertEqual(self.command(0x21, bytes((19, 45, 3))), b"\0")
        self.assertEqual(self.command(0x23, b"\0"), b"\0")
        self.assertEqual(self.command(0x24, b"\x01"), b"\0")
        self.assertEqual(self.command(0x2A, b"\0"), b"\0")
        status = self.reply(request(0x11))
        self.assertEqual(status[25:33], bytes((29, 2, 28, 19, 45, 3, 1, 0)))
        self.assertEqual(status[36], 0)
        self.scale.set_mass(1000)
        self.assertEqual(self.command(0x33, struct.pack("<I", 800)), b"\0")
        self.assertEqual(self.special(0x41)[0], 0)
        self.assertIn("Упаковано: 2028.02.29 07:45 PM", printed_label(self.scale).lines)

    def test_operator_timeout_and_display_messages(self):
        message = "Внимание".encode("cp1251").ljust(22)
        self.assertEqual(self.command(0x97, message), b"\0")
        self.assertEqual(self.command(0x96), b"\0" + message)
        self.time = 300
        self.assertEqual(self.reply(request(0x12))[3:], b"\0\0\x02\0")
        self.assertEqual(self.command(0x98, message), b"\0")
        self.assertEqual(self.reply(request(0x12))[3:], b"\0\0\0\x04")
        self.assertEqual(self.key(ord("8")), b"\0")  # Dismiss, without changing price.
        self.assertEqual(self.reply(request(0x12))[3:], b"\0\0\0\0")
        self.assertEqual(struct.unpack_from("<I", self.reply(request(0x11)), 46), (0,))
        self.assertEqual(self.command(0x8F, b"\x01"), b"\0")
        self.assertEqual(self.command(0x8E), b"\0\x01")
        self.assertEqual(self.command(0x50, b"\x01\0" + product(800)), b"\0")
        self.assertEqual(self.special(0x37, b"\x01\0"), b"\0")
        self.time += 6
        self.assertEqual(self.scale.weighing.plu, 1)
        self.assertEqual(self.special(0x37, b"\0\0"), b"\0")
        shortcut = b"\x01" + struct.pack("<BI", 1, 1)
        self.assertEqual(self.command(0xB1, shortcut), b"\0")
        self.assertEqual(self.key(0x80), b"\0")
        self.time += 3
        self.scale.set_mass(1000)
        self.time += 3
        self.assertEqual(struct.unpack_from("<H", self.reply(request(0x11)), 54), (1,))
        self.time += 2
        self.assertEqual(struct.unpack_from("<H", self.reply(request(0x11)), 54), (0,))

    def test_screen_currency_bitmap_wire_validation_and_preview(self):
        self.assertEqual(self.command(0xC1, b"\x01\x07" + bytes(6)), bytes((121,)))
        self.assertEqual(self.command(0xC1, b"\x03\x07" + bytes(7)), bytes((162,)))
        self.assertEqual(self.command(0xC1, b"\x01\x01\0"), bytes((163,)))
        self.assertEqual(self.command(0xC1, b"\x01\x07" + b"\xf8" * 7), b"\0")
        with self.assertLogs(level="INFO") as messages:
            self.scale.console_input("display", None)
        self.assertIn("#####\n#####\n", messages.output[-1])

    def test_scale_constructions_report_ids_and_shortcut_ranges(self):
        for model, construction, count in (
            ("standard", 0, 90),
            ("c", 1, 240),
            ("m", 2, 90),
            ("f", 3, 36),
            ("pv", 4, 36),
        ):
            with self.subTest(model=model), closing(Scale(model=model)) as scale:
                status = UdpProtocol(scale).reply(request(0x11), HOST)
                self.assertEqual(struct.unpack_from("<H", status, 6)[0], construction)
                self.assertEqual(
                    scale.execute(0xB0, b"\xb00030" + bytes((count,))),
                    (0, b"\xff" + bytes(4)),
                )
                self.assertEqual(
                    scale.execute(0xB0, b"\xb00030" + bytes((count + 1,))), (124, b"")
                )

    def test_c_construction_uses_direct_keys_and_print_on_plu_selection(self):
        with closing(Scale(model="c")) as scale:
            scale.set_mass(1250)
            self.assertEqual(
                scale.execute(0x50, b"\x500030\x01\0" + product(800)), (0, b"")
            )
            self.assertEqual(
                scale.execute(0xB1, b"\xb10030\xf0" + struct.pack("<BI", 1, 1)),
                (0, b""),
            )
            self.assertEqual(scale.execute(0x79, b"\x790030\x01"), (0, b""))
            self.assertEqual(scale.execute(0x8A, b"\x8a0030"), (0, b"\x01"))
            self.assertEqual(scale.press_key(240), 0)
            self.assertEqual(scale.weighing.plu, 1)
            self.assertEqual(printed_label(scale).kind, "product")
            self.assertEqual(scale.execute(0xB2, b"\xb20030"), (0, b"\x01"))
            self.assertEqual(scale.execute(0xB3, b"\xb30030\x02"), (0, b""))
            self.assertEqual(scale.press_key(247), 123)
            self.assertEqual(scale.press_key(248), 123)
            self.assertEqual(scale.press_key(245), 0)
            self.assertEqual(scale.execute(0x12, b"\x12"), (0, b"\0\x08\0"))
            for key in b"30":
                self.assertEqual(scale.press_key(key), 0)
            self.assertEqual(scale.press_key(245), 0)
            self.assertEqual(scale.execute(0x12, b"\x12"), (0, b"\0\x10\0"))

    def test_pack110_identification_and_large_attached_scale_limits(self):
        for capacity in (15, 60, 300):
            with (
                self.subTest(capacity=capacity),
                closing(Scale(model="pack110", pack_max_kg=capacity)) as scale,
            ):
                protocol = UdpProtocol(scale)
                identity = protocol.reply(request(0xFC), HOST)
                self.assertEqual(identity[4:10], b"\x01\x01\x01\x04\x01\0")
                self.assertEqual(identity[10:].decode("cp1251"), "Штрих-ПАК110")
                scale.set_mass(capacity * 1000)
                status = protocol.reply(request(0x11), HOST)
                self.assertEqual(
                    status[16:18], bytes((capacity if capacity < 255 else 0, 0))
                )
                if capacity < 60:
                    self.assertEqual(
                        scale.execute(0x38, b"\x380030"), (0, struct.pack("<h", 15000))
                    )
                else:
                    for command, password in (
                        (0x38, b"0030"),
                        (0x39, b"0030"),
                        (0x3A, b"0030"),
                        (0x41, b"0000"),
                    ):
                        self.assertEqual(
                            scale.execute(command, bytes((command,)) + password),
                            (123, b""),
                        )


if __name__ == "__main__":
    unittest.main()
