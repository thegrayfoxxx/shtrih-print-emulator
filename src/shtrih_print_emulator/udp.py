"""Ethernet framing and socket loop."""

import logging
import select
import socket
import struct
from contextlib import ExitStack
from time import monotonic

from .exchange_log import execute_request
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
    def __init__(self, scale, *, clock=monotonic, log_payload=False):
        self.scale = scale
        self.clock = clock
        self.log_payload = log_payload
        self.request_number = 0
        self.tx_context = "UDP"
        self.sync_context = ""
        self.sync_owner = None
        self.sync_response = None
        self.ack_deadline = None

    def reply(self, packet, sender, *, broadcast=False):
        context = f"UDP {sender[0]}:{sender[1]}"
        self.tx_context = context
        if broadcast:
            self.receive_broadcast(packet, f"{context} broadcast")
            return None
        if (owner := self.sync_owner) is not None:
            return self.sync_reply(packet, sender, owner, context)
        if packet == ENQ:
            logger.debug("RX %s ENQ: ready", context)
            return ACK
        if len(packet) < 3 or packet[0] not in (STX, STE):
            logger.debug(
                "RX %s: NAK, invalid frame header (%d bytes)", context, len(packet)
            )
            return NAK
        prefix, length, command = packet[:3]
        expected_length = 0xFF if command in BATCH_RECORDS else len(packet) - 2
        if length != expected_length:
            logger.debug(
                "RX %s 0x%02X: NAK, invalid frame length: LEN=%d expected=%d (%d bytes)",
                context,
                command,
                length,
                expected_length,
                len(packet),
            )
            return NAK
        if prefix == STE and (
            command not in SYNC_COMMANDS or self.scale.broadcast_enabled
        ):
            logger.debug(
                "RX %s 0x%02X: NAK, synchronized mode unavailable", context, command
            )
            return NAK

        self.request_number += 1
        context = f"{context} #{self.request_number}"
        self.tx_context = context
        error, data = execute_request(
            self.scale, context, packet[2:], log_payload=self.log_payload
        )
        body = bytes((command, error)) + data
        response = bytes((prefix, len(body))) + body
        if prefix == STE:
            self.sync_context = context
            self.sync_owner = sender
            self.sync_response = response
            self.ack_deadline = self.clock() + ACK_TIMEOUT
            logger.debug("%s: waiting for ACK", context)
        return response

    def receive_broadcast(self, packet, context="UDP broadcast"):
        if not self.scale.broadcast_enabled or self.sync_owner is not None:
            logger.debug(
                "RX %s: ignored, broadcast unavailable (%d bytes)", context, len(packet)
            )
            return
        if len(packet) < 3 or packet[0] != STX or packet[2] not in BROADCAST_COMMANDS:
            logger.debug(
                "RX %s: ignored, unsupported broadcast frame (%d bytes)",
                context,
                len(packet),
            )
            return
        command = packet[2]
        expected_length = 0xFF if command in BATCH_RECORDS else len(packet) - 2
        if packet[1] != expected_length:
            logger.debug(
                "RX %s 0x%02X: ignored, invalid frame length", context, command
            )
            return
        self.request_number += 1
        error, _ = execute_request(
            self.scale,
            f"{context} #{self.request_number}",
            packet[2:],
            log_payload=self.log_payload,
            broadcast=True,
        )
        self.scale.broadcast_received = (self.scale.broadcast_received + 1) & 0xFFFF
        if not error:
            self.scale.broadcast_success = (self.scale.broadcast_success + 1) & 0xFFFF

    def sync_reply(self, packet, sender, owner, context):
        if sender != owner:
            logger.debug("RX %s: BUSY, waiting on %s", context, self.sync_context)
            address, port = owner
            first, second, third, fourth = socket.inet_aton(address)
            return struct.pack("<5BH", BUSY, second, first, fourth, third, port)
        self.tx_context = self.sync_context
        self.expire_ack()
        if self.ack_deadline is None:
            if packet == ENQ:
                logger.debug("RX %s ENQ: replay cached response", self.sync_context)
                self.ack_deadline = self.clock() + ACK_TIMEOUT
                return self.sync_response
            logger.debug("RX %s: NAK, waiting for ENQ", self.sync_context)
            return NAK
        if packet == ACK:
            logger.debug("RX %s ACK: response confirmed", self.sync_context)
            self.sync_owner = self.sync_response = self.ack_deadline = None
            self.sync_context = ""
            return None
        if packet == NAK:
            logger.debug("RX %s NAK: retaining response for replay", self.sync_context)
            self.ack_deadline = None
            return None
        logger.debug("RX %s: NAK, waiting for ACK or NAK", self.sync_context)
        return NAK

    def expire_ack(self):
        if self.ack_deadline is not None and self.clock() >= self.ack_deadline:
            logger.debug("%s: ACK timeout, retaining response", self.sync_context)
            self.ack_deadline = None

    def transmitted(self, response):
        if response == ACK:
            logger.debug("TX %s ACK", self.tx_context)
        elif response == NAK:
            logger.debug("TX %s NAK", self.tx_context)
        elif response[0] == BUSY:
            logger.debug("TX %s BUSY", self.tx_context)
        else:
            logger.debug(
                "TX %s 0x%02X: result %d (%d frame bytes)",
                self.tx_context,
                response[2],
                response[3],
                len(response),
            )


def serve(
    host,
    port,
    scale,
    *,
    broadcast_address=None,
    console_inputs=None,
    scanner_port=None,
    log_payload=False,
):
    protocol = UdpProtocol(scale, log_payload=log_payload)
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
            timeout = poll_interval
            if protocol.ack_deadline is not None:
                ack_wait = max(0.0, protocol.ack_deadline - protocol.clock())
                timeout = ack_wait if timeout is None else min(timeout, ack_wait)
            ready, _, _ = select.select(listeners, [], [], timeout)
            protocol.expire_ack()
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
                            protocol.transmitted(response)
                    except BlockingIOError:
                        # The nonblocking broadcast queue can empty.
                        break
                    except ConnectionResetError:
                        # Windows may report late ICMP errors.
                        logger.debug("UDP: socket reported a connection reset")
                        break
