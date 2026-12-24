import argparse
import asyncio
import sys
from decimal import InvalidOperation

from dotenv import load_dotenv

from mt5_runner import HeartbeatStrategy, StrategyRunner
from paper import PaperSession, selected_account


def main():
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--login", type=int, help="Логин MT5, по умолчанию MT5_LOGIN или единственный счёт")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Однократная проверка демосчёта")
    mode.add_argument("--quote", action="store_true", help="Дождаться свежей котировки и выйти")
    mode.add_argument("--paper", action="store_true", help="Запустить одну виртуальную серию")
    args = parser.parse_args()
    try:
        account = asyncio.run(selected_account(login=args.login))
        if args.paper or args.quote:
            PaperSession().run(account, quote_only=args.quote)
        else:
            StrategyRunner(account, HeartbeatStrategy()).run(once=args.once)
    except (ValueError, RuntimeError, InvalidOperation) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        print("Остановлено. Принудительного закрытия виртуальных позиций нет.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
