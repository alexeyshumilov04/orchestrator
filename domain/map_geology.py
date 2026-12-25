"""Геологичная обработка полей карт: числовые сетки, а не готовые PNG.

Модуль не знает имён полей/карт (правило 1): все режимы и параметры приходят
из конфигурации (`maps.geology`), а имена карт и их виды — из данных
(`checks.map_kinds`). Отвечает за:

  * чтение регулярной сетки из ASCII-выгрузки (IRAP) или CPS-3 Grid → FieldGrid;
  * метрики «до/после»: локальные экстремумы, замкнутые изолинии, корреляционная
    длина, локальные «посадки» у скважин (бычьи глаза);
  * регуляризованное сглаживание с мягкой привязкой к скважинам (основной
    оператор непрерывных полей);
  * категориальную фильтрацию (majority + удаление малых связных компонент)
    для дискретных полей.

Только numpy обязателен; matplotlib используется для метрики замкнутых
изолиний (если его нет — метрика помечается unknown).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .irap import read_irap

try:                                        # matplotlib опционален (как в map_render)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except Exception:                           # noqa: BLE001 — деградация без библиотеки
    plt = None

_MIN_RENDER_POINTS = 10


@dataclass
class FieldGrid:
    """Регулярное поле: значения ``ny × nx`` (строка 0 = y0, столбец 0 = x0)."""

    values: np.ndarray
    x0: float
    y0: float
    dx: float
    dy: float

    @property
    def ny(self) -> int:
        return int(self.values.shape[0])

    @property
    def nx(self) -> int:
        return int(self.values.shape[1])

    def coordinates(self) -> tuple[np.ndarray, np.ndarray]:
        x = self.x0 + np.arange(self.nx, dtype=float) * self.dx
        y = self.y0 + np.arange(self.ny, dtype=float) * self.dy
        return np.meshgrid(x, y)

    def valid_mask(self) -> np.ndarray:
        return np.isfinite(self.values)


# -- чтение сетки -----------------------------------------------------------------
def _blank_values(values: np.ndarray, novalue: float | None, blank_abs: float | None
                  ) -> np.ndarray:
    out = values.astype(float, copy=True)
    if novalue is not None:
        try:
            out[np.abs(out - float(novalue)) < 1.0] = np.nan
        except (TypeError, ValueError):
            pass
    thr = 1.0e6 if blank_abs is None else float(blank_abs)
    out[np.abs(out) >= thr] = np.nan
    return out


def _read_cps_grid(path: Path) -> tuple[np.ndarray, float, float, float, float,
                                        float | None] | None:
    """CPS-3 Grid → (values, x0, y0, dx, dy, blank).

    Подтверждённый порядок выгрузки тНава: FSNROW <строк> <столбцов>, значения
    хранятся по столбцам (сверху вниз от ymax к ymin), столбцы — от xmin к xmax.
    После разворота строка 0 = y0 (как в IRAP). Экстент — FSLIMI.
    """
    try:
        lines = [ln.strip() for ln in
                 path.read_text(encoding="utf-8", errors="replace").splitlines()]
    except OSError:
        return None
    nrows = ncols = 0
    extent: list[float] | None = None
    inc: list[float] | None = None
    blank: float | None = None
    start = -1
    for i, ln in enumerate(lines):
        if ln.startswith("FSASCI"):
            parts = ln.split()
            if len(parts) >= 6:
                try:
                    blank = float(parts[5])
                except ValueError:
                    blank = None
        elif ln.startswith("FSLIMI"):
            try:
                extent = [float(x) for x in ln.split()[1:5]]
            except ValueError:
                extent = None
        elif ln.startswith("FSNROW"):
            try:
                parts = ln.split()
                nrows, ncols = int(float(parts[1])), int(float(parts[2]))
            except (IndexError, ValueError):
                return None
        elif ln.startswith("FSXINC"):
            try:
                inc = [float(x) for x in ln.split()[1:3]]
            except ValueError:
                inc = None
        elif ln.startswith("->"):
            start = i + 1
            break
    if start < 0 or nrows <= 0 or ncols <= 0 or not extent:
        return None
    values: list[float] = []
    for ln in lines[start:]:
        for tok in ln.replace(",", " ").split():
            try:
                values.append(float(tok))
            except ValueError:
                continue
    total = nrows * ncols
    if len(values) < total:
        return None
    if len(values) > total:
        values = values[len(values) - total:]
    arr = np.asarray(values, dtype=float).reshape(ncols, nrows).T[::-1, :]
    if inc and len(inc) >= 2 and inc[0] > 0 and inc[1] > 0:
        dx, dy = float(inc[0]), float(inc[1])
    else:
        dx = (extent[1] - extent[0]) / max(ncols - 1, 1)
        dy = (extent[3] - extent[2]) / max(nrows - 1, 1)
    return arr, float(extent[0]), float(extent[2]), dx, dy, blank


def read_field(path: Path, *, novalue: float | None = None,
               blank_abs: float | None = None) -> FieldGrid | None:
    """Прочитать регулярную сетку (IRAP или CPS) → FieldGrid или None."""
    path = Path(path)
    if not path.is_file():
        return None
    grid = read_irap(path)
    if grid is not None:
        if grid.nx <= 0 or grid.ny <= 0:
            return None
        values = np.asarray(grid.values, dtype=float).reshape(grid.ny, grid.nx)
        values = _blank_values(values, novalue, blank_abs)
        x0, x1 = min(grid.x0, grid.x1), max(grid.x0, grid.x1)
        y0, y1 = min(grid.y0, grid.y1), max(grid.y0, grid.y1)
        dx = (x1 - x0) / max(grid.nx - 1, 1)
        dy = (y1 - y0) / max(grid.ny - 1, 1)
        return FieldGrid(values=values, x0=x0, y0=y0, dx=dx, dy=dy)
    cps = _read_cps_grid(path)
    if cps is None:
        return None
    values, x0, y0, dx, dy, header_blank = cps
    # Бланк CPS берётся из заголовка FSASCI (и применяется ВСЕГДА), плюс общий
    # novalue из данных. Иначе переданный novalue (для IRAP) перекрывает код
    # бланка CPS и значения-бланк 99999 становятся «данными» (ложные выбросы).
    values = _blank_values(values, header_blank, blank_abs)
    if novalue is not None and (header_blank is None
                                or abs(float(novalue) - float(header_blank)) >= 1.0):
        values = _blank_values(values, novalue, blank_abs)
    return FieldGrid(values=values, x0=x0, y0=y0, dx=dx, dy=dy)


# -- метрики ----------------------------------------------------------------------
def extrema_stats(values: np.ndarray, *, radius: int = 1) -> dict:
    """Доля строгих локальных экстремумов среди узлов без бланка."""
    values = np.asarray(values, dtype=float)
    if values.ndim != 2 or radius < 1:
        return {"share": None, "local_max": None, "local_min": None, "valid": 0}
    padded = np.pad(values, radius, constant_values=np.nan)
    windows = np.lib.stride_tricks.sliding_window_view(
        padded, (2 * radius + 1, 2 * radius + 1))
    flat = windows.reshape(windows.shape[0], windows.shape[1], -1)
    center_index = radius * (2 * radius + 1) + radius
    keep = np.ones(flat.shape[2], dtype=bool)
    keep[center_index] = False
    others = flat[:, :, keep]
    center = windows[..., radius, radius]
    valid = np.isfinite(center) & np.isfinite(others).all(axis=2)
    hi = valid & (center > others.max(axis=2))
    lo = valid & (center < others.min(axis=2))
    n_valid = int(valid.sum())
    return {"share": float((int(hi.sum()) + int(lo.sum())) / n_valid)
            if n_valid else None,
            "local_max": int(hi.sum()), "local_min": int(lo.sum()),
            "valid": n_valid}


def _contour_segments(values: np.ndarray, levels: int) -> list[np.ndarray]:
    """Сегменты изолиний в координатах узлов (ячейки) через matplotlib."""
    if plt is None:
        return []
    finite = np.isfinite(values)
    if int(finite.sum()) < _MIN_RENDER_POINTS:
        return []
    vmin, vmax = float(np.nanmin(values)), float(np.nanmax(values))
    if not np.isfinite(vmin) or not np.isfinite(vmax) or vmax <= vmin:
        return []
    y, x = np.mgrid[0:values.shape[0], 0:values.shape[1]]
    lv = np.linspace(vmin, vmax, max(int(levels), 2) + 1)
    fig, ax = plt.subplots()
    try:
        cs = ax.contour(x, y, values, levels=lv)
        segments: list[np.ndarray] = []
        for level_segs in (cs.allsegs or []):
            for seg in level_segs:
                arr = np.asarray(seg, dtype=float)
                if arr.shape[0] >= 2:
                    segments.append(arr)
        return segments
    except Exception:                       # noqa: BLE001 — метрика опциональна
        return []
    finally:
        plt.close(fig)


def _closed_area(seg: np.ndarray) -> float:
    if seg.shape[0] < 3:
        return 0.0
    xs, ys = seg[:, 0], seg[:, 1]
    return float(0.5 * abs(np.dot(xs, np.roll(ys, 1)) - np.dot(ys, np.roll(xs, 1))))


def loop_stats(values: np.ndarray, *, levels: int = 12,
               area_min_cells: float = 20.0) -> dict:
    """Замкнутые изолинии: всего, замкнутых, мелких (площадь < порога, узлов²).

    None в результате означает «неизвестно» (нет matplotlib / мало данных),
    а не ноль (правило 6).
    """
    segments = _contour_segments(values, levels)
    if not segments:
        return {"total": None, "closed": None, "small": None,
                "area_min_cells": float(area_min_cells)}
    total = len(segments)
    closed = 0
    small = 0
    for seg in segments:
        if not np.allclose(seg[0], seg[-1]):
            continue
        closed += 1
        if _closed_area(seg) < float(area_min_cells):
            small += 1
    return {"total": total, "closed": closed, "small": small,
            "area_min_cells": float(area_min_cells)}


def correlation_length(values: np.ndarray, dx: float, dy: float, *,
                       threshold: float = 0.5, max_lag: int = 200) -> dict:
    """Корреляционная длина по X и Y (расстояние, где ρ падает ниже порога)."""
    values = np.asarray(values, dtype=float)
    finite = np.isfinite(values)
    if int(finite.sum()) < _MIN_RENDER_POINTS:
        return {"x_m": None, "y_m": None, "threshold": float(threshold)}
    z = values.copy()
    mean = float(np.nanmean(z))
    z = z - mean
    var = float(np.nanmean(z * z))
    if not np.isfinite(var) or var <= 0:
        return {"x_m": None, "y_m": None, "threshold": float(threshold)}

    def lag_corr(step: int, axis: int) -> float | None:
        if axis == 1:
            a = z[:, :-step]
            b = z[:, step:]
        else:
            a = z[:-step, :]
            b = z[step:, :]
        m = np.isfinite(a) & np.isfinite(b)
        if int(m.sum()) < _MIN_RENDER_POINTS:
            return None
        return float(np.mean(a[m] * b[m]) / var)

    def crossing(axis: int, step_m: float) -> float | None:
        limit = min(int(max_lag), (z.shape[axis] - 1))
        prev_lag = 0
        prev_rho = 1.0
        for lag in range(1, max(limit, 1) + 1):
            rho = lag_corr(lag, axis)
            if rho is None:
                return None
            if rho < float(threshold):
                if rho == prev_rho:
                    return lag * step_m
                # линейная интерполяция пересечения порога
                frac = (prev_rho - float(threshold)) / (prev_rho - rho)
                return (prev_lag + frac * (lag - prev_lag)) * step_m
            prev_lag, prev_rho = lag, rho
        return None

    return {"x_m": crossing(1, dx), "y_m": crossing(0, dy),
            "threshold": float(threshold)}


def well_cells(field: FieldGrid, wells: list[tuple[float, float]]
               ) -> list[tuple[int, int, float]]:
    """Узлы скважин: [(iy, ix, исходное значение)] только для непустых ячеек."""
    out: list[tuple[int, int, float]] = []
    if field is None or field.dx == 0 or field.dy == 0:
        return out
    for x, y in wells or []:
        if x is None or y is None:
            continue
        ix = int(round((float(x) - field.x0) / field.dx))
        iy = int(round((float(y) - field.y0) / field.dy))
        if 0 <= ix < field.nx and 0 <= iy < field.ny:
            value = float(field.values[iy, ix])
            if np.isfinite(value):
                out.append((iy, ix, value))
    return out


def bullseye_stats(values: np.ndarray, cells: list[tuple[int, int, float]], *,
                   radius: int = 3, threshold: float | None = None) -> dict:
    """«Бычьи глаза» у скважин: отклонение от медианы кольца + локальный экстремум."""
    values = np.asarray(values, dtype=float)
    if not cells or radius < 1:
        return {"checked": 0, "bullseyes": 0, "share": None,
                "threshold": threshold, "max_abs_dev": None}
    ny, nx = values.shape
    found: list[dict] = []
    devs: list[float] = []
    checked = 0
    for iy, ix, _ in cells:
        if not np.isfinite(values[iy, ix]):
            continue
        ring: list[float] = []
        for dj in range(-radius, radius + 1):
            for di in range(-radius, radius + 1):
                if abs(di) != radius and abs(dj) != radius:
                    continue
                jj, ii = iy + dj, ix + di
                if 0 <= jj < ny and 0 <= ii < nx and np.isfinite(values[jj, ii]):
                    ring.append(float(values[jj, ii]))
        if len(ring) < 8:
            continue
        checked += 1
        center = float(values[iy, ix])
        dev = center - float(np.median(ring))
        devs.append(dev)
        nbrs = [float(values[jj, ii])
                for jj in range(max(0, iy - 1), min(ny, iy + 2))
                for ii in range(max(0, ix - 1), min(nx, ix + 2))
                if (jj != iy or ii != ix) and np.isfinite(values[jj, ii])]
        is_ext = bool(nbrs) and (center >= max(nbrs) or center <= min(nbrs))
        if threshold is not None and abs(dev) >= float(threshold) and is_ext:
            found.append({"iy": iy, "ix": ix, "dev": float(dev)})
    return {"checked": checked, "bullseyes": len(found),
            "share": float(len(found) / checked) if checked else None,
            "threshold": threshold,
            "max_abs_dev": float(max(abs(d) for d in devs)) if devs else None}


def well_deviation_stats(values: np.ndarray, cells: list[tuple[int, int, float]]) -> dict:
    """Отклонение результата от исходных значений в узлах скважин."""
    values = np.asarray(values, dtype=float)
    devs: list[float] = []
    for iy, ix, original in cells:
        if 0 <= iy < values.shape[0] and 0 <= ix < values.shape[1]:
            v = float(values[iy, ix])
            if np.isfinite(v):
                devs.append(v - float(original))
    if not devs:
        return {"checked": 0, "max_abs": None, "mean": None}
    return {"checked": len(devs),
            "max_abs": float(max(abs(d) for d in devs)),
            "mean": float(float(np.mean(devs)))}


def _sample_cell(field: FieldGrid, sample: dict) -> tuple[int, int] | None:
    x, y = sample.get("x"), sample.get("y")
    if x is None or y is None or not field.dx or not field.dy:
        return None
    ix = int(round((float(x) - field.x0) / field.dx))
    iy = int(round((float(y) - field.y0) / field.dy))
    if 0 <= ix < field.nx and 0 <= iy < field.ny:
        return iy, ix
    return None


def sample_cells(field: FieldGrid, samples: list[dict] | None
                 ) -> list[tuple[int, int, float]]:
    """Наблюдения → узлы сетки для мягкой привязки: [(iy, ix, значение)]."""
    out: list[tuple[int, int, float]] = []
    for sample in samples or []:
        if not isinstance(sample, dict):
            continue
        raw = sample.get("value")
        if not isinstance(raw, (int, float)) or not np.isfinite(float(raw)):
            continue
        cell = _sample_cell(field, sample)
        if cell is not None:
            out.append((cell[0], cell[1], float(raw)))
    return out


def bilinear_weights(field: FieldGrid, x: float, y: float
                     ) -> tuple[list[tuple[int, int]], list[float]] | None:
    """Веса билинейной интерполяции в точке (x, y) по узлам сетки."""
    if not field.dx or not field.dy:
        return None
    fx = (float(x) - field.x0) / field.dx
    fy = (float(y) - field.y0) / field.dy
    ix = int(np.floor(fx))
    iy = int(np.floor(fy))
    if ix < 0 or iy < 0 or ix >= field.nx - 1 or iy >= field.ny - 1:
        return None
    tx = float(fx - ix)
    ty = float(fy - iy)
    nodes = [(iy, ix), (iy, ix + 1), (iy + 1, ix), (iy + 1, ix + 1)]
    weights = [(1.0 - tx) * (1.0 - ty), tx * (1.0 - ty),
               (1.0 - tx) * ty, tx * ty]
    return nodes, weights


def bilinear_value(field: FieldGrid, x: float, y: float) -> float | None:
    """Билинейное значение поля в точке (x, y); None — вне сетки/у бланка."""
    got = bilinear_weights(field, x, y)
    if got is None:
        return None
    nodes, weights = got
    total = 0.0
    for (iy, ix), w in zip(nodes, weights):
        v = float(field.values[iy, ix])
        if not np.isfinite(v):
            return None
        total += w * v
    return float(total)


def _group_well_samples(field: FieldGrid, samples: list[dict] | None
                        ) -> tuple[list[tuple[int, int, dict]], list[dict]]:
    """Разложить наблюдения по узлам сетки; конфликты одного узла — отдельно."""
    groups: dict[tuple[int, int], list[dict]] = {}
    order: list[tuple[int, int]] = []
    skipped: list[dict] = []
    for sample in samples or []:
        if not isinstance(sample, dict):
            continue
        cell = _sample_cell(field, sample)
        if cell is None:
            skipped.append({"well": sample.get("well"), "reason": "вне сетки карты"})
            continue
        if cell not in groups:
            groups[cell] = []
            order.append(cell)
        groups[cell].append(sample)
    chosen: list[tuple[int, int, dict]] = []
    conflicts: list[dict] = []
    for cell in order:
        group = groups[cell]
        if len(group) == 1:
            chosen.append((cell[0], cell[1], group[0]))
            continue
        values = [float(g.get("value")) for g in group
                  if isinstance(g.get("value"), (int, float))]
        if values and max(values) - min(values) <= 1.0e-9:
            chosen.append((cell[0], cell[1], group[0]))
            continue
        # Несколько скважин в одном узле с разными значениями: точное совпадение
        # невозможно физически — фиксируем конфликт и берём ближайшую к центру узла.
        cx = field.x0 + cell[1] * field.dx
        cy = field.y0 + cell[0] * field.dy
        best = min(group, key=lambda g: (float(g.get("x", cx)) - cx) ** 2
                   + (float(g.get("y", cy)) - cy) ** 2)
        chosen.append((cell[0], cell[1], best))
        conflicts.append({"cell": [cell[0], cell[1]],
                          "wells": [str(g.get("well")) for g in group],
                          "values": values,
                          "chosen": str(best.get("well"))})
    return chosen, conflicts


def pin_well_values(values: np.ndarray, samples: list[dict] | None, *,
                    field: FieldGrid, categorical: bool = False
                    ) -> tuple[np.ndarray, dict]:
    """Жёсткая привязка: значение в узле скважины = независимому наблюдению.

    ``samples`` — ``[{well, x, y, value, source}]`` (см. ``domain.map_wells``).
    Если несколько скважин попадают в один узел с разными значениями, точное
    совпадение для всех невозможно: узел получает значение ближайшей к центру
    скважины, конфликт честно попадает в отчёт (``conflicts``). Возвращает
    (новый массив, отчёт).
    """
    arr = np.asarray(values, dtype=float).copy()
    chosen, conflicts = _group_well_samples(field, samples)
    pinned: list[dict] = []
    for iy, ix, sample in chosen:
        raw = sample.get("value")
        if not isinstance(raw, (int, float)) or not np.isfinite(float(raw)):
            continue
        value = float(raw)
        if categorical:
            value = float(round(value))
        arr[iy, ix] = value
        pinned.append({"well": str(sample.get("well") or ""), "cell": [iy, ix],
                       "value": value, "source": str(sample.get("source") or "")})
    return arr, {"applied": True, "pinned": len(pinned), "cells": pinned,
                 "conflicts": conflicts}


def _nearest_finite(field: FieldGrid, iy: int, ix: int) -> float | None:
    """Ближайшее конечное значение поля к узлу (iy, ix) — для локальной заливки."""
    values = field.values
    if not np.isfinite(values).any():
        return None
    if np.isfinite(values[iy, ix]):
        return float(values[iy, ix])
    try:
        from scipy import ndimage                   # type: ignore
        idx = ndimage.distance_transform_edt(
            ~np.isfinite(values), return_distances=False, return_indices=True)
        return float(values[idx[0][iy, ix], idx[1][iy, ix]])
    except Exception:                               # noqa: BLE001
        ys, xs = np.where(np.isfinite(values))
        if ys.size == 0:
            return None
        k = int(np.argmin((ys - iy) ** 2 + (xs - ix) ** 2))
        return float(values[ys[k], xs[k]])


def tie_wells_exact(values: np.ndarray, samples: list[dict] | None, *,
                    field: FieldGrid, categorical: bool = False,
                    bounds=None, tolerance: float = 1.0e-7
                    ) -> tuple[np.ndarray, dict]:
    """Точная привязка карты к независимым скважинным наблюдениям.

    Непрерывное поле: значение карты в ТОЧКЕ скважины (билинейная интерполяция
    по 4 узлам сетки) приводится к наблюдению минимальной по норме поправкой
    узлов. Несколько скважин решаются совместно (общие узлы не конфликтуют);
    поправка минимальна, поэтому не создаёт нового крупного «купола».
    Категориальное поле: класс в ближайшем узле равен классу наблюдения
    (дискретная карта не имеет смысла между узлами); конфликт одного узла
    фиксируется в отчёте.

    ``bounds`` — физические границы: поправка не выводит узлы за них (если это
    возможно без нарушения точности; иначе остаток честно попадает в отчёт).
    Возвращает (новый массив, отчёт).
    """
    arr = np.asarray(values, dtype=float).copy()
    if categorical:
        return pin_well_values(arr, samples, field=field, categorical=True)

    rows: list[tuple[dict, list[tuple[int, int]], list[float], float]] = []
    skipped: list[dict] = []
    filled_well_nodes: list[dict] = []
    for sample in samples or []:
        if not isinstance(sample, dict):
            continue
        raw = sample.get("value")
        if not isinstance(raw, (int, float)) or not np.isfinite(float(raw)):
            skipped.append({"well": sample.get("well"), "reason": "нет значения"})
            continue
        got = bilinear_weights(field, float(sample.get("x", 0.0)),
                               float(sample.get("y", 0.0)))
        if got is None:
            skipped.append({"well": sample.get("well"),
                            "reason": "вне сетки карты"})
            continue
        nodes, weights = got
        if any(not np.isfinite(float(field.values[iy, ix]))
               for iy, ix in nodes):
            # Узел интерполяции в точке скважины — бланк (скважина вне контура
            # данных карты). Требование заказчика: карта в точке скважины равна
            # скважинному значению. Локально заполняем только эти узлы ближайшим
            # конечным значением (расширение маски — ТОЛЬКО под скважиной, честно
            # в отчёте `filled_well_nodes`), затем обычная точная привязка.
            for iy, ix in nodes:
                if not np.isfinite(float(field.values[iy, ix])):
                    nearest = _nearest_finite(field, iy, ix)
                    if nearest is None:
                        continue
                    arr[iy, ix] = nearest
                    filled_well_nodes.append({"well": sample.get("well"),
                                              "cell": [iy, ix],
                                              "value": float(nearest)})
            if any(not np.isfinite(float(arr[iy, ix])) for iy, ix in nodes):
                skipped.append({"well": sample.get("well"),
                                "reason": "узел интерполяции — бланк"})
                continue
        rows.append((sample, nodes, weights, float(raw)))
    if not rows:
        return arr, {"applied": False, "checked": 0, "max_abs": None,
                     "reason": "нет скважинных значений в узлах карты",
                     "skipped": skipped, "conflicts": []}

    node_list: list[tuple[int, int]] = []
    node_index: dict[tuple[int, int], int] = {}
    for _sample, nodes, _weights, _target in rows:
        for node in nodes:
            if node not in node_index:
                node_index[node] = len(node_list)
                node_list.append(node)
    m, n = len(rows), len(node_list)
    A = np.zeros((m, n), dtype=float)
    rhs = np.zeros(m, dtype=float)
    current = np.zeros(n, dtype=float)
    for k, (iy, ix) in enumerate(node_list):
        current[k] = float(arr[iy, ix])
    for i, (_sample, nodes, weights, target) in enumerate(rows):
        for node, weight in zip(nodes, weights):
            A[i, node_index[node]] = weight
        value = sum(weight * float(arr[iy, ix])
                    for (iy, ix), weight in zip(nodes, weights))
        rhs[i] = target - value
    correction = None
    if bounds is not None:
        try:
            from scipy.optimize import lsq_linear
            lo = (-np.inf if bounds.lo is None
                  else float(bounds.lo) - current)
            hi = (np.inf if bounds.hi is None
                  else float(bounds.hi) - current)
            solved = lsq_linear(A, rhs, bounds=(lo, hi), method="bvls",
                                tol=1.0e-12, max_iter=10000)
            correction = np.asarray(solved.x, dtype=float)
        except Exception:                           # noqa: BLE001
            correction = None
    if correction is None:
        try:
            correction, *_ = np.linalg.lstsq(A, rhs, rcond=None)
        except Exception as exc:                     # noqa: BLE001
            return arr, {"applied": False, "checked": 0, "max_abs": None,
                         "reason": f"не удалось решить привязку: {exc}",
                         "skipped": skipped, "conflicts": []}
    flat = arr.reshape(-1)
    ny, nx = arr.shape
    for k, (iy, ix) in enumerate(node_list):
        flat[iy * nx + ix] += float(correction[k])

    clipped_lo = clipped_hi = 0
    if bounds is not None:
        finite = np.isfinite(arr)
        if bounds.lo is not None:
            mask = finite & (arr < bounds.lo)
            clipped_lo = int(mask.sum())
            arr[mask] = bounds.lo
        if bounds.hi is not None:
            mask = finite & (arr > bounds.hi)
            clipped_hi = int(mask.sum())
            arr[mask] = bounds.hi

    residuals: list[dict] = []
    for sample, nodes, weights, target in rows:
        value = sum(weight * float(arr[iy, ix])
                    for (iy, ix), weight in zip(nodes, weights))
        residual = value - target
        residuals.append({"well": str(sample.get("well") or ""),
                          "value": float(value), "target": float(target),
                          "deviation": float(residual),
                          "source": str(sample.get("source") or "")})
    max_abs = max((abs(r["deviation"]) for r in residuals), default=0.0)
    conflicts = [r for r in residuals if abs(r["deviation"]) > tolerance]
    return arr, {
        "applied": True, "checked": len(residuals),
        "max_abs": float(max_abs),
        "mean": float(np.mean([r["deviation"] for r in residuals]))
        if residuals else None,
        "exact": not conflicts,
        "skipped": skipped,
        "conflicts": conflicts,
        "physical_clipped": clipped_lo + clipped_hi,
        "filled_well_nodes": filled_well_nodes,
        "wells": residuals,
        "method": "bilinear_min_norm",
    }


def _kernel_value(distance, range_m: float, kernel: str = "gaussian",
                  ) -> np.ndarray:
    """Положительно определённое ядро для гладкой поправки.

    ``matern32``/``matern52`` устойчивее гауссова при близких скважинах;
    ``gaussian`` оставлен для обратной совместимости с прежними тестами.
    """
    d = np.asarray(distance, dtype=float)
    length = max(float(range_m), 1.0e-9)
    kind = str(kernel or "gaussian").strip().lower()
    if kind == "matern32":
        rho = np.sqrt(3.0) * d / length
        return (1.0 + rho) * np.exp(-rho)
    if kind == "matern52":
        rho = np.sqrt(5.0) * d / length
        return (1.0 + rho + rho * rho / 3.0) * np.exp(-rho)
    return np.exp(-(d / length) ** 2 / 2.0)


def _kernel_matrix(field: FieldGrid, points: list[tuple[float, float]],
                   range_m: float, *, at_nodes: bool = False,
                   kernel: str = "gaussian") -> np.ndarray:
    """Матрица «значение ядра k в точке наблюдения j» (с билинейным оператором).

    Строка j — те же 4 узла и веса, по которым потом проверяется совпадение
    карты со скважиной (`well_tie_stats`). Поэтому решение системы даёт точное
    значение в ТОЧКЕ ствола, а не только в ближайшем узле. ``at_nodes=True`` —
    ограничения заданы в центрах узлов (категориальная карта): там оператор
    тождественный, включая крайние узлы сетки.
    """
    m = len(points)
    out = np.zeros((m, m), dtype=float)
    r2 = max(float(range_m), 1.0e-9) ** 2
    for j, (xj, yj) in enumerate(points):
        if at_nodes:
            if abs(float(field.dx)) <= 0.0 or abs(float(field.dy)) <= 0.0:
                continue
            ix = int(round((xj - field.x0) / field.dx))
            iy = int(round((yj - field.y0) / field.dy))
            if not (0 <= ix < field.nx and 0 <= iy < field.ny):
                continue
            nodes, weights = [(iy, ix)], [1.0]
        else:
            got = bilinear_weights(field, xj, yj)
            if got is None:
                continue
            nodes, weights = got
        for k, (xk, yk) in enumerate(points):
            total = 0.0
            for (iy, ix), w in zip(nodes, weights):
                nx = field.x0 + float(ix) * field.dx
                ny = field.y0 + float(iy) * field.dy
                total += float(w) * float(_kernel_value(
                    np.hypot(nx - xk, ny - yk), range_m, kernel))
            out[j, k] = total
    return out


def _solve_kernel_weights(matrix: np.ndarray, rhs: np.ndarray) -> np.ndarray:
    """Решить систему коэффициентов ядра устойчиво (solve → lstsq при плохой матрице)."""
    try:
        cond = float(np.linalg.cond(matrix))
        if np.isfinite(cond) and cond < 1.0e12:
            return np.linalg.solve(matrix, rhs)
    except Exception:                               # noqa: BLE001
        pass
    try:
        weights, *_ = np.linalg.lstsq(matrix, rhs, rcond=None)
        return np.asarray(weights, dtype=float)
    except Exception:                               # noqa: BLE001
        return np.zeros_like(rhs, dtype=float)


def _apply_kernel_correction(field: FieldGrid,
                             points: list[tuple[float, float]],
                             weights: np.ndarray, range_m: float,
                             kernel: str = "gaussian") -> np.ndarray:
    """Поле поправки: сумма гладких ядер с коэффициентами ``weights``."""
    X, Y = field.coordinates()
    corr = np.zeros(field.values.shape, dtype=float)
    for (x, y), weight in zip(points, np.asarray(weights, dtype=float)):
        if not np.isfinite(weight) or float(weight) == 0.0:
            continue
        corr += float(weight) * _kernel_value(
            np.hypot(X - float(x), Y - float(y)), range_m, kernel)
    return corr


def _convex_hull_points(points: np.ndarray) -> np.ndarray:
    """Выпуклая оболочка (монотонная цепочка) без scipy.spatial.

    Нужна как fallback, когда scipy не установлен: заполнение внутренних
    бланков и продление карты до внешних скважин не должны молча отключаться.
    """
    pts = sorted({(float(x), float(y)) for x, y in np.asarray(points, dtype=float)})

    def cross(o, a, b):
        return ((a[0] - o[0]) * (b[1] - o[1])
                - (a[1] - o[1]) * (b[0] - o[0]))

    if len(pts) <= 2:
        return np.asarray(pts, dtype=float).reshape(-1, 2)
    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    return np.asarray(hull, dtype=float)


def _points_in_convex(points: np.ndarray, hull: np.ndarray) -> np.ndarray:
    """Точки внутри выпуклого многоугольника (hull — вершины в обходе)."""
    pts = np.asarray(points, dtype=float)
    poly = np.asarray(hull, dtype=float)
    if poly.shape[0] < 3:
        return np.zeros(pts.shape[0], dtype=bool)
    inside = np.ones(pts.shape[0], dtype=bool)
    scale = max(1.0, float(np.nanmax(np.abs(pts))) if pts.size else 1.0)
    eps = 1.0e-9 * scale
    for i in range(poly.shape[0]):
        a = poly[i]
        b = poly[(i + 1) % poly.shape[0]]
        cross = ((b[0] - a[0]) * (pts[:, 1] - a[1])
                 - (b[1] - a[1]) * (pts[:, 0] - a[0]))
        inside &= cross >= -eps
    return inside


def _gaussian_filter2d(arr: np.ndarray, sigma_y: float, sigma_x: float) -> np.ndarray:
    """Gaussian-сглаживание 2D без обязательного scipy (constant=0 на краях)."""
    arr = np.asarray(arr, dtype=float)
    try:
        from scipy.ndimage import gaussian_filter             # type: ignore
        return gaussian_filter(arr, sigma=(sigma_y, sigma_x),
                               mode="constant", cval=0.0)
    except Exception:                               # noqa: BLE001 — fallback numpy
        def kernel(sigma: float) -> np.ndarray:
            sigma = max(float(sigma), 1.0e-6)
            radius = max(1, int(round(4.0 * sigma)))
            x = np.arange(-radius, radius + 1, dtype=float)
            k = np.exp(-0.5 * (x / sigma) ** 2)
            return k / k.sum()

        ky, kx = kernel(sigma_y), kernel(sigma_x)
        out = arr
        # по столбцам (Y), затем по строкам (X); np.convolve(mode="same") —
        # нулевое продолжение за границей, как cval=0 у scipy.
        out = np.apply_along_axis(
            lambda col: np.convolve(col, ky, mode="same"), 0, out)
        out = np.apply_along_axis(
            lambda row: np.convolve(row, kx, mode="same"), 1, out)
        return out


def tie_wells_smooth(values: np.ndarray, samples: list[dict] | None, *,
                     field: FieldGrid, bounds=None,
                     range_m: float = 800.0,
                     kernel: str = "matern32",
                     tolerance: float = 1.0e-7
                     ) -> tuple[np.ndarray, dict]:
    """Точная, но гладкая привязка карты к скважинным наблюдениям.

    Невязки в точках стволов интерполируются гладким положительно
    определённым ядром (Matérn по умолчанию) с радиусом ``range_m`` и
    итеративно уточняются до машинной точности. В отличие от
    ``tie_wells_exact`` в одиночку поправка распределена по площади, а не
    сосредоточена в 4 узлах, поэтому не даёт одиночных «иголок».
    """
    arr = np.asarray(values, dtype=float).copy()
    points: list[tuple[float, float]] = []
    rows: list[dict] = []
    skipped: list[dict] = []
    sample_conflicts: list[dict] = []
    filled_well_nodes: list[dict] = []
    seen: dict[tuple[float, float], float] = {}

    for sample in samples or []:
        if not isinstance(sample, dict):
            continue
        raw = sample.get("value")
        if not isinstance(raw, (int, float)) or not np.isfinite(float(raw)):
            skipped.append({"well": sample.get("well"), "reason": "нет значения"})
            continue
        x, y = sample.get("x"), sample.get("y")
        if x is None or y is None or not np.isfinite(float(x)) \
                or not np.isfinite(float(y)):
            skipped.append({"well": sample.get("well"), "reason": "нет координат"})
            continue
        x, y = float(x), float(y)
        key = (round(x, 4), round(y, 4))
        target = float(raw)
        if key in seen:
            if abs(seen[key] - target) > tolerance:
                sample_conflicts.append({
                    "well": str(sample.get("well") or ""),
                    "value": target, "previous": float(seen[key]),
                    "reason": "несколько скважин в одной точке с разными значениями"})
            continue
        got = bilinear_weights(field, x, y)
        if got is None:
            skipped.append({"well": sample.get("well"),
                            "reason": "вне сетки карты"})
            continue
        nodes, weights = got
        if any(not np.isfinite(float(arr[iy, ix])) for iy, ix in nodes):
            # Последний рубеж: расширение области данных уже сделано в
            # fill_internal_blanks(extra_points=...), но если узел всё же пуст —
            # локально берём ближайшее конечное значение (без него привязка
            # невозможна). Это фиксируется в отчёте.
            for iy, ix in nodes:
                if not np.isfinite(float(arr[iy, ix])):
                    nearest = _nearest_finite(field, iy, ix)
                    if nearest is None:
                        continue
                    arr[iy, ix] = nearest
                    filled_well_nodes.append({"well": sample.get("well"),
                                              "cell": [iy, ix],
                                              "value": float(nearest)})
            if any(not np.isfinite(float(arr[iy, ix])) for iy, ix in nodes):
                skipped.append({"well": sample.get("well"),
                                "reason": "узел интерполяции — бланк"})
                continue
        current = sum(float(w) * float(arr[iy, ix])
                      for (iy, ix), w in zip(nodes, weights))
        points.append((x, y))
        seen[key] = target
        rows.append({"sample": sample, "nodes": nodes, "weights": weights,
                     "target": target, "current": float(current),
                     "source": str(sample.get("source") or "")})

    if not rows:
        return arr, {"applied": False, "checked": 0, "max_abs": None,
                     "reason": "нет скважинных значений в узлах карты",
                     "skipped": skipped, "conflicts": [],
                     "sample_conflicts": sample_conflicts,
                     "filled_well_nodes": filled_well_nodes,
                     "method": "gaussian_kernel"}

    residuals0 = np.asarray([row["target"] - row["current"] for row in rows],
                            dtype=float)
    convergence = min(float(tolerance), 1.0e-10)
    initial_residual_max = (float(np.max(np.abs(residuals0)))
                            if residuals0.size else None)
    clipped_total = 0
    clipped_last = 0
    correction = np.zeros_like(arr, dtype=float)
    iterations = 0
    # Матрица ядра постоянна; на каждом проходе решаем C·α = невязка и
    # добавляем гладкое поле. Отсечение по физическим границам может слегка
    # сдвинуть поле — следующий проход возвращает точность в скважинах.
    matrix = _kernel_matrix(field, points, range_m, kernel=kernel)
    for iterations in range(1, 61):
        residual_vector = np.asarray([
            row["target"] - sum(float(w) * float(arr[iy, ix])
                               for (iy, ix), w in zip(row["nodes"], row["weights"]))
            for row in rows], dtype=float)
        if float(np.max(np.abs(residual_vector))) <= convergence:
            break
        weights = _solve_kernel_weights(matrix, residual_vector)
        correction = _apply_kernel_correction(
            field, points, weights, range_m, kernel=kernel)
        finite = np.isfinite(arr)
        arr = np.where(finite, arr + correction, np.nan)
        clipped_last = 0
        if bounds is not None:
            if bounds.lo is not None:
                mask = finite & (arr < bounds.lo)
                clipped_last += int(mask.sum())
                arr[mask] = bounds.lo
            if bounds.hi is not None:
                mask = finite & (arr > bounds.hi)
                clipped_last += int(mask.sum())
                arr[mask] = bounds.hi
        clipped_total += clipped_last

    residuals: list[dict] = []
    for row in rows:
        value = sum(float(w) * float(arr[iy, ix])
                    for (iy, ix), w in zip(row["nodes"], row["weights"]))
        residual = value - row["target"]
        residuals.append({
            "well": str(row["sample"].get("well") or ""),
            "value": float(value), "target": float(row["target"]),
            "deviation": float(residual), "source": row["source"]})
    max_abs = max((abs(r["deviation"]) for r in residuals), default=0.0)
    conflicts = [r for r in residuals if abs(r["deviation"]) > tolerance]
    return arr, {
        "applied": True,
        "checked": len(residuals),
        "max_abs": float(max_abs),
        "mean": float(np.mean([r["deviation"] for r in residuals]))
        if residuals else None,
        "exact": not conflicts,
        "skipped": skipped,
        "conflicts": conflicts,
        "sample_conflicts": sample_conflicts,
        "physical_clipped": clipped_total,
        "physical_clipped_last": clipped_last,
        "filled_well_nodes": filled_well_nodes,
        "wells": residuals,
        "method": "kernel_residual_iterative",
        "kernel": str(kernel),
        "range_m": float(range_m),
        "residual_max_initial": initial_residual_max,
        "iterations": int(iterations),
        "correction_max": float(np.nanmax(np.abs(correction)))
        if np.isfinite(correction).any() else None,
    }


def _categorical_constraints(field: FieldGrid, samples: list[dict] | None,
                             values: np.ndarray
                             ) -> tuple[list[dict], list[dict], list[dict]]:
    """Категориальные наблюдения → ограничения в ближайших узлах сетки."""
    groups: dict[tuple[int, int], list[dict]] = {}
    order: list[tuple[int, int]] = []
    skipped: list[dict] = []
    for sample in samples or []:
        if not isinstance(sample, dict):
            continue
        raw = sample.get("value")
        if not isinstance(raw, (int, float)) or not np.isfinite(float(raw)):
            skipped.append({"well": sample.get("well"), "reason": "нет значения"})
            continue
        cell = _sample_cell(field, sample)
        if cell is None or not np.isfinite(float(values[cell[0], cell[1]])):
            skipped.append({"well": sample.get("well"),
                            "reason": "вне сетки карты"})
            continue
        if cell not in groups:
            groups[cell] = []
            order.append(cell)
        groups[cell].append(sample)
    chosen: list[dict] = []
    conflicts: list[dict] = []
    for cell in order:
        group = groups[cell]
        values_list = [float(g.get("value")) for g in group]
        target = float(round(values_list[0]))
        if any(abs(float(round(v)) - target) > 1.0e-9 for v in values_list):
            conflicts.append({"cell": [cell[0], cell[1]],
                              "wells": [str(g.get("well")) for g in group],
                              "values": values_list})
            continue
        chosen.append({"cell": cell, "target": target,
                       "wells": [str(g.get("well")) for g in group]})
    return chosen, conflicts, skipped


def tie_categorical_smooth(values: np.ndarray, samples: list[dict] | None, *,
                           field: FieldGrid, range_m: float = 800.0,
                           smooth_sigma_m: float = 400.0,
                           tolerance: float = 1.0e-7
                           ) -> tuple[np.ndarray, dict]:
    """Гладкая привязка категориальной карты к скважинам.

    Вместо закрашивания одной клетки: классы переводятся в гладкие поля
    вероятностей (Gaussian), затем гладкими ядрами в узлах скважин
    выставляются наблюдаемые классы. Итоговый класс — argmax вероятностей.
    Так класс в скважине соблюдается точно, но не превращается в одиночную
    цветную клетку.
    """
    arr = np.asarray(values, dtype=float).copy()
    finite = np.isfinite(arr)
    if not finite.any():
        return arr, {"applied": False, "checked": 0, "max_abs": None,
                     "reason": "нет конечных значений",
                     "skipped": [], "conflicts": []}
    chosen, conflicts, skipped = _categorical_constraints(field, samples, arr)
    if not chosen:
        return arr, {"applied": False, "checked": 0, "max_abs": None,
                     "reason": "нет скважинных классов в узлах карты",
                     "skipped": skipped, "conflicts": conflicts,
                     "method": "gaussian_kernel_categorical"}

    map_classes = sorted({float(c) for c in np.unique(arr[finite])})
    sample_classes = sorted({float(c["target"]) for c in chosen})
    classes = sorted({*map_classes, *sample_classes})
    if abs(float(field.dx)) <= 0.0 or abs(float(field.dy)) <= 0.0:
        return arr, {"applied": False, "checked": 0, "max_abs": None,
                     "reason": "некорректная геометрия сетки",
                     "skipped": skipped, "conflicts": conflicts,
                     "method": "gaussian_kernel_categorical"}
    sigma_x = max(float(smooth_sigma_m) / abs(float(field.dx)), 1.0e-6)
    sigma_y = max(float(smooth_sigma_m) / abs(float(field.dy)), 1.0e-6)

    # Гладкие вероятности классов. Делим на сглаженную маску, чтобы у границы
    # данных вероятности не «проваливались» к нулю.
    mask = finite.astype(float)
    denom = _gaussian_filter2d(mask, sigma_y, sigma_x)
    probs: dict[float, np.ndarray] = {}
    for cls in classes:
        indicator = ((arr == cls) & finite).astype(float)
        numerator = _gaussian_filter2d(indicator, sigma_y, sigma_x)
        probs[cls] = np.divide(numerator, denom, out=np.zeros_like(numerator),
                               where=denom > 1.0e-12)

    constraints = chosen
    points = [(field.x0 + float(cell[1]) * field.dx,
               field.y0 + float(cell[0]) * field.dy)
              for cell in (c["cell"] for c in constraints)]
    matrix = _kernel_matrix(field, points, range_m, at_nodes=True)
    for cls in classes:
        prior = np.asarray([probs[cls][cell[0], cell[1]]
                            for cell in (c["cell"] for c in constraints)],
                           dtype=float)
        target = np.asarray([1.0 if abs(c["target"] - cls) <= 1.0e-9 else 0.0
                             for c in constraints], dtype=float)
        weights = _solve_kernel_weights(matrix, target - prior)
        probs[cls] = probs[cls] + _apply_kernel_correction(
            field, points, weights, range_m)

    stack = np.stack([probs[cls] for cls in classes], axis=0)
    stack = np.clip(stack, 0.0, 1.0)
    total = stack.sum(axis=0)
    total = np.where(total > 1.0e-12, total, 1.0)
    stack = stack / total
    index = np.argmax(stack, axis=0)
    out = np.full_like(arr, np.nan)
    labels = np.asarray(classes, dtype=float)
    out[finite] = labels[index][finite]

    residual_rows: list[dict] = []
    for item in constraints:
        iy, ix = item["cell"]
        value = float(out[iy, ix])
        residual_rows.append({"well": ",".join(item["wells"]),
                              "cell": [iy, ix], "value": value,
                              "target": item["target"],
                              "deviation": value - item["target"]})
    max_abs = max((abs(r["deviation"]) for r in residual_rows), default=0.0)
    bad = [r for r in residual_rows if abs(r["deviation"]) > tolerance]
    return out, {
        "applied": True, "checked": len(residual_rows),
        "pinned": len(residual_rows),
        "max_abs": float(max_abs), "exact": not bad,
        "conflicts": conflicts + bad, "skipped": skipped,
        "method": "gaussian_kernel_categorical",
        "range_m": float(range_m), "smooth_sigma_m": float(smooth_sigma_m),
        "classes": classes,
    }


def well_tie_stats(values: np.ndarray, samples: list[dict] | None, *,
                   field: FieldGrid, categorical: bool = False) -> dict:
    """Отклонение карты от НЕЗАВИСИМЫХ скважинных наблюдений (не от исходной карты).

    Для непрерывного поля значение карты в точке скважины — билинейная
    интерполяция по 4 узлам; для категориального — класс ближайшего узла.
    """
    arr = np.asarray(values, dtype=float)
    rows: list[dict] = []
    conflicts: list[dict] = []
    skipped: list[dict] = []
    if categorical:
        chosen, conflicts = _group_well_samples(field, samples)
        for iy, ix, sample in chosen:
            raw = sample.get("value")
            if not isinstance(raw, (int, float)) or not np.isfinite(float(raw)):
                continue
            value = float(arr[iy, ix])
            if not np.isfinite(value):
                continue
            target = float(round(float(raw)))
            rows.append({"well": str(sample.get("well") or ""),
                         "cell": [iy, ix], "map": value,
                         "well_value": target,
                         "deviation": value - target,
                         "source": str(sample.get("source") or "")})
    else:
        for sample in samples or []:
            if not isinstance(sample, dict):
                continue
            raw = sample.get("value")
            if not isinstance(raw, (int, float)) or not np.isfinite(float(raw)):
                continue
            value = bilinear_value(field, float(sample.get("x", 0.0)),
                                   float(sample.get("y", 0.0)))
            if value is None:
                skipped.append({"well": sample.get("well"),
                                "reason": "вне сетки/бланк"})
                continue
            target = float(raw)
            rows.append({"well": str(sample.get("well") or ""),
                         "x": float(sample.get("x", 0.0)),
                         "y": float(sample.get("y", 0.0)),
                         "map": float(value), "well_value": target,
                         "deviation": float(value) - target,
                         "source": str(sample.get("source") or "")})
    if not rows:
        return {"checked": 0, "max_abs": None, "mean": None,
                "wells": [], "conflicts": conflicts, "skipped": skipped,
                "reason": "нет независимых скважинных значений в узлах карты"}
    devs = [row["deviation"] for row in rows]
    return {"checked": len(rows), "max_abs": float(max(abs(d) for d in devs)),
            "mean": float(np.mean(devs)), "wells": rows,
            "conflicts": conflicts, "skipped": skipped,
            "sources": sorted({r["source"] for r in rows})}


# -- M1: регуляризованное сглаживание ---------------------------------------------
def _cg_solve(values: np.ndarray, dx: float, dy: float, *, scale_m: float,
              data_weight: float, active: list[tuple[int, int, float, int]] | None,
              well_weight: float, max_iterations: int, tol: float) -> np.ndarray:
    """Решить (data_weight·I + L + diag)·u = data_weight·z + rhs на области данных."""
    valid = np.isfinite(values)
    z = np.where(valid, values, 0.0)
    lx = (scale_m / dx) ** 2 if dx else 0.0
    ly = (scale_m / dy) ** 2 if dy else 0.0

    def laplacian(u: np.ndarray) -> np.ndarray:
        out = np.zeros_like(u)
        vh = valid[:, :-1] & valid[:, 1:]
        dh = (u[:, :-1] - u[:, 1:]) * vh
        out[:, :-1] += lx * dh
        out[:, 1:] -= lx * dh
        vv = valid[:-1, :] & valid[1:, :]
        dv = (u[:-1, :] - u[1:, :]) * vv
        out[:-1, :] += ly * dv
        out[1:, :] -= ly * dv
        return out * valid

    diag = np.zeros_like(z)
    rhs = data_weight * z.copy()
    for iy, ix, target, sign in (active or []):
        # штраф 1/2·w·(u−target)²: нормальная система даёт +w·u = +w·target
        diag[iy, ix] += float(well_weight)
        rhs[iy, ix] += float(well_weight) * float(target)

    def matvec(u: np.ndarray) -> np.ndarray:
        return (data_weight * u + laplacian(u) + diag * u) * valid

    x = z.copy()
    r = (rhs - matvec(x)) * valid
    p = r.copy()
    rs = float((r * r).sum())
    bnorm = max(float((rhs * rhs).sum()), 1.0e-30)
    for _ in range(max(int(max_iterations), 1)):
        if rs < tol * bnorm:
            break
        ap = matvec(p)
        denom = float((p * ap).sum())
        if denom <= 0.0:
            break
        alpha = rs / denom
        x = x + alpha * p
        r = r - alpha * ap
        rs_new = float((r * r).sum())
        if rs_new <= 0.0:
            break
        p = r + (rs_new / rs) * p
        rs = rs_new
    return np.where(valid, x, np.nan)


def regularized_smooth(field: FieldGrid, *, scale_m: float = 150.0,
                       data_weight: float = 1.0,
                       wells: list[tuple[int, int, float]] | None = None,
                       well_tolerance: float | None = None,
                       well_weight: float = 1000.0,
                       max_iterations: int = 400,
                       tolerance: float = 1.0e-10,
                       max_outer: int = 20) -> tuple[np.ndarray, dict]:
    """M1: сглаживание с мягкой привязкой к скважинам.

    J(u) = data_weight/2 · Σ(u−z)² + 1/2 · Σ_рёбер w(u_p−u_q)²
         + well_weight/2 · Σ [max(0, |u−z_w|−τ)]²
    Рёбра существуют только между узлами без бланка. При ``well_tolerance=None``
    член привязки не активен (неизвестное ≠ ложь). ``active``-набор обновляется
    по знаку отклонения, пока не стабилизируется.
    """
    values = np.asarray(field.values, dtype=float)
    valid = np.isfinite(values)
    if int(valid.sum()) < _MIN_RENDER_POINTS:
        return values.copy(), {"method": "regularized", "applied": False,
                               "reason": "мало данных"}
    if not np.isfinite(field.dx) or not np.isfinite(field.dy) \
            or field.dx <= 0 or field.dy <= 0:
        return values.copy(), {"method": "regularized", "applied": False,
                               "reason": "некорректная геометрия сетки"}
    cells = list(wells or [])
    if well_tolerance is not None and cells:
        tau = float(well_tolerance)
        # базовое решение без привязки → направление допустимого сдвига у скважин
        u = _cg_solve(values, field.dx, field.dy, scale_m=scale_m,
                      data_weight=data_weight, active=None, well_weight=well_weight,
                      max_iterations=max_iterations, tol=tolerance)
        active: dict[tuple[int, int], tuple[float, int]] = {}
        outer = 0
        for outer in range(max(int(max_outer), 1)):
            added = False
            for iy, ix, original in cells:
                if (iy, ix) in active:
                    continue
                deviation = float(u[iy, ix] - original)
                if abs(deviation) > tau + 1.0e-12:
                    # цель штрафа — граница коридора; знак фиксируется по базовому
                    # решению, чтобы набор не осциллировал между проходами
                    active[(iy, ix)] = (original, 1 if deviation > 0 else -1)
                    added = True
            if not added and active:
                break
            if not active:
                break
            targets = [(iy, ix, original + sign * tau, sign)
                       for (iy, ix), (original, sign) in active.items()]
            u = _cg_solve(values, field.dx, field.dy, scale_m=scale_m,
                          data_weight=data_weight, active=targets,
                          well_weight=well_weight,
                          max_iterations=max_iterations, tol=tolerance)
            if not added:
                break
        info = {"method": "regularized", "applied": True, "outer": outer + 1,
                "active_wells": len(active), "well_tolerance": tau,
                "stable": True}
    else:
        u = _cg_solve(values, field.dx, field.dy, scale_m=scale_m,
                      data_weight=data_weight, active=None, well_weight=well_weight,
                      max_iterations=max_iterations, tol=tolerance)
        info = {"method": "regularized", "applied": True, "outer": 1,
                "active_wells": 0, "well_tolerance": well_tolerance,
                "stable": True}
    info.update({"scale_m": float(scale_m), "data_weight": float(data_weight),
                 "max_iterations": int(max_iterations)})
    return u, info


# -- заполнение внутренних бланков для отрисовки -----------------------------------
def fill_internal_blanks(field: FieldGrid, *, method: str = "harmonic",
                         max_iterations: int = 600,
                         tolerance: float = 1.0e-8,
                         extra_points: list[tuple[float, float]] | None = None
                         ) -> tuple[FieldGrid, dict]:
    """Заполнить бланки ВНУТРИ выпуклого контура данных (для отрисовки).

    Внешняя граница области данных не расширяется: заполняются только узлы,
    лежащие внутри выпуклой оболочки непустых узлов (внутренние «дыры» маски,
    например разрыв сейсмической съёмки). Метод ``harmonic`` — решение Δu = 0
    в дыре с граничными значениями данных (гладкое продолжение без новых
    экстремумов — принцип максимума); ``nearest`` — ближайший непустой узел
    (для категориальных полей). Без scipy заполнение не выполняется
    (неизвестное ≠ ложь: отчёт помечает ``applied: false``).
    """
    values = np.asarray(field.values, dtype=float)
    valid = np.isfinite(values)
    info: dict = {"applied": False, "filled": 0, "method": method}
    if int(valid.sum()) < _MIN_RENDER_POINTS:
        return field, info
    ys, xs = np.where(valid)
    pts = np.column_stack([field.x0 + xs * field.dx,
                           field.y0 + ys * field.dy])
    if extra_points:
        # Точки скважин вне исходного контура данных: включаем их в выпуклую
        # оболочку, чтобы карта дошла до скважины плавным продолжением, а не
        # одиночной заплатой из 4 узлов. Значения новых узлов задаёт этот же
        # заполнитель (harmonic — без новых экстремумов, nearest — для классов).
        extra = np.asarray([[float(px), float(py)] for px, py in extra_points
                            if px is not None and py is not None
                            and np.isfinite(float(px)) and np.isfinite(float(py))],
                           dtype=float)
        if extra.size:
            pts = np.vstack([pts, extra])
    grid_x, grid_y = field.coordinates()
    points = np.column_stack([grid_x.ravel(), grid_y.ravel()])
    try:
        from scipy.spatial import ConvexHull             # type: ignore
        hull = ConvexHull(pts)
        inside = np.all(points @ hull.equations[:, :2].T + hull.equations[:, 2]
                        <= 1.0e-6, axis=1).reshape(values.shape)
    except Exception:                               # noqa: BLE001 — fallback без scipy
        try:
            hull_pts = _convex_hull_points(pts)
            inside = _points_in_convex(points, hull_pts).reshape(values.shape)
        except Exception:                           # noqa: BLE001 — вырожденный контур
            return field, info
    hole = inside & ~valid
    count = int(hole.sum())
    if count == 0:
        info["applied"] = True
        return field, info
    out = values.copy()
    if method == "nearest":
        try:
            from scipy import ndimage                 # type: ignore
            idx = ndimage.distance_transform_edt(
                ~valid, return_distances=False, return_indices=True)
            out[hole] = values[idx[0][hole], idx[1][hole]]
        except Exception:                       # noqa: BLE001 — fallback BFS
            # Многоисточниковый BFS от конечных узлов: заполняем дыру ближайшим
            # (по 4-связности) значением. Без scipy это медленнее, но карта
            # не остаётся с разрывом.
            from collections import deque
            known = valid.copy()
            queue = deque()
            ys_k, xs_k = np.where(known)
            for yy, xx in zip(ys_k.tolist(), xs_k.tolist()):
                queue.append((yy, xx))
            filled_any = False
            while queue:
                yy, xx = queue.popleft()
                value = out[yy, xx]
                for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    jj, ii = yy + dy, xx + dx
                    if 0 <= jj < out.shape[0] and 0 <= ii < out.shape[1] \
                            and hole[jj, ii] and not np.isfinite(out[jj, ii]):
                        out[jj, ii] = value
                        known[jj, ii] = True
                        queue.append((jj, ii))
                        filled_any = True
            if not filled_any:
                return field, info
        info.update({"applied": True, "filled": count})
        return FieldGrid(out, field.x0, field.y0, field.dx, field.dy), info
    # harmonic: Δu = 0 в дыре с граничными значениями данных (принцип максимума
    # не создаёт новых экстремумов). Точное решение разреженной системы, если
    # есть scipy; иначе — итерации Якоби.
    out[hole] = float(np.nanmean(values))
    shifts = ((1, 0), (-1, 0), (0, 1), (0, -1))
    ny, nx = values.shape
    try:
        from scipy import sparse
        from scipy.sparse.linalg import spsolve
        ys_h, xs_h = np.where(hole)
        index = -np.ones((ny, nx), dtype=np.int64)
        index[ys_h, xs_h] = np.arange(ys_h.size)
        rows: list[int] = []
        cols: list[int] = []
        vals: list[float] = []
        rhs = np.zeros(ys_h.size, dtype=float)
        diag = np.zeros(ys_h.size, dtype=float)
        for dy, dx in shifts:
            jj, ii = ys_h + dy, xs_h + dx
            inside_nb = (jj >= 0) & (jj < ny) & (ii >= 0) & (ii < nx)
            jj_c = np.clip(jj, 0, ny - 1)
            ii_c = np.clip(ii, 0, nx - 1)
            inside_nb &= inside[jj_c, ii_c]
            diag += inside_nb
            hole_nb = inside_nb & hole[jj_c, ii_c]
            rows.extend(np.where(hole_nb)[0].tolist())
            cols.extend(index[jj_c[hole_nb], ii_c[hole_nb]].tolist())
            vals.extend([-1.0] * int(hole_nb.sum()))
            valid_nb = inside_nb & valid[jj_c, ii_c]
            rhs[valid_nb] += values[jj_c[valid_nb], ii_c[valid_nb]]
        rows.extend(range(ys_h.size))
        cols.extend(range(ys_h.size))
        vals.extend(diag.tolist())
        matrix = sparse.csr_matrix((vals, (rows, cols)),
                                   shape=(ys_h.size, ys_h.size))
        solution = spsolve(matrix, rhs)
        if not np.all(np.isfinite(solution)):
            return field, info
        out[ys_h, xs_h] = solution
        info.update({"applied": True, "filled": count, "solver": "sparse"})
        return FieldGrid(out, field.x0, field.y0, field.dx, field.dy), info
    except Exception:                           # noqa: BLE001 — fallback Якоби
        pass
    for _ in range(max(int(max_iterations), 1)):
        nb_sum = np.zeros_like(out)
        nb_cnt = np.zeros((ny, nx), dtype=float)
        for dy, dx in shifts:
            shifted = np.zeros_like(out)
            present = np.zeros((ny, nx), dtype=float)
            ys0 = slice(max(0, dy), ny + min(0, dy))
            yd = slice(max(0, -dy), ny + min(0, -dy))
            xs0 = slice(max(0, dx), nx + min(0, dx))
            xd = slice(max(0, -dx), nx + min(0, -dx))
            shifted[ys0, xs0] = out[yd, xd]
            present[ys0, xs0] = inside[yd, xd]
            nb_sum += shifted * present
            nb_cnt += present
        new = np.where(hole & (nb_cnt > 0), nb_sum / np.maximum(nb_cnt, 1.0),
                       out)
        delta = float(np.max(np.abs(new[hole] - out[hole]))) if count else 0.0
        out = np.where(hole, new, out)
        if delta <= tolerance:
            break
    info.update({"applied": True, "filled": count})
    return FieldGrid(out, field.x0, field.y0, field.dx, field.dy), info


# -- M2: категориальная фильтрация ------------------------------------------------
def _label_components(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """Подписи 4-связных компонент (scipy.ndimage, если есть; иначе BFS)."""
    try:
        from scipy import ndimage                   # type: ignore
        labels, count = ndimage.label(mask)
        return labels.astype(np.int32), int(count)
    except Exception:                               # noqa: BLE001 — fallback
        pass
    ny, nx = mask.shape
    labels = np.zeros((ny, nx), dtype=np.int32)
    current = 0
    for start_y in range(ny):
        for start_x in range(nx):
            if not mask[start_y, start_x] or labels[start_y, start_x] != 0:
                continue
            current += 1
            stack = [(start_y, start_x)]
            labels[start_y, start_x] = current
            while stack:
                y, x = stack.pop()
                for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    yy, xx = y + dy, x + dx
                    if 0 <= yy < ny and 0 <= xx < nx \
                            and mask[yy, xx] and labels[yy, xx] == 0:
                        labels[yy, xx] = current
                        stack.append((yy, xx))
    return labels, current


def _majority(values: np.ndarray, valid: np.ndarray, classes: np.ndarray,
              radius: int) -> np.ndarray:
    ny, nx = values.shape
    best = np.full((ny, nx), np.nan, dtype=float)
    best_count = np.zeros((ny, nx), dtype=np.int64)
    y0 = np.clip(np.arange(ny) - radius, 0, ny)
    y1 = np.clip(np.arange(ny) + radius + 1, 0, ny)
    x0 = np.clip(np.arange(nx) - radius, 0, nx)
    x1 = np.clip(np.arange(nx) + radius + 1, 0, nx)
    for cls in classes:
        indicator = (valid & (values == cls)).astype(np.int64)
        summed = np.zeros((ny + 1, nx + 1), dtype=np.int64)
        summed[1:, 1:] = indicator.cumsum(0).cumsum(1)
        count = (summed[np.ix_(y1, x1)] - summed[np.ix_(y0, x1)]
                 - summed[np.ix_(y1, x0)] + summed[np.ix_(y0, x0)])
        better = valid & (count > best_count)
        best[better] = float(cls)
        best_count[better] = count[better]
    return np.where(valid, best, np.nan)


def categorical_filter(values: np.ndarray, *, majority_radius: int = 2,
                       min_component_area: float = 40.0,
                       quantize: bool = True, max_passes: int = 4,
                       quantize_codes: list | tuple | None = None
                       ) -> tuple[np.ndarray, dict]:
    """M2: majority-фильтр + удаление малых связных компонент (4-связность).

    ``quantize_codes`` — реальные коды классов из данных (например, коды
    литологии), если исходное поле дробное (среднее кода). Тогда значения
    относят к ближайшему коду по серединам между соседними кодами; без списка
    кодов — округление к целому (старое поведение, совместимость).
    """
    values = np.asarray(values, dtype=float)
    valid = np.isfinite(values)
    info: dict = {"method": "categorical", "applied": bool(valid.any())}
    if int(valid.sum()) < _MIN_RENDER_POINTS:
        info["applied"] = False
        info["reason"] = "мало данных"
        return values.copy(), info
    work = values.copy()
    classes_before = [float(c) for c in np.unique(work[valid])]
    info["classes_before"] = classes_before
    if quantize_codes is not None:
        codes = sorted({float(c) for c in quantize_codes if np.isfinite(c)})
        if len(codes) < 2:
            info["applied"] = False
            info["reason"] = "менее двух кодов классов"
            return values.copy(), info
        bounds = np.array([0.5 * (a + b) for a, b in zip(codes[:-1], codes[1:])])
        idx = np.searchsorted(bounds, work[valid], side="right")
        snapped = np.asarray(codes, dtype=float)[np.clip(idx, 0, len(codes) - 1)]
        work[valid] = snapped
        info["quantized"] = True
        info["quantize_codes"] = codes
    elif quantize:
        work[valid] = np.floor(work[valid] + 0.5)
        info["quantized"] = True
    else:
        info["quantized"] = False
    quantized = np.unique(work[valid])
    total = max(int(valid.sum()), 1)
    info["classes_quantized"] = [float(c) for c in quantized]
    info["shares_quantized"] = {
        f"{float(c):g}": float(np.sum(valid & (work == c))) / total
        for c in quantized}
    classes = quantized
    work = _majority(work, valid, classes, max(int(majority_radius), 0))
    changed = float(np.mean(work[valid] != values[valid])) if valid.any() else 0.0
    info["majority_changed_share"] = changed

    def remove_small(arr: np.ndarray) -> tuple[np.ndarray, int]:
        out = arr.copy()
        removed = 0
        for cls in np.unique(out[valid]):
            mask = valid & (out == cls)
            labels, count = _label_components(mask)
            if count == 0:
                continue
            for k in range(1, count + 1):
                comp = (labels == k)
                size = int(comp.sum())
                if size >= float(min_component_area):
                    continue
                # соседи компоненты по общей границе
                border = np.zeros_like(mask)
                for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    shifted = np.zeros_like(mask)
                    ys = slice(max(0, dy), mask.shape[0] + min(0, dy))
                    xs = slice(max(0, dx), mask.shape[1] + min(0, dx))
                    yd = slice(max(0, -dy), mask.shape[0] + min(0, -dy))
                    xd = slice(max(0, -dx), mask.shape[1] + min(0, -dx))
                    shifted[ys, xs] = comp[yd, xd]
                    border |= shifted & valid & ~comp & np.isfinite(out)
                if not border.any():
                    continue
                vals, counts = np.unique(out[border], return_counts=True)
                out[comp] = vals[int(np.argmax(counts))]
                removed += 1
        return out, removed

    total_removed = 0
    passes = 0
    for passes in range(max(int(max_passes), 1)):
        work, removed = remove_small(work)
        total_removed += removed
        if removed == 0:
            break
    info.update({"min_component_area": float(min_component_area),
                 "majority_radius": int(majority_radius),
                 "small_components_removed": int(total_removed),
                 "passes": passes + 1,
                 "classes_after": [float(c) for c in np.unique(work[valid])],
                 "shares_after": {
                     f"{float(c):g}": float(np.sum(valid & (work == c))) / total
                     for c in np.unique(work[valid])}})
    return work, info


# -- диагностика поля -------------------------------------------------------------
def diagnose(field: FieldGrid, *, wells: list[tuple[int, int, float]] | None = None,
             radius: int = 1, loop_levels: int = 12,
             loop_area_min_cells: float = 20.0,
             bullseye_radius: int = 3,
             bullseye_threshold: float | None = None) -> dict:
    """Метрики поля до/после: экстремумы, контуры, масштаб, скважины."""
    values = field.values
    out: dict = {
        "extrema": extrema_stats(values, radius=radius),
        "loops": loop_stats(values, levels=loop_levels,
                            area_min_cells=loop_area_min_cells),
        "correlation": correlation_length(values, field.dx, field.dy),
    }
    if wells:
        out["bullseye"] = bullseye_stats(
            values, wells, radius=bullseye_radius,
            threshold=bullseye_threshold)
    return out
