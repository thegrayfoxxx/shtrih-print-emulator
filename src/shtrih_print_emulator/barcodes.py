"""ШТРИХ-ПРИНТ barcode structures and EAN module patterns."""

from itertools import groupby

STRUCTURES = (
    "",
    "PPCCCCCcSSSS",
    "PPCCCCcSSSSS",
    "PPCCCCCCSSSS",
    "PPCCCCCSSSSS",
    "PPCCCCSSSSSS",
    "PPCCCCCCWWWW",
    "PPCCCCCWWWWW",
    "PPCCCCWWWWWW",
    "PCCCCCCWWWWW",
    "PPPEEEEEEECC",
    "PPPEEEEEECCC",
    "PPPEEEEECCCC",
    "PPPEEEECCCCC",
    "PPPEEECCCCCC",
)

LEFT = (
    "0001101",
    "0011001",
    "0010011",
    "0111101",
    "0100011",
    "0110001",
    "0101111",
    "0111011",
    "0110111",
    "0001011",
)
RIGHT = tuple(pattern.translate(str.maketrans("01", "10")) for pattern in LEFT)
EVEN = tuple(pattern[::-1] for pattern in RIGHT)
EAN13_PARITY = (
    "LLLLLL",
    "LLELEE",
    "LLEELE",
    "LLEEEL",
    "LELLEE",
    "LEELLE",
    "LEEELL",
    "LELELE",
    "LELEEL",
    "LEELEL",
)
EAN5_PARITY = (
    "EELLL",
    "ELELL",
    "ELLEL",
    "ELLLE",
    "LEELL",
    "LLEEL",
    "LLLEE",
    "LELEL",
    "LELLE",
    "LLELE",
)


def build_ean13(
    structure, *, prefix, item, cost, amount, enterprise, total_without_weight=False
):
    template = STRUCTURES[structure]
    if not template:
        return ""
    if total_without_weight:
        template = template.replace("W", "S")
    values = {
        "P": prefix,
        "C": item,
        "c": sum(map(int, str(item))) % 10,
        "S": cost,
        "W": amount,
        "E": enterprise,
    }
    parts = []
    for symbol, columns in groupby(template):
        width = len(tuple(columns))
        value = values[symbol]
        if not 0 <= value < 10**width:
            raise ValueError(f"{symbol}={value} does not fit in {width} barcode digits")
        parts.append(f"{value:0{width}d}")
    digits = "".join(parts)
    return digits + ean13_check_digit(digits)


def ean13_check_digit(digits):
    check = (
        -sum(
            int(digit) * (1 if index % 2 == 0 else 3)
            for index, digit in enumerate(digits)
        )
        % 10
    )
    return str(check)


def ean13_pattern(digits):
    first, *data = map(int, digits)
    left = "".join(
        (LEFT if parity == "L" else EVEN)[digit]
        for parity, digit in zip(EAN13_PARITY[first], data[:6])
    )
    return "101" + left + "01010" + "".join(RIGHT[digit] for digit in data[6:]) + "101"


def ean5_pattern(digits):
    data = tuple(map(int, digits))
    check = (3 * sum(data[::2]) + 9 * sum(data[1::2])) % 10
    parts = (
        (LEFT if parity == "L" else EVEN)[digit]
        for parity, digit in zip(EAN5_PARITY[check], data)
    )
    return "1011" + "01".join(parts)
