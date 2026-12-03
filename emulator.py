"""ШТРИХ-ПРИНТ 4.5 UDP emulator for the vendor's driver test utility."""

import argparse
from contextlib import closing
import logging
import sqlite3
import sys

from scale import Scale
from udp import serve


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="IPv4 address to bind")
    parser.add_argument("--port", type=int, default=1111, help="UDP port to bind")
    parser.add_argument("--password", default="0030", help="Four-digit emulator password")
    parser.add_argument("--serial-number", type=int, default=1, help="Virtual scale serial number")
    parser.add_argument("--database", default=":memory:", help="SQLite catalog file (default: in memory)")
    parser.add_argument("--broadcast-address", help="IPv4 broadcast address to bind (Linux only)")
    parser.add_argument("--verbose", action="store_true", help="Also log readiness probes and PLU details")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if len(args.password) != 4 or not args.password.isascii() or not args.password.isdecimal():
        parser.error("--password must consist of four ASCII digits")
    if not 0 <= args.serial_number <= 65535:
        parser.error("--serial-number must be between 0 and 65535")
    if args.broadcast_address:
        if not sys.platform.startswith("linux"):
            parser.error("--broadcast-address currently requires Linux")
        if args.host in ("", "0.0.0.0", args.broadcast_address):
            parser.error("--broadcast-address requires a distinct unicast --host")

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s: %(message)s")
    try:
        with closing(Scale(args.password, database=args.database, serial_number=args.serial_number)) as scale:
            serve(args.host, args.port, scale, broadcast_address=args.broadcast_address)
    except KeyboardInterrupt:
        logging.info("Emulator stopped")
    except OSError as error:
        parser.exit(1, f"UDP error: {error}\n")
    except sqlite3.Error as error:
        parser.exit(1, f"Catalog error: {error}\n")


if __name__ == "__main__":
    main()
