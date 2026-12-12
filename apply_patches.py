import os, json

# 1. config.json & config.default.json
for cf in ["config.json", "config.default.json"]:
    if os.path.exists(cf):
        c = json.load(open(cf))
        c["pause_after_consecutive_losses"] = 4
        c["pause_duration_minutes"] = 30
        c["reset_bet_after_losses"] = 6
        json.dump(c, open(cf, "w"), indent=2, ensure_ascii=False)

# 2. config_manager.py
if os.path.exists("config_manager.py"):
    cm = open("config_manager.py").read()
    if "\"pause_after_consecutive_losses\": 4" not in cm:
        cm = cm.replace("\"pause_after_losses\": 4,\n    \"pause_after_losses_sec\": 1800,",
                        "\"pause_after_losses\": 4,\n    \"pause_after_losses_sec\": 1800,\n    \"pause_after_consecutive_losses\": 4,\n    \"pause_duration_minutes\": 30,\n    \"reset_bet_after_losses\": 6,")
        open("config_manager.py", "w").write(cm)

# 3. trader_state.py
if os.path.exists("trader_state.py"):
    ts = open("trader_state.py").read()
    if "self.pair_consecutive_losses" not in ts:
        ts = ts.replace("self.adaptive_series_trades: int = 0",
                        "self.adaptive_series_trades: int = 0\n        self.pair_consecutive_losses: dict = {}\n        self.global_consecutive_losses: int = 0")
        open("trader_state.py", "w").write(ts)

# 4. execution_engine.py
if os.path.exists("execution_engine.py"):
    ee = open("execution_engine.py").read()
    if "_reset_bet_after = int(CFG.get(\"reset_bet_after_losses\", 6))" not in ee:
        old_calc = """        expected_bet = round(_start_bet * (_mult ** (cur_step - 1)), 2)
        if abs(cur_bet - expected_bet) > 0.05:
            cur_bet = expected_bet
            state.adaptive_bet = cur_bet"""
        new_calc = """        _reset_bet_after = int(CFG.get("reset_bet_after_losses", 6))
        if cur_step > _reset_bet_after:
            cur_bet = _start_bet
            state.adaptive_bet = cur_bet
            logger.info(
                f"   🛡 [ЗАЩИТА СТАВКИ] Шаг серии {cur_step} > {_reset_bet_after} — ставка сброшена к базе ${_start_bet:.2f} "
                f"(попытка {cur_step}/{_max_steps}, PnL серии: ${series_pnl:+.2f})"
            )
        else:
            expected_bet = round(_start_bet * (_mult ** (cur_step - 1)), 2)
            if abs(cur_bet - expected_bet) > 0.05:
                cur_bet = expected_bet
                state.adaptive_bet = cur_bet"""
        ee = ee.replace(old_calc, new_calc)

    if "На паре {pair} получено {p_losses} минуса подряд" not in ee:
        old_l = """            loss_amount = abs(float(deal_profit)) if deal_profit and deal_profit < 0 else cur_bet
            state.adaptive_series_pnl -= loss_amount
            state.adaptive_series_trades += 1
            state.last_delta = -loss_amount
            old_step = state.adaptive_step
            state.adaptive_step += 1"""
        new_l = """            loss_amount = abs(float(deal_profit)) if deal_profit and deal_profit < 0 else cur_bet
            state.adaptive_series_pnl -= loss_amount
            state.adaptive_series_trades += 1
            state.last_delta = -loss_amount
            old_step = state.adaptive_step
            state.adaptive_step += 1

            if state is not None:
                state.pair_consecutive_losses[pair] = state.pair_consecutive_losses.get(pair, 0) + 1
                state.global_consecutive_losses += 1
                p_losses = state.pair_consecutive_losses[pair]
                g_losses = state.global_consecutive_losses

                if p_losses >= 2:
                    logger.warning(f"⚠️ [РОТАЦИЯ] На паре {pair} получено {p_losses} минуса подряд! Принудительная смена пары перед следующим шагом.")
                    state.pair_consecutive_losses[pair] = 0
                    state.mark_bad_pair(pair, minutes=10)
                    state.change_pair(reason=f"2 минуса подряд на {pair}")

                max_consec = int(CFG.get("pause_after_consecutive_losses", 4))
                p_min = float(CFG.get("pause_duration_minutes", 30))
                if max_consec > 0 and g_losses >= max_consec:
                    p_sec = int(p_min * 60)
                    logger.critical(f"\\n🛑 CRITICAL: {g_losses} УБЫТКОВ ПОДРЯД (GLOBAL) — ПАУЗА НА {p_min:.0f} МИНУТ ({p_sec} сек)...")
                    state.global_consecutive_losses = 0
                    if stopper and hasattr(stopper, "sleep"):
                        await stopper.sleep(p_sec)
                    else:
                        await asyncio.sleep(p_sec)"""
        ee = ee.replace(old_l, new_l)

        # Сброс ставки при шаге > 6
        old_step_set = """                state.adaptive_bet = round(_start_bet * (_mult ** (state.adaptive_step - 1)), 2)"""
        new_step_set = """                if state.adaptive_step > _reset_bet_after:
                    state.adaptive_bet = _start_bet
                else:
                    state.adaptive_bet = round(_start_bet * (_mult ** (state.adaptive_step - 1)), 2)"""
        ee = ee.replace(old_step_set, new_step_set)

    # Победа: сброс счетчиков
    if "state.global_consecutive_losses = 0" not in ee:
        ee = ee.replace("if is_win:\n            win_profit",
                        "if is_win:\n            if state is not None:\n                if pair in state.pair_consecutive_losses:\n                    state.pair_consecutive_losses[pair] = 0\n                state.global_consecutive_losses = 0\n            win_profit")
    open("execution_engine.py", "w").write(ee)

# 5. analyzer_bot.py: фильтрация bad_pairs при ротации догона
if os.path.exists("analyzer_bot.py"):
    ab = open("analyzer_bot.py").read()
    ab = ab.replace("other_pairs = [p for p in self.state.pairs if p != current_pair]",
                    "other_pairs = [p for p in self.state.pairs if p != current_pair and not self.state.is_bad_pair(p)]")
    open("analyzer_bot.py", "w").write(ab)

print("🎉 Все 3 защитных механизма успешно применены!")

