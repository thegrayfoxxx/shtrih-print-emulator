"""Shared command logging for UDP and RS-232C."""

import logging
from time import monotonic

from .request_fields import command_name, describe_request
from .scale import BATCH_RECORDS

logger = logging.getLogger(__name__)

RESULT_NAMES = {
    0: "success",
    1: "out of label stock",
    2: "label not positioned",
    3: "print head open",
    4: "printed label not removed",
    5: "print head overheated",
    6: "print head overheated during printing",
    9: "incomplete label",
    20: "zero label cost",
    115: "printing unavailable",
    120: "unknown command",
    121: "invalid request length",
    122: "incorrect password",
    123: "command unavailable in current mode",
    124: "invalid parameter",
    125: "invalid serial exchange parameter selector",
    128: "PLU number out of range",
    129: "message line out of range",
    130: "item code out of range",
    131: "price out of range",
    132: "shelf life out of range",
    133: "tare out of range",
    134: "group code out of range",
    135: "message number out of range",
    136: "image number out of range",
    139: "catalog cleared",
    140: "PLU not found",
    142: "invalid expiry date",
    143: "invalid production date",
    144: "invalid product barcode type",
    150: "cannot zero the scale",
    151: "cannot set tare",
    152: "weight not stable",
    153: "cost out of range",
    154: "invalid label format priority",
    155: "catalog layout cannot be changed while data remains",
    162: "currency bitmap number out of range",
    163: "invalid currency bitmap size",
    167: "command unavailable on this transport",
    170: "password attempts exhausted",
}

POLL_COMMANDS = {0x11, 0x12, 0x38, 0x39, 0x3A, 0x4A}


def execute_request(
    scale, context, request, *, log_payload=False, broadcast=False, serial=False
):
    command = request[0]
    name = command_name(command)
    logger.debug(
        "RX %s 0x%02X (%s): %d body bytes", context, command, name, len(request)
    )
    if log_payload:
        group_is_date = command in (0x50, 0x55, 0x57) and bool(
            scale.catalog.get_setting("group_purpose")
        )
        for fields in describe_request(command, request, group_is_date=group_is_date):
            logger.info("RX %s 0x%02X (%s): %s", context, command, name, fields)

    start = monotonic()
    applied = []
    if command in BATCH_RECORDS:
        error, data = scale.execute(
            command, request, broadcast=broadcast, serial=serial, batch_applied=applied
        )
    else:
        error, data = scale.execute(
            command, request, broadcast=broadcast, serial=serial
        )
    elapsed_ms = (monotonic() - start) * 1000
    level = logging.DEBUG if not error and command in POLL_COMMANDS else logging.INFO
    logger.log(
        level,
        "%s 0x%02X (%s): result %d (%s), %d request bytes, %d response data bytes, %.2f ms%s",
        context,
        command,
        name,
        error,
        RESULT_NAMES.get(error, "device result"),
        len(request),
        len(data),
        elapsed_ms,
        "; broadcast has no reply" if broadcast else "",
    )
    if applied:
        total, saved = request[5], applied[0]
        if error:
            logger.info(
                "%s 0x%02X batch: %d received, %d saved, record %d rejected, %d not processed",
                context,
                command,
                total,
                saved,
                saved + 1,
                total - saved - 1,
            )
        else:
            logger.info(
                "%s 0x%02X batch: %d received, %d saved", context, command, total, saved
            )
    elif command in BATCH_RECORDS:
        logger.info("%s 0x%02X batch not processed; no records saved", context, command)
    return error, data
