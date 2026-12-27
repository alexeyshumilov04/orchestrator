"""Числовые регулярные поля карт: чтение, запись, билинейная выборка.

Карта обрабатывается как ЧИСЛОВАЯ сетка (`Z[ny, nx]` + геометрия), а не как
готовая картинка: только так можно контролировать единицы, диапазоны, среднее и
совпадение со скважинными наблюдениями (правило 1 — имён полей/карт здесь нет).

Поддерживаемые форматы выгрузок:
  * полный/простой IRAP (``-996 ny dx dy`` / ``nx ny``), разбор — ``domain.irap``;
  * CPS-3 Grid (ASCII) — структура ``FSASCI/FSLIMI/FSNROW/FSXINC`` (выгрузка
    ``map_2d_export_cps_format`` и ``horizon_export_cps_format``).

Сетка row-major: строка 0 → y0, столбец 0 → x0 (как в ``domain.irap``).
Бланк → NaN; NaN никогда не становится нулём.

Только numpy обязателен (есть в requirements); scipy в этом модуле не нужен.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .irap import read_irap

MIN_VALID_POINTS = 10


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

    def copy(self) -> "FieldGrid":
        return FieldGrid(np.array(self.values, dtype=float, copy=True),
                         self.x0, self.y0, self.dx, self.dy)

    def extent(self) -> tuple[float, float, float, float]:
        return (self.x0, self.x0 + (self.nx - 1) * self.dx,
                self.y0, self.y0 + (self.ny - 1) * self.dy)

    def stats(self) -> dict:
        vals = self.values[np.isfinite(self.values)]
        if vals.size == 0:
            return {"count": 0, "min": None, "max": None, "mean": None}
        return {"count": int(vals.size), "min": float(vals.min()),
                "max": float(vals.max()), "mean": float(vals.mean()),
                "blank": int(self.values.size - vals.size)}


# -- чтение -------------------------------------------------------------------
def blank_to_nan(values: np.ndarray, novalue: float | None = None,
                 blank_abs: float | None = None) -> np.ndarray:
    """Заменить бланковые значения на NaN (abs(value) >= blank_abs)."""
    out = np.array(values, dtype=float, copy=True)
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
        values = blank_to_nan(values, novalue, blank_abs)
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
    values = blank_to_nan(values, header_blank, blank_abs)
    if novalue is not None and (header_blank is None
                                or abs(float(novalue) - float(header_blank)) >= 1.0):
        values = blank_to_nan(values, novalue, blank_abs)
    return FieldGrid(values=values, x0=x0, y0=y0, dx=dx, dy=dy)


# -- запись (для аудита обработанных полей) ------------------------------------
def to_irap_text(field: FieldGrid, *, novalue: float = 9999900.0) -> str:
    """Сериализовать поле в полный IRAP (значения бланка — ``novalue``)."""
    ny, nx = field.ny, field.nx
    x1 = field.x0 + (nx - 1) * field.dx
    y1 = field.y0 + (ny - 1) * field.dy
    lines = [f"-996 {ny} {field.dx:.6f} {field.dy:.6f}",
             f"{field.x0:.6f} {x1:.6f} {field.y0:.6f} {y1:.6f}",
             f"{nx} 0.000000 {field.x0:.6f} {field.y0:.6f}",
             "0 0 0 0 0 0 0"]
    for iy in range(ny):
        row: list[str] = []
        for ix in range(nx):
            value = float(field.values[iy, ix])
            row.append(f"{novalue:.6f}" if not np.isfinite(value)
                       else f"{value:.6f}")
        lines.append(" ".join(row))
    return "\n".join(lines) + "\n"


def write_irap(field: FieldGrid, path: Path, *, novalue: float = 9999900.0) -> Path:
    """Записать поле в полный IRAP (каталог создаётся)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_irap_text(field, novalue=novalue), encoding="utf-8")
    return path


# -- выборка ------------------------------------------------------------------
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
    for (iy, ix), weight in zip(nodes, weights):
        value = float(field.values[iy, ix])
        if not np.isfinite(value):
            return None
        total += weight * value
    return float(total)


def nearest_cell(field: FieldGrid, x: float, y: float) -> tuple[int, int] | None:
    """Ближайший узел сетки к точке (x, y); None — вне сетки."""
    if not field.dx or not field.dy:
        return None
    ix = int(round((float(x) - field.x0) / field.dx))
    iy = int(round((float(y) - field.y0) / field.dy))
    if 0 <= ix < field.nx and 0 <= iy < field.ny:
        return iy, ix
    return None
