"""Локальная правка карт: маленькие патчи вместо глобального сглаживания.

Проверки (офлайн):
  * искусственный «бугор» исходной карты у скважины убирается локально, остальная
    карта (вне патча) не меняется;
  * меняется малая доля ячеек;
  * физические границы соблюдаются (SO и др.);
  * опциональная точная привязка даёт max|Δ| ≤ 1e-6;
  * данные конфигурации: `maps.local`, границы SO, экспорт горизонтов.

Запуск: python -X utf8 tests/test_map_local.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np                                            # noqa: E402

from core.config import load_config                         # noqa: E402
from domain.map_fields import FieldGrid, bilinear_value      # noqa: E402
from domain.map_local import (bullseye_stats, local_cleanup,  # noqa: E402
                              local_cleanup_positions,
                              strict_extrema_at_wells, well_cells)

_PASS: list[str] = []
_FAIL: list[str] = []


def check(title: str, ok: bool, detail: str = "") -> None:
    if ok:
        _PASS.append(title)
        print(f"[OK ] {title}")
    else:
        _FAIL.append(title)
        print(f"[FAIL] {title}  <-- {detail}")


def _field(n: int = 31, dx: float = 50.0
           ) -> tuple[FieldGrid, np.ndarray, list[dict]]:
    x = np.arange(n, dtype=float) * dx
    gx, gy = np.meshgrid(x, x)
    trend = 100.0 + 0.02 * gx + 0.01 * gy
    wx, wy = 15 * dx + 17.0, 15 * dx + 9.0
    radius = np.hypot(gx - wx, gy - wy)
    spike = 15.0 * np.exp(-(radius / (2.0 * dx)) ** 2)
    samples = [
        {"well": "W1", "x": wx, "y": wy,
         "value": 100.0 + 0.02 * wx + 0.01 * wy},
        {"well": "W2", "x": 5 * dx + 20.0, "y": 25 * dx + 10.0,
         "value": 100.0 + 0.02 * (5 * dx + 20.0) + 0.01 * (25 * dx + 10.0)},
        {"well": "W3", "x": 25 * dx + 5.0, "y": 6 * dx + 15.0,
         "value": 100.0 + 0.02 * (25 * dx + 5.0) + 0.01 * (6 * dx + 15.0)},
        {"well": "W4", "x": 25 * dx + 5.0, "y": 25 * dx + 15.0,
         "value": 100.0 + 0.02 * (25 * dx + 5.0) + 0.01 * (25 * dx + 15.0)},
    ]
    return FieldGrid(trend + spike, 0.0, 0.0, dx, dx), trend, samples


def test_local_bullseye() -> None:
    field, trend, samples = _field()
    cells = well_cells(field, samples)
    thr = 0.5 * float(np.nanstd(field.values))
    before = bullseye_stats(field.values, cells, radius=3, threshold=thr)
    work, report = local_cleanup(
        field, samples, bounds=None, median_size=7, residual_sigma=2.0,
        detect_radius_cells=3, patch_radius_cells=3, exact=False)
    after = bullseye_stats(work.values, cells, radius=3, threshold=thr)
    check("локально: «бугор» у скважины убран",
          after.get("bullseyes", 0) < before.get("bullseyes", 0),
          f"{before.get('bullseyes')} -> {after.get('bullseyes')}")
    check("локально: строгих экстремумов в скважинах не стало больше",
          len(strict_extrema_at_wells(work, samples))
          <= len(strict_extrema_at_wells(field, samples)),
          f"{strict_extrema_at_wells(work, samples)}")
    check("локально: изменена малая доля ячеек (< 15%)",
          0.0 < float(report.get("changed_share", 0)) < 0.15,
          str(report.get("changed_share")))
    # Угол карты далеко от скважин должен остаться нетронутым.
    check("локально: далёкие от скважин ячейки не изменены",
          float(work.values[0, 0]) == float(field.values[0, 0])
          and float(work.values[0, -1]) == float(field.values[0, -1]))
    value = bilinear_value(work, samples[0]["x"], samples[0]["y"])
    check("локально: значение у скважины близко к наблюдению (без жёсткой привязки)",
          value is not None and abs(value - samples[0]["value"]) < 5.0,
          str(value))


def test_exact_option() -> None:
    field, _trend, samples = _field()
    work, report = local_cleanup(
        field, samples, bounds=None, median_size=7, residual_sigma=2.0,
        exact=True)
    check("exact=True: точная привязка к скважинам",
          report.get("exact") is True
          and report.get("max_abs") is not None
          and float(report.get("max_abs")) <= 1e-6,
          f"{report.get('exact')} {report.get('max_abs')}")


def test_positions_only() -> None:
    field, _trend, samples = _field()
    positions = [{"well": s["well"], "x": s["x"], "y": s["y"]}
                 for s in samples]
    cells = well_cells(field, positions)
    thr = 0.5 * float(np.nanstd(field.values))
    before = bullseye_stats(field.values, cells, radius=3, threshold=thr)
    work, report = local_cleanup_positions(
        field, positions, bounds=None, median_size=7, residual_sigma=2.0,
        patch_radius_cells=3, passes=4)
    after = bullseye_stats(work.values, cells, radius=3, threshold=thr)
    check("только позиции: «глаза» у скважин уменьшаются",
          after.get("bullseyes", 0) <= before.get("bullseyes", 0),
          f"{before.get('bullseyes')} -> {after.get('bullseyes')}")
    check("только позиции: отчёт без выдуманных невязок",
          report.get("positions_only") is True
          and report.get("exact") is None
          and report.get("max_abs") is None,
          str({k: report.get(k) for k in ("positions_only", "exact", "max_abs")}))
    check("только позиции: изменена малая доля ячеек",
          0.0 < float(report.get("changed_share", 0)) < 0.2,
          str(report.get("changed_share")))


def test_bounds_so() -> None:
    x = np.arange(31, dtype=float) * 50.0
    gx, gy = np.meshgrid(x, x)
    raw = (0.2 + 0.3 * np.sin(gx / 500.0) * np.cos(gy / 500.0)) - 0.4
    field = FieldGrid(raw, 0.0, 0.0, 50.0, 50.0)
    samples = [{"well": "SO1", "x": 12 * 50.0 + 10.0,
                "y": 14 * 50.0 + 20.0, "value": 0.3}]
    work, report = local_cleanup(
        field, samples, bounds=(0.0, 1.0), median_size=7,
        residual_sigma=2.0, exact=False)
    check("SO: отрицательные значения обрезаны до 0",
          float(np.nanmin(work.values)) >= -1e-9,
          str(np.nanmin(work.values)))
    check("SO: верхняя граница соблюдена",
          float(np.nanmax(work.values)) <= 1.0 + 1e-9,
          str(np.nanmax(work.values)))


def test_data() -> None:
    cfg = load_config()
    spec = cfg.get("maps.local") or {}
    check("данные: maps.local.enabled задан и штатно выключен (диагностический режим)",
          spec.get("enabled") is False)
    clamp = spec.get("clamp") or {}
    check("данные: SO ограничена [0, 1]", clamp.get("SO") == [0.0, 1.0],
          str(clamp.get("SO")))
    check("данные: exact_wells — список (по умолчанию пуст)",
          isinstance(spec.get("exact_wells"), list),
          str(spec.get("exact_wells")))
    check("данные: объёмные карты обрабатываются по позициям скважин",
          {"HCPV", "PoreVolume", "NetVolume", "STOIIP"}
          <= {str(x) for x in (spec.get("position_only_maps") or [])},
          str(spec.get("position_only_maps")))
    check("данные: для SWAT задана палитра без белого (viridis)",
          (spec.get("palettes") or {}).get("SWAT") == "viridis",
          str(spec.get("palettes")))
    from domain.qc import maps as qc_maps
    project = qc_maps.project_graph(cfg)
    horizons = {str(s.get("name")) for s in qc_maps.horizon_export_steps(project)
                if s.get("name")}
    native = qc_maps.native_candidates(project)
    check("данные: экспорт горизонтов участвует в источниках карт",
          bool(horizons) and horizons <= set(native),
          f"{sorted(horizons)} vs {sorted(native)}")


def main() -> int:
    for fn in (test_local_bullseye, test_exact_option, test_positions_only,
               test_bounds_so, test_data):
        try:
            fn()
        except Exception as exc:                    # noqa: BLE001
            check(f"{fn.__name__}: без исключений", False, repr(exc))
    print("\n=== ИТОГ ===")
    print(f"пройдено: {len(_PASS)} | провалено: {len(_FAIL)}")
    if _FAIL:
        print("Проваленные: " + ", ".join(_FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
