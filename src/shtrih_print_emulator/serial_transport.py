"""RS-232C transport: framed commands, byte deadlines and response replay."""

import logging
from collections import deque
from functools import reduce
from operator import xor
from time import monotonic, sleep

from .exchange_log import execute_request
from .scale import BATCH_RECORDS
from .wire import ACK, BAUD_RATES, ENQ, NAK, STX

logger = logging.getLogger(__name__)


def serial_frame(body, *, variable=False):
    length = 0xFF if variable else len(body)
    frame = bytes((length,)) + body
    return bytes((STX,)) + frame + bytes((reduce(xor, frame, 0),))


class SerialProtocol:
    def __init__(self, scale, *, clock=monotonic, name=None, log_payload=False):
        self.scale = scale
        self.clock = clock
        self.source = "RS-232C" if name is None else f"RS-232C {name}"
        self.log_payload = log_payload
        self.request_number = 0
        self.settings = scale.exchange_settings()
        self.frame = bytearray()
        self.frame_deadline = None
        self.controls = deque()
        self.response = None
        self.response_context = self.source
        self.response_sent = False
        self.probe_due = None
        self.response_due = None
        self.ack_deadline = None

    @property
    def baud(self):
        return BAUD_RATES[self.settings[0]]

    @property
    def byte_wait(self):
        return (self.settings[1] or 256) / 1000

    def step(self, received=b""):
        """Consume bytes and return the transmissions whose delays have elapsed."""
        return [data for data, _ in self.transmissions(received)]

    def transmissions(self, received=b""):
        """Return ready transmissions with their log context."""
        now = self.clock()
        output = []
        if (
            self.frame
            and self.frame_deadline is not None
            and now >= self.frame_deadline
        ):
            logger.debug(
                "RX %s: NAK, inter-byte timeout after %d frame bytes",
                self.source,
                len(self.frame),
            )
            self.frame.clear()
            output.append((NAK, self.source))
        if self.ack_deadline is not None and now >= self.ack_deadline:
            logger.debug("%s: ACK timeout, retaining response", self.response_context)
            self.ack_deadline = None
        for value in received:
            self.receive_byte(value, now)
        while self.controls and self.controls[0][0] <= now:
            _, control, context = self.controls.popleft()
            output.append((control, context))
        if self.probe_due is not None and self.probe_due <= now:
            output.append((ACK, self.response_context))
            self.probe_due = None
            self.response_due = now + 2 * self.byte_wait
        if self.response_due is not None and self.response_due <= now:
            self.response_due = None
            self.ack_deadline = now + 2 * self.byte_wait
            output.append((self.response, self.response_context))
            self.response_sent = True
        return output

    def receive_byte(self, value, now):
        if self.frame:
            self.frame.append(value)
            self.frame_deadline = now + self.byte_wait
            size = self.frame_size()
            if size is not None and len(self.frame) >= size:
                self.finish_frame(now)
            return
        if value == STX:
            self.frame.append(value)
            self.frame_deadline = now + self.byte_wait
            return
        if value == ENQ[0]:
            if self.response is None:
                logger.debug("RX %s ENQ: NAK, no pending response", self.source)
                self.controls.append((now + self.byte_wait, NAK, self.source))
            elif self.probe_due is None and self.response_due is None:
                logger.debug(
                    "RX %s ENQ: %s",
                    self.response_context,
                    "replay cached response" if self.response_sent else "send response",
                )
                self.probe_due = now + self.byte_wait
                self.ack_deadline = None
            else:
                logger.debug(
                    "RX %s ENQ: response already scheduled", self.response_context
                )
            return
        if value == ACK[0]:
            if self.ack_deadline is not None:
                logger.debug("RX %s ACK: response confirmed", self.response_context)
                self.ack_deadline = None
                self.response = None
                self.settings = self.scale.exchange_settings()
            else:
                logger.debug(
                    "RX %s ACK: no response awaiting confirmation", self.source
                )
            return
        if value == NAK[0]:
            if self.response is not None:
                logger.debug(
                    "RX %s NAK: retaining response for replay", self.response_context
                )
            else:
                logger.debug("RX %s NAK: no pending response", self.source)
            self.ack_deadline = None
            return
        logger.debug("RX %s: NAK, unexpected byte outside frame", self.source)
        self.controls.append((now + self.byte_wait, NAK, self.source))

    def frame_size(self):
        length = self.frame[1]
        if length == 0:
            return 2
        if length != 0xFF:
            return length + 3
        if len(self.frame) < 3:
            return None
        if self.frame[2] not in BATCH_RECORDS:
            return length + 3
        if len(self.frame) < 8:
            return None
        record_width, _ = BATCH_RECORDS[self.frame[2]]
        return 9 + record_width * self.frame[7]

    def finish_frame(self, now):
        frame = bytes(self.frame)
        self.frame.clear()
        due = now + self.byte_wait
        reason = None
        if len(frame) < 4:
            reason = "invalid frame length"
        elif reduce(xor, frame[1:], 0) != 0:
            reason = "invalid LRC checksum"
        elif self.response is not None:
            reason = f"previous response still pending ({self.response_context})"
        if reason is not None:
            logger.debug(
                "RX %s: NAK, %s (%d frame bytes)", self.source, reason, len(frame)
            )
            self.controls.append((due, NAK, self.source))
            return
        self.request_number += 1
        context = f"{self.source} #{self.request_number}"
        self.controls.append((due, ACK, context))
        command = frame[2]
        error, data = execute_request(
            self.scale, context, frame[2:-1], log_payload=self.log_payload, serial=True
        )
        self.response = serial_frame(bytes((command, error)) + data)
        self.response_context = context
        self.response_sent = False

    def response_transmitted(self):
        # A long response can still be in the operating system's transmit buffer.
        self.ack_deadline = self.clock() + 2 * self.byte_wait


def open_port(name, baud, *, stop_bits=1):
    try:
        import serial
    except ImportError as error:
        raise ValueError(
            "COM ports require pyserial (python -m pip install pyserial)"
        ) from error
    return serial.Serial(
        name,
        baudrate=baud,
        bytesize=serial.EIGHTBITS,
        parity=serial.PARITY_NONE,
        stopbits=stop_bits,
        timeout=0,
        write_timeout=2,
        xonxoff=False,
        rtscts=False,
        dsrdtr=False,
    )


def serve_serial(name, scale, *, console_inputs=None, log_payload=False):
    protocol = SerialProtocol(scale, name=name, log_payload=log_payload)
    with open_port(name, protocol.baud) as port:
        logger.info(
            "ШТРИХ-ПРИНТ 4.5 emulator listening on %s at %d baud (RS-232C)",
            name,
            port.baudrate,
        )
        while True:
            scale.drain_console(console_inputs)
            output = protocol.transmissions(port.read(port.in_waiting or 1))
            if port.baudrate != protocol.baud:
                port.baudrate = protocol.baud
                logger.info("RS-232C exchange changed to %d baud", port.baudrate)
            for transmission, context in output:
                written = port.write(transmission)
                if written != len(transmission):
                    logger.warning(
                        "TX %s: wrote %d of %d bytes",
                        context,
                        written,
                        len(transmission),
                    )
                elif transmission == ACK:
                    logger.debug("TX %s ACK", context)
                elif transmission == NAK:
                    logger.debug("TX %s NAK", context)
                else:
                    logger.debug(
                        "TX %s 0x%02X: result %d (%d frame bytes)",
                        context,
                        transmission[2],
                        transmission[3],
                        len(transmission),
                    )
                if transmission[0] == STX:
                    port.flush()
                    protocol.response_transmitted()
            sleep(0.005)
