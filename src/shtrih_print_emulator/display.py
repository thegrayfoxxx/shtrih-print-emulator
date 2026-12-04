"""Clock settings, operator display messages and inactivity timers."""

from datetime import timedelta

from .label_layout import decode_text

DISPLAY_REQUEST_SIZES = {
    0x21: 8,
    0x22: 8,
    0x23: 6,
    0x24: 6,
    0x2A: 6,
    0x8E: 5,
    0x8F: 6,
    0x96: 5,
    0x97: 27,
    0x98: 27,
}
DISPLAY_SETTINGS = {
    0x23: ("time_format", 1),
    0x24: ("date_format", 2),
    0x2A: ("sound", 1),
    0x8F: ("plu_timeout", 7),
}
PLU_TIMEOUTS = (0, 5, 10, 15, 30, 60, 120, 180)


class Display:
    def __init__(self, catalog, clock):
        self.catalog = catalog
        self.clock = clock
        self.last_activity = clock()
        self.urgent = ""
        self.plu_period = 0

    def activity(self):
        self.last_activity = self.clock()

    def select_plu(self):
        self.plu_period = PLU_TIMEOUTS[self.catalog.get_setting("plu_timeout")]
        self.activity()

    @property
    def plu_expired(self):
        return (
            self.plu_period != 0
            and self.clock() - self.last_activity >= self.plu_period
        )

    @property
    def advertisement(self):
        if self.clock() - self.last_activity >= 300:
            return decode_text(self.catalog.label_data("advertising"))
        return ""

    def current_time(self, wall_time):
        return wall_time + timedelta(seconds=self.catalog.get_setting("clock_offset"))

    def date_text(self, moment, *, year=2):
        formats = ("%d.%m.%Y", "%Y.%m.%d", "%m.%d.%Y")
        pattern = formats[self.catalog.get_setting("date_format")]
        return moment.strftime(pattern if year == 4 else pattern.replace("%Y", "%y"))

    def time_text(self, moment, *, seconds=False):
        use_24_hours = self.catalog.get_setting("time_format", 1)
        pattern = ("%H" if use_24_hours else "%I") + ":%M"
        if seconds:
            pattern += ":%S"
        if not use_24_hours:
            pattern += " %p"
        return moment.strftime(pattern)

    def execute(self, command, payload, wall_time):
        if command in (0x21, 0x22):
            return self.set_clock(command, payload, wall_time)
        if command in DISPLAY_SETTINGS:
            setting, maximum = DISPLAY_SETTINGS[command]
            if payload[0] > maximum:
                return 124, b""
            with self.catalog.db:
                self.catalog.set_setting(setting, payload[0])
            return 0, b""
        if command == 0x8E:
            return 0, bytes((self.catalog.get_setting("plu_timeout"),))
        if command == 0x96:
            return 0, self.catalog.label_data("advertising", bytes(22))
        if command == 0x97:
            with self.catalog.db:
                self.catalog.set_label_data("advertising", payload)
            return 0, b""
        self.urgent = decode_text(payload)
        return 0, b""

    def set_clock(self, command, fields, wall_time):
        current = self.current_time(wall_time).replace(microsecond=0)
        try:
            first, second, third = fields
            if command == 0x21:
                changed = current.replace(hour=first, minute=second, second=third)
            else:
                if third > 99:
                    return 124, b""
                changed = current.replace(year=2000 + third, month=second, day=first)
        except ValueError:
            return 124, b""
        offset = int((changed - wall_time.replace(microsecond=0)).total_seconds())
        with self.catalog.db:
            self.catalog.set_setting("clock_offset", offset)
        return 0, b""
