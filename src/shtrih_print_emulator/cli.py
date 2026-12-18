"""SHTRIH-PRINT 4.5 UDP and RS-232C emulator."""

import argparse
import logging
import sqlite3
import sys
from contextlib import closing
from queue import SimpleQueue
from threading import Thread

from .catalog import LAYOUTS
from .label_png import PngRenderer
from .printer import PRINTER_FAULTS
from .profiles import PROFILES
from .scale import Scale
from .serial_transport import open_port, serve_serial
from .udp import serve
from .wire import BAUD_RATES

logger = logging.getLogger(__name__)


def read_console(inputs):
    logger.info(
        "Console: mass GRAMS [stable|unstable], key HEX, display, printer STATE"
    )
    with open(sys.stdin.fileno(), "rb", buffering=0, closefd=False) as console:
        for line in console:
            fields = line.lower().split()
            if not fields:
                continue
            try:
                if fields[0] == b"mass" and len(fields) in (2, 3):
                    grams = int(fields[1])
                    stability = fields[2] if len(fields) == 3 else b"stable"
                    if grams < 0 or stability not in (b"stable", b"unstable"):
                        raise ValueError
                    inputs.put(("mass", (grams, stability == b"stable")))
                elif fields[0] == b"key" and len(fields) == 2:
                    key = int(fields[1], 16)
                    if not 0 <= key <= 255:
                        raise ValueError
                    inputs.put(("key", key))
                elif fields == [b"display"]:
                    inputs.put(("display", None))
                elif fields[0] == b"printer" and len(fields) == 2:
                    fault = fields[1].decode("ascii")
                    if fault not in PRINTER_FAULTS:
                        raise ValueError
                    inputs.put(("printer", fault))
                else:
                    raise ValueError
            except ValueError:
                logger.warning(
                    "Use: mass GRAMS [stable|unstable], key HEX, display, printer STATE (%s)",
                    ", ".join(sorted(PRINTER_FAULTS)),
                )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="IPv4 address to bind")
    parser.add_argument("--port", type=int, default=1111, help="UDP port to bind")
    serial_ports = parser.add_mutually_exclusive_group()
    serial_ports.add_argument(
        "--serial-port",
        help="Use this COM port or TTY instead of UDP (requires pyserial)",
    )
    serial_ports.add_argument(
        "--scanner-port", help="Separate COM port or TTY for a scanner in UDP mode"
    )
    parser.add_argument("--scanner-baud", type=int, choices=BAUD_RATES, default=9600)
    parser.add_argument("--scanner-stop-bits", type=int, choices=(1, 2), default=1)
    parser.add_argument(
        "--password", default="0030", help="Four-digit emulator password"
    )
    parser.add_argument(
        "--special-password",
        default="0000",
        help="Four ASCII characters for protected commands",
    )
    parser.add_argument(
        "--serial-number", type=int, default=1, help="Virtual scale serial number"
    )
    parser.add_argument(
        "--model", choices=PROFILES, default="standard", help="Scale construction"
    )
    parser.add_argument(
        "--pack-max-kg",
        type=int,
        choices=(3, 6, 15, 30, 60, 150, 300),
        help="Capacity of the platform attached to --model pack110",
    )
    parser.add_argument(
        "--database",
        default=":memory:",
        help="SQLite catalog file (default: in memory)",
    )
    parser.add_argument(
        "--layout",
        type=int,
        choices=range(len(LAYOUTS)),
        help="Set the catalog layout at startup (changing it requires an empty catalog)",
    )
    parser.add_argument(
        "--ignore-plu-message",
        action="store_true",
        help="In layout 0, save incoming PLUs without their message references",
    )
    parser.add_argument(
        "--broadcast-address", help="IPv4 broadcast address to bind (Linux only)"
    )
    parser.add_argument(
        "--mass", type=int, default=0, help="Initial virtual mass in grams"
    )
    parser.add_argument(
        "--console",
        action="store_true",
        help="Read virtual platform and keyboard commands",
    )
    parser.add_argument(
        "--labels-dir", help="Write printed labels as PNG files (requires Pillow)"
    )
    parser.add_argument("--label-font", help="TrueType font for PNG output")
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Log polling, handshakes, retries and framing diagnostics",
    )
    parser.add_argument(
        "--log-payload",
        action="store_true",
        help="Log decoded request fields (including product and message text, excluding passwords)",
    )
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if (
        len(args.password) != 4
        or not args.password.isascii()
        or not args.password.isdecimal()
    ):
        parser.error("--password must consist of four ASCII digits")
    if len(args.special_password) != 4 or not args.special_password.isascii():
        parser.error("--special-password must consist of four ASCII characters")
    if not 0 <= args.serial_number <= 65535:
        parser.error("--serial-number must be between 0 and 65535")
    if args.mass < 0:
        parser.error("--mass must be nonnegative")
    if args.pack_max_kg is not None and args.model != "pack110":
        parser.error("--pack-max-kg requires --model pack110")
    if args.label_font and not args.labels_dir:
        parser.error("--label-font requires --labels-dir")
    if args.broadcast_address:
        if args.serial_port:
            parser.error("--broadcast-address cannot be used with --serial-port")
        if not sys.platform.startswith("linux"):
            parser.error("--broadcast-address currently requires Linux")
        if args.host in ("", "0.0.0.0", args.broadcast_address):
            parser.error("--broadcast-address requires a distinct unicast --host")

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s: %(message)s",
    )
    renderer = None
    if args.labels_dir:
        try:
            renderer = PngRenderer(args.labels_dir, args.label_font)
        except (ValueError, OSError) as error:
            parser.error(str(error))
    try:
        scale = Scale(
            args.password,
            database=args.database,
            serial_number=args.serial_number,
            special_password=args.special_password,
            renderer=renderer,
            model=args.model,
            pack_max_kg=args.pack_max_kg,
            ignore_plu_message=args.ignore_plu_message,
        )
        with closing(scale):
            if args.layout is not None:
                if not scale.catalog.set_layout_if_empty(args.layout):
                    current = scale.catalog.get_setting("layout")
                    if current != args.layout:
                        raise ValueError(
                            f"Cannot apply --layout {args.layout}: the database is not "
                            f"empty and uses layout {current}"
                        )
                logger.info("Catalog layout: %d", args.layout)
            scale.set_mass(args.mass)
            console_inputs = None
            if args.console:
                console_inputs = SimpleQueue()
                Thread(target=read_console, args=(console_inputs,), daemon=True).start()
            if args.serial_port:
                serve_serial(
                    args.serial_port,
                    scale,
                    console_inputs=console_inputs,
                    log_payload=args.log_payload,
                )
            elif args.scanner_port:
                with open_port(
                    args.scanner_port,
                    args.scanner_baud,
                    stop_bits=args.scanner_stop_bits,
                ) as scanner:
                    logger.info(
                        "Barcode scanner listening on %s at %d baud",
                        args.scanner_port,
                        args.scanner_baud,
                    )
                    serve(
                        args.host,
                        args.port,
                        scale,
                        broadcast_address=args.broadcast_address,
                        console_inputs=console_inputs,
                        scanner_port=scanner,
                        log_payload=args.log_payload,
                    )
            else:
                serve(
                    args.host,
                    args.port,
                    scale,
                    broadcast_address=args.broadcast_address,
                    console_inputs=console_inputs,
                    log_payload=args.log_payload,
                )
    except KeyboardInterrupt:
        logger.info("Emulator stopped")
    except OSError as error:
        logger.error("Transport error: %s", error)
        parser.exit(1)
    except ValueError as error:
        logger.error("%s", error)
        parser.exit(1)
    except sqlite3.Error as error:
        logger.error("Catalog error: %s", error)
        parser.exit(1)
