"""Два воспроизводимых прогона без подключения к терминалу."""
import sys
from decimal import Decimal

from strategy import STEP, Series, Terms, Tick


def simulate(prices, terms=Terms(Decimal(100))):
    series = Series(terms, lambda execution: True)
    for index, price in enumerate(prices):
        event = series.on_tick(Tick(index, Decimal(price), Decimal(price)))
        if event:
            print(event)
    return series


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print("Контрольный пример без расходов")
    simulate([3000, 3000 - STEP, 3000 - 2 * STEP])
    print("Шесть входов, пропуск седьмого и закрытие на снижении")
    simulate([3000, 3000 - STEP] * 3 + [3000, 3000 - 2 * STEP])
