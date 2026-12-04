"""Ethernet framing and socket loop."""

import logging
import select
import socket
import struct
from contextlib import ExitStack
from time import monotonic

from .scale import BATCH_RECORDS
from .scanner import BarcodeScanner
from .wire import ACK, ENQ, NAK, STX

logger = logging.getLogger(__name__)

STE = 0x03
BUSY = 0x0B
ACK_TIMEOUT = 1.0
MAX_BROADCAST_DRAIN = 256
SYNC_COMMANDS = {
    0x08,
    0x16,
    0x18,
    0x19,
    0x30,
    0x31,
    0x32,
    0x37,
    0x40,
    0x41,
    0x42,
    0x44,
    0x45,
    0xE1,
    0xE2,
    0xE3,
}
BROADCAST_COMMANDS = {
    0x09,
    0x13,
    0x50,
    0x52,
    0x55,
    0x56,
    0x57,
    0x59,
    0x91,
    0x93,
    0x95,
    0x97,
    0x98,
    0xB1,
    0xC0,
    0xC1,
    0xC2,
}


class UdpProtocol:
    def __init__(self, scale, *, clock=monotonic):
        self.scale = scale
        self.clock = clock
        self.sync_owner = None
        self.sync_response = None
        self.ack_deadline = None

    def reply(self, packet, sender, *, broadcast=False):
        if broadcast:
            self.receive_broadcast(packet)
            return None
        if (owner := self.sync_owner) is not None:
            return self.sync_reply(packet, sender, owner)
        if packet == ENQ:
            logger.debug("ENQ → ACK")
            return ACK
        if len(packet) < 3 or packet[0] not in (STX, STE):
            return NAK
        prefix, length, command = packet[:3]
        expected_length = 0xFF if command in BATCH_RECORDS else len(packet) - 2
        if length != expected_length:
            logger.warning("Unsupported or malformed UDP frame (%d bytes)", len(packet))
            return NAK
        if prefix == STE and (
            command not in SYNC_COMMANDS or self.scale.broadcast_enabled
        ):
            return NAK

        error, data = self.scale.execute(command, packet[2:])
        body = bytes((command, error)) + data
        response = bytes((prefix, len(body))) + body
        logger.info(
            "Command 0x%02X: result %d (%d data bytes)", command, error, len(data)
        )
        if prefix == STE:
            self.sync_owner = sender
            self.sync_response = response
            self.ack_deadline = self.clock() + ACK_TIMEOUT
        return response

    def receive_broadcast(self, packet):
        if not self.scale.broadcast_enabled or self.sync_owner is not None:
            return
        if len(packet) < 3 or packet[0] != STX or packet[2] not in BROADCAST_COMMANDS:
            return
        command = packet[2]
        expected_length = 0xFF if command in BATCH_RECORDS else len(packet) - 2
        if packet[1] != expected_length:
            return
        error, _ = self.scale.execute(command, packet[2:], broadcast=True)
        self.scale.broadcast_received = (self.scale.broadcast_received + 1) & 0xFFFF
        if not error:
            self.scale.broadcast_success = (self.scale.broadcast_success + 1) & 0xFFFF
        logger.info("Broadcast command 0x%02X: result %d", command, error)

    def sync_reply(self, packet, sender, owner):
        if sender != owner:
            address, port = owner
            first, second, third, fourth = socket.inet_aton(address)
            return struct.pack("<5BH", BUSY, second, first, fourth, third, port)
        if self.ack_deadline is not None and self.clock() >= self.ack_deadline:
            self.ack_deadline = None
        if self.ack_deadline is None:
            if packet == ENQ:
                self.ack_deadline = self.clock() + ACK_TIMEOUT
                return self.sync_response
            return NAK
        if packet == ACK:
            self.sync_owner = self.sync_response = self.ack_deadline = None
            return None
        if packet == NAK:
            self.ack_deadline = None
            return None
        return NAK


def serve(
    host, port, scale, *, broadcast_address=None, console_inputs=None, scanner_port=None
):
    protocol = UdpProtocol(scale)
    scanner = (
        (scanner_port, BarcodeScanner(scale)) if scanner_port is not None else None
    )
    poll_interval = 0.1 if console_inputs is not None or scanner is not None else None
    with ExitStack() as stack:
        server = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        server.bind((host, port))
        logger.info(
            "ШТРИХ-ПРИНТ 4.5 emulator listening on %s:%d (UDP)", *server.getsockname()
        )
        listeners = [server]
        if broadcast_address is not None:
            broadcast = stack.enter_context(
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            )
            broadcast.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            broadcast.bind((broadcast_address, port))
            broadcast.setblocking(False)
            listeners.append(broadcast)
            logger.info("Listening for broadcast on %s:%d", broadcast_address, port)
        while True:
            ready, _, _ = select.select(listeners, [], [], poll_interval)
            scale.drain_console(console_inputs)
            if scanner is not None:
                source, decoder = scanner
                decoder.feed(source.read(min(source.in_waiting, 4096)))
            # Process queued broadcast commands before a unicast request for their counts.
            for listener in reversed(ready):
                is_broadcast = listener is not server
                for _ in range(MAX_BROADCAST_DRAIN if is_broadcast else 1):
                    try:
                        packet, sender = listener.recvfrom(65535)
                        response = protocol.reply(
                            packet, sender, broadcast=is_broadcast
                        )
                        if response is not None:
                            server.sendto(response, sender)
                    except (BlockingIOError, ConnectionResetError):
                        # The broadcast queue can empty; Windows may report late ICMP errors.
                        break
