"""Virtual printer commands, sensors and label content."""

import logging
import re
import sqlite3
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from .barcodes import build_ean13
from .label_layout import (
    ASSET_REQUEST_SIZES,
    FORMAT_LENGTHS,
    Frame,
    LabelAssets,
    PositionedImage,
    PositionedText,
)
from .weighing import MIN_GRAMS

logger = logging.getLogger(__name__)

PREFIX_DEFAULTS = (20, 21, 29)
PRINTER_FAULTS = {
    "ready",
    "paper-out",
    "head-open",
    "not-positioned",
    "overheat",
    "overheat-during",
    "incomplete",
    "remove",
}

# Name, emulator default, wire width, upper bound.
SETTINGS = {
    0x3C: ("ean5", 0, 1, 2),
    0x3E: ("print_rotate", 0, 1, 1),
    0x46: ("print_offset", 0, 1, 15),
    0x48: ("print_contrast", 8, 1, 15),
    0x6C: ("gs1_enterprise", 0, 4, 9999999),
    0x6E: ("gs1_prefix", 0, 2, 999),
    0x70: ("label_format", 0, 1, 14),
    0x72: ("prefix_type", 0, 1, 3),
    0x74: ("barcode_structure", 7, 1, 14),
    0x78: ("print_on_add", 0, 1, 1),
    0x7A: ("print_stock", 0, 1, 1),
    0x7C: ("label_sensor", 0, 1, 2),
    0x7E: ("print_fields", 0xFF, 1, 255),
    0x84: ("reset_after_print", 0, 1, 1),
    0x8A: ("print_on_select", 0, 1, 1),
}
PRINT_REQUEST_SIZES = {
    0x25: 6,  # Logical scale number
    0x27: 6,  # Print mode
    0x28: 7,  # Autoprint threshold
    0x40: 5,  # Feed
    0x41: 5,  # Standard label
    0x42: 5,  # Totals label
    0x44: 5,  # Test label
    0x45: 7,  # Sales report
    0x4A: 5,  # Printer status
    0x76: 5,  # Read prefixes
    0x77: 7,  # Write prefix
    **dict.fromkeys(SETTINGS, 5),
    **{command + 1: 5 + setting[2] for command, setting in SETTINGS.items()},
    **ASSET_REQUEST_SIZES,
}


@dataclass(frozen=True)
class LabelProduct:
    code: int = 0
    names: tuple[str, ...] = ("Товар",)
    group: int = 0
    shelf_days: int = 0
    expires: datetime | None = None
    manufactured: datetime | None = None
    format_override: int = 0
    structure_override: int = 0
    prefix_override: int = 0
    message: int = 0
    image_mask: int = 0
    certificate: str = ""


@dataclass(frozen=True)
class Label:
    kind: str
    number: int
    length_mm: int
    lines: tuple[str, ...]
    ean13: str = ""
    ean5: str = ""
    elements: tuple[PositionedText | PositionedImage | Frame, ...] = ()
    barcode_at: tuple[int, int, int] | None = None
    test_line: bool = False


def prefix(catalog, index):
    return catalog.get_setting(f"barcode_prefix_{index}", PREFIX_DEFAULTS[index])


def money(value, point):
    return str(value) if point == 0 else f"{value // 100},{value % 100:02d}"


class Printer:
    def __init__(self, catalog, renderer=None):
        self.assets = LabelAssets(catalog)
        self.renderer = renderer
        self.fault = "ready"
        self.label_present = False
        self.last_label: Label | None = None
        self.last_path = None
        self.auto_armed = True

    def set_fault(self, fault):
        if fault == "remove":
            self.label_present = False
        else:
            self.fault = fault

    @property
    def flags(self):
        return (
            int(self.fault != "paper-out")
            | (self.label_present << 1)
            | ((self.fault not in ("not-positioned", "paper-out")) << 2)
            | ((self.fault == "head-open") << 3)
        )

    def execute(self, command, scale, payload):
        catalog = scale.catalog
        if command in ASSET_REQUEST_SIZES:
            return self.assets.execute(command, payload)
        if command in SETTINGS:
            name, default, width, _ = SETTINGS[command]
            if command == 0x78 and scale.profile.direct_shortcut_codes:
                name = "print_on_select"
            return 0, catalog.get_setting(name, default).to_bytes(width, "little")
        if command - 1 in SETTINGS:
            name, _, _, maximum = SETTINGS[command - 1]
            if command == 0x79 and scale.profile.direct_shortcut_codes:
                name = "print_on_select"
            return self.set_value(
                catalog, name, int.from_bytes(payload, "little"), 0, maximum
            )
        if command == 0x25:
            return self.set_value(catalog, "scale_number", payload[0], 1, 99)
        if command == 0x27:
            return self.set_value(catalog, "print_mode", payload[0], 0, 2)
        if command == 0x28:
            threshold = int.from_bytes(payload, "little")
            return self.set_value(
                catalog,
                "print_threshold",
                threshold,
                MIN_GRAMS if threshold else 0,
                scale.weighing.maximum,
            )
        if command == 0x76:
            return 0, bytes(prefix(catalog, n) for n in range(3))
        if command == 0x77:
            index, value = payload
            if index > 2:
                return 124, b""
            return self.set_value(catalog, f"barcode_prefix_{index}", value, 0, 99)
        if command == 0x4A:
            return 0, bytes((self.flags,))
        if command == 0x40:
            return self.feed(), b""
        if command == 0x41:
            return self.print_product(scale)
        if command == 0x42:
            return self.print_total(scale), b""
        if command == 0x44:
            label = self.simple_label(
                scale, "test", ("Тест печати", "ШТРИХ-ПРИНТ 4.5", "0123456789")
            )
            return self.emit(scale, label), b""
        return self.print_report(scale, int.from_bytes(payload, "little")), b""

    @staticmethod
    def set_value(catalog, name, value, minimum, maximum):
        if not minimum <= value <= maximum:
            return 124, b""
        with catalog.db:
            catalog.set_setting(name, value)
        return 0, b""

    def feed(self):
        if self.fault == "not-positioned":
            self.fault = "ready"
        return {"paper-out": 1, "head-open": 3, "overheat": 5}.get(self.fault, 0)

    def print_error(self, catalog):
        if not catalog.get_setting("print_mode", 1):
            return 115
        if self.fault == "not-positioned" and not catalog.get_setting("print_stock"):
            return 2
        codes = {"paper-out": 1, "head-open": 3, "overheat": 5, "overheat-during": 6}
        if self.fault in codes:
            return codes[self.fault]
        if self.label_present and catalog.get_setting("label_sensor") == 1:
            return 4
        return 0

    def print_product(self, scale, *, operator=False, account_sale=True):
        weight = scale.weighing
        catalog = scale.catalog
        if operator and not weight.plu and catalog.get_setting("forbid_free_price"):
            return 115, b""
        error, cost = weight.cost()
        if error:
            return error, b""
        if not cost:
            return 20, b""
        amount = weight.amount
        piece = weight.piece
        error, label = self.make_sale_label(scale, scale.label_product(), amount, cost)
        if error:
            return error, b""
        sale = None
        if operator and account_sale and catalog.get_setting("record_sales"):
            sale = (weight.plu, piece, cost, amount)
        result = self.emit(scale, label, sale=sale)
        if result not in (0, 9):
            return result, b""
        if (
            operator
            and catalog.get_setting("reset_after_print")
            and not scale.prepack_locked
        ):
            scale.reset_product()
        response = b"" if operator else struct.pack("<IhB", cost, amount, piece)
        return result, response

    def consider_auto_print(self, scale):
        weight = scale.weighing
        if weight.stable and weight.net == 0:
            self.auto_armed = True
            return
        if (
            not self.auto_armed
            or weight.piece
            or not weight.fixed
            or scale.keyboard.mode
        ):
            return
        catalog = scale.catalog
        if catalog.get_setting(
            "print_mode", 1
        ) != 2 or weight.net < catalog.get_setting("print_threshold"):
            return
        if catalog.get_setting("prepack"):
            result = scale.operator_add()
        else:
            result = self.print_product(scale, operator=True)[0]
        if result in (0, 9):
            self.auto_armed = False

    def on_operator_selection(self, scale):
        if scale.catalog.get_setting("print_on_select") and scale.weighing.cost()[1]:
            result, _ = self.print_product(scale, operator=True)
            if result in (0, 9):
                self.auto_armed = False

    def print_total(self, scale):
        if not scale.summator.count:
            return 146
        if not prefix(scale.catalog, 2):
            return 149
        prepack = bool(scale.catalog.get_setting("prepack"))
        item = (
            scale.label_product()
            if prepack
            else LabelProduct(names=("Итоговая этикетка",))
        )
        error, label = self.make_sale_label(
            scale, item, scale.summator.amount, scale.summator.total, total=True
        )
        if error:
            return error
        result = self.emit(scale, label)
        if result in (0, 9):
            scale.summator.clear()
            scale.keyboard.total_mode = False
        return result

    def print_report(self, scale, plu):
        catalog = scale.catalog
        point = catalog.get_setting("point", 2)
        if plu > catalog.capacity[0]:
            return 128
        if plu:
            cost, amount, count = catalog.product_totals(plu)
            lines = (
                f"Отчёт по ПЛУ {plu}",
                f"Сумма: {money(cost, point)}",
                f"Масса / количество: {amount}",
                f"Операций: {count}",
            )
        else:
            by_weight, by_piece, products = catalog.sales_totals()
            lines = (
                "Общие итоги продаж",
                f"Весовые вне базы: {money(by_weight, point)}",
                f"Штучные вне базы: {money(by_piece, point)}",
                f"По ПЛУ: {money(products, point)}",
            )
        return self.emit(scale, self.simple_label(scale, "report", lines))

    @staticmethod
    def simple_label(scale, kind, lines):
        return Label(kind, scale.catalog.get_setting("label_number"), 40, lines)

    def make_sale_label(self, scale, item, amount, cost, *, total=False):
        catalog = scale.catalog
        layout_number = (
            item.format_override - 1
            if item.format_override
            else catalog.get_setting("label_format")
        )
        layout = self.assets.layout(layout_number)
        if not layout.length:
            return 7, None
        custom = layout_number >= len(FORMAT_LENGTHS)
        prepack = bool(catalog.get_setting("prepack"))
        structure = item.structure_override or catalog.get_setting(
            "barcode_structure", 7
        )
        barcode_at = layout.coords["barcode"]
        if custom and not (barcode_at[1] and barcode_at[2]):
            structure = 0
        prefix_type = (
            item.prefix_override - 1
            if item.prefix_override
            else catalog.get_setting("prefix_type")
        )
        logical_number = catalog.get_setting("scale_number", 1)
        piece = scale.weighing.piece
        barcode_prefix = (
            logical_number,
            item.group,
            prefix(catalog, 2 if total else int(piece)),
            catalog.get_setting("gs1_prefix"),
        )[prefix_type]
        manual_barcode = (
            scale.keyboard.barcode_value
            if scale.weighing.plu and (not total or prepack)
            else ""
        )
        if manual_barcode and (not custom or (barcode_at[1] and barcode_at[2])):
            ean13 = manual_barcode
        else:
            if structure and ((structure >= 10) != (prefix_type == 3)):
                return 106, None
            try:
                ean13 = build_ean13(
                    structure,
                    prefix=barcode_prefix,
                    item=item.code,
                    cost=cost,
                    amount=amount,
                    enterprise=catalog.get_setting("gs1_enterprise"),
                    total_without_weight=total and not prepack,
                )
            except ValueError:
                return 14, None
        now = scale.current_time()
        # A supplied date of sale is the base; otherwise use manufacture or weighing time.
        expires = None
        if item.shelf_days or item.expires:
            expires = (item.expires or item.manufactured or now) + timedelta(
                days=item.shelf_days
            )
        ean5 = ""
        if ean13 and (not total or prepack):
            ean5 = self.make_addon(
                catalog.get_setting("ean5"), amount, piece, expires, item.shelf_days
            )
        fields = catalog.get_setting("print_fields", 0xFF)
        point = catalog.get_setting("point", 2)
        number = catalog.get_setting("label_number")
        names = self.label_names(
            catalog,
            item,
            total=total,
            prepack=prepack,
            has_plu=bool(scale.weighing.plu),
        )
        kind = "total" if total else "product"
        certificate = "" if item.certificate.startswith("%") else item.certificate
        images = self.assets.images(item.image_mask, certificate)
        if custom:
            values = self.custom_values(
                scale, item, names, amount, cost, now, expires, total=total
            )
            currencies = self.assets.currencies() if fields & 0x80 else None
            elements = layout.elements(values, images, currencies)
            if not elements and not ean13:
                return 7, None
            return 0, Label(
                kind,
                number,
                layout.length,
                (),
                ean13,
                ean5,
                elements,
                barcode_at,
                layout.test_line,
            )

        lines = list(names)
        if fields & 0x40:
            price = money(scale.weighing.price, point)
            lines.append(
                f"Стоимость: {money(cost, point)}"
                if total
                else f"Цена: {price}   Сумма: {money(cost, point)}"
            )
        if total:
            lines.append(f"Покупок: {scale.summator.count}")
        if not total or prepack:
            lines.append(
                f"Количество: {amount}"
                if piece
                else f"Масса: {amount // 1000},{amount % 1000:03d} кг"
            )
        if expires and fields & 0x20:
            lines.append(f"Годен до: {scale.display.date_text(expires, year=4)}")
        if not total and not piece and fields & 0x10 and scale.weighing.tare:
            lines.append(f"Тара: {scale.weighing.tare} г")
        packed_at = " ".join(
            part
            for part in (
                scale.display.date_text(now, year=4) if fields & 1 else "",
                scale.display.time_text(now) if fields & 2 else "",
            )
            if part
        )
        if packed_at:
            lines.append(f"Упаковано: {packed_at}")
        identifiers = " ".join(
            part
            for part in (
                f"Весы №{logical_number}" if fields & 8 else "",
                f"№{number:04d}" if fields & 4 else "",
            )
            if part
        )
        if identifiers:
            lines.append(identifiers)
        return 0, Label(
            kind,
            number,
            layout.length,
            tuple(lines),
            ean13,
            ean5,
            layout.elements({}, images),
        )

    def label_names(self, catalog, item, *, total, prepack, has_plu):
        if total and not prepack:
            return (self.assets.text(0x92) or "Итоговая этикетка",)
        if not has_plu:
            return (self.assets.text(0x90) or "Товар",)
        return item.names[: catalog.get_setting("name_lines", 2)]

    def custom_values(self, scale, item, names, amount, cost, now, expires, *, total):
        catalog = scale.catalog
        weight = scale.weighing
        prepack = catalog.get_setting("prepack")
        point = catalog.get_setting("point", 2)
        fields = catalog.get_setting("print_fields", 0xFF)
        selected = weight.plu if not total or prepack else 0
        values = {
            "name": names,
            "shop": tuple(self.assets.text(0x94, i) for i in (1, 2)),
            "date": (scale.display.date_text(now),) if fields & 1 else (),
            "time": (scale.display.time_text(now, seconds=True),) if fields & 2 else (),
            "expires": (scale.display.date_text(expires),)
            if expires and fields & 0x20
            else (),
            "number": (f"{catalog.get_setting('label_number'):04d}",)
            if fields & 4
            else (),
            "scale": (str(catalog.get_setting("scale_number", 1)),)
            if fields & 8
            else (),
            "group": (str(item.group),) if selected else (),
            "plu": (str(selected),),
            "code": (str(item.code),),
            "purchases": (str(scale.summator.count),) if total else (),
            "packed_title": ("Упаковано",),
            "expires_title": ("Годен до",),
            "amount_title": ("Кол-во" if weight.piece else "Масса",),
            "price_title": ("Цена, руб/шт" if weight.piece else "Цена, руб/кг",),
            "cost_title": ("Стоимость",),
            "shelf_title": ("Срок годности",),
            "manufactured_title": ("Дата изготовления",),
            "gross_title": ("Масса брутто",),
        }
        if not total or prepack:
            values["amount"] = (
                str(amount) if weight.piece else self.kilograms(amount),
            )
        if fields & 0x40:
            values["cost"] = (money(cost, point),)
            if not total:
                values["price"] = (money(weight.price, point),)
        if selected:
            values["manufactured"] = (
                scale.display.date_text(item.manufactured or now),
            )
            if item.shelf_days:
                values["shelf_days"] = (str(item.shelf_days),)
        if not total and not weight.piece:
            values["gross"] = (self.kilograms(max(0, weight.gross)),)
            if fields & 0x10:
                values["tare"] = (self.kilograms(weight.tare),)
            if re.fullmatch(r"%([0-9]{2}|[0-9]\.[0-9])", item.certificate):
                net = round(amount * (100 - Decimal(item.certificate[1:])) / 100)
                values["calculated_net"] = (self.kilograms(net),)
        exchange_rate = catalog.get_setting("exchange_rate", 100)
        if fields & 0x40 and weight.currency_enabled and exchange_rate:
            converted = (cost * 10**point + exchange_rate // 2) // exchange_rate
            values["equivalent"] = (money(converted, point),)
        _, max_messages, lines = catalog.capacity
        if 1 <= item.message <= max_messages:
            values["message"] = tuple(
                self.assets.decode_message(item.message, line)
                for line in range(1, lines + 1)
            )
        for index in range(1, 6):
            text = self.assets.text(0x99, index)
            if text:
                values[f"text{index}"] = (text,)
        return values

    @staticmethod
    def kilograms(grams):
        return f"{grams // 1000},{grams % 1000:03d}"

    @staticmethod
    def make_addon(mode, amount, piece, expires, shelf_days):
        if mode == 2 and not piece:
            return f"{amount:05d}"
        if mode == 1 and expires:
            return expires.strftime("%j%y" if shelf_days > 3 else "%j%H")
        return ""

    def emit(self, scale, label, *, sale=None):
        catalog = scale.catalog
        error = self.print_error(catalog)
        if error:
            return error
        incomplete = self.fault == "incomplete"
        path = None
        if self.renderer is not None:
            offset = catalog.get_setting("print_offset")
            try:
                path = self.renderer.write(
                    label,
                    scale.serial_number,
                    rotate=catalog.get_setting("print_rotate"),
                    offset=8 - offset if offset else 0,
                    incomplete=incomplete,
                )
            except OSError as error:
                logger.error("Unable to write label: %s", error)
                return 115
        try:
            with catalog.db:
                catalog.set_setting("label_number", (label.number + 1) % 10000)
                if sale is not None:
                    catalog.record_sale(*sale)
        except sqlite3.Error:
            if path is not None:
                path.unlink(missing_ok=True)
            raise
        self.last_label = label
        self.last_path = path
        self.label_present = not catalog.get_setting("print_stock")
        logger.info(
            "Printed %s label %04d%s%s",
            label.kind,
            label.number,
            " (incomplete)" if incomplete else "",
            f": {path}" if path else "",
        )
        return 9 if incomplete else 0
