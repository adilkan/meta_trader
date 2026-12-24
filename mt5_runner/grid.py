"""Read the current visible XAUUSD M1 grid from the XauGrid indicator."""
import struct
import time
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import numpy as np


def grid_pitch(data, width, height, color):
    """Validate the dotted grid on both axes. Ignore price lines and isolated gaps."""
    if len(data) < 54 or data[:2] != b"BM":
        raise ValueError("Неполный образец графика")
    offset, _, w, h, planes, depth, codec = struct.unpack_from("<IIiiHHI", data, 10)
    if (w != width or abs(h) != height or w < 240 or height < 128 or
            planes != 1 or depth not in (24, 32) or codec != 0):
        raise ValueError("Размеры графика изменились")
    size = depth // 8
    stride = (w * size + 3) & ~3
    pixels = np.frombuffer(data, dtype=np.uint8, offset=offset, count=stride * height)
    pixels = pixels.reshape(height, stride)[:, :w*size].reshape(height, w, size)
    if not 0 <= color <= 0xffffff:
        raise ValueError("Некорректный цвет сетки")
    grid = ((pixels[:, :, 0] == color >> 16) &
            (pixels[:, :, 1] == (color >> 8) & 255) &
            (pixels[:, :, 2] == color & 255))
    xs = np.flatnonzero(grid.sum(axis=0) > height * .12)
    ys = np.flatnonzero(grid.sum(axis=1) > width * .12)
    if len(xs) < 5 or len(ys) < 4:
        raise ValueError("Сетка M1 не распознана")
    # MT5 uses square cells. Rounding price labels to quote precision and
    # exporting a chart with a time axis can shift individual horizontal rows.
    pitch = int(np.median(np.diff(xs)))
    if (pitch < 8 or np.mean(np.diff(xs) == pitch) < .6 or
            np.mean(abs(np.diff(ys) - pitch) <= max(2, pitch * .12)) < .6):
        raise ValueError("Неоднозначная сетка M1")
    return pitch


class ChartGrid:
    def __init__(self, directory, account, point):
        self.directory = Path(directory)
        self.account = account
        self.point = point
        self.version = self.chart = self.cell = None
        self.problem = ""

    def read(self):
        try:
            path = self.directory / "XauGrid.csv"
            if abs(time.time() - path.stat().st_mtime) > 1.5:
                raise ValueError("Нет свежих данных XauGrid")
            login, server, symbol, period, chart, w, h, slope, color, shot, _, top, bottom = (
                path.read_text(encoding="ascii").strip().split(";"))
            if (int(login) != self.account.login or server != self.account.server or
                    symbol != "XAUUSD" or period != "60" or self.chart not in (None, chart)):
                raise ValueError("Проверьте счёт и график XAUUSD M1")
            version = chart, shot, slope, w, h, color
            if version != self.version:
                sample = self.directory / "XauGrid.bmp"
                if sample.stat().st_size > 128_000_000:
                    raise ValueError("Слишком большой образец графика")
                pitch = grid_pitch(sample.read_bytes(), int(w), int(h), int(color))
                scale = Decimal(slope)
                span = Decimal(top) - Decimal(bottom)
                if not (scale.is_finite() and span.is_finite() and scale > 0 and
                        abs(scale * int(h) - span) < max(span * Decimal(".02"), self.point * 2)):
                    raise ValueError("Проверка масштаба не пройдена")
                cell = (scale * pitch / self.point).quantize(Decimal(1), rounding=ROUND_HALF_UP) * self.point
                if cell <= 0:
                    raise ValueError("Нулевая цена клетки")
                self.version, self.chart, self.cell = version, chart, cell
            self.problem = ""
            return self.cell
        except (OSError, ValueError, ArithmeticError, struct.error) as exc:
            self.problem = str(exc)
            return None
