from contextlib import closing
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from scale import Scale
from udp import UdpProtocol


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
    return struct.pack("<I", code) + basic[4:70] + struct.pack("<H", message) + basic[72:] + b"\0" * 3


def batch(command, *records):
    return bytes((2, 255, command)) + b"0030" + bytes((len(records),)) + b"".join(records)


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
        self.assertEqual(self.reply(bytes.fromhex("020112")), bytes.fromhex("02051200000000"))

    def test_write_read_and_update_basic_product(self):
        self.assertEqual(self.reply(request(0x51, self.first_plu)), b"\x02\x02\x51\x8c")
        for price in (12990, 13450):
            fields = product(price)
            self.assertEqual(self.reply(request(0x50, self.first_plu + fields)),
                             b"\x02\x02\x50\x00")
            self.assertEqual(self.reply(request(0x51, self.first_plu)),
                             frame(b"\x51\x00" + fields))
        self.assertEqual(self.command(0x5B), b"\0\x02\0")

    def test_basic_and_extended_reads_share_a_table(self):
        basic = product(12990)
        extended = basic[:63] + b"\x76" + basic[64:] + b"\x03\x06\x1a"
        self.assertEqual(self.reply(request(0x57, self.first_plu + extended)),
                         b"\x02\x02\x57\x00")
        self.assertEqual(self.reply(request(0x58, self.first_plu)),
                         frame(b"\x58\x00" + extended))
        self.assertEqual(self.reply(request(0x51, self.first_plu)),
                         frame(b"\x51\x00" + basic))

    def test_invalid_frames_and_writes_do_not_modify_table(self):
        self.assertEqual(self.reply(b"\x02\x06\x11"), b"\x15")
        self.assertEqual(self.reply(request(0x50, self.first_plu)), b"\x02\x02\x50\x79")
        self.assertEqual(self.reply(request(0x50, b"9999\x01\x00" + product(12990))),
                         b"\x02\x02\x50\x7a")
        self.assertEqual(self.reply(request(0x50, b"0030\x00\x00" + product(12990))),
                         b"\x02\x02\x50\x80")
        self.assertEqual(self.reply(request(0x50, self.first_plu + product(1000000))),
                         b"\x02\x02\x50\x83")
        self.assertEqual(self.command(0x5B), b"\0\x01\0")

    def test_layout_capacity_status_and_clear(self):
        capacities = ((22700, 0, 0), (13700, 4000, 4), (4900, 4000, 8),
                      (2900, 2900, 12), (1800, 1800, 20), (1200, 1200, 30))
        for layout, capacity in enumerate(capacities):
            with self.subTest(layout=layout):
                self.assertEqual(self.command(0xD5, bytes((layout,))), b"\0")
                self.assertEqual(self.command(0xD0), b"\0" + struct.pack("<H", capacity[0]))
                self.assertEqual(self.command(0xD1), b"\0" + struct.pack("<H", capacity[1]))
                self.assertEqual(self.command(0xD2), bytes((0, capacity[2])))
                self.assertEqual(struct.unpack_from("<HHB", self.reply(request(0x11)), 11), capacity)
        self.assertEqual(self.command(0x57, b"\x01\0" + extended_product(12990, message=1)), b"\0")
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
        records = [struct.pack("<H", plu) + extended_product(plu * 100) for plu in range(1, 7)]
        packet = batch(0x55, *records)
        self.assertGreater(len(packet), 255)
        self.assertEqual(self.command(0x56, b"\x01"), b"\0")
        self.assertEqual(self.reply(request(0x12))[3:], b"\0\0\x40\0")
        self.assertEqual(self.command(0x5B), bytes((123,)))
        self.assertEqual(self.reply(packet[:-1])[3:], bytes((121,)))
        self.assertEqual(self.command(0x58, b"\x01\0"), bytes((140,)))
        self.assertEqual(self.reply(packet)[3:], b"\0\0\0")
        self.assertEqual(self.command(0x58, b"\x06\0"), b"\0" + extended_product(600))
        self.assertEqual(self.command(0x56, b"\0"), b"\0")
        self.assertEqual(self.command(0x5B), b"\0\x07\0")
        self.assertEqual(self.command(0x5A, struct.pack("<I", 1234)), b"\0\x01\0")
        self.assertEqual(self.command(0x54, b"\x01\0"), b"\0")
        self.assertEqual(self.command(0x5A, struct.pack("<I", 1234)), b"\0\x02\0")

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
        packet = batch(0x55, first + fields, invalid + extended_product(100, code=0), later + fields)
        self.assertEqual(self.reply(packet)[3:], bytes((130,)) + invalid)
        self.assertEqual(self.command(0x58, first), b"\0" + fields)
        self.assertEqual(self.command(0x58, invalid), bytes((140,)))
        self.assertEqual(self.command(0x58, later), bytes((140,)))

    def test_sqlite_catalog_survives_reopen(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "scale.sqlite"
            with closing(Scale(database=path)) as scale:
                protocol = UdpProtocol(scale)
                self.assertEqual(protocol.reply(request(0xD5, b"0030\x01"), HOST)[3:], b"\0")
                fields = extended_product(199, message=1)
                self.assertEqual(protocol.reply(request(0x57, self.first_plu + fields), HOST)[3:], b"\0")
                line = b"0030\x01\0\x01"
                self.assertEqual(protocol.reply(request(0x52, line + b"X" * 50), HOST)[3:], b"\0")
            with closing(Scale(database=path)) as scale:
                protocol = UdpProtocol(scale)
                self.assertEqual(protocol.reply(request(0xD2, b"0030"), HOST)[3:], b"\0\x04")
                self.assertEqual(protocol.reply(request(0x58, self.first_plu), HOST)[3:], b"\0" + fields)
                self.assertEqual(protocol.reply(request(0x53, line), HOST)[3:], b"\0" + b"X" * 50)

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


if __name__ == "__main__":
    unittest.main()
