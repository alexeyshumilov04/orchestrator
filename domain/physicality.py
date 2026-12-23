"""Скейлер физичности: границы величин и приведение значений к ним.

Модуль не содержит имён полей/карт/кубов и числовых порогов (правило 1):
границы и способ приведения приходят из ДАННЫХ:

  * проектный граф (`ontology_project/<поле>.yaml`) → секция ``physicality``
    (``method`` и ``ranges``) — жёсткие ФИЗИЧЕСКИЕ границы величин; это не
    пороги скрининга ``thresholds`` (они проверяются QA/QC отдельно);
  * без секции ``physicality`` физические границы НЕ выдумываются из
    ``thresholds``: «неизвестное ≠ ложь», преобразование не применяется;
  * связь роль → куб/карта — из ``config.yaml`` (``checks.properties``);
  * способ приведения — из ``maps.geology`` (ключ ``physicality``: строка
    ``clip|normalize|none`` или словарь с ``method``) либо из
    ``physicality.method`` проекта (``clip`` — по умолчанию, ``normalize`` —
    линейное растяжение наблюдаемого диапазона в физический, ``none`` — только
    фиксация нарушения без изменения значений).

Что делает:
  * :func:`load_rules` — правила физичности из данных;
  * :func:`apply_bounds` — привести массив значений (NaN сохраняются) к
    границам и вернуть ``(новый массив, отчёт)``; отчёт содержит min/max до и
    после, сколько значений было ниже/выше границы и насколько они изменены;
  * :func:`workflow_truncation` — параметры штатного отсечения tNavigator
    (``output_trunc_*`` для функции интерполяции ГИС) из тех же границ.

«Неизвестное ≠ ложь»: нет границы для величины — преобразование не применяется
и в отчёте остаётся ``applied: false`` с причиной; значения NaN не становятся
нулём.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

try:                                             # numpy нужен картам/полям
    import numpy as np
except Exception:                                # noqa: BLE001 — деградация без numpy
    np = None


def normalize_name(name) -> str:
    """Нормализованное имя величины: регистр, подчёркивания, пробелы не важны."""
    return re.sub(r"[^a-z0-9]+", "", str(name or "").lower())


@dataclass(frozen=True)
class Bounds:
    """Физические границы одной величины (None — сторона не ограничена)."""

    name: str
    lo: float | None = None
    hi: float | None = None
    source: str = ""

    def to_dict(self) -> dict:
        return {"name": self.name, "lo": self.lo, "hi": self.hi,
                "source": self.source}


@dataclass
class PhysicalRules:
    """Правила физичности, прочитанные из данных проекта."""

    ranges: dict[str, Bounds]
    method: str = "clip"
    source: str = ""

    def bounds(self, name) -> Bounds | None:
        key = normalize_name(name)
        if key in self.ranges:
            return self.ranges[key]
        return None

    def to_dict(self) -> dict:
        return {key: value.to_dict() for key, value in self.ranges.items()}

    def __bool__(self) -> bool:
        return bool(self.ranges)


def _as_float(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("", "none", "null", "nan"):
            return None
        if text in ("inf", "+inf", "infinity"):
            return float("inf")
        if text in ("-inf", "-infinity"):
            return float("-inf")
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_range(value) -> tuple[float | None, float | None] | None:
    """Значение из данных → (lo, hi). Поддержаны [lo, hi] и {min, max}."""
    if isinstance(value, dict):
        lo = _as_float(value.get("min", value.get("lo", value.get("lower"))))
        hi = _as_float(value.get("max", value.get("hi", value.get("upper"))))
    elif isinstance(value, (list, tuple)) and len(value) == 2:
        lo, hi = _as_float(value[0]), _as_float(value[1])
    else:
        return None
    if lo is not None and hi is not None and lo > hi:
        return None
    if lo is None and hi is None:
        return None
    return lo, hi


def _section_ranges(raw) -> dict:
    """Достать словарь «имя → границы» из секции physicality/thresholds."""
    if not isinstance(raw, dict):
        return {}
    inner = raw.get("ranges")
    if isinstance(inner, dict):
        return inner
    # формат «имя → [lo, hi]»; служебные ключи метода пропускаем
    out: dict = {}
    for key, value in raw.items():
        if str(key).lower() in ("method", "enabled", "source", "note", "comment"):
            continue
        if isinstance(value, (list, tuple, dict)):
            out[str(key)] = value
    return out


def load_rules(project: dict | None, cfg=None) -> PhysicalRules:
    """Прочитать физические границы из проектного YAML (+ связи ролей из cfg).

    Приоритет источников: ``physicality.ranges`` → ``physicality`` (плоско) →
    ``thresholds``. Связи роль→куб из ``checks.properties`` добавляют алиасы,
    чтобы границы находились и по роли (poro), и по имени куба/карты (PORO).
    """
    project = project if isinstance(project, dict) else {}
    phys = project.get("physicality")
    method = "clip"
    source = "project.physicality"
    raw = _section_ranges(phys) if isinstance(phys, dict) else {}
    if isinstance(phys, dict):
        method = str(phys.get("method") or method)
    if cfg is not None and hasattr(cfg, "get"):
        configured = cfg.get("maps.geology.physicality")
        if isinstance(configured, str) and configured.strip():
            method = configured.strip()
        elif isinstance(configured, dict) and configured.get("method"):
            method = str(configured.get("method"))
    if not raw:
        # «неизвестное != ложь»: thresholds — это пороги СКРИНИНГА (cut-off),
        # а не физические границы. Без явной секции physicality физичность
        # не выдумывается; проверка/скейлер честно сообщают, что границ нет.
        return PhysicalRules(ranges={}, method=method, source="")

    entries: dict[str, tuple[float | None, float | None, str]] = {}
    for name, value in raw.items():
        parsed = _parse_range(value)
        if parsed is None:
            continue
        lo, hi = parsed
        entries[normalize_name(name)] = (lo, hi, f"{source}.{name}")

    # Алиасы «роль → куб» из данных config: границы, заданные для роли,
    # доступны по имени куба/карты, и наоборот.
    props = None
    if cfg is not None and hasattr(cfg, "get"):
        props = cfg.get("checks.properties")
    if isinstance(props, dict):
        for role, item in props.items():
            cube = item.get("cube") if isinstance(item, dict) else None
            if not cube:
                continue
            role_key, cube_key = normalize_name(role), normalize_name(cube)
            if role_key in entries and cube_key not in entries:
                entries[cube_key] = entries[role_key]
            elif cube_key in entries and role_key not in entries:
                entries[role_key] = entries[cube_key]

    ranges = {key: Bounds(name=key, lo=lo, hi=hi, source=src)
              for key, (lo, hi, src) in entries.items()}
    return PhysicalRules(ranges=ranges, method=method, source=source)


def _stats(values) -> dict:
    """min/max/mean по конечным значениям (без NaN); пусто → None."""
    if values is None:
        return {"count": 0, "min": None, "max": None, "mean": None}
    finite = np.asarray(values, dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return {"count": 0, "min": None, "max": None, "mean": None}
    return {"count": int(finite.size), "min": float(finite.min()),
            "max": float(finite.max()), "mean": float(finite.mean())}


def apply_bounds(values, bounds: Bounds | None, *, method: str = "clip",
                 name: str = "") -> tuple[object, dict]:
    """Привести значения к физическим границам и вернуть (массив, отчёт).

    ``clip`` — значения ниже ``lo`` заменяются на ``lo``, выше ``hi`` — на ``hi``
    (значения внутри и NaN не меняются). ``normalize`` — наблюдаемый диапазон
    линейно растягивается в ``[lo, hi]`` (только при обеих конечных границах).
    ``none`` — значения не меняются, но нарушения фиксируются в отчёте.
    """
    arr = np.asarray(values, dtype=float).copy()
    report: dict = {"method": str(method or "clip"), "applied": False,
                    "bounds": bounds.to_dict() if bounds is not None else None,
                    "before": _stats(arr), "after": _stats(arr)}
    if bounds is None or (bounds.lo is None and bounds.hi is None):
        report["reason"] = "физический диапазон величины не задан в данных"
        return arr, report
    method = str(method or "clip").strip().lower()
    finite = np.isfinite(arr)
    if not finite.any():
        report["reason"] = "нет конечных значений"
        return arr, report
    if method == "none":
        below = int(np.sum(finite & (arr < bounds.lo))) if bounds.lo is not None else 0
        above = int(np.sum(finite & (arr > bounds.hi))) if bounds.hi is not None else 0
        report.update({"below": below, "above": above,
                       "violations": below + above, "applied": False,
                       "reason": "метод none — значения не изменяются"})
        return arr, report

    below = above = 0
    if method == "normalize":
        if bounds.lo is None or bounds.hi is None or bounds.hi <= bounds.lo:
            report["reason"] = "normalize требует обеих конечных границ lo < hi"
            return arr, report
        obs = arr[finite]
        obs_lo, obs_hi = float(obs.min()), float(obs.max())
        if not obs_hi > obs_lo:
            report["reason"] = "наблюдаемый диапазон вырожден — растягивать нечего"
            return arr, report
        arr[finite] = bounds.lo + (obs - obs_lo) * ((bounds.hi - bounds.lo)
                                                    / (obs_hi - obs_lo))
        report.update({"applied": True, "below": 0, "above": 0, "violations": 0,
                       "observed_range": [obs_lo, obs_hi],
                       "factor": float((bounds.hi - bounds.lo)
                                       / (obs_hi - obs_lo))})
        report["after"] = _stats(arr)
        return arr, report

    # clip (по умолчанию)
    if bounds.lo is not None:
        mask = finite & (arr < bounds.lo)
        below = int(mask.sum())
        arr[mask] = bounds.lo
    if bounds.hi is not None:
        mask = finite & (arr > bounds.hi)
        above = int(mask.sum())
        arr[mask] = bounds.hi
    changed = below + above
    total = int(finite.sum())
    before, after = report["before"], report["after"]
    max_shift = 0.0
    if before["min"] is not None and after["min"] is not None:
        max_shift = max(max_shift, abs(before["min"] - after["min"]))
    if before["max"] is not None and after["max"] is not None:
        max_shift = max(max_shift, abs(before["max"] - after["max"]))
    report.update({"applied": True, "below": below, "above": above,
                   "violations": changed, "changed": changed,
                   "changed_share": (float(changed) / total) if total else 0.0,
                   "max_shift": max_shift})
    report["after"] = _stats(arr)
    return arr, report


def workflow_truncation(bounds: Bounds | None, *, method: str = "clip") -> dict:
    """Параметры штатного отсечения tNavigator из физических границ.

    Возвращает словарь аргументов ``output_trunc_*`` для функции
    ``grid_property_interpolate_by_wells_log_3d`` (машинные аргументы шаблона
    ``domain/templates/grid_property_interpolate_by_wells_log_3d.txt``).
    ``clip`` включает те стороны, границы которых конечны; при ``none`` или
    отсутствии границ возвращается пустой словарь (значения не отсекаются).
    """
    if bounds is None or str(method or "clip").strip().lower() == "none":
        return {}
    out: dict = {}
    if bounds.lo is not None and np.isfinite(bounds.lo):
        out.update({"output_trunc_use_min": True,
                    "output_trunc_min": float(bounds.lo)})
    if bounds.hi is not None and np.isfinite(bounds.hi):
        out.update({"output_trunc_use_max": True,
                    "output_trunc_max": float(bounds.hi)})
    if out:
        out["output_trunc_type"] = "clamp"
    return out
