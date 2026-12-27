"""Независимые скважинные значения для проверки/привязки карт (только для визуализации).

Модуль не содержит имён полей/маркеров/кубов: всё берётся из проектного графа
(``pipeline``, ``petrophysics``, ``saturation``, ``structural``, ``inputs``).

Наблюдения:
  * структурный горизонт — отметка Z ствола на глубине маркера; если маркер
    задан парой top/base с одним именем, берётся среднее (так же строит
    поверхность tNavigator);
  * толщина по формуле горизонтов — разность средних отметок двух маркеров;
  * свойство — среднее (непрерывное) или мода (категориальное) кривой ГИС по
    моделируемому интервалу (границы интервала — средние глубины маркеров);
  * производная карта — значение по правилу ``so_from_swat`` (одна минус).

Бланки (NULL/NaN) отбрасываются; имена скважин сопоставляются без учёта
регистра и дополнительно по UWI. Это ТОЛЬКО наблюдения для визуального слоя:
модель и кубы не изменяются.
"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np

from .geostat import read_las
from .welltops import read_welltops

_HORIZON_RE = re.compile(r'horizon\s*\(\s*["\']([^"\']+)["\']\s*\)')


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
    """Траектории из ``Wells/<well>.txt`` (MD X Y Z). Ключ — имя файла."""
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


def _wellhead_aliases(run_dir: Path, project: dict) -> dict[str, str]:
    """UWI → имя скважины проекта (данные Wellhead; колонки — по заголовку)."""
    inputs = (project or {}).get("inputs") or {}
    rel = str(inputs.get("wellhead") or inputs.get("well_header") or "")
    if not rel:
        return {}
    path = Path(run_dir) / rel
    if not path.is_file():
        return {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    if not lines:
        return {}
    header = [h.strip().lower()
              for h in re.split(r"[\t;,]+|\s{2,}", lines[0].strip())]
    if len(header) < 2:
        header = [h.strip().lower() for h in lines[0].split("\t")]
    try:
        i_uwi = next(i for i, h in enumerate(header)
                     if "uwi" in h or "идентификатор" in h)
    except StopIteration:
        i_uwi = 0
    try:
        i_name = next(i for i, h in enumerate(header)
                      if "well_name" in h or "well name" in h or "имя" in h)
    except StopIteration:
        i_name = 1
    out: dict[str, str] = {}
    for line in lines[1:]:
        parts = re.split(r"[\t;,]+|\s{2,}", line.strip())
        if len(parts) <= max(i_uwi, i_name):
            parts = line.split()
        if len(parts) <= max(i_uwi, i_name):
            continue
        uwi = parts[i_uwi].strip()
        name = parts[i_name].strip()
        if uwi and name:
            out[uwi.lower()] = name
    return out


def _logs(run_dir: Path, project: dict, aliases: dict[str, str]
          ) -> dict[str, dict]:
    """LAS-кривые по имени скважины (без учёта регистра), ключ — lower."""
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
            out[well.lower()] = las
        uwi = str(las.get("uwi") or "").strip().lower()
        if uwi and uwi in aliases:
            out.setdefault(aliases[uwi].lower(), las)
    return out


def _interval(project: dict) -> tuple[str, str]:
    structural = (project or {}).get("structural") or {}
    markers = (project or {}).get("markers") or {}
    top = str(structural.get("interval_top_marker")
              or markers.get("reservoir_top") or "")
    base = str(structural.get("interval_base_marker")
               or markers.get("reservoir_base") or "")
    return top, base


def _horizon_steps(project: dict) -> dict[str, str]:
    """Имя горизонта → маркер отбивки (из шагов пайплайна, роль well_marker)."""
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
    """Спецификации карт свойств из секций проекта и шагов пайплайна."""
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
    for step in _iter_steps(project):
        objs = step.get("objects") or {}
        if "result_grid_property" in objs and "well_log" in objs:
            target = _obj_name(objs.get("result_grid_property"))
            log = _obj_name(objs.get("well_log"))
            if target and log:
                specs[target] = {"kind": "categorical", "log": log}
    return specs


def _las_values(las: dict, log: str, top_md: float, base_md: float) -> list[float]:
    """Значения кривой по интервалу (только бланки/NaN отбрасываются)."""
    mnems = [str(m).upper() for m in (las.get("mnems") or [])]
    key = str(log).upper()
    if key not in mnems:
        return []
    idx = mnems.index(key)
    null = las.get("null")
    out: list[float] = []
    for row in las.get("data") or []:
        if len(row) <= idx:
            continue
        depth = float(row[0])
        if depth < top_md - 1.0e-6 or depth > base_md + 1.0e-6:
            continue
        value = float(row[idx])
        if not np.isfinite(value) or abs(value) > 1.0e28:
            continue
        if null is not None and abs(value - float(null)) < 1.0e-3:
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

    Возвращает ``{имя_карты: {kind, source, samples, reason?}}``.
    """
    run_dir = Path(run_dir)
    project = project if isinstance(project, dict) else {}
    inputs = project.get("inputs") or {}
    welltop_rel = inputs.get("welltop")
    tops = read_welltops(run_dir / str(welltop_rel)) if welltop_rel else {}
    trajs = _trajectories(run_dir)
    aliases = _wellhead_aliases(run_dir, project)
    logs = _logs(run_dir, project, aliases)
    top_marker, base_marker = _interval(project)
    out: dict[str, dict] = {}

    traj_lower = {k.lower(): (k, v) for k, v in trajs.items()}
    top_lower = {k.lower(): (k, v) for k, v in tops.items()}

    def _canon(name: str) -> str:
        item = traj_lower.get(str(name).lower())
        return item[0] if item else str(name)

    def _traj(name: str) -> list[list[float]]:
        item = traj_lower.get(str(name).lower())
        return item[1] if item else []

    def _add(name: str, kind: str, source: str, samples: list[dict]) -> None:
        item = {"kind": kind, "source": source, "samples": samples}
        if not samples:
            item["reason"] = "нет независимых скважинных значений"
        out[name] = item

    def _marker_stats(well_key: str, marker: str):
        """(x, y, средняя отметка Z, средняя глубина MD) по всем строкам маркера.

        Маркеры в Welltop бывают заданы парой top/base с одним именем; tNavigator
        импортирует обе строки и строит поверхность по средней глубине. Наблюдение
        использует ту же конвенцию.
        """
        marks = top_lower.get(well_key, (None, []))[1]
        depths = [float(d) for m, d in marks
                  if str(m).upper() == str(marker).upper()]
        if not depths:
            return None
        traj = _traj(well_key)
        avg_md = float(np.mean(depths))
        pos = _at(traj, avg_md)
        if pos is None:
            return None
        zs = []
        for md in depths:
            p = _at(traj, md)
            if p is not None:
                zs.append(float(p[2]))
        if not zs:
            return None
        return pos[0], pos[1], float(np.mean(zs)), avg_md

    # -- структурные горизонты ---------------------------------------------------
    horizons = _horizon_steps(project)
    for name, marker in horizons.items():
        samples: list[dict] = []
        for well_key in top_lower:
            stats = _marker_stats(well_key, marker)
            if stats is None:
                continue
            x, y, z, md = stats
            samples.append({"well": _canon(well_key), "x": x, "y": y,
                            "value": z, "source": f"marker:{marker}", "md": md})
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
        for well_key in top_lower:
            s1 = _marker_stats(well_key, m1)
            s2 = _marker_stats(well_key, m2)
            if s1 is None or s2 is None:
                continue
            mid = 0.5 * (s1[3] + s2[3])
            pos = _at(_traj(well_key), mid)
            if pos is None:
                continue
            samples.append({"well": _canon(well_key), "x": pos[0], "y": pos[1],
                            "value": float(s1[2]) - float(s2[2]),
                            "source": f"{first}-{second}", "md": mid})
        _add(name, "continuous", "formula", samples)

    # -- свойства по кривым ГИС --------------------------------------------------
    specs = _cube_specs(project)
    for name, spec in specs.items():
        kind = str(spec.get("kind") or "")
        log = str(spec.get("log") or "")
        samples = []
        for well_key in top_lower:
            if not log:
                continue
            s_top = _marker_stats(well_key, top_marker) if top_marker else None
            s_base = _marker_stats(well_key, base_marker) if base_marker else None
            if s_top is None or s_base is None:
                continue
            md_top, md_base = float(s_top[3]), float(s_base[3])
            mid = 0.5 * (md_top + md_base)
            pos = _at(_traj(well_key), mid)
            canon = _canon(well_key)
            las = logs.get(canon.lower())
            if pos is None or las is None:
                continue
            vals = _las_values(las, log, md_top, md_base)
            if not vals:
                continue
            value = _mode(vals) if kind == "categorical" else float(np.mean(vals))
            if value is None or not np.isfinite(value):
                continue
            samples.append({"well": canon, "x": pos[0], "y": pos[1],
                            "value": float(value), "source": f"log:{log}", "md": mid})
        if kind == "continuous":
            _add(name, "continuous", f"log:{log}", samples)
        elif kind == "categorical":
            _add(name, "categorical", f"log:{log}", samples)
        elif kind == "derived":
            source_cube = str(spec.get("source_cube") or "")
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
            _add(name, "derived", f"1-{source_cube}", derived)
            out[name]["source_cube"] = source_cube
            out[name]["form"] = form
    return out
