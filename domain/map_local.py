"""Локальная правка карт: только маленькие патчи вокруг артефактов.

Карта-основа остаётся исходной (выгрузка тНава/экспорт горизонта). Меняются
только локальные области, где рядом со скважиной обнаружен резкий локальный
выброс относительно медианного фона:

  1. медианный фильтр большого окна (`median_size`) даёт местный фон;
  2. остаток `z − median` нормируется на робастное СКО (MAD);
  3. у каждой скважины в маленьком окне ищется максимальный по модулю остаток;
     если он превышает `residual_sigma` · MAD, вокруг этого узла заменяется
     диск радиуса `patch_radius_cells` на медианный фон;
  4. физические границы — обрезка (`SO`/`SWAT`/`PORO` → [0,1], `PERM` → ≥0);
  5. для карт из `exact_wells` после зачистки выполняется точная билинейная
     привязка к скважинам (минимальная поправка); для остальных невязки честно
     остаются в отчёте.

Глобального сглаживания, перестройки поверхности и изменения модели нет.
"""
from __future__ import annotations

import numpy as np

from .map_fields import (FieldGrid, bilinear_value, bilinear_weights,
                         nearest_cell)

TIE_TOLERANCE = 1.0e-6


# ─────────────────────────────────────────────────────────────────────────────
# Вспомогательные операции
# ─────────────────────────────────────────────────────────────────────────────
def _sample_value(sample: dict) -> float | None:
    raw = sample.get("value")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    return value if np.isfinite(value) else None


def prepare_samples(field: FieldGrid, samples, *, bounds=None
                    ) -> tuple[list[dict], list[dict]]:
    used: list[dict] = []
    skipped: list[dict] = []
    for sample in samples or []:
        if not isinstance(sample, dict):
            continue
        value = _sample_value(sample)
        if value is None:
            skipped.append({"well": sample.get("well"), "reason": "нет значения"})
            continue
        x, y = sample.get("x"), sample.get("y")
        if x is None or y is None:
            skipped.append({"well": sample.get("well"), "reason": "нет координат"})
            continue
        if bounds:
            lo, hi = bounds
            if (lo is not None and value < float(lo)) or \
                    (hi is not None and value > float(hi)):
                skipped.append({"well": sample.get("well"),
                                "reason": "значение вне диапазона карты",
                                "value": value})
                continue
        if bilinear_weights(field, float(x), float(y)) is None:
            skipped.append({"well": sample.get("well"),
                            "reason": "вне сетки карты"})
            continue
        used.append({"well": str(sample.get("well") or ""), "x": float(x),
                     "y": float(y), "value": value,
                     "source": str(sample.get("source") or "")})
    return used, skipped


def clamp_values(values, bounds) -> tuple[np.ndarray, dict]:
    arr = np.asarray(values, dtype=float).copy()
    info = {"applied": False, "below": 0, "above": 0}
    if not bounds:
        return arr, info
    lo, hi = bounds
    finite = np.isfinite(arr)
    if lo is not None:
        mask = finite & (arr < float(lo))
        info["below"] = int(mask.sum())
        arr[mask] = float(lo)
    if hi is not None:
        mask = finite & (arr > float(hi))
        info["above"] = int(mask.sum())
        arr[mask] = float(hi)
    info["applied"] = bool(info["below"] or info["above"])
    return arr, info


def _nearest_fill(values: np.ndarray) -> np.ndarray:
    """Заполнить NaN значениями ближайших конечных (без scipy)."""
    out = values.copy()
    known = np.isfinite(out)
    if known.all() or not known.any():
        return out
    while not known.all():
        total = np.zeros_like(out)
        count = np.zeros_like(out)
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ys0 = slice(max(0, dy), out.shape[0] + min(0, dy))
            yd0 = slice(max(0, -dy), out.shape[0] + min(0, -dy))
            xs0 = slice(max(0, dx), out.shape[1] + min(0, dx))
            xd0 = slice(max(0, -dx), out.shape[1] + min(0, -dx))
            shifted = np.zeros_like(out)
            presence = np.zeros_like(known)
            shifted[ys0, xs0] = out[yd0, xd0]
            presence[ys0, xs0] = known[yd0, xd0]
            total += np.where(presence, shifted, 0.0)
            count += presence.astype(float)
        update = (~known) & (count > 0)
        if not update.any():
            break
        out[update] = total[update] / count[update]
        known[update] = True
    return out


def _median_filter(values: np.ndarray, size: int) -> np.ndarray:
    """Медианный фильтр (scipy, если есть; иначе numpy-окно)."""
    size = max(int(size), 3)
    if size % 2 == 0:
        size += 1
    try:
        from scipy import ndimage
        return ndimage.median_filter(values, size=size, mode="nearest")
    except Exception:                               # noqa: BLE001
        pass
    pad = size // 2
    padded = np.pad(values, pad, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(
        padded, (size, size))
    flat = windows.reshape(values.shape[0], values.shape[1], -1)
    return np.median(flat, axis=2)


def tie_wells(field: FieldGrid, samples, *, bounds=None,
              tolerance: float = TIE_TOLERANCE,
              max_rounds: int = 3) -> tuple[FieldGrid, dict]:
    """Точная привязка: билинейное значение в точке ствола = наблюдению."""
    arr = field.values.copy()
    used, skipped = prepare_samples(field, samples, bounds=bounds)
    rows = []
    for sample in used:
        got = bilinear_weights(field, sample["x"], sample["y"])
        if got is None:
            continue
        nodes, weights = got
        if any(not np.isfinite(float(arr[iy, ix])) for iy, ix in nodes):
            filled = _nearest_fill(arr)
            for iy, ix in nodes:
                if not np.isfinite(float(arr[iy, ix])) and \
                        np.isfinite(float(filled[iy, ix])):
                    arr[iy, ix] = filled[iy, ix]
        if any(not np.isfinite(float(arr[iy, ix])) for iy, ix in nodes):
            skipped.append({"well": sample["well"], "reason": "узел — бланк"})
            continue
        rows.append((sample, nodes, weights))
    if not rows:
        return FieldGrid(arr, field.x0, field.y0, field.dx, field.dy), {
            "applied": False, "checked": 0, "max_abs": None, "exact": None,
            "reason": "нет применимых скважинных значений",
            "skipped": skipped, "conflicts": [], "wells": []}
    node_list: list[tuple[int, int]] = []
    node_index: dict[tuple[int, int], int] = {}
    for _sample, nodes, _weights in rows:
        for node in nodes:
            if node not in node_index:
                node_index[node] = len(node_list)
                node_list.append(node)
    m, n = len(rows), len(node_list)
    for _round in range(max(int(max_rounds), 1)):
        a = np.zeros((m, n), dtype=float)
        rhs = np.zeros(m, dtype=float)
        for i, (sample, nodes, weights) in enumerate(rows):
            for node, weight in zip(nodes, weights):
                a[i, node_index[node]] = weight
            value = sum(weight * float(arr[iy, ix])
                        for (iy, ix), weight in zip(nodes, weights))
            rhs[i] = sample["value"] - value
        if float(np.max(np.abs(rhs))) <= tolerance:
            break
        try:
            delta, *_ = np.linalg.lstsq(a, rhs, rcond=None)
        except Exception as exc:                    # noqa: BLE001
            return field, {"applied": False, "checked": 0, "max_abs": None,
                           "exact": None, "reason": f"МНК не решён: {exc}",
                           "skipped": skipped, "conflicts": [], "wells": []}
        for k, (iy, ix) in enumerate(node_list):
            arr[iy, ix] += float(delta[k])
        if bounds:
            lo, hi = bounds
            finite = np.isfinite(arr)
            if lo is not None:
                arr[finite & (arr < float(lo))] = float(lo)
            if hi is not None:
                arr[finite & (arr > float(hi))] = float(hi)
    residuals = []
    for sample, nodes, weights in rows:
        value = sum(weight * float(arr[iy, ix])
                    for (iy, ix), weight in zip(nodes, weights))
        residuals.append({"well": sample["well"], "value": float(value),
                          "target": sample["value"],
                          "deviation": float(value - sample["value"]),
                          "source": sample.get("source") or ""})
    max_abs = max((abs(r["deviation"]) for r in residuals), default=0.0)
    conflicts = [r for r in residuals if abs(r["deviation"]) > tolerance]
    return FieldGrid(arr, field.x0, field.y0, field.dx, field.dy), {
        "applied": True, "checked": len(residuals), "max_abs": float(max_abs),
        "mean": float(np.mean([r["deviation"] for r in residuals]))
        if residuals else None,
        "exact": not conflicts, "tolerance": float(tolerance),
        "skipped": skipped, "conflicts": conflicts, "wells": residuals,
        "method": "bilinear_least_squares",
    }


# ─────────────────────────────────────────────────────────────────────────────
# Метрики
# ─────────────────────────────────────────────────────────────────────────────
def well_cells(field: FieldGrid, samples) -> list[tuple[int, int]]:
    cells: list[tuple[int, int]] = []
    for sample in samples or []:
        if not isinstance(sample, dict):
            continue
        cell = nearest_cell(field, float(sample.get("x", 0.0)),
                            float(sample.get("y", 0.0)))
        if cell is not None:
            cells.append(cell)
    return cells


def bullseye_stats(values, cells, *, radius: int = 3,
                   threshold: float | None = None) -> dict:
    values = np.asarray(values, dtype=float)
    if not cells or radius < 1:
        return {"checked": 0, "bullseyes": 0, "share": None}
    ny, nx = values.shape
    found = checked = 0
    for iy, ix in cells:
        if not (0 <= iy < ny and 0 <= ix < nx) or not np.isfinite(values[iy, ix]):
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
        nbrs = [float(values[jj, ii])
                for jj in range(max(0, iy - 1), min(ny, iy + 2))
                for ii in range(max(0, ix - 1), min(nx, ix + 2))
                if (jj != iy or ii != ix) and np.isfinite(values[jj, ii])]
        is_ext = bool(nbrs) and (center >= max(nbrs) or center <= min(nbrs))
        if threshold is not None and abs(dev) >= float(threshold) and is_ext:
            found += 1
    return {"checked": checked, "bullseyes": found,
            "share": float(found / checked) if checked else None}


def strict_extrema_at_wells(field: FieldGrid, samples) -> list[str]:
    values = field.values
    out: list[str] = []
    for sample in samples or []:
        cell = nearest_cell(field, float(sample.get("x", 0.0)),
                            float(sample.get("y", 0.0)))
        if cell is None:
            continue
        iy, ix = cell
        center = float(values[iy, ix])
        if not np.isfinite(center):
            continue
        nbrs = [float(values[jj, ii])
                for jj in range(max(0, iy - 1), min(field.ny, iy + 2))
                for ii in range(max(0, ix - 1), min(field.nx, ix + 2))
                if (jj != iy or ii != ix)
                and np.isfinite(values[jj, ii])]
        if nbrs and (center > max(nbrs) or center < min(nbrs)):
            out.append(str(sample.get("well") or ""))
    return out


def field_stats(values) -> dict:
    arr = np.asarray(values, dtype=float)
    finite = arr[np.isfinite(arr)]
    if finite.size == 0:
        return {"count": 0, "min": None, "max": None, "mean": None}
    return {"count": int(finite.size), "min": float(finite.min()),
            "max": float(finite.max()), "mean": float(finite.mean())}


# ─────────────────────────────────────────────────────────────────────────────
# Локальная зачистка
# ─────────────────────────────────────────────────────────────────────────────
def local_cleanup(field: FieldGrid, samples, *, bounds=None,
                  median_size: int = 7, residual_sigma: float = 2.0,
                  detect_radius_cells: int = 3, patch_radius_cells: int = 3,
                  exact: bool = False,
                  tolerance: float = TIE_TOLERANCE,
                  positions_only: bool = False) -> tuple[FieldGrid, dict]:
    """Убрать локальные «глаза» маленькими патчами, сохранив остальную карту.

    ``positions_only=True`` — используются только координаты скважин (для карт
    без независимых наблюдений, например объёмных); невязки по значениям не
    считаются.
    """
    if positions_only:
        used = []
        skipped = []
        for sample in samples or []:
            if not isinstance(sample, dict):
                continue
            x, y = sample.get("x"), sample.get("y")
            if x is None or y is None:
                skipped.append({"well": sample.get("well"), "reason": "нет координат"})
                continue
            if bilinear_weights(field, float(x), float(y)) is None:
                skipped.append({"well": sample.get("well"), "reason": "вне сетки карты"})
                continue
            used.append({"well": str(sample.get("well") or ""),
                         "x": float(x), "y": float(y)})
    else:
        used, skipped = prepare_samples(field, samples, bounds=bounds)
    if not used:
        return field.copy(), {
            "applied": False, "method": "local_median_patch",
            "reason": "нет применимых скважинных значений",
            "samples": {"used": 0, "skipped": len(skipped)},
            "skipped": skipped}
    raw = np.asarray(field.values, dtype=float)
    finite = np.isfinite(raw)
    values, clamp_info = clamp_values(raw, bounds)
    filled = _nearest_fill(values)
    median = _median_filter(filled, median_size)
    residual = values - median
    finite_res = residual[np.isfinite(residual)]
    if finite_res.size:
        center = float(np.median(finite_res))
        mad = float(np.median(np.abs(finite_res - center)))
        scale = 1.4826 * mad
    else:
        scale = 0.0
    if scale <= 0.0:
        scale = float(np.std(finite_res)) if finite_res.size else 0.0
    if scale <= 0.0:
        scale = 1.0e-12

    patch_mask = np.zeros(values.shape, dtype=bool)
    patched_wells: list[str] = []
    detect = max(int(detect_radius_cells), 0)
    patch = max(int(patch_radius_cells), 0)
    for sample in used:
        cell = nearest_cell(field, sample["x"], sample["y"])
        if cell is None:
            continue
        cy, cx = cell
        best: tuple[int, int] | None = None
        best_abs = 0.0
        for j in range(max(0, cy - detect), min(field.ny, cy + detect + 1)):
            for i in range(max(0, cx - detect), min(field.nx, cx + detect + 1)):
                value = residual[j, i]
                if np.isfinite(value) and abs(value) > best_abs:
                    best_abs = abs(value)
                    best = (j, i)
        if best is not None and best_abs > float(residual_sigma) * scale:
            by, bx = best
            patched_wells.append(sample["well"])
            for j in range(max(0, by - patch), min(field.ny, by + patch + 1)):
                for i in range(max(0, bx - patch), min(field.nx, bx + patch + 1)):
                    if (j - by) ** 2 + (i - bx) ** 2 <= patch * patch:
                        patch_mask[j, i] = True
    cleaned = values.copy()
    replaceable = patch_mask & finite
    cleaned[replaceable] = median[replaceable]
    cleaned, clamp_after = clamp_values(cleaned, bounds)
    # маска исходной карты сохраняется (патч не заполняет бланки)
    cleaned[~finite] = np.nan

    tie_report: dict = {}
    if exact and not positions_only:
        surface = FieldGrid(cleaned, field.x0, field.y0, field.dx, field.dy)
        tied, tie_report = tie_wells(surface, used, bounds=bounds,
                                     tolerance=tolerance, max_rounds=3)
        cleaned = tied.values
        if bounds:
            cleaned, _ = clamp_values(cleaned, bounds)
    else:
        tie_report = {"applied": False,
                      "reason": "точная привязка не включена для этой карты"}

    result = FieldGrid(cleaned, field.x0, field.y0, field.dx, field.dy)
    residuals = []
    if not positions_only:
        for sample in used:
            value = bilinear_value(result, sample["x"], sample["y"])
            if value is None:
                continue
            residuals.append({"well": sample["well"],
                              "target": float(sample["value"]),
                              "value": float(value),
                              "deviation": float(value - sample["value"])})
    max_res = max((abs(r["deviation"]) for r in residuals), default=0.0)
    mean_res = float(np.mean([abs(r["deviation"]) for r in residuals])) \
        if residuals else None
    cells = well_cells(field, used)
    raw_sigma = float(np.std(raw[finite])) if finite.any() else 0.0
    threshold = 0.5 * raw_sigma if raw_sigma > 0 else None
    before_bull = bullseye_stats(raw, cells, radius=3, threshold=threshold)
    after_bull = bullseye_stats(result.values, cells, radius=3,
                                threshold=threshold)
    extrema_wells = strict_extrema_at_wells(result, used)
    changed = int(np.sum(finite & (result.values != raw)))
    total_finite = int(finite.sum())
    report = {
        "applied": True,
        "method": "local_median_patch",
        "median_size": int(median_size),
        "residual_sigma": float(residual_sigma),
        "detect_radius_cells": detect,
        "patch_radius_cells": patch,
        "bounds": list(bounds) if bounds else None,
        "clamp": clamp_info,
        "clamp_after": clamp_after,
        "scale": float(scale),
        "samples": {"used": len(used), "skipped": len(skipped),
                    "total": len(used) + len(skipped)},
        "skipped": skipped,
        "patched_wells": patched_wells,
        "changed_cells": changed,
        "changed_share": float(changed / total_finite) if total_finite else 0.0,
        "positions_only": bool(positions_only),
        "exact_well_tie": bool(exact) and not positions_only,
        "exact": bool(residuals) and max_res <= tolerance,
        "max_abs": float(max_res) if not positions_only else None,
        "mean_abs": mean_res,
        "tolerance": float(tolerance),
        "tie": tie_report,
        "wells": residuals,
        "before": {"stats": field_stats(raw), "bullseye": before_bull},
        "after": {"stats": field_stats(result.values), "bullseye": after_bull},
        "local_extrema_at_wells": extrema_wells,
        "local_extrema_count": len(extrema_wells),
    }
    return result, report


def local_cleanup_positions(field: FieldGrid, positions, *, bounds=None,
                            median_size: int = 7, residual_sigma: float = 2.0,
                            detect_radius_cells: int = 3,
                            patch_radius_cells: int = 3, passes: int = 8,
                            tolerance: float = TIE_TOLERANCE
                            ) -> tuple[FieldGrid, dict]:
    """Локальная зачистка карт без наблюдений (только позиции скважин).

    Несколько проходов локальных патчей; сохраняется лучший по числу «глаз» у
    скважин (при равенстве — более ранний, т.е. менее изменённая карта).
    """
    raw = np.asarray(field.values, dtype=float)
    finite = np.isfinite(raw)
    cells = well_cells(field, positions)
    raw_sigma = float(np.std(raw[finite])) if finite.any() else 0.0
    threshold = 0.5 * raw_sigma if raw_sigma > 0 else None
    before_bull = bullseye_stats(raw, cells, radius=3, threshold=threshold)
    best_count = before_bull.get("bullseyes", 0) or 0
    best_field = field
    best_changed = np.zeros(raw.shape, dtype=bool)
    best_pass = 0
    best_report: dict | None = None
    patched_union: list[str] = []
    current = field
    passes_run = 0
    for it in range(max(int(passes), 1)):
        nxt, rep = local_cleanup(
            current, positions, bounds=bounds, median_size=median_size,
            residual_sigma=residual_sigma,
            detect_radius_cells=detect_radius_cells,
            patch_radius_cells=patch_radius_cells, exact=False,
            tolerance=tolerance, positions_only=True)
        if not rep.get("applied"):
            break
        passes_run += 1
        patched_union.extend(rep.get("patched_wells") or [])
        # изменения относительно исходной карты
        current_changed = np.isfinite(raw) & (nxt.values != raw)
        count = bullseye_stats(nxt.values, cells, radius=3,
                               threshold=threshold).get("bullseyes", 0) or 0
        if count < best_count:
            best_count = count
            best_field = nxt
            best_changed = current_changed
            best_pass = it + 1
            best_report = rep
        current = nxt
        if count == 0:
            break
        if not rep.get("patched_wells"):
            break
    if best_report is None:
        # ни один проход не улучшил метрику — возвращаем исходную карту
        return field.copy(), {
            "applied": False, "method": "local_median_patch_positions",
            "reason": "локальная зачистка не улучшила метрику",
            "positions": len(positions or []), "passes": passes_run,
            "before": {"bullseye": before_bull},
            "after": {"bullseye": before_bull}}
    after_bull = bullseye_stats(best_field.values, cells, radius=3,
                                threshold=threshold)
    changed_cells = int(np.sum(best_changed))
    total_finite = int(finite.sum())
    report = {
        "applied": True,
        "method": "local_median_patch_positions",
        "median_size": int(median_size),
        "residual_sigma": float(residual_sigma),
        "detect_radius_cells": int(detect_radius_cells),
        "patch_radius_cells": int(patch_radius_cells),
        "bounds": list(bounds) if bounds else None,
        "positions": len(positions or []),
        "passes": passes_run,
        "best_pass": int(best_pass),
        "patched_wells": sorted(set(patched_union)),
        "changed_cells": changed_cells,
        "changed_share": float(changed_cells / total_finite) if total_finite else 0.0,
        "positions_only": True,
        "exact": None,
        "max_abs": None,
        "mean_abs": None,
        "before": {"stats": field_stats(raw), "bullseye": before_bull},
        "after": {"stats": field_stats(best_field.values),
                  "bullseye": after_bull},
        "local_extrema_at_wells": strict_extrema_at_wells(best_field, positions),
        "local_extrema_count": len(strict_extrema_at_wells(best_field, positions)),
    }
    return best_field, report
