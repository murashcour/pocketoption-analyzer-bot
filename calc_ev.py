# -*- coding: utf-8 -*-
"""
calc_ev.py: Расчет математического ожидания (EV) по ступеням мартингейла для пар.
Expected Value (EV) calculation tool evaluating martingale risk steps against historical outcomes.

[Arena.ai Agent / Рефакторинг]:
  - RU: Структурированные двуязычные комментарии к блокам.
  - EN: Structured bilingual block comments.
[DeepSeek / Исходный код: Расчет EV]:
  - RU: Расчет EV на серию для 4 и 5 ступеней мартингейла по статистике wins_by_attempt.
  - EN: Series EV calculation across 4-step and 5-step martingale ladders using attempt statistics.
"""
import json
from pathlib import Path

# =====================================================================
# [DeepSeek / Исходный код: Параметры ступеней мартингейла]
# RU: Сетки ставок (4 шага и 5 шагов) и фиксированная выплата брокера (92%).
# EN: Martingale progression steps (4 vs 5 steps) and broker payout constant.
# =====================================================================
STEPS_4 = [1.0, 2.3, 5.29, 12.17]
STEPS_5 = [1.0, 2.3, 5.29, 12.17, 27.98]
PAYOUT = 0.92


# =====================================================================
# [DeepSeek / Исходный код: Расчет профита и EV]
# RU: Формулы чистого профита при выигрыше на шаге и математического ожидания серии.
# EN: Formulas for net profit on winning step and expected value per trade series.
# =====================================================================
def profit_at_step(steps: list, step_idx: int) -> float:
    """RU: Профит при победе на шаге. / EN: Net profit if win occurs on step_idx."""
    bet = steps[step_idx]
    prev_loss = sum(steps[:step_idx])
    return bet * PAYOUT - prev_loss


def ev_for_steps(stats: dict, steps: list):
    """RU: Расчет EV на серию для ступеней. / EN: Calculate expected value for step series."""
    K = len(steps) - 1
    total_ev = 0.0
    wins_by_attempt = {int(k): v for k, v in stats.get("wins_by_attempt", {}).items()}

    for attempt in range(1, K + 2):
        w = wins_by_attempt.get(attempt, 0)
        if attempt <= len(steps) and w > 0:
            profit = profit_at_step(steps, attempt - 1)
            total_ev += w * profit
        elif w > 0:
            loss = sum(steps)
            total_ev -= w * loss

    series_losses = stats.get("series_losses", 0)
    loss = sum(steps)
    total_ev -= series_losses * loss

    total_series = stats.get("series_total", 0)
    return total_ev, total_series


# =====================================================================
# [DeepSeek / Исходный код: Точка входа calc_ev]
# RU: Чтение pair_stats_flip_core.json и вывод сводной таблицы EV.
# EN: Read pair_stats_flip_core.json and print comparative EV table.
# =====================================================================
def main():
    stats_file = Path("pair_stats_flip_core.json")
    if not stats_file.exists():
        print(f"❌ {stats_file} не найден")
        return

    d = json.loads(stats_file.read_text(encoding="utf-8"))

    print(f"{'PAIR':22} {'4-step EV':>12} {'5-step EV':>12} {'series WR':>10} {'n':>5}")
    print("-" * 70)

    ev4_total = ev5_total = 0.0
    positive_4 = positive_5 = 0

    for pair in sorted(d.keys()):
        stats = d[pair]
        if stats.get("series_total", 0) < 30:
            continue

        ev4, n = ev_for_steps(stats, STEPS_4)
        ev5, _ = ev_for_steps(stats, STEPS_5)

        ev4_total += ev4
        ev5_total += ev5
        if ev4 > 0:
            positive_4 += 1
        if ev5 > 0:
            positive_5 += 1

        if ev4 > 0 or ev5 > 0:
            print(f"{pair:22} {ev4:>+11.2f} {ev5:>+11.2f} {stats['series_winrate']:>9.1f}% {n:>5}")

    print()
    print("ИТОГО:")
    print(f"  4-step EV: {ev4_total:+.2f} (положительных пар: {positive_4})")
    print(f"  5-step EV: {ev5_total:+.2f} (положительных пар: {positive_5})")


if __name__ == "__main__":
    main()
