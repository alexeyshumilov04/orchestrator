"""Поиск локальных «бычьих глаз» на числовых картах свойств.

Проверка независима от способа локальной правки: она смотрит на итоговое поле и
скважинные позиции. Для каждой скважины в окне поиска выбирается экстремум
сглаженного поля; он сравнивается с кольцом на заданном удалении. Аномалией
считается выраженный экстремум, который заметно выше/ниже окружающего кольца и
является его крайним значением. Пороги, радиусы и список карт — ДАННЫЕ.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from domain.map_fields import FieldGrid, nearest_cell, read_field


def _box_mean(values: np.ndarray, radius: int) -> np.ndarray:
    """Среднее по квадратному окну с учётом только конечных значений."""
    radius = max(int(radius), 0)
    arr = np.asarray(values, dtype=float)
    finite = np.isfinite(arr)
    data = np.where(finite, arr, 0.0).astype(float)
    weight = finite.astype(float)
    pad = ((radius, radius), (radius, radius))
    data = np.pad(data, pad, mode="constant")
    weight = np.pad(weight, pad, mode="constant")
    sum_data = np.cumsum(np.cumsum(data, axis=0), axis=1)
    sum_weight = np.cumsum(np.cumsum(weight, axis=0), axis=1)
    sum_data = np.pad(sum_data, ((1, 0), (1, 0)), mode="constant")
    sum_weight = np.pad(sum_weight, ((1, 0), (1, 0)), mode="constant")
    k = 2 * radius + 1
    total = (sum_data[k:, k:] - sum_data[:-k, k:]
             - sum_data[k:, :-k] + sum_data[:-k, :-k])
    count = (sum_weight[k:, k:] - sum_weight[:-k, k:]
             - sum_weight[k:, :-k] + sum_weight[:-k, :-k])
    return np.where(count > 0, total / np.where(count > 0, count, 1.0), np.nan)


def _unique_positions(samples) -> list[dict]:
    """По одной позиции на скважину: разные глубины/карты — не разные «глаза»."""
    out: list[dict] = []
    seen: set[tuple[float, float]] = set()
    seen_wells: set[str] = set()
    for sample in samples or []:
        if not isinstance(sample, dict):
            continue
        try:
            x, y = float(sample.get("x")), float(sample.get("y"))
        except (TypeError, ValueError):
            continue
        if not (np.isfinite(x) and np.isfinite(y)):
            continue
        well = str(sample.get("well") or "").strip().lower()
        if well:
            if well in seen_wells:
                continue
            seen_wells.add(well)
        else:
            key = (round(x, 2), round(y, 2))
            if key in seen:
                continue
            seen.add(key)
        out.append({"well": str(sample.get("well") or ""), "x": x, "y": y})
    return out


def bullseye_report(field: FieldGrid, positions, *, smooth_radius_cells: int = 2,
                    background_radius_cells: int = 10,
                    search_radius_cells: int = 3,
                    ring_inner_cells: int = 6, ring_outer_cells: int = 8,
                    sigma_threshold: float = 2.5,
                    global_sigma_threshold: float = 2.0,
                    min_prominence: float | None = None,
                    direction: str = "both",
                    max_share: float = 0.0,
                    max_count: int = 0) -> dict:
    """Посчитать локальные экстремумы у скважин на одном поле."""
    values = np.asarray(field.values, dtype=float)
    finite = np.isfinite(values)
    points = _unique_positions(positions)
    base = {"checked": 0, "bullseyes": 0, "share": None, "verdict": "unverified",
            "threshold": None, "sigma": None, "local_sigma": None,
            "global_sigma": None, "worst": [], "positions": len(points),
            "max_share": float(max_share), "max_count": int(max_count)}
    if not points or not finite.any():
        base["reason"] = "нет скважинных позиций или конечных ячеек карты"
        return base

    smooth = _box_mean(values, smooth_radius_cells)
    background = _box_mean(values, background_radius_cells)
    residual = smooth - background
    valid_res = residual[np.isfinite(residual)]
    if valid_res.size == 0:
        base["reason"] = "не удалось построить локальный фон"
        return base
    finite_values = values[finite]
    global_sigma = float(np.std(finite_values)) if finite_values.size else 0.0
    center = float(np.median(valid_res))
    mad = float(np.median(np.abs(valid_res - center)))
    sigma = 1.4826 * mad
    if sigma <= 0.0:
        sigma = float(np.std(valid_res))
    threshold = max(float(sigma_threshold) * sigma,
                    float(global_sigma_threshold) * global_sigma)
    if min_prominence is not None:
        threshold = max(threshold, float(min_prominence))

    ny, nx = values.shape
    rings_cells = max(int(ring_outer_cells), int(ring_inner_cells) + 1, 2)
    search = max(int(search_radius_cells), 0)
    sign_mode = str(direction or "both").lower()
    found: list[dict] = []
    checked = 0
    for point in points:
        cell = nearest_cell(field, point["x"], point["y"])
        if cell is None:
            continue
        iy, ix = cell
        y0, y1 = max(0, iy - search), min(ny, iy + search + 1)
        x0, x1 = max(0, ix - search), min(nx, ix + search + 1)
        block = smooth[y0:y1, x0:x1]
        if not np.isfinite(block).any():
            continue
        checked += 1
        candidates: list[tuple[float, float, int, int, str]] = []
        if sign_mode in ("both", "high", "max", "maximum"):
            local = np.where(np.isfinite(block), block, -np.inf)
            j, i = np.unravel_index(int(np.argmax(local)), local.shape)
            candidates.append((float(local[j, i]), float(local[j, i]), y0 + int(j),
                               x0 + int(i), "high"))
        if sign_mode in ("both", "low", "min", "minimum"):
            local = np.where(np.isfinite(block), block, np.inf)
            j, i = np.unravel_index(int(np.argmin(local)), local.shape)
            candidates.append((float(local[j, i]), float(local[j, i]), y0 + int(j),
                               x0 + int(i), "low"))
        for peak_value, _raw, py, px, kind in candidates:
            ring: list[float] = []
            for dj in range(-rings_cells, rings_cells + 1):
                for di in range(-rings_cells, rings_cells + 1):
                    distance = (di * di + dj * dj) ** 0.5
                    if not (ring_inner_cells <= distance <= ring_outer_cells):
                        continue
                    jj, ii = py + dj, px + di
                    if 0 <= jj < ny and 0 <= ii < nx and np.isfinite(smooth[jj, ii]):
                        ring.append(float(smooth[jj, ii]))
            if len(ring) < 8:
                continue
            ring_arr = np.asarray(ring, dtype=float)
            ring_median = float(np.median(ring_arr))
            prominence = peak_value - ring_median
            if kind == "low":
                prominence = -prominence
            is_edge = (peak_value >= float(np.quantile(ring_arr, 0.9))
                       if kind == "high" else
                       peak_value <= float(np.quantile(ring_arr, 0.1)))
            if prominence > threshold and is_edge:
                found.append({"well": point["well"], "kind": kind,
                              "x": point["x"], "y": point["y"],
                              "peak": float(peak_value),
                              "ring_median": ring_median,
                              "prominence": float(prominence),
                              "prominence_sigma": float(prominence / sigma)
                              if sigma > 0 else None})
    found.sort(key=lambda item: abs(item["prominence"]), reverse=True)
    share = float(len(found) / checked) if checked else None
    failed = bool(checked and (len(found) > int(max_count)
                               or (share is not None and share > float(max_share))))
    return {**base, "checked": checked, "bullseyes": len(found), "share": share,
            "verdict": "failed" if failed else ("passed" if checked else "unverified"),
            "threshold": threshold, "sigma": sigma, "local_sigma": sigma,
            "global_sigma": global_sigma, "found": found[:50],
            "worst": [{"well": f["well"], "kind": f["kind"],
                       "prominence": f["prominence"],
                       "prominence_sigma": f["prominence_sigma"]}
                      for f in found[:5]],
            "reason": (f"локальных экстремумов у скважин: {len(found)} из {checked} "
                       f"(порог {threshold:.4g}, кольцо {ring_inner_cells}–{ring_outer_cells} "
                       f"ячеек)")}


def spike_report(field: FieldGrid, *, sigma_threshold: float = 2.0) -> dict:
    """Одиночные ячейки-«иголки»: значение резко отличается от медианы соседей."""
    values = np.asarray(field.values, dtype=float)
    finite = np.isfinite(values)
    out = {"spikes": 0, "threshold": float(sigma_threshold),
           "sigma": None, "worst": [], "verdict": "unverified"}
    if not finite.any():
        return out
    sigma = float(np.std(values[finite]))
    out["sigma"] = sigma
    if sigma <= 0.0:
        out["verdict"] = "passed"
        return out
    ny, nx = values.shape
    found: list[dict] = []
    for j in range(1, ny - 1):
        for i in range(1, nx - 1):
            if not finite[j, i]:
                continue
            nb = values[j - 1:j + 2, i - 1:i + 2].copy()
            nb[1, 1] = np.nan
            neighbors = nb[np.isfinite(nb)]
            if neighbors.size < 5:
                continue
            median = float(np.median(neighbors))
            deviation = abs(float(values[j, i]) - median) / sigma
            if deviation > float(sigma_threshold):
                found.append({"value": float(values[j, i]),
                              "neighbor_median": median,
                              "deviation_sigma": float(deviation),
                              "x": float(field.x0 + i * field.dx),
                              "y": float(field.y0 + j * field.dy)})
    found.sort(key=lambda item: item["deviation_sigma"], reverse=True)
    out["spikes"] = len(found)
    out["worst"] = found[:10]
    out["verdict"] = "failed" if found else "passed"
    return out


def evaluate_run_maps(run_dir: Path, cfg, project: dict | None = None, *,
                      names: list[str] | None = None) -> dict:
    """Оценить «бычьи глаза» на картах прогона по их числовым источникам."""
    spec = (cfg.get("checks.map_bullseye") or {}) if cfg is not None else {}
    if not isinstance(spec, dict) or not spec.get("enabled"):
        return {"enabled": False,
                "reason": "checks.map_bullseye.enabled не задан — проверка выключена"}
    try:
        from domain.map_observations import build_samples
        from domain.qc.maps import native_candidates, novalue_from_project
    except Exception as exc:                            # noqa: BLE001
        return {"enabled": True, "maps": {}, "error": str(exc)}
    project = project if project is not None else {}
    run_dir = Path(run_dir)
    observations = build_samples(run_dir, project, cfg)
    positions: list[dict] = []
    for item in observations.values():
        positions.extend(item.get("samples") or [])
    configured = [str(x) for x in (spec.get("maps") or []) if str(x)]
    if names is not None:
        wanted = [str(x) for x in names if str(x)]
    elif configured:
        wanted = configured
    else:
        wanted = [str(x) for x in (cfg.get("checks.map_files") or []) if str(x)]
    candidates = native_candidates(project)
    sources = (cfg.get("checks.map_sources") or {}) if cfg is not None else {}
    novalue = novalue_from_project(project)
    blank_abs = cfg.get("checks.blank_abs") if cfg is not None else None
    filter_spec = (cfg.get("maps.filter") or {}) if cfg is not None else {}
    filter_on = bool(isinstance(filter_spec, dict) and filter_spec.get("enabled"))
    filter_dir = str((filter_spec or {}).get("dir") or "maps_filtered") \
        if isinstance(filter_spec, dict) else "maps_filtered"
    result: dict[str, dict] = {}
    for name in wanted:
        rel = next((f for f in (candidates.get(name) or [])
                    if (run_dir / f).is_file()), "")
        if not rel:
            fallback = str((sources or {}).get(name) or "")
            rel = fallback if fallback and (run_dir / fallback).is_file() else ""
        if filter_on:
            processed = run_dir / filter_dir / f"{name}.txt"
            if processed.is_file():
                rel = f"{filter_dir}/{name}.txt"
        if not rel:
            result[name] = {"checked": 0, "bullseyes": 0, "share": None,
                            "verdict": "unverified",
                            "reason": "нет числового источника карты"}
            continue
        field = read_field(run_dir / rel, novalue=novalue, blank_abs=blank_abs)
        if field is None:
            result[name] = {"checked": 0, "bullseyes": 0, "share": None,
                            "verdict": "unverified", "source": rel,
                            "reason": "файл не разобран как сетка"}
            continue
        transform = ""
        if name in {str(x) for x in (spec.get("log_maps") or [])}:
            raw = np.asarray(field.values, dtype=float)
            logged = np.full_like(raw, np.nan)
            positive = np.isfinite(raw) & (raw > 0)
            logged[positive] = np.log10(raw[positive])
            field = FieldGrid(logged, field.x0, field.y0, field.dx, field.dy)
            transform = "log10"
        report = bullseye_report(
            field, positions,
            smooth_radius_cells=int(spec.get("smooth_radius_cells", 2)),
            background_radius_cells=int(spec.get("background_radius_cells", 10)),
            search_radius_cells=int(spec.get("search_radius_cells", 3)),
            ring_inner_cells=int(spec.get("ring_inner_cells", 6)),
            ring_outer_cells=int(spec.get("ring_outer_cells", 8)),
            sigma_threshold=float(spec.get("sigma_threshold", 2.5)),
            global_sigma_threshold=float(spec.get("global_sigma_threshold", 2.0)),
            min_prominence=(None if spec.get("min_prominence") is None
                            else float(spec.get("min_prominence"))),
            direction=str(spec.get("direction", "both")),
            max_share=float(spec.get("max_share", 0.0)),
            max_count=int(spec.get("max_count", 0)))
        report["source"] = rel
        report["transform"] = transform
        spike = spike_report(field, sigma_threshold=float(spec.get("spike_sigma", 2.0)))
        report["spikes"] = spike["spikes"]
        report["spike_verdict"] = spike["verdict"]
        report["spike_threshold"] = spike["threshold"]
        report["spike_worst"] = spike["worst"]
        result[name] = report
    return {"enabled": True, "maps": result,
            "checked_maps": sum(1 for r in result.values() if r.get("checked")),
            "failed_maps": sorted(n for n, r in result.items()
                                  if r.get("verdict") == "failed"
                                  or r.get("spike_verdict") == "failed")}
