"""Конвертация таблицы отбивок поля в ПЛОСКУЮ таблицу для импорта маркеров.

Зачем: шаг tNavigator `marker_import_txt_format` ожидает плоскую таблицу с колонками
`Well, Marker, MD` (default-шаблон: `columns=["Well", "Marker", "MD"]`). Если файл поля в
другом формате (проверено на ТЕСТ2: Petrel Well Tops), импорт не создаёт маркеров, и
потребители роли `reservoir_top` падают с «Parameter "Well Marker" is not valid».

Правила чтения форматов — ДАННЫЕ онтологии (`ontology/input_recognition_rules.yaml →
formats`); доменных имён в коде нет. Инструмент НИКОГДА не пишет в каталог данных поля:
результат кладётся туда, куда указано (`--out`), по умолчанию — в stdout.

Использование:
    python tools/prepare_marker_table.py --source <файл отбивок> [--out <файл>] [--dry]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SENTINEL_BLANKS = (-999.0, -999.2, -999.25, 9999900.0)


def _read_text(path: Path) -> str:
    """Прочитать файл, перебрав кодировки (Petrel-файлы бывают в cp1251)."""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp1251", "utf-16"):
        try:
            return raw.decode(enc)
        except Exception:  # noqa: BLE001
            continue
    return raw.decode("utf-8", errors="replace")


def _marker_suffixes() -> tuple[list[str], list[str]]:
    """Суффиксы меток кровли/подошвы — из онтологии (данные, не код)."""
    path = Path(__file__).resolve().parents[1] / "ontology" / "input_recognition_rules.yaml"
    if not path.is_file():
        return [], []
    try:
        import yaml
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:                                   # noqa: BLE001 — данные опциональны
        return [], []
    markers = dict(data.get("markers") or {})
    top = [str(x) for x in ((markers.get("top") or {}).get("suffix_patterns") or [])]
    base = [str(x) for x in ((markers.get("base") or {}).get("suffix_patterns") or [])]
    return top, base


def _label_matches(label: str, suffixes: list[str]) -> bool:
    text = str(label or "").strip().upper()
    if not text:
        return False
    return any(text.endswith(str(s).strip().upper()) for s in suffixes if str(s).strip())


def select_marker_rows(rows: list[tuple[str, str, float, str]],
                       *, top_suffixes: list[str] | None = None,
                       base_suffixes: list[str] | None = None
                       ) -> tuple[list[tuple[str, str, float, str]], dict]:
    """Оставить по одной строке на (скважина, маркер): строку КРОВЛИ.

    Файл поля хранит пару `*_top`/`*_base` на каждый маркер. Импорт маркеров
    tNavigator при двух строках усредняет глубины (проверено по `BAJ_markers.txt`:
    `1;2518.800/2497.900`), и горизонт перестаёт точно садиться на отбивку.
    Здесь выбирается строка с меткой кровли (суффиксы — из онтологии); строки
    без меток (плоская таблица из 3 колонок) сохраняются как есть.
    """
    if top_suffixes is None or base_suffixes is None:
        top_default, base_default = _marker_suffixes()
        top_suffixes = top_default if top_suffixes is None else top_suffixes
        base_suffixes = base_default if base_suffixes is None else base_suffixes
    groups: dict[tuple[str, str], list[tuple[str, str, float, str]]] = {}
    order: list[tuple[str, str]] = []
    for row in rows:
        key = (str(row[0]), str(row[1]))
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(row)
    out: list[tuple[str, str, float, str]] = []
    dropped = 0
    for key in order:
        group = groups[key]
        if len(group) == 1:
            out.append(group[0])
            continue
        top_rows = [r for r in group if _label_matches(r[3], top_suffixes or [])]
        if top_rows:
            keep = top_rows
        else:
            keep = [r for r in group
                    if not _label_matches(r[3], base_suffixes or [])]
            if not keep:
                keep = group
        dropped += len(group) - len(keep)
        out.extend(keep)
    return out, {"rows_before": len(rows), "rows_after": len(out),
                 "dropped": dropped,
                 "top_suffixes": list(top_suffixes or []),
                 "base_suffixes": list(base_suffixes or [])}


def parse_well_tops_detailed(path: Path) -> tuple[list[tuple[str, str, float, str]], str]:
    """Как :func:`parse_well_tops`, но с меткой строки (`*_top`/`*_base`)."""
    lines = _read_text(path).splitlines()
    head = (lines[0] if lines else "").strip()

    # Petrel Well Tops: колонки X Y Z MD Type "Surface Name" "Well Name" Interpreter
    if head.lower().startswith("#petrel") or "petrel well tops" in head.lower():
        rows: list[tuple[str, str, float, str]] = []
        for line in lines:
            s = line.strip()
            if not s or s.startswith("#") or s.upper().startswith(("BEGIN", "END", "VERSION")):
                continue
            quoted = [q for q in re.findall(r'"([^"]*)"', s)]
            if len(quoted) < 2:
                continue
            marker, well = quoted[0].strip(), quoted[1].strip()
            nums = [t for t in s.split() if re.fullmatch(r"-?\d+(\.\d+)?", t)]
            if not marker or not well or len(nums) < 3:
                continue
            try:
                depth = float(nums[3]) if len(nums) >= 4 else float(nums[2])
            except ValueError:
                continue
            if any(abs(depth - b) < 1e-6 for b in SENTINEL_BLANKS):
                continue
            rows.append((well, marker, depth, ""))
        return rows, "petrel_well_tops"

    # Плоская таблица: `well, marker, MD, label` — метка строки сохраняется.
    rows = []
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.replace(",", " ").replace("\t", " ").split()
        if len(parts) < 3:
            continue
        depth = None
        for tok in parts[2:]:
            try:
                depth = float(tok)
            except ValueError:
                continue
            break
        if depth is None:
            continue
        if any(abs(depth - b) < 1e-6 for b in SENTINEL_BLANKS):
            continue
        label = parts[3] if len(parts) >= 4 else ""
        rows.append((parts[0], parts[1], depth, label))
    return rows, "flat_table"


def parse_well_tops(path: Path) -> tuple[list[tuple[str, str, float]], str]:
    """Разобрать отбивки: [(скважина, маркер, глубина)], имя распознанного формата."""
    detailed, fmt = parse_well_tops_detailed(path)
    return [(w, m, d) for w, m, d, _label in detailed], fmt


def to_flat_table(rows: list[tuple[str, str, float]]) -> str:
    """Плоская таблица `Well Marker MD` (табуляция) БЕЗ строки заголовка.

    tNavigator-импорт `marker_import_txt_format` читает файл с `skip_lines=0`:
    первая строка должна быть данными. Заголовок `Well Marker MD` он пытается
    разобрать как глубину и падает (`'md' (float) value is expected`).
    Имена колонок задаются в шаблоне импорта, а не в файле.
    """
    return "\n".join(f"{w}\t{m}\t{d:.2f}" for w, m, d in rows) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="Подготовка плоской таблицы отбивок для импорта")
    ap.add_argument("--source", required=True, help="файл отбивок поля")
    ap.add_argument("--out", default="", help="куда записать результат (по умолчанию stdout)")
    ap.add_argument("--dry", action="store_true", help="только показать статистику")
    args = ap.parse_args()

    src = Path(args.source)
    if not src.is_file():
        print(f"файл не найден: {src}")
        return 2
    rows, fmt = parse_well_tops(src)
    wells = {w for w, _m, _d in rows}
    markers = {m for _w, m, _d in rows}
    print(f"формат: {fmt} | строк: {len(rows)} | скважин: {len(wells)} | маркеров: {len(markers)}")
    if not rows:
        print("пустая таблица — импорт маркеров не получит данных (проверить формат/кодировку)")
        return 1
    table = to_flat_table(rows)
    if args.dry or not args.out:
        head = "\n".join(table.splitlines()[:5])
        print("--- начало таблицы ---")
        print(head)
        return 0
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(table, encoding="utf-8")
    print(f"записано: {out} ({len(rows)} строк)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
