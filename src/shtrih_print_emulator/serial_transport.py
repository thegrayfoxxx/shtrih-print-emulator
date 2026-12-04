"""RS-232C transport: framed commands, byte deadlines and response replay."""

import logging
from collections import deque
from functools import reduce
from operator import xor
from time import monotonic, sleep

from .scale import BATCH_RECORDS
from .wire import ACK, BAUD_RATES, ENQ, NAK, STX

logger = logging.getLogger(__name__)


def serial_frame(body, *, variable=False):
    length = 0xFF if variable else len(body)
    frame = bytes((length,)) + body
    return bytes((STX,)) + frame + bytes((reduce(xor, frame, 0),))


class SerialProtocol:
    def __init__(self, scale, *, clock=monotonic):
        self.scale = scale
        self.clock = clock
        self.settings = scale.exchange_settings()
        self.frame = bytearray()
        self.frame_deadline = None
        self.controls = deque()
        self.response = None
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
        now = self.clock()
        output = []
        if (
            self.frame
            and self.frame_deadline is not None
            and now >= self.frame_deadline
        ):
            self.frame.clear()
            output.append(NAK)
        if self.ack_deadline is not None and now >= self.ack_deadline:
            self.ack_deadline = None
        for value in received:
            self.receive_byte(value, now)
        while self.controls and self.controls[0][0] <= now:
            _, control = self.controls.popleft()
            output.append(control)
        if self.probe_due is not None and self.probe_due <= now:
            output.append(ACK)
            self.probe_due = None
            self.response_due = now + 2 * self.byte_wait
        if self.response_due is not None and self.response_due <= now:
            self.response_due = None
            self.ack_deadline = now + 2 * self.byte_wait
            output.append(self.response)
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
                self.controls.append((now + self.byte_wait, NAK))
            elif self.probe_due is None and self.response_due is None:
                self.probe_due = now + self.byte_wait
                self.ack_deadline = None
            return
        if value == ACK[0]:
            if self.ack_deadline is not None:
                self.ack_deadline = None
                self.response = None
                self.settings = self.scale.exchange_settings()
            return
        if value == NAK[0]:
            self.ack_deadline = None
            return
        self.controls.append((now + self.byte_wait, NAK))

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
        if (
            len(frame) < 4
            or reduce(xor, frame[1:], 0) != 0
            or self.response is not None
        ):
            self.controls.append((due, NAK))
            return
        self.controls.append((due, ACK))
        command = frame[2]
        error, data = self.scale.execute(command, frame[2:-1], serial=True)
        self.response = serial_frame(bytes((command, error)) + data)
        logger.info(
            "RS-232C command 0x%02X: result %d (%d data bytes)",
            command,
            error,
            len(data),
        )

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


def serve_serial(name, scale, *, console_inputs=None):
    protocol = SerialProtocol(scale)
    with open_port(name, protocol.baud) as port:
        logger.info(
            "ШТРИХ-ПРИНТ 4.5 emulator listening on %s at %d baud (RS-232C)",
            name,
            port.baudrate,
        )
        while True:
            scale.drain_console(console_inputs)
            output = protocol.step(port.read(port.in_waiting or 1))
            if port.baudrate != protocol.baud:
                port.baudrate = protocol.baud
                logger.info("RS-232C exchange changed to %d baud", port.baudrate)
            for transmission in output:
                port.write(transmission)
                if transmission[0] == STX:
                    port.flush()
                    protocol.response_transmitted()
            sleep(0.005)
