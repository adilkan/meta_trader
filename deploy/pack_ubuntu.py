"""Build a local allowlisted bundle. Never include .env, terminal profiles or trade logs."""
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = """
.env.example README.md UBUNTU.md requirements.txt
strategy.py trading_rules.py benchmark_accounts.py xauusd_sim.py
history_xau.py backtest_xau.py main.py demo_five.py monitor.py paper.py
XauGrid.mq5 XauGrid.ex5
mt5_runner/__init__.py mt5_runner/core.py mt5_runner/quotes.py mt5_runner/grid.py
mt5_runner/recovery.py tests/test_recovery.py
database/__init__.py database/models.py database/repository.py
telegram_bot/__init__.py telegram_bot/__main__.py telegram_bot/handlers.py
tests/test_demo.py tests/test_grid.py tests/test_paper.py tests/test_strategy.py
deploy/wine-check.sh deploy/benchmark-results.json deploy/pack_ubuntu.py
paper_data/peak-minute.csv
""".split()


def main():
    target = ROOT / "meta-trader-ubuntu.tar.gz"
    with tarfile.open(target, "w:gz") as archive:
        for name in FILES:
            path = ROOT / name
            if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(ROOT):
                raise ValueError(name)
            info = tarfile.TarInfo("meta-trader/" + name)
            info.size = path.stat().st_size
            info.mode = 0o755 if name.endswith(".sh") else 0o644
            with path.open("rb") as stream:
                archive.addfile(info, stream)
    print(target.name, len(FILES), target.stat().st_size)


if __name__ == "__main__":
    main()
