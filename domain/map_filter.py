"""Картографическая зачистка одиночных выбросов (без глобального сглаживания).

Малый медианный фильтр по маске: заменяет значение ячейки медианой конечных
значений окна. Он не заполняет бланки и не меняет геометрию карты. Применяется
только к итоговым 2D-картам как последний шаг рендера, чтобы убрать единичные
ячейки-«иголки», которые на рисунке выглядят точками.
"""
from __future__ import annotations

import numpy as np

from .map_fields import FieldGrid


def median_filter_field(field: FieldGrid, *, size: int = 3) -> FieldGrid:
    """Медианный фильтр по конечным значениям, маска сохраняется."""
    size = max(int(size), 3)
    if size % 2 == 0:
        size += 1
    half = size // 2
    values = np.asarray(field.values, dtype=float)
    finite = np.isfinite(values)
    out = values.copy()
    ny, nx = values.shape
    for j in range(ny):
        j0, j1 = max(0, j - half), min(ny, j + half + 1)
        for i in range(nx):
            if not finite[j, i]:
                continue
            i0, i1 = max(0, i - half), min(nx, i + half + 1)
            window = values[j0:j1, i0:i1]
            window = window[np.isfinite(window)]
            if window.size:
                out[j, i] = float(np.median(window))
    out[~finite] = np.nan
    return FieldGrid(out, field.x0, field.y0, field.dx, field.dy)
