"""Human-readable request fields for the opt-in payload log.

The request passed here is the device body, starting with the command byte and
including the four password bytes for commands that use a password.  Passwords
are deliberately never part of the description.
"""

import struct

from .display import DISPLAY_SETTINGS, PLU_TIMEOUTS
from .keyboard import KEYBOARD_SETTINGS
from .label_layout import (
    BASIC_POSITIONS,
    EXTRA_POSITIONS,
    FONT_FIELDS,
    INDEXED_TEXT_LIMITS,
    LAYOUT_WIDTHS,
    TEXT_WIDTHS,
    decode_text,
    positions,
)
from .printer import SETTINGS
from .scale import (
    BASIC_PRODUCT,
    BATCH_RECORDS,
    EXTENDED_PRODUCT,
    REQUEST_SIZES,
    unpack_group_date,
)
from .wire import BAUD_RATES

_SETTINGS_NAMES = SETTINGS | KEYBOARD_SETTINGS
_TEXT_MEANINGS = {
    0x90: "default product name",
    0x92: "totals label title",
    0x94: "shop name",
    0x99: "user text",
}

COMMAND_NAMES = {
    **{
        code: f"read {spec[0].replace('_', ' ')}"
        for code, spec in _SETTINGS_NAMES.items()
    },
    **{
        code + 1: f"set {spec[0].replace('_', ' ')}"
        for code, spec in _SETTINGS_NAMES.items()
    },
    **{code: f"read {name}" for code, name in _TEXT_MEANINGS.items()},
    **{code + 1: f"set {name}" for code, name in _TEXT_MEANINGS.items()},
    0x08: "emulate key",
    0x09: "lock/unlock keyboard",
    0x0A: "enable broadcast",
    0x0B: "end broadcast",
    0x11: "scale status",
    0x12: "current mode",
    0x13: "beep",
    0x14: "set serial exchange",
    0x15: "read serial exchange",
    0x16: "change administrator password",
    0x17: "restore configuration",
    0x18: "clear catalog",
    0x19: "clear sales totals",
    0x1A: "serial number",
    0x20: "decimal point",
    0x21: "set clock time",
    0x22: "set clock date",
    0x23: "time format",
    0x24: "date format",
    0x25: "logical scale number",
    0x27: "print mode",
    0x28: "autoprint threshold",
    0x29: "prepacking",
    0x2A: "sound",
    0x2B: "currency exchange rate",
    0x2C: "read PLU access",
    0x2F: "set PLU access",
    0x30: "zero",
    0x31: "weigh tare",
    0x32: "preset tare",
    0x33: "set price",
    0x34: "set quantity",
    0x35: "set product type",
    0x36: "enable currency equivalent",
    0x37: "select PLU",
    0x38: "fixed weight",
    0x39: "weight, price and cost",
    0x3A: "weighing state",
    0x40: "feed label",
    0x41: "print standard label",
    0x42: "print totals label",
    0x44: "print test label",
    0x45: "print sales report",
    0x4A: "printer status",
    0x50: "write basic PLU",
    0x51: "read basic PLU",
    0x52: "write message line",
    0x53: "read message line",
    0x54: "clear PLU",
    0x55: "write PLU batch",
    0x56: "set fast load mode",
    0x57: "write extended PLU",
    0x58: "read extended PLU",
    0x59: "write message batch",
    0x5A: "find PLU by item code",
    0x5B: "find first free PLU",
    0x60: "PLU sales totals",
    0x61: "overall sales totals",
    0x76: "read barcode prefixes",
    0x77: "set barcode prefix",
    0x78: "read print on add/select",
    0x79: "set print on add/select",
    0x8C: "read group code purpose",
    0x8D: "set group code purpose",
    0x8E: "read PLU timeout",
    0x8F: "set PLU timeout",
    0x96: "read advertising text",
    0x97: "set advertising text",
    0x98: "show urgent text",
    0xA0: "read basic layout",
    0xA1: "set basic layout",
    0xA2: "read extra layout",
    0xA3: "set extra layout",
    0xA4: "read label fonts",
    0xA5: "set label fonts",
    0xA6: "layout parameter A6h",
    0xA7: "field lengths",
    0xB0: "read shortcut",
    0xB1: "program shortcut",
    0xC0: "write image block",
    0xC1: "write display currency bitmap",
    0xC2: "write label currency bitmap",
    0xC3: "set image position",
    0xC4: "read image position",
    0xC5: "read image size",
    0xD0: "PLU capacity",
    0xD1: "message capacity",
    0xD2: "lines per message",
    0xD3: "read product name line count",
    0xD4: "set product name line count",
    0xD5: "set catalog layout",
    0xE0: "read summator",
    0xE1: "add to summator",
    0xE2: "undo summator",
    0xE3: "clear summator",
    0xFC: "device identification",
}

_HOTKEY_FUNCTIONS = {
    0x00: "set price",
    0x01: "select PLU",
    0x02: "select PLU by item code",
    0x03: "currency equivalent",
    0x0C: "barcode entry",
    0x0E: "PLU lookup",
    0x0F: "item code lookup",
    0x27: "print mode",
    0x29: "prepacking",
    0x47: "print offset",
    0x49: "print contrast",
    0x71: "label format",
    0x79: "print on add/select",
    0x7B: "print stock",
    0x7D: "label sensor",
    0x85: "reset after print",
    0x8B: "print on select",
    0xFF: "no function",
}


def command_name(command: int) -> str:
    """Return the protocol name for a command byte, or ``"command"``."""

    return COMMAND_NAMES.get(command, "command")


def describe_request(command: int, request: bytes, *, group_is_date=False) -> list[str]:
    """Return readable field descriptions for a request body.

    Each returned string is a self-contained fragment suitable for a log line.
    No password bytes or new-password bytes are ever included.  Unknown or
    malformed requests produce only command, length and expectation metadata.
    """

    try:
        return _describe(command, request, group_is_date)
    except (IndexError, ValueError, struct.error):
        return [_malformed(command, len(request))]


def _describe(code, data, group_is_date):
    # Command 16 carries the old password followed by the new one.
    if code == 0x16:
        return [f"{_label(code)}: redacted; request_bytes={len(data)}"]

    known = code in BATCH_RECORDS or code in (0xC1, 0xC2) or code in REQUEST_SIZES
    if not known:
        return [f"unknown command 0x{code:02X}; request_bytes={len(data)}"]
    if not data:
        return [_malformed(code, 0)]
    if data[0] != code:
        return [
            (
                f"{_label(code)}: command mismatch "
                f"(request[0]=0x{data[0]:02X}, command=0x{code:02X}); "
                f"request_bytes={len(data)}"
            )
        ]

    if code in BATCH_RECORDS:
        return _batch(code, data, group_is_date)
    if code in (0xC1, 0xC2):
        return _currency_bitmap(code, data)

    expected = REQUEST_SIZES[code]
    if len(data) != expected:
        return [_malformed(code, len(data), expected)]
    return _dispatch(code, data, group_is_date)


def _dispatch(code, data, group_is_date):
    if code in (0x50, 0x57):
        return [
            _product_fields(
                _u16(data, 5),
                data[7:],
                extended=code == 0x57,
                group_is_date=group_is_date,
            )
        ]
    if code in (0x51, 0x54, 0x58, 0x60):
        return [f"plu={_u16(data, 5)}"]
    if code == 0x5A:
        return [f"code={_u32(data, 5)}"]
    if code == 0x52:
        return [_message_fields(_u16(data, 5), data[7], data[8:])]
    if code == 0x53:
        return [f"message number={_u16(data, 5)}, line={data[7]}"]
    if code == 0x08:
        return [f"key=0x{data[5]:02X}"]
    if code == 0x09:
        return [f"keyboard_locked={data[5]}"]
    if code == 0xB0:
        return [f"shortcut={data[5]}"]
    if code == 0xB1:
        shortcut = data[5]
        function, value = struct.unpack_from("<BI", data, 6)
        name = _HOTKEY_FUNCTIONS.get(function, "unknown function")
        return [
            f"shortcut={shortcut}, function=0x{function:02X} ({name}), value={value}"
        ]

    if code in KEYBOARD_SETTINGS:
        return []
    if code - 1 in KEYBOARD_SETTINGS:
        return _keyboard_setting(code - 1, data[5])

    if code in SETTINGS:
        return []
    if code - 1 in SETTINGS:
        return _printer_setting(code - 1, data)
    if code == 0x25:
        return [f"scale_number={data[5]}"]
    if code == 0x27:
        return [f"print_mode={data[5]}"]
    if code == 0x28:
        return [f"print_threshold={_u16(data, 5)} g"]
    if code == 0x45:
        plu = _u16(data, 5)
        return [f"report_plu={plu} ({'overall' if plu == 0 else 'per PLU'})"]
    if code == 0x77:
        return [f"prefix[{data[5]}]={data[6]}"]

    if code == 0x14:
        baud_code = data[6]
        baud = BAUD_RATES[baud_code] if baud_code < len(BAUD_RATES) else "invalid"
        timeout = data[7]
        effective = timeout or 256
        return [
            (
                f"reserved={data[5]}, baud_code={baud_code}, baud={baud}, "
                f"byte_timeout={timeout} ms (effective={effective} ms)"
            )
        ]
    if code == 0x15:
        return [f"reserved={data[5]}"]

    if code in DISPLAY_SETTINGS:
        name = DISPLAY_SETTINGS[code][0]
        value = data[5]
        parts = [f"{name}={value}"]
        if name == "plu_timeout" and value < len(PLU_TIMEOUTS):
            parts.append(f"seconds={PLU_TIMEOUTS[value]}")
        return [", ".join(parts)]
    if code == 0x21:
        hour, minute, second = data[5], data[6], data[7]
        return [
            (
                f"hour={hour}, minute={minute}, second={second} "
                f"({hour:02d}:{minute:02d}:{second:02d})"
            )
        ]
    if code == 0x22:
        day, month, year = data[5], data[6], data[7]
        return [
            (
                f"date={day:02d}.{month:02d}.{2000 + year:04d} "
                f"(day={day}, month={month}, year={year})"
            )
        ]
    if code in (0x97, 0x98):
        kind = "advertising" if code == 0x97 else "urgent"
        return [f"{kind}={decode_text(data[5:])!r}"]

    if code == 0x20:
        return [f"point={data[5]}"]
    if code == 0x29:
        return [f"prepack={data[5]}"]
    if code == 0x2B:
        return [f"exchange_rate={_u32(data, 5)}"]
    if code == 0x2F:
        return [f"plu_access={data[5]}"]

    if code == 0x32:
        tare = int.from_bytes(data[5:7], "little", signed=True)
        return [f"tare={tare} g"]
    if code == 0x33:
        price = _u32(data, 5)
        return [f"price={price} ({_money(price)})"]
    if code == 0x34:
        return [f"quantity={data[5]}"]
    if code == 0x35:
        return [f"piece={data[5]}"]
    if code == 0x36:
        return [f"currency_equivalent={data[5]}"]
    if code == 0x37:
        plu = _u16(data, 5)
        return [f"plu={plu}{' (reset)' if plu == 0 else ''}"]

    if code == 0x8D:
        return [f"group_purpose={data[5]}"]
    if code == 0xD4:
        return [f"name_lines={data[5]}"]
    if code == 0xD5:
        return [f"layout={data[5]}"]
    if code == 0x56:
        return [f"fast_load={data[5]}"]

    if code in LAYOUT_WIDTHS or code - 1 in LAYOUT_WIDTHS:
        return _layout_command(code, data)
    if code in TEXT_WIDTHS or code - 1 in TEXT_WIDTHS:
        return _text_command(code, data)
    if code == 0xC0:
        return _image_block(data)
    if code == 0xC3:
        return [f"image={data[5]}, x={data[6]}, y={data[7]}"]
    if code in (0xC4, 0xC5):
        return [f"image={data[5]}"]

    return []


def _batch(code, data, group_is_date):
    width, maximum = BATCH_RECORDS[code]
    if len(data) < 6:
        return [_malformed(code, len(data), "at least 6")]
    count = data[5]
    expected = 6 + width * count
    if len(data) != expected:
        return [_malformed(code, len(data), expected, note=f"count={count}")]
    if not 1 <= count <= maximum:
        return [
            (
                f"{_label(code)}: invalid batch count "
                f"(count={count}, maximum={maximum}, request_bytes={len(data)})"
            )
        ]

    lines = [f"count={count}"]
    for index in range(count):
        offset = 6 + index * width
        record = data[offset : offset + width]
        if code == 0x55:
            fields = _product_fields(
                _u16(record, 0), record[2:], extended=True, group_is_date=group_is_date
            )
        else:
            fields = _message_fields(_u16(record, 0), record[2], record[3:])
        lines.append(f"record {index + 1}: {fields}")
    return lines


def _product_fields(plu, data, *, extended, group_is_date):
    if extended:
        (
            code,
            name,
            name2,
            price,
            priority,
            shelf_life,
            tare,
            group,
            message,
            flags,
            certificate,
            expires,
        ) = EXTENDED_PRODUCT.unpack(data)
        price_value = int.from_bytes(price, "little")
        day, month, year = expires
        expiry = (
            "none" if not any(expires) else f"{day:02d}.{month:02d}.{2000 + year:04d}"
        )
        return ", ".join(
            (
                f"plu={plu}",
                f"code={code}",
                f"name={_product_name(name)!r}",
                f"name2={_product_name(name2)!r}",
                f"price={price_value} ({_money(price_value)})",
                f"priority=0x{priority:02X}",
                f"format_override={priority & 0x0F}",
                f"structure_override={priority >> 4}",
                f"shelf_life={shelf_life} d",
                f"tare={tare} g",
                _group_fields(group, group_is_date),
                f"message={message}",
                f"flags=0x{flags:02X}",
                f"image_mask={flags & 0x0F}",
                f"prefix_override={(flags >> 4) & 0x07}",
                f"piece={int(bool(flags & 0x80))}",
                f"certificate={_certificate(certificate)!r}",
                f"expires={expiry}",
            )
        )

    (
        code,
        name,
        name2,
        price,
        shelf_life,
        tare,
        group,
        message,
        image,
        certificate,
    ) = BASIC_PRODUCT.unpack(data)
    return ", ".join(
        (
            f"plu={plu}",
            f"code={code}",
            f"name={_product_name(name)!r}",
            f"name2={_product_name(name2)!r}",
            f"price={price} ({_money(price)})",
            f"shelf_life={shelf_life} d",
            f"tare={tare} g",
            _group_fields(group, group_is_date),
            f"message={message}",
            f"image={image}",
            f"certificate={_certificate(certificate)!r}",
        )
    )


def _message_fields(number, line, data):
    return f"message number={number}, line={line}, text={decode_text(data)!r}"


def _group_fields(group, group_is_date):
    if not group_is_date:
        return f"group={group}"
    if not group:
        return "group=0, production_date=none"
    day, month, year = unpack_group_date(group)
    return f"group={group}, production_date={day:02d}.{month:02d}.{2000 + year:04d}"


def _product_name(data):
    return data.rstrip(b" \0").decode("cp1251", errors="replace")


def _certificate(data):
    return data.rstrip(b" \0").decode("ascii", errors="replace")


def _keyboard_setting(base, value):
    name, _default, maximum = KEYBOARD_SETTINGS[base]
    parts = [f"{name}={value}"]
    if maximum == 1:
        parts.append("on" if value else "off")
    elif name == "functional_keys":
        parts.append(f"bits=0x{value:02X}")
    return [", ".join(parts)]


def _printer_setting(base, data):
    name, _default, width, maximum = SETTINGS[base]
    if base == 0x78:
        name = "print_on_add_or_select"
    value = int.from_bytes(data[5:], "little")
    parts = [f"{name}={value}"]
    if width == 1 and maximum == 1:
        parts.append("on" if value else "off")
    return [", ".join(parts)]


def _layout_command(code, data):
    base = code if code in LAYOUT_WIDTHS else code - 1
    number = data[5]
    kinds = {0xA0: "basic positions", 0xA2: "extra positions", 0xA4: "fonts"}
    kind = kinds[base]
    if code == base:
        return [f"layout={number} ({kind})"]

    payload = data[6:]
    if base == 0xA0:
        parts = [f"layout={number}", f"length={payload[0]}"]
        parts.extend(
            _position_text(field, values)
            for field, values in positions(payload[1:], BASIC_POSITIONS)
        )
        return [", ".join(parts)]

    if base == 0xA2:
        parts = [f"layout={number}"]
        parts.extend(
            _position_text(field, values)
            for field, values in positions(payload, EXTRA_POSITIONS)
        )
        parts.append(f"test_line={payload[30]}")
        parts.append(f"reserved={payload[31:].hex() or '-'}")
        return [", ".join(parts)]

    fonts = ", ".join(f"{field}:{value}" for field, value in zip(FONT_FIELDS, payload))
    reserved = payload[len(FONT_FIELDS) :].hex()
    return [f"layout={number}, fonts={fonts}, reserved={reserved or '-'}"]


def _position_text(field, values):
    if len(values) == 3:
        return f"{field}=({values[0]},{values[1]},{values[2]})"
    return f"{field}=({values[0]},{values[1]})"


def _text_command(code, data):
    base = code if code in TEXT_WIDTHS else code - 1
    meaning = _TEXT_MEANINGS.get(base, "text")
    limit = INDEXED_TEXT_LIMITS.get(base)
    if code == base:
        if limit is None:
            return []
        return [f"text=0x{base:02X} ({meaning}), index={data[5]}"]

    if limit is None:
        return [f"text=0x{base:02X} ({meaning}), value={decode_text(data[5:])!r}"]
    return [
        (
            f"text=0x{base:02X} ({meaning}), index={data[5]}, "
            f"value={decode_text(data[6:])!r}"
        )
    ]


def _image_block(data):
    width, height, number, block = data[5], data[6], data[7], data[8]
    chunk = data[9:]
    size = width * height * 8
    offset = (block - 1) * 100
    return [
        (
            f"image={number}, width={width}, height={height}, block={block}, "
            f"chunk_bytes={len(chunk)}, expected_bytes={size}, offset={offset}"
        )
    ]


def _currency_bitmap(code, data):
    expected_size = 7 if code == 0xC1 else 48
    target = "display" if code == 0xC1 else "label"
    if len(data) < 7:
        return [_malformed(code, len(data), "at least 7")]
    number, size = data[5], data[6]
    expected = 7 + size
    if len(data) != expected:
        return [
            _malformed(
                code,
                len(data),
                expected,
                note=f"number={number}, size={size}",
            )
        ]
    return [
        (
            f"number={number}, size={size}, expected_size={expected_size}, "
            f"data_bytes={len(data) - 7}, target={target}"
        )
    ]


def _malformed(code, length, expected=None, *, note=None):
    details = [f"request_bytes={length}"]
    if expected is not None:
        details.append(f"expected={expected}")
    if note is not None:
        details.append(note)
    return f"{_label(code)}: malformed request ({', '.join(details)})"


def _label(code):
    return f"0x{code:02X} {command_name(code)}"


def _u16(data, offset):
    return int.from_bytes(data[offset : offset + 2], "little")


def _u32(data, offset):
    return int.from_bytes(data[offset : offset + 4], "little")


def _money(value):
    rubles, kopecks = divmod(value, 100)
    return f"{rubles}.{kopecks:02d} RUB"
