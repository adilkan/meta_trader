import os
import struct
import tempfile
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase

from mt5_runner.grid import ChartGrid


class GridTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.account = SimpleNamespace(login=123, server="MetaQuotes-Demo")
        self.grid = ChartGrid(self.folder, self.account, D("0.01"))
        self.csv = self.folder / "XauGrid.csv"
        self.bmp = self.folder / "XauGrid.bmp"
        header = bytearray(54)
        header[:2] = b"BM"
        struct.pack_into("<IIiiHHI", header, 10, 54, 40, 320, 320, 1, 32, 0)
        dots = bytearray(320*320*4)
        for y in range(320):
            for x in range(320):
                if (x%32 == 0 and y%3 == 0) or (y%32 == 0 and x%3 == 0):
                    k = (y*320+x)*4
                    dots[k:k+3] = bytes([153,136,119])
        self.bmp.write_bytes(header+dots)
        self.scale()

    def scale(self, slope="0.0292887931", login=123, period=60, chart=1):
        self.csv.write_text(f"{login};MetaQuotes-Demo;XAUUSD;{period};{chart};320;320;"
                            f"{slope};10061943;22;33;{3500+320*float(slope)};3500")

    def test_pixel_scale(self):
        self.assertEqual(self.grid.read(), D("0.94"))
        self.scale("0.0179849138")
        self.assertEqual(self.grid.read(), D("0.58"))

    def test_reject_stale_wrong_chart_and_wrong_account(self):
        self.assertEqual(self.grid.read(), D("0.94"))
        os.utime(self.csv, (1, 1))
        self.assertIsNone(self.grid.read())
        for kwargs in [dict(login=7), dict(period=3600), dict(chart=2)]:
            self.scale(**kwargs)
            self.assertIsNone(self.grid.read())

    def test_unreadable_grid(self):
        self.bmp.write_bytes(b"BM")
        self.assertIsNone(self.grid.read())
        self.csv.write_text("")
        self.assertIsNone(self.grid.read())
