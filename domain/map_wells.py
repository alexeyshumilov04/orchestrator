"""Независимые скважинные значения для привязки карт (данные, не код).

Модуль не содержит имён полей/маркеров/кубов: всё берётся из проектного графа
(`pipeline`, `petrophysics`, `saturation`, `structural`, `markers`, `inputs`) и
конфигурации (`checks.properties`). Он отвечает за:

  * чтение отбивок (строка кровли для пары `*_top`/`*_base`), траекторий
    (`Wells/<well>.txt`) и LAS-кривых из каталога прогона;
  * формирование для каждой карты списка независимых наблюдений
    ``{well, x, y, value, source}``:
      - структурная карта горизонта — отметка Z ствола на глубине маркера;
      - карта толщины, заданная формулой из двух горизонтов, — разность отметок
        этих горизонтов в скважине;
      - карта свойства — среднее (непрерывное) или мода (категориальное) кривой
        ГИС по интервалу между маркерами;
      - производная карта — значение по правилу (`so_from_swat` и т.п.);
  * честный отказ: для карты без независимого скважинного измерения
    возвращается причина, а не выдуманное значение.
"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np

from .geostat import read_las
from .welltops import read_welltops


def _obj_name(value) -> str:
    if isinstance(value, dict):
        return str(value.get("obj_name") or value.get("name") or "")
    return ""


def _iter_steps(project: dict):
    for stage in (project or {}).get("pipeline") or []:
        if not isinstance(stage, dict):
            continue
        for step in stage.get("steps") or []:
            if isinstance(step, dict):
                yield step


def _trajectories(run_dir: Path) -> dict[str, list[list[float]]]:
    out: dict[str, list[list[float]]] = {}
    wdir = Path(run_dir) / "Wells"
    if not wdir.is_dir():
        return out
    for path in sorted(wdir.glob("*.txt")):
        rows: list[list[float]] = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            try:
                rows.append([float(v) for v in parts[:4]])
            except (TypeError, ValueError):
                continue
        if rows:
            rows.sort(key=lambda r: r[0])
            out[path.stem] = rows
    return out


def _at(traj: list[list[float]], md: float | None):
    """(x, y, z) ствола на глубине MD (линейная интерполяция)."""
    if not traj or md is None:
        return None
    arr = np.asarray(traj, dtype=float)
    if not (arr[0, 0] - 1.0e-6 <= float(md) <= arr[-1, 0] + 1.0e-6):
        return None
    return (float(np.interp(float(md), arr[:, 0], arr[:, 1])),
            float(np.interp(float(md), arr[:, 0], arr[:, 2])),
            float(np.interp(float(md), arr[:, 0], arr[:, 3])))


def _logs(run_dir: Path, project: dict) -> dict[str, dict]:
    inputs = (project or {}).get("inputs") or {}
    rel = str(inputs.get("logs") or "")
    if not rel:
        return {}
    root = Path(run_dir) / rel
    files = sorted(root.glob("*.las")) if root.is_dir() else (
        [root] if root.is_file() else [])
    out: dict[str, dict] = {}
    for path in files:
        if path.name.startswith("._") or not path.is_file():
            continue
        las = read_las(path)
        well = str(las.get("well") or "").strip() or path.stem
        if well and las.get("data"):
            out[well] = las
    return out


def _interval(project: dict) -> tuple[str, str]:
    structural = (project or {}).get("structural") or {}
    markers = (project or {}).get("markers") or {}
    top = str(structural.get("interval_top_marker") or markers.get("reservoir_top") or "")
    base = str(structural.get("interval_base_marker") or markers.get("reservoir_base") or "")
    return top, base


def _horizon_steps(project: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for step in _iter_steps(project):
        objs = step.get("objects") or {}
        if "result_horizon" not in objs or "well_marker" not in objs:
            continue
        name = _obj_name(objs.get("result_horizon"))
        marker = _obj_name(objs.get("well_marker"))
        if name and marker:
            out[name] = marker
    return out


_HORIZON_RE = re.compile(r'horizon\s*\(\s*["\']([^"\']+)["\']\s*\)')


def _formula_maps(project: dict) -> dict[str, list[str]]:
    """Карты по формуле из горизонтов: имя → список имён горизонтов."""
    out: dict[str, list[str]] = {}
    for step in _iter_steps(project):
        objs = step.get("objects") or {}
        name = _obj_name(objs.get("result_map_2d"))
        formula = str((step.get("parameters") or {}).get("formula") or "")
        if not name or not formula:
            continue
        names = _HORIZON_RE.findall(formula)
        if names:
            out[name] = names
    return out


def _cube_specs(project: dict) -> dict[str, dict]:
    """Спецификации карт по секциям проекта и шагам пайплайна."""
    specs: dict[str, dict] = {}
    petro = (project or {}).get("petrophysics") or {}
    for item in petro.get("cubes") or []:
        if isinstance(item, dict) and item.get("cube") and item.get("log"):
            specs[str(item["cube"])] = {"kind": "continuous",
                                        "log": str(item["log"])}
    sat = (project or {}).get("saturation") or {}
    for item in sat.get("cubes") or []:
        if isinstance(item, dict) and item.get("cube") and item.get("log"):
            specs[str(item["cube"])] = {"kind": "continuous",
                                        "log": str(item["log"])}
    so = dict(sat.get("so_from_swat") or {})
    if so.get("target_cube") and so.get("source_cube"):
        specs[str(so["target_cube"])] = {"kind": "derived",
                                         "source_cube": str(so["source_cube"]),
                                         "form": str(so.get("form") or "")}
    # Категориальные свойства: шаг, создающий свойство по кривой ГИС напрямую
    # (вход `well_log`, а не blocked_wells).
    for step in _iter_steps(project):
        objs = step.get("objects") or {}
        if "result_grid_property" in objs and "well_log" in objs:
            target = _obj_name(objs.get("result_grid_property"))
            log = _obj_name(objs.get("well_log"))
            if target and log:
                specs[target] = {"kind": "categorical", "log": log}
    return specs


def _las_values(las: dict, log: str, top_md: float, base_md: float) -> list[float]:
    mnems = [str(m).upper() for m in (las.get("mnems") or [])]
    key = str(log).upper()
    if key not in mnems:
        return []
    idx = mnems.index(key)
    null = las.get("null")
    depth_idx = 0
    out: list[float] = []
    for row in las.get("data") or []:
        if len(row) <= idx or len(row) <= depth_idx:
            continue
        depth = float(row[depth_idx])
        if depth < top_md - 1.0e-6 or depth > base_md + 1.0e-6:
            continue
        value = float(row[idx])
        if null is not None and abs(value - float(null)) < 1.0e-3:
            continue
        if abs(value) > 1.0e28:
            continue
        out.append(value)
    return out


def _mode(values: list[float]) -> float | None:
    if not values:
        return None
    rounded = [round(float(v), 6) for v in values]
    counts: dict[float, int] = {}
    for v in rounded:
        counts[v] = counts.get(v, 0) + 1
    return float(max(counts, key=lambda k: counts[k]))


def build_samples(run_dir: Path, project: dict, cfg=None) -> dict[str, dict]:
    """Собрать независимые скважинные наблюдения по картам прогона.

    Возвращает ``{имя_карты: {kind, source, samples, reason?}}``; отсутствие
    скважинного измерения для карты отражается в ``reason`` (не подменяется).
    """
    run_dir = Path(run_dir)
    project = project if isinstance(project, dict) else {}
    inputs = project.get("inputs") or {}
    welltop_rel = inputs.get("welltop")
    tops = read_welltops(run_dir / str(welltop_rel)) if welltop_rel else {}
    trajs = _trajectories(run_dir)
    logs = _logs(run_dir, project)
    top_marker, base_marker = _interval(project)
    out: dict[str, dict] = {}

    def _add(name: str, kind: str, source: str, samples: list[dict]) -> None:
        item = {"kind": kind, "source": source, "samples": samples}
        if not samples:
            item["reason"] = "нет независимых скважинных значений"
        out[name] = item

    # -- структурные горизонты ---------------------------------------------------
    horizons = _horizon_steps(project)
    for name, marker in horizons.items():
        samples: list[dict] = []
        for well, marks in tops.items():
            md = next((d for m, d in marks
                       if str(m).upper() == str(marker).upper()), None)
            if md is None:
                continue
            pos = _at(trajs.get(well) or [], md)
            if pos is None:
                continue
            x, y, z = pos
            samples.append({"well": well, "x": x, "y": y, "value": z,
                            "source": f"marker:{marker}", "md": md})
        _add(name, "continuous", "well marker", samples)

    # -- карты толщин по формуле горизонтов -------------------------------------
    for name, horizon_names in _formula_maps(project).items():
        if len(horizon_names) != 2:
            _add(name, "continuous", "formula", [])
            continue
        first, second = horizon_names
        m1, m2 = horizons.get(first), horizons.get(second)
        if not m1 or not m2:
            _add(name, "continuous", "formula", [])
            continue
        samples = []
        for well, marks in tops.items():
            by_marker = {str(m).upper(): d for m, d in marks}
            md1 = by_marker.get(str(m1).upper())
            md2 = by_marker.get(str(m2).upper())
            if md1 is None or md2 is None:
                continue
            mid = 0.5 * (float(md1) + float(md2))
            pos = _at(trajs.get(well) or [], mid)
            p1 = _at(trajs.get(well) or [], md1)
            p2 = _at(trajs.get(well) or [], md2)
            if pos is None or p1 is None or p2 is None:
                continue
            x, y, _z = pos
            samples.append({"well": well, "x": x, "y": y,
                            "value": float(p1[2]) - float(p2[2]),
                            "source": f"{first}-{second}", "md": mid})
        _add(name, "continuous", "formula", samples)

    # -- свойства по кривым ГИС --------------------------------------------------
    specs = _cube_specs(project)
    for name, spec in specs.items():
        kind = str(spec.get("kind") or "")
        log = str(spec.get("log") or "")
        samples = []
        for well, marks in tops.items():
            if not log:
                continue
            by_marker = {str(m).upper(): d for m, d in marks}
            md_top = by_marker.get(top_marker.upper()) if top_marker else None
            md_base = by_marker.get(base_marker.upper()) if base_marker else None
            if md_top is None or md_base is None:
                continue
            mid = 0.5 * (float(md_top) + float(md_base))
            pos = _at(trajs.get(well) or [], mid)
            las = logs.get(well)
            if pos is None or las is None:
                continue
            vals = _las_values(las, log, float(md_top), float(md_base))
            if not vals:
                continue
            value = _mode(vals) if kind == "categorical" else float(np.mean(vals))
            if value is None or not np.isfinite(value):
                continue
            x, y, _z = pos
            samples.append({"well": well, "x": x, "y": y, "value": float(value),
                            "source": f"log:{log}", "md": mid})
        if kind == "continuous":
            _add(name, "continuous", f"log:{log}", samples)
        elif kind == "categorical":
            _add(name, "categorical", f"log:{log}", samples)
        elif kind == "derived":
            source_cube = str(spec.get("source_cube") or "")
            source_spec = specs.get(source_cube) or {}
            source_samples = (out.get(source_cube) or {}).get("samples") or []
            derived: list[dict] = []
            form = str(spec.get("form") or "")
            if source_samples and ("one_minus" in form or not form):
                for item in source_samples:
                    try:
                        value = 1.0 - float(item.get("value"))
                    except (TypeError, ValueError):
                        continue
                    derived.append({**item, "value": value,
                                    "source": f"1-{source_cube}"})
            _add(name, "continuous", f"1-{source_cube}", derived)

    return out
