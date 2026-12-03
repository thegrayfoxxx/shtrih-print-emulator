"""Control bytes shared by the device transports."""

STX = 0x02
ENQ = b"\x05"
ACK = b"\x06"
NAK = b"\x15"
BAUD_RATES = (2400, 4800, 9600, 19200, 38400, 57600, 115200)
