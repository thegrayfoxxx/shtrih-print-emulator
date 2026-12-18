"""Regression tests for transport diagnostics and decoded request logs."""

import re
import socket
import struct
import subprocess
import sys
import unittest
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from unittest import mock

from shtrih_print_emulator import serial_transport
from shtrih_print_emulator.scale import Scale
from shtrih_print_emulator.serial_transport import (
    SerialProtocol,
    serial_frame,
    serve_serial,
)
from shtrih_print_emulator.udp import BUSY, UdpProtocol
from shtrih_print_emulator.wire import ACK, ENQ, NAK
from tests.test_emulator import HOST, extended_product, request


def plu_fields(name, price, *, code=1234, message=0, tare=0, group=0):
    data = bytearray(extended_product(price, code=code, message=message))
    data[4:32] = name.encode("cp1251").ljust(28, b"\0")
    struct.pack_into("<HH", data, 66, tare, group)
    return bytes(data)


def batch_packet(command, password, *records):
    return (
        bytes((2, 255, command)) + password + bytes((len(records),)) + b"".join(records)
    )


def command_body(command, password, payload=b""):
    return bytes((command,)) + password + payload


def message_text(text):
    return text.encode("cp1251").ljust(50, b" ")


class LoggingTestCase(unittest.TestCase):
    def setUp(self):
        self.time = 0.0
        self.scale = Scale(
            password="4321",
            special_password="8765",
            clock=lambda: self.time,
        )
        self.addCleanup(self.scale.close)

    def new_scale(self):
        scale = Scale(
            password="4321",
            special_password="8765",
            clock=lambda: self.time,
        )
        self.addCleanup(scale.close)
        return scale

    def udp(self, scale=None, **kwargs):
        return UdpProtocol(
            scale or self.scale,
            clock=lambda: self.time,
            **kwargs,
        )

    def serial(self, scale=None, **kwargs):
        return SerialProtocol(
            scale or self.scale,
            clock=lambda: self.time,
            **kwargs,
        )

    def advance(self, protocol, seconds):
        self.time += seconds
        return protocol.step()

    def ask_for_answer(self, protocol):
        self.assertEqual(protocol.step(ENQ), [])
        self.assertEqual(self.advance(protocol, protocol.byte_wait + 0.001), [ACK])
        self.assertEqual(self.advance(protocol, protocol.byte_wait), [])
        (answer,) = self.advance(protocol, protocol.byte_wait + 0.001)
        return answer

    def serial_request(self, protocol, body, *, variable=False, acknowledge=True):
        self.assertEqual(protocol.step(serial_frame(body, variable=variable)), [])
        self.assertEqual(self.advance(protocol, protocol.byte_wait + 0.001), [ACK])
        answer = self.ask_for_answer(protocol)
        if acknowledge:
            self.assertEqual(protocol.step(ACK), [])
        return answer

    def assert_field(self, output, name, value):
        pattern = (
            rf"\b{re.escape(name)}\s*=\s*['\"]?"
            rf"{re.escape(str(value))}['\"]?(?!\w)"
        )
        self.assertRegex(output, pattern)

    def assert_result_log(
        self,
        output,
        *,
        source,
        number,
        command,
        result,
        request_bytes,
        response_bytes,
    ):
        self.assertIn(f"{source} #{number} 0x{command:02X}", output)
        self.assertIn(f"result {result} (", output)
        self.assertIn(f"{request_bytes} request bytes", output)
        self.assertIn(f"{response_bytes} response data bytes", output)

    def assert_no_raw_frame(self, output, *packets):
        self.assertNotIn("\x02", output)
        self.assertNotIn("\\x02", output)
        self.assertNotIn("\x00", output)
        self.assertNotIn("\\x00", output)
        for packet in packets:
            self.assertNotIn(packet.hex().lower(), output.lower())


class TransportLoggingTests(LoggingTestCase):
    UDP_SOURCE = "UDP 127.0.0.1:2111"

    def test_default_info_suppresses_successful_polling(self):
        protocol = self.udp()
        with self.assertNoLogs(level="INFO"):
            self.assertEqual(protocol.reply(request(0x11), HOST)[2], 0x11)
            self.assertEqual(protocol.reply(request(0x12), HOST)[2], 0x12)

    def test_failed_polling_is_logged_with_result_and_lengths(self):
        protocol = self.udp()
        self.assertEqual(protocol.reply(request(0x18, b"4321"), HOST)[3], 0)
        poll = request(0x11)
        with self.assertLogs(level="INFO") as logs:
            response = protocol.reply(poll, HOST)
        self.assertEqual(response[3], 123)
        output = "\n".join(logs.output)
        self.assert_result_log(
            output,
            source=self.UDP_SOURCE,
            number=2,
            command=0x11,
            result=123,
            request_bytes=len(poll) - 2,
            response_bytes=len(response) - 4,
        )

    def test_udp_result_log_has_request_id_source_result_and_lengths(self):
        protocol = self.udp()
        first = request(0xFC)
        second = request(0x1A, b"4321")
        with self.assertLogs(level="INFO") as logs:
            first_response = protocol.reply(first, HOST)
            second_response = protocol.reply(second, HOST)
        self.assertEqual(first_response[3], 0)
        self.assertEqual(second_response[3], 0)
        output = "\n".join(logs.output)
        self.assert_result_log(
            output,
            source=self.UDP_SOURCE,
            number=1,
            command=0xFC,
            result=0,
            request_bytes=len(first) - 2,
            response_bytes=len(first_response) - 4,
        )
        self.assert_result_log(
            output,
            source=self.UDP_SOURCE,
            number=2,
            command=0x1A,
            result=0,
            request_bytes=len(second) - 2,
            response_bytes=len(second_response) - 4,
        )

    def test_serial_result_log_has_request_id_source_result_and_lengths(self):
        protocol = self.serial(name="COM1")
        first_body = b"\xfc"
        second_body = b"\x1a4321"
        with self.assertLogs(level="INFO") as logs:
            first_response = self.serial_request(protocol, first_body)
            second_response = self.serial_request(protocol, second_body)
        self.assertEqual(first_response[2:4], b"\xfc\0")
        self.assertEqual(second_response[2:4], b"\x1a\0")
        output = "\n".join(logs.output)
        self.assert_result_log(
            output,
            source="RS-232C COM1",
            number=1,
            command=0xFC,
            result=0,
            request_bytes=len(serial_frame(first_body)) - 3,
            response_bytes=len(first_response) - 5,
        )
        self.assert_result_log(
            output,
            source="RS-232C COM1",
            number=2,
            command=0x1A,
            result=0,
            request_bytes=len(serial_frame(second_body)) - 3,
            response_bytes=len(second_response) - 5,
        )

    def test_serial_replay_keeps_request_id_and_does_not_relog_payload(self):
        protocol = self.serial(name="COM1", log_payload=True)
        calls = []
        execute = self.scale.execute

        def counting_execute(command, request, **kwargs):
            calls.append(command)
            return execute(command, request, **kwargs)

        self.scale.execute = counting_execute
        body = command_body(
            0x57,
            b"4321",
            struct.pack("<H", 1) + plu_fields("Яблоки", 12990),
        )
        with self.assertLogs(level="INFO") as initial:
            answer = self.serial_request(protocol, body, acknowledge=False)
        initial_output = "\n".join(initial.output)
        self.assertEqual(answer[2:4], b"\x57\0")
        self.assertEqual(calls, [0x57])
        self.assert_result_log(
            initial_output,
            source="RS-232C COM1",
            number=1,
            command=0x57,
            result=0,
            request_bytes=len(serial_frame(body)) - 3,
            response_bytes=len(answer) - 5,
        )
        self.assert_field(initial_output, "name", "Яблоки")
        self.assertEqual(initial_output.count("Яблоки"), 1)

        with self.assertLogs(level="DEBUG") as replay:
            self.assertEqual(protocol.step(NAK), [])
            repeated = self.ask_for_answer(protocol)
        replay_output = "\n".join(replay.output)
        self.assertEqual(repeated, answer)
        self.assertEqual(calls, [0x57])
        self.assertIn("RS-232C COM1 #1", replay_output)
        self.assertNotIn("RS-232C COM1 #2", replay_output)
        self.assertIn("NAK", replay_output)
        self.assertIn("replay", replay_output.lower())
        self.assertNotIn("Яблоки", replay_output)
        self.assertEqual(protocol.step(ACK), [])

    def test_udp_sync_replay_and_busy_traces(self):
        protocol = self.udp()
        calls = []
        execute = self.scale.execute

        def counting_execute(command, request, **kwargs):
            calls.append(command)
            return execute(command, request, **kwargs)

        self.scale.execute = counting_execute
        packet = b"\x03\x05\x184321"
        with self.assertLogs(level="INFO") as initial:
            response = protocol.reply(packet, HOST)
        initial_output = "\n".join(initial.output)
        self.assertEqual(response, b"\x03\x02\x18\0")
        self.assertEqual(calls, [0x18])
        self.assert_result_log(
            initial_output,
            source=self.UDP_SOURCE,
            number=1,
            command=0x18,
            result=0,
            request_bytes=len(packet) - 2,
            response_bytes=len(response) - 4,
        )

        with self.assertLogs(level="DEBUG") as replay:
            premature = protocol.reply(ENQ, HOST)
            protocol.transmitted(premature)
            busy = protocol.reply(ENQ, ("127.0.0.1", 9999))
            protocol.transmitted(busy)
            self.time += 1.0
            repeated = protocol.reply(ENQ, HOST)
            protocol.transmitted(repeated)
            self.assertIsNone(protocol.reply(ACK, HOST))
        replay_output = "\n".join(replay.output)
        self.assertEqual(premature, NAK)
        self.assertEqual(repeated, response)
        self.assertEqual(busy[0], BUSY)
        self.assertEqual(calls, [0x18])
        self.assertIn("UDP 127.0.0.1:2111 #1", replay_output)
        self.assertNotIn("#2", replay_output)
        self.assertIn("ENQ", replay_output)
        self.assertIn("ACK", replay_output)
        self.assertIn("NAK", replay_output)
        self.assertIn("replay", replay_output.lower())
        self.assertIn("BUSY", replay_output)
        self.assertIn("TX UDP 127.0.0.1:2111 #1 0x18", replay_output)
        self.assert_no_raw_frame(replay_output, packet)

    def test_udp_handshake_and_malformed_frame_traces(self):
        protocol = self.udp()
        bad = b"\x02\x06\x11"
        with self.assertLogs(level="DEBUG") as logs:
            ack = protocol.reply(ENQ, HOST)
            protocol.transmitted(ack)
            nak = protocol.reply(bad, HOST)
            protocol.transmitted(nak)
        self.assertEqual(ack, ACK)
        self.assertEqual(nak, NAK)
        output = "\n".join(logs.output)
        self.assertIn("ENQ", output)
        self.assertIn("TX UDP 127.0.0.1:2111 ACK", output)
        self.assertIn("TX UDP 127.0.0.1:2111 NAK", output)
        self.assertIn("NAK", output)
        self.assertIn("length", output.lower())
        self.assertNotIn("result 0", output)
        self.assert_no_raw_frame(output, bad)

    def test_serial_verbose_trace_logs_handshake_and_result(self):
        protocol = self.serial(name="COM1")
        body = b"\xfc"
        packet = serial_frame(body)
        with self.assertLogs(level="DEBUG") as logs:
            answer = self.serial_request(protocol, body)
        self.assertEqual(answer[2:4], b"\xfc\0")
        output = "\n".join(logs.output)
        self.assertIn("ENQ", output)
        self.assertIn("ACK", output)
        self.assertIn("RS-232C COM1 #1", output)
        self.assertNotIn("RS-232C COM1 #2", output)
        self.assert_result_log(
            output,
            source="RS-232C COM1",
            number=1,
            command=0xFC,
            result=0,
            request_bytes=len(packet) - 3,
            response_bytes=len(answer) - 5,
        )
        self.assert_no_raw_frame(output, packet)

    def test_serial_serve_logs_transmitted_handshake_and_result(self):
        packets = iter([serial_frame(b"\xfc"), b"", ENQ, b"", b""])
        written = []

        class FakePort:
            def __init__(self):
                self.baudrate = 9600
                self.in_waiting = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, size):
                try:
                    return next(packets)
                except StopIteration as error:
                    raise KeyboardInterrupt from error

            def write(self, data):
                written.append(data)
                return len(data)

            def flush(self):
                pass

        ticks = iter(range(1, 100))
        original = SerialProtocol

        def protocol_factory(scale, *, name=None, log_payload=False):
            return original(
                scale,
                clock=lambda: next(ticks),
                name=name,
                log_payload=log_payload,
            )

        with (
            mock.patch.object(
                serial_transport, "open_port", lambda *a, **k: FakePort()
            ),
            mock.patch.object(serial_transport, "sleep", lambda *a: None),
            mock.patch.object(serial_transport, "SerialProtocol", protocol_factory),
            self.assertLogs(level="DEBUG") as logs,
            self.assertRaises(KeyboardInterrupt),
        ):
            serve_serial("COM1", self.scale)
        output = "\n".join(logs.output)
        self.assertIn("TX RS-232C COM1 #1 ACK", output)
        self.assertIn("TX RS-232C COM1 #1 0xFC", output)
        self.assertIn("result 0", output)
        self.assertTrue(any(frame[:1] == b"\x02" for frame in written))
        self.assertTrue(any(frame == ACK for frame in written))
        self.assert_no_raw_frame(output, serial_frame(b"\xfc"))

    def test_serial_split_frame_uses_one_request_trace(self):
        protocol = self.serial(name="COM1")
        packet = serial_frame(b"\xfc")
        with self.assertLogs(level="DEBUG") as logs:
            self.assertEqual(protocol.step(packet[:3]), [])
            self.assertEqual(self.advance(protocol, 0.04), [])
            self.assertEqual(protocol.step(packet[3:]), [])
            self.assertEqual(self.advance(protocol, protocol.byte_wait + 0.001), [ACK])
            answer = self.ask_for_answer(protocol)
            self.assertEqual(protocol.step(ACK), [])
        self.assertEqual(answer[2:4], b"\xfc\0")
        output = "\n".join(logs.output)
        self.assertIn("RS-232C COM1 #1", output)
        self.assertNotIn("RS-232C COM1 #2", output)
        self.assert_result_log(
            output,
            source="RS-232C COM1",
            number=1,
            command=0xFC,
            result=0,
            request_bytes=len(packet) - 3,
            response_bytes=len(answer) - 5,
        )
        self.assert_no_raw_frame(output, packet)

    def test_serial_checksum_and_timeout_reasons(self):
        protocol = self.serial(name="COM1")
        good = serial_frame(b"\xfc")
        bad = good[:-1] + bytes((good[-1] ^ 0xFF,))
        with self.assertLogs(level="DEBUG") as checksum_logs:
            self.assertEqual(protocol.step(bad), [])
            self.assertEqual(self.advance(protocol, protocol.byte_wait + 0.001), [NAK])
        checksum_output = "\n".join(checksum_logs.output)
        self.assertIn("checksum", checksum_output.lower())
        self.assertIn("NAK", checksum_output)
        self.assert_no_raw_frame(checksum_output, bad)

        partial = b"\x02\x05"
        with self.assertLogs(level="DEBUG") as timeout_logs:
            self.assertEqual(protocol.step(partial), [])
            self.assertEqual(self.advance(protocol, protocol.byte_wait + 0.001), [NAK])
        timeout_output = "\n".join(timeout_logs.output)
        self.assertIn("timeout", timeout_output.lower())
        self.assertIn("NAK", timeout_output)
        self.assert_no_raw_frame(timeout_output, partial)


class PayloadLoggingTests(LoggingTestCase):
    UDP_SOURCE = "UDP 127.0.0.1:2111"

    def enable_messages(self):
        self.assertEqual(
            self.scale.execute(0xD5, command_body(0xD5, b"4321", b"\x01")),
            (0, b""),
        )

    def plu_request(self, plu, fields, password=b"4321"):
        return request(0x57, password + struct.pack("<H", plu) + fields)

    def message_request(self, number, line, text, password=b"4321"):
        return request(
            0x52,
            password + struct.pack("<HB", number, line) + message_text(text),
        )

    def test_payload_flag_is_independent_and_logs_at_info(self):
        fields = plu_fields("Яблоки", 12990)
        packet = self.plu_request(1, fields)

        disabled = self.udp()
        with self.assertLogs(level="INFO") as disabled_logs:
            response = disabled.reply(packet, HOST)
        disabled_output = "\n".join(disabled_logs.output)
        self.assertEqual(response[3], 0)
        self.assert_result_log(
            disabled_output,
            source=self.UDP_SOURCE,
            number=1,
            command=0x57,
            result=0,
            request_bytes=len(packet) - 2,
            response_bytes=len(response) - 4,
        )
        self.assertNotIn("Яблоки", disabled_output)
        self.assertNotIn("name=", disabled_output)

        enabled_scale = self.new_scale()
        enabled = self.udp(enabled_scale, log_payload=True)
        with self.assertLogs(level="INFO") as enabled_logs:
            response = enabled.reply(packet, HOST)
        enabled_output = "\n".join(enabled_logs.output)
        self.assertEqual(response[3], 0)
        self.assertIn("result 0 (", enabled_output)
        self.assert_field(enabled_output, "plu", 1)
        self.assert_field(enabled_output, "code", 1234)
        self.assert_field(enabled_output, "name", "Яблоки")
        self.assert_field(enabled_output, "price", 12990)

        verbose_scale = self.new_scale()
        verbose_only = self.udp(verbose_scale, log_payload=False)
        with self.assertLogs(level="DEBUG") as verbose_logs:
            response = verbose_only.reply(packet, HOST)
        verbose_output = "\n".join(verbose_logs.output)
        self.assertEqual(response[3], 0)
        self.assertIn("RX UDP 127.0.0.1:2111 #1 0x57", verbose_output)
        self.assertNotIn("Яблоки", verbose_output)
        self.assertNotIn("name=", verbose_output)

        both_scale = self.new_scale()
        payload_and_trace = self.udp(both_scale, log_payload=True)
        with self.assertLogs(level="DEBUG") as both_logs:
            ack = payload_and_trace.reply(ENQ, HOST)
            payload_and_trace.transmitted(ack)
            response = payload_and_trace.reply(packet, HOST)
        both_output = "\n".join(both_logs.output)
        self.assertEqual(ack, ACK)
        self.assertEqual(response[3], 0)
        self.assertIn("ENQ", both_output)
        self.assertIn("TX UDP 127.0.0.1:2111 ACK", both_output)
        self.assert_field(both_output, "name", "Яблоки")
        self.assertIn("UDP 127.0.0.1:2111 #1", both_output)

    def test_plu_and_message_fields_are_logged_at_info(self):
        self.enable_messages()
        self.assertEqual(self.scale.execute(0x8D, b"\x8d4321\x01"), (0, b""))
        group = (18 << 11) | (12 << 7) | 26
        fields = plu_fields(
            "Яблоки", 12990, code=1234, message=1, tare=200, group=group
        )
        protocol = self.udp(log_payload=True)
        plu_packet = self.plu_request(1, fields)
        message_packet = self.message_request(1, 1, "Состав")
        with self.assertLogs(level="INFO") as logs:
            plu_response = protocol.reply(plu_packet, HOST)
            message_response = protocol.reply(message_packet, HOST)
        self.assertEqual(plu_response[3], 0)
        self.assertEqual(message_response[3], 0)
        output = "\n".join(logs.output)
        self.assert_field(output, "plu", 1)
        self.assert_field(output, "code", 1234)
        self.assert_field(output, "name", "Яблоки")
        self.assert_field(output, "price", 12990)
        self.assert_field(output, "message", 1)
        self.assert_field(output, "tare", 200)
        self.assertIn("production_date=18.12.2026", output)
        self.assert_field(output, "number", 1)
        self.assert_field(output, "line", 1)
        self.assert_field(output, "text", "Состав")
        self.assertIn("result 0 (", output)
        self.assert_no_raw_frame(output, plu_packet, message_packet)

    def test_rejected_plu_and_message_payloads_are_logged(self):
        self.enable_messages()
        protocol = self.udp(log_payload=True)
        fields = plu_fields("Брак", 500, code=0, message=1)
        plu_packet = self.plu_request(2, fields)
        message_packet = self.message_request(1, 5, "Ошибка")
        with self.assertLogs(level="INFO") as logs:
            plu_response = protocol.reply(plu_packet, HOST)
            message_response = protocol.reply(message_packet, HOST)
        self.assertEqual(plu_response[3], 130)
        self.assertEqual(message_response[3], 129)
        output = "\n".join(logs.output)
        self.assert_field(output, "plu", 2)
        self.assert_field(output, "code", 0)
        self.assert_field(output, "name", "Брак")
        self.assert_field(output, "price", 500)
        self.assert_field(output, "message", 1)
        self.assertIn("result 130 (", output)
        self.assert_field(output, "number", 1)
        self.assert_field(output, "line", 5)
        self.assert_field(output, "text", "Ошибка")
        self.assertIn("result 129 (", output)
        self.assertNotIn("4321", output)
        self.assert_no_raw_frame(output, plu_packet, message_packet)

    def test_broadcast_logs_escaped_message_and_has_no_reply(self):
        self.enable_messages()
        protocol = self.udp(log_payload=True)
        protocol.reply(request(0x0A, b"4321"), HOST)
        packet = self.message_request(1, 1, "Состав\nСтрока", password=b"5678")
        with self.assertLogs(level="INFO") as logs:
            response = protocol.reply(packet, HOST, broadcast=True)
        self.assertIsNone(response)
        self.assertEqual(self.scale.broadcast_success, 1)
        output = "\n".join(logs.output)
        self.assertIn("UDP 127.0.0.1:2111 broadcast #2", output)
        self.assertIn(r"text='Состав\nСтрока'", output)
        self.assertIn("broadcast has no reply", output)
        self.assertNotIn("5678", output)

    def test_batch_partial_plu_and_message_payloads_are_logged(self):
        self.enable_messages()
        protocol = self.udp(log_payload=True)
        valid_plu = struct.pack("<H", 1) + plu_fields(
            "Яблоки", 12990, code=1234, message=1
        )
        invalid_plu = struct.pack("<H", 2) + plu_fields("Брак", 500, code=0, message=1)
        later_plu = struct.pack("<H", 3) + plu_fields(
            "Груши", 800, code=5678, message=1
        )
        plu_packet = batch_packet(0x55, b"4321", valid_plu, invalid_plu, later_plu)
        first_message = struct.pack("<HB", 1, 1) + message_text("Первая")
        invalid_message = struct.pack("<HB", 1, 5) + message_text("Ошибка")
        later_message = struct.pack("<HB", 2, 1) + message_text("Третья")
        message_packet = batch_packet(
            0x59, b"4321", first_message, invalid_message, later_message
        )
        with self.assertLogs(level="INFO") as logs:
            plu_response = protocol.reply(plu_packet, HOST)
            message_response = protocol.reply(message_packet, HOST)
        self.assertEqual(plu_response[3:], bytes((130,)) + struct.pack("<H", 2))
        self.assertEqual(message_response[3:], bytes((129,)) + struct.pack("<HB", 1, 5))
        output = "\n".join(logs.output)
        self.assert_field(output, "plu", 1)
        self.assert_field(output, "code", 1234)
        self.assert_field(output, "name", "Яблоки")
        self.assert_field(output, "price", 12990)
        self.assert_field(output, "plu", 2)
        self.assert_field(output, "code", 0)
        self.assert_field(output, "name", "Брак")
        self.assert_field(output, "price", 500)
        self.assertIn("result 130 (", output)
        self.assert_field(output, "number", 1)
        self.assert_field(output, "line", 1)
        self.assert_field(output, "text", "Первая")
        self.assert_field(output, "line", 5)
        self.assert_field(output, "text", "Ошибка")
        self.assertIn("result 129 (", output)
        self.assertEqual(
            output.count("3 received, 1 saved, record 2 rejected, 1 not processed"),
            2,
        )
        self.assertIn("UDP 127.0.0.1:2111 #1", output)
        self.assertIn("UDP 127.0.0.1:2111 #2", output)
        self.assertNotIn("4321", output)
        self.assert_no_raw_frame(output, plu_packet, message_packet)

    def test_password_current_new_and_raw_frames_are_never_logged(self):
        protocol = self.udp(log_payload=True)
        first_plu = self.plu_request(1, plu_fields("Яблоки", 12990))
        key_packet = request(0x08, b"8765\x30")
        change_packet = request(0x16, b"4321" + b"9876")
        second_plu = self.plu_request(
            3, plu_fields("Груши", 800, code=5678), password=b"9876"
        )
        with self.assertLogs(level="INFO") as logs:
            first_response = protocol.reply(first_plu, HOST)
            key_response = protocol.reply(key_packet, HOST)
            change_response = protocol.reply(change_packet, HOST)
            second_response = protocol.reply(second_plu, HOST)
        self.assertEqual(first_response[3], 0)
        self.assertNotEqual(key_response[3], 122)
        self.assertEqual(change_response[3], 0)
        self.assertEqual(second_response[3], 0)
        output = "\n".join(logs.output)
        self.assert_field(output, "name", "Яблоки")
        self.assert_field(output, "name", "Груши")
        self.assertIn("redacted", output)
        for secret in ("4321", "8765", "9876"):
            self.assertNotIn(secret, output)
        self.assertNotRegex(output, r"(?i)\b(?:password|special_password|current|new)=")
        self.assert_no_raw_frame(
            output, first_plu, key_packet, change_packet, second_plu
        )

    def test_serial_payload_uses_named_source_and_lengths(self):
        protocol = self.serial(name="COM9", log_payload=True)
        body = command_body(
            0x57,
            b"4321",
            struct.pack("<H", 1) + plu_fields("Яблоки", 12990),
        )
        packet = serial_frame(body)
        with self.assertLogs(level="INFO") as logs:
            answer = self.serial_request(protocol, body)
        self.assertEqual(answer[2:4], b"\x57\0")
        output = "\n".join(logs.output)
        self.assert_field(output, "plu", 1)
        self.assert_field(output, "code", 1234)
        self.assert_field(output, "name", "Яблоки")
        self.assert_field(output, "price", 12990)
        self.assert_result_log(
            output,
            source="RS-232C COM9",
            number=1,
            command=0x57,
            result=0,
            request_bytes=len(packet) - 3,
            response_bytes=len(answer) - 5,
        )
        self.assertNotIn("4321", output)
        self.assert_no_raw_frame(output, packet)


class CliLoggingTests(unittest.TestCase):
    def test_help_lists_verbose_and_log_payload_flags(self):
        completed = subprocess.run(
            [sys.executable, "-m", "shtrih_print_emulator", "--help"],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--verbose", completed.stdout)
        self.assertIn("--log-payload", completed.stdout)

    def test_verbose_startup_log_has_millisecond_timestamps(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "shtrih_print_emulator",
                "--port",
                str(port),
                "--verbose",
                "--log-payload",
            ],
            cwd=Path(__file__).resolve().parents[1],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            stderr = process.stderr
            assert stderr is not None
            lines = Queue()

            def read_line():
                lines.put(stderr.readline())

            Thread(target=read_line, daemon=True).start()
            try:
                line = lines.get(timeout=10)
            except Empty:
                self.fail("emulator did not write a startup log line")
            self.assertRegex(line, r"\b\d{2}:\d{2}:\d{2}[.,]\d{3}\b")
            self.assertIn("emulator listening", line)
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()


if __name__ == "__main__":
    unittest.main()
