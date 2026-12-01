#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Smoke-тест analyzer_bot.py через ast.

Проверяет:
1. Все вызовы (Call) ссылаются на имена, которые определены:
   - в модуле (def/class)
   - импортированы
   - являются встроенными (builtins)
   - параметрами функций
   - локальными переменными

Не панацея — но ловит 'висячие' вызовы типа _find_signal_for_step_3.

Запуск:  python3 smoke_test.py
"""

import ast
import builtins
import sys
from pathlib import Path

FILES_TO_CHECK = [
    Path("analyzer_bot.py"),
    Path("analyzer_manual.py"),
    Path("strategy_flip_core.py"),
    Path("strategy_sr_cci.py"),
    Path("strategy_classic.py"),
    Path("strategy_orchestrator.py"),
    Path("config_manager.py"),
    Path("pairs_manager.py"),
    Path("market_data.py"),
    Path("execution_engine.py"),
]

def check_file(file_path: Path) -> bool:
    if not file_path.exists():
        print(f"❌ Файл {file_path} не найден")
        return False

    src = file_path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        print(f"❌ {file_path}: Синтаксическая ошибка: {e}")
        return False

    module_names = set(dir(builtins)) | {"__name__", "__file__", "__doc__", "__builtins__"}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            module_names.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    module_names.add(t.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            module_names.add(node.target.id)
        elif isinstance(node, ast.Import):
            for a in node.names:
                module_names.add(a.asname or a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                module_names.add(a.asname or a.name)

    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            calls.append((node.lineno, node.func.id))

    local_names = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for arg in node.args.args + node.args.kwonlyargs + node.args.posonlyargs:
                local_names.add(arg.arg)
            if node.args.vararg:
                local_names.add(node.args.vararg.arg)
            if node.args.kwarg:
                local_names.add(node.args.kwarg.arg)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    local_names.add(t.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            local_names.add(node.target.id)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            local_names.add(node.target.id)
        elif isinstance(node, ast.For) and isinstance(node.target, ast.Name):
            local_names.add(node.target.id)
        elif isinstance(node, ast.With):
            for item in node.items:
                if item.optional_vars and isinstance(item.optional_vars, ast.Name):
                    local_names.add(item.optional_vars.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            local_names.add(node.name)
        elif isinstance(node, ast.comprehension) and isinstance(node.target, ast.Name):
            local_names.add(node.target.id)

    defined = module_names | local_names
    unknown = [(l, n) for l, n in calls if n not in defined]

    if unknown:
        print(f"⚠ {file_path}: Найдено {len(unknown)} вызовов неизвестных имён (строки: {[l for l, _ in unknown[:5]]})")
        return False
    else:
        print(f"✅ {str(file_path):25}: Все Call-узлы валидны ({len(calls)} вызовов, {len(src.splitlines())} строк)")
        return True

def main():
    print("=== SMOKE TEST: ПРОВЕРКА МОДУЛЕЙ ЧЕРЕЗ AST ===")
    all_ok = True
    for p in FILES_TO_CHECK:
        if not check_file(p):
            all_ok = False

    if not all_ok:
        sys.exit(2)
    print("\n🎉 Все ключевые модули прошли smoke-тест без ошибок имён и синтаксиса!")

if __name__ == "__main__":
    main()
