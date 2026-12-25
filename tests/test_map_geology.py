"""Геологичная обработка карт (M0/M1/M2/M3): числовые сетки → PNG.

Проверяется:
  * чтение IRAP и CPS-3 Grid (порядок по столбцам, строка 0 = y0) → одна и та же
    сетка значений;
  * M1 — регуляризованное сглаживание убирает синтетический «бычий глаз» и
    удерживает скважины в допуске (мягкая привязка);
  * M2 — категориальная фильтрация убирает одиночный шум и малые компоненты,
    сохраняя классы;
  * M3/интеграция — `render_map` со `style` строит PNG и отчёт с метриками
    «до/после», без `style` поведение прежнее;
  * конфиг `maps.geology` читается как ДАННЫЕ, отсутствие секции = выключено.

Запуск:  python -X utf8 tests/test_map_geology.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_PASS: list[str] = []
_FAIL: list[str] = []


def check(title: str, ok: bool, detail: str = "") -> None:
    (_PASS if ok else _FAIL).append(title)
    print(f"[{'OK ' if ok else 'FAIL'}] {title}" + ("" if ok else f"  <-- {detail}"))


def _workdir() -> Path:
    """Рабочий каталог теста: папка внутри проекта (tempfile под sandbox бывает закрыт)."""
    import uuid
    base = ROOT / f".test_map_geology_tmp_{uuid.uuid4().hex[:8]}"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _irap(values: list[list[float]], *, x0: float = 0.0, y0: float = 0.0,
          step: float = 50.0) -> str:
    ny, nx = len(values), len(values[0])
    rows = [" ".join(repr(float(v)) for v in row) for row in values]
    return (f"-996 {ny} {step} {step}\n"
            f"{x0} {x0 + step * (nx - 1)} {y0} {y0 + step * (ny - 1)}\n"
            f"{nx} 0.0 {x0} {y0}\n" + "\n".join(rows) + "\n")


def _cps_from_grid(values: list[list[float]], *, x0: float = 0.0,
                   y0: float = 0.0, step: float = 50.0) -> str:
    """CPS-3 Grid: FSNROW <nrows> <ncols>, значения по столбцам сверху вниз."""
    ny, nx = len(values), len(values[0])
    tokens: list[str] = []
    for ix in range(nx):
        for iy in range(ny - 1, -1, -1):
            tokens.append(repr(float(values[iy][ix])))
    rows = [" ".join(tokens[i:i + nx]) for i in range(0, len(tokens), nx)]
    return ("FSASCI 0 1 \"Computed\" 0 99999.000000 0\nFSATTR 0 0\n"
            f"FSLIMI {x0} {x0 + step * (nx - 1)} {y0} {y0 + step * (ny - 1)} 0 0\n"
            f"FSNROW {ny} {nx}\nFSXINC {step} {step}\n-> Surface\n"
            + "\n".join(rows) + "\n")


def test_read_grids() -> None:
    from domain.map_geology import read_field

    base = _workdir()
    try:
        ny, nx = 12, 9
        values = [[0.1 * (ix + 2 * iy) for ix in range(nx)] for iy in range(ny)]
        irap_path = base / "grid.irap"
        irap_path.write_text(_irap(values), encoding="utf-8")
        cps_path = base / "grid.cps"
        cps_path.write_text(_cps_from_grid(values), encoding="utf-8")
        f_irap = read_field(irap_path)
        f_cps = read_field(cps_path)
        check("read: IRAP разобран", f_irap is not None and f_irap.values.shape == (ny, nx),
              str(None if f_irap is None else f_irap.values.shape))
        check("read: CPS разобран (строки=ny, столбцы=nx)",
              f_cps is not None and f_cps.values.shape == (ny, nx),
              str(None if f_cps is None else f_cps.values.shape))
        if f_irap is not None and f_cps is not None:
            check("read: IRAP и CPS дают один и тот же порядок значений",
                  bool((abs(f_irap.values - f_cps.values) < 1e-9).all()),
                  str(abs(f_irap.values - f_cps.values).max()))
            check("read: геометрия CPS: x0/y0/dx/dy",
                  (f_cps.x0, f_cps.y0, f_cps.dx, f_cps.dy) == (0.0, 0.0, 50.0, 50.0),
                  str((f_cps.x0, f_cps.y0, f_cps.dx, f_cps.dy)))
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_smoothing_removes_bump() -> None:
    import numpy as np
    from domain.map_geology import (FieldGrid, regularized_smooth, extrema_stats,
                                    well_cells, well_deviation_stats)

    ny, nx = 30, 30
    yy, xx = np.mgrid[0:ny, 0:nx]
    # A) без привязки к скважине: регуляризация гасит локальный «куполок»
    base = 0.01 * xx + 0.02 * yy
    base[15, 15] += 5.0                             # локальный «куполок» = бычий глаз
    field = FieldGrid(values=base, x0=0.0, y0=0.0, dx=50.0, dy=50.0)
    e0 = extrema_stats(base)["share"]
    smoothed, info = regularized_smooth(field, scale_m=500.0, data_weight=1.0)
    e1 = extrema_stats(smoothed)["share"]
    check("M1: локальный экстремум-«глаз» исчез (доля упала)",
          e0 is not None and e1 is not None and e1 < e0, f"{e0} -> {e1}")
    check("M1: амплитуда «куполка» резко снижена",
          float(smoothed[15, 15]) < 0.2 * float(base[15, 15]),
          f"{base[15, 15]} -> {smoothed[15, 15]}")
    check("M1: метод применён (отчёт)", info.get("applied") is True, str(info))
    # B) с привязкой к скважине: отклонение не выходит за допуск τ
    cells = well_cells(field, [(15 * 50.0, 15 * 50.0)])
    smoothed_w, info_w = regularized_smooth(
        field, scale_m=150.0, data_weight=1.0, wells=cells,
        well_tolerance=0.2, well_weight=100000.0)
    dev = well_deviation_stats(smoothed_w, cells)
    check("M1: скважина удержана в допуске τ=0.2 (мягкая привязка)",
          dev["checked"] == 1 and dev["max_abs"] is not None and dev["max_abs"] <= 0.21,
          str(dev))
    check("M1: отчёт привязки содержит активные скважины",
          info_w.get("active_wells", 0) >= 1, str(info_w))


def test_categorical() -> None:
    import numpy as np
    from domain.map_geology import categorical_filter

    ny, nx = 25, 25
    values = np.full((ny, nx), 3.0)
    values[:, 12:] = 2.0                            # два тела
    values[5, 5] = 4.0                              # одиночный шум
    values[20, 5] = 1.0                             # ещё один шум
    values[18:20, 5:8] = 4.0                        # малая связная компонента (6 узлов)
    out, info = categorical_filter(values, majority_radius=1,
                                   min_component_area=10.0, quantize=True)
    check("M2: одиночный шум убран majority/компонентами",
          out[5, 5] in (2.0, 3.0) and out[20, 5] in (2.0, 3.0), str((out[5, 5], out[20, 5])))
    check("M2: крупные классы сохранены",
          set(np.unique(out)) == {2.0, 3.0}, str(np.unique(out)))
    check("M2: отчёт содержит число удалённых компонент и классы",
          info.get("small_components_removed", 0) >= 1
          and info.get("classes_after") == [2.0, 3.0], str(info)[:240])


def test_quantize_codes_and_blanks() -> None:
    import numpy as np
    from domain.map_geology import (FieldGrid, categorical_filter,
                                    fill_internal_blanks)

    # дробное среднее кодов литологии {0,1,2,3,8}: снимок кодов по серединам
    # соседних кодов, а не округление к ближайшему целому
    values = np.array([[2.4, 2.6, 2.9, 3.4],
                       [2.4, 2.6, 2.9, 3.4],
                       [2.4, 2.6, 2.9, 3.4],
                       [2.4, 2.6, 2.9, 3.4]], dtype=float)
    out, info = categorical_filter(values, majority_radius=0,
                                   min_component_area=1.0, quantize=True,
                                   quantize_codes=[0.0, 1.0, 2.0, 3.0, 8.0])
    check("M2: коды классов из данных задают границы квантования",
          sorted(np.unique(out)) == [2.0, 3.0] and info.get("quantized") is True
          and info.get("quantize_codes") == [0.0, 1.0, 2.0, 3.0, 8.0],
          str((out.tolist(), info))[:240])
    check("M2: отчёт фиксирует доли классов до/после",
          "shares_quantized" in info and "shares_after" in info, str(info)[:240])

    # внутренний бланк внутри контура данных заполняется, внешний — нет
    ny, nx = 11, 11
    grid = np.full((ny, nx), np.nan)
    grid[1:10, 1:10] = 5.0
    grid[5, 5] = np.nan
    field = FieldGrid(values=grid, x0=0.0, y0=0.0, dx=50.0, dy=50.0)
    filled, finfo = fill_internal_blanks(field, method="harmonic")
    check("M3: внутренний бланк заполнен гладким продолжением",
          finfo.get("filled") == 1 and bool(np.isfinite(filled.values[5, 5])),
          str(finfo))
    check("M3: внешняя граница области данных не расширена",
          bool(np.isnan(filled.values[0, 0])) and bool(np.isnan(filled.values[10, 10])),
          str((filled.values[0, 0], filled.values[10, 10])))
    check("M3: заполнение сохраняет значения данных",
          bool(np.allclose(filled.values[1:10, 1:10], 5.0, equal_nan=True)),
          str(filled.values[1:10, 1:10]))


def test_cps_blank_from_header() -> None:
    import numpy as np
    from domain.map_geology import read_field

    base = _workdir()
    try:
        ny, nx = 5, 5
        values = [[float(iy * nx + ix) for ix in range(nx)] for iy in range(ny)]
        values[2][2] = 99999.0                    # бланк CPS из заголовка FSASCI
        path = base / "blank.cps"
        path.write_text(_cps_from_grid(values), encoding="utf-8")
        field = read_field(path, novalue=9999900.0, blank_abs=1.0e6)
        check("read: бланк CPS (FSASCI 99999) не становится данным",
              field is not None and bool(np.isnan(field.values[2][2]))
              and int(np.isfinite(field.values).sum()) == ny * nx - 1,
              str(None if field is None else field.values[2][2]))
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_render_and_style() -> None:
    import numpy as np
    from domain.map_geology import FieldGrid
    from domain.map_render import render_map, render_map_detailed
    from core.config import load_config
    from domain.qc.maps import geology_style, style_for, map_kinds

    cfg = load_config()
    style = geology_style(cfg)
    check("config: секция maps.geology читается как данные",
          isinstance(style, dict) and "default" in style, str(sorted(style))[:120])
    style_on = style_for(style, "structural", "SYN")
    check("config: style_for включает обработку и наследует default",
          bool(style_on.get("enabled")) and "smooth_scale_m" in style_on, str(style_on)[:160])
    kinds = map_kinds(cfg)
    check("config: map_kinds классифицирует объёмные карты",
          kinds.get("HCPV") == "volumetrics" and kinds.get("STOIIP") == "volumetrics",
          str(kinds.get("HCPV")))

    base = _workdir()
    try:
        ny, nx = 20, 20
        values = np.full((ny, nx), 10.0)
        values[10, 10] += 5.0
        src = base / "syn.txt"
        src.write_text(_irap(values.tolist()), encoding="utf-8")
        out_off = base / "off.png"
        res_off = render_map_detailed(src, out_off, title="SYN")
        check("M3: без style — прежний путь (legacy)",
              res_off is not None and (res_off.get("geology") or {}).get("method") == "legacy",
              str(res_off and res_off.get("geology")))
        out_on = base / "on.png"
        res_on = render_map_detailed(
            src, out_on, title="SYN", style=style_on, kind="structural",
            wells=[(10 * 50.0, 10 * 50.0)])
        geo = (res_on or {}).get("geology") or {}
        check("M3: со style — PNG и отчёт метрик",
              res_on is not None and bool(out_on.is_file()) and "extrema_after" in geo,
              str(geo)[:200])
        check("M3: метрика «до/после» показывает снижение экстремумов",
              geo.get("extrema_after") is not None
              and geo.get("extrema_before") is not None
              and geo["extrema_after"] < geo["extrema_before"],
              f"{geo.get('extrema_before')} -> {geo.get('extrema_after')}")
        check("M3: render_map возвращает Path и совместим по сигнатуре",
              isinstance(render_map(src, base / "plain.png"), Path))
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_physicality_scaler() -> None:
    import numpy as np
    from domain import physicality as phys

    project = {
        "physicality": {
            "method": "clip",
            "ranges": {"PORO": [0.0, 1.0], "PERM": [0.0, None],
                       "SO": [0.0, 1.0]},
        }
    }
    rules = phys.load_rules(project, None)
    check("phys: границы читаются из ДАННЫХ проекта",
          rules.bounds("PORO") is not None
          and rules.bounds("PORO").lo == 0.0 and rules.bounds("PORO").hi == 1.0,
          str(rules.to_dict()))
    check("phys: нормализация имени (регистр/подчёркивания)",
          rules.bounds("poro") is not None and rules.bounds("PORO") is not None)
    check("phys: величина без границ — None (неизвестное != ложь)",
          rules.bounds("UNKNOWN_PROP") is None)
    no_phys = phys.load_rules({"thresholds": {"poro": [0.02, 0.35]}}, None)
    check("phys: пороги скрининга НЕ подменяют физические границы",
          no_phys.bounds("PORO") is None and no_phys.bounds("poro") is None,
          str(no_phys.to_dict()))

    values = np.array([[-0.2, 0.5, 1.3], [np.nan, -0.01, 2.0]])
    clipped, rep = phys.apply_bounds(values, rules.bounds("SO"), method="clip")
    check("phys: clip отсекает отрицательные/сверхединичные значения",
          bool(np.nanmin(clipped) >= 0.0) and bool(np.nanmax(clipped) <= 1.0)
          and clipped[0, 0] == 0.0 and clipped[0, 2] == 1.0,
          str(clipped.tolist()))
    check("phys: NaN сохраняется (не становится нулём)",
          bool(np.isnan(clipped[1, 0])), str(clipped.tolist()))
    check("phys: отчёт содержит сколько значений изменено",
          rep.get("below") == 2 and rep.get("above") == 2
          and rep.get("violations") == 4, str(rep)[:240])
    unchanged, rep_none = phys.apply_bounds(values, rules.bounds("SO"),
                                            method="none")
    check("phys: none — значения не меняются, нарушения фиксируются",
          bool(np.allclose(unchanged, values, equal_nan=True))
          and rep_none.get("violations") == 4
          and rep_none.get("applied") is False, str(rep_none)[:200])
    tr = phys.workflow_truncation(rules.bounds("PORO"))
    check("phys: параметры штатного отсечения tNavigator из границ",
          tr.get("output_trunc_use_min") is True
          and tr.get("output_trunc_min") == 0.0
          and tr.get("output_trunc_use_max") is True
          and tr.get("output_trunc_max") == 1.0
          and tr.get("output_trunc_type") == "clamp", str(tr))
    check("phys: нет границ — отсечение не включается",
          phys.workflow_truncation(None) == {})


def test_exact_well_tie() -> None:
    import numpy as np
    from domain.map_geology import (FieldGrid, tie_wells_exact,
                                    bilinear_value, well_tie_stats)

    ny, nx = 20, 20
    yy, xx = np.mgrid[0:ny, 0:nx]
    base = 0.001 * xx + 0.002 * yy
    field = FieldGrid(values=base, x0=0.0, y0=0.0, dx=50.0, dy=50.0)
    samples = [
        {"well": "W1", "x": 7 * 50.0 + 17.0, "y": 9 * 50.0 + 23.0,
         "value": 0.45, "source": "synthetic"},
        {"well": "W2", "x": 12 * 50.0 + 5.0, "y": 4 * 50.0 + 30.0,
         "value": 0.02, "source": "synthetic"},
    ]
    tied, info = tie_wells_exact(base, samples, field=field)
    check("tie: точная привязка в точке скважины (не только в узле)",
          info.get("exact") is True and info.get("max_abs", 1.0) < 1e-9,
          str(info.get("max_abs")))
    check("tie: билинейное значение в точке равно наблюдению",
          all(abs(bilinear_value(
              FieldGrid(values=tied, x0=field.x0, y0=field.y0,
                        dx=field.dx, dy=field.dy),
              s["x"], s["y"]) - s["value"]) < 1e-9 for s in samples),
          str([bilinear_value(FieldGrid(values=tied, x0=field.x0,
                                        y0=field.y0, dx=field.dx,
                                        dy=field.dy),
                              s["x"], s["y"]) for s in samples]))
    check("tie: поправка минимальна — остальное поле почти не изменено",
          float(np.mean(np.abs(tied - base))) < 0.01,
          str(float(np.mean(np.abs(tied - base)))))
    # физические границы: привязка не выводит узлы за них
    tied_b, info_b = tie_wells_exact(
        base, samples, field=field,
        bounds=type("B", (), {"lo": 0.0, "hi": 1.0})())
    check("tie: с физическими границами узлы остаются в [lo, hi]",
          float(np.min(tied_b)) >= -1e-9 and float(np.max(tied_b)) <= 1.0 + 1e-9,
          str((float(tied_b.min()), float(tied_b.max()))))
    check("tie: отчёт различает точную привязку и остаток",
          "exact" in info_b and "max_abs" in info_b, str(info_b)[:200])
    # категориальное поле: класс ближайшего узла = наблюдению
    cats = np.full((ny, nx), 2.0)
    tied_c, info_c = tie_wells_exact(
        cats, [{"well": "W1", "x": 7 * 50.0 + 17.0, "y": 9 * 50.0 + 23.0,
                "value": 3.0, "source": "synthetic"}],
        field=field, categorical=True)
    check("tie: категориальное поле — класс в узле скважины равен наблюдению",
          float(tied_c[9, 7]) == 3.0 and info_c.get("pinned") == 1,
          str((tied_c[9, 7], info_c)))
    stats = well_tie_stats(
        tied_c, [{"well": "W1", "x": 7 * 50.0 + 17.0, "y": 9 * 50.0 + 23.0,
                  "value": 3.0, "source": "synthetic"}],
        field=field, categorical=True)
    check("tie: метрика отклонения для категориального поля равна 0",
          stats.get("max_abs") == 0.0, str(stats)[:200])


def test_marker_selection() -> None:
    from tools.prepare_marker_table import select_marker_rows, to_flat_table

    rows = [
        ("1", "M1", 100.0, "M1_top"),
        ("1", "M1", 110.0, "M1_base"),
        ("1", "M2", 200.0, "M2_top"),
        ("1", "M2", 215.0, "M2_base"),
        ("2", "M1", 300.0, "M1_base"),
    ]
    selected, info = select_marker_rows(rows)
    kept = {(w, m): d for w, m, d, _label in selected}
    check("markers: из пары top/base остаётся строка кровли",
          kept.get(("1", "M1")) == 100.0 and kept.get(("1", "M2")) == 200.0,
          str(kept))
    check("markers: строка только с меткой base не теряется и не дублируется",
          kept.get(("2", "M1")) == 300.0 and len(selected) == 3, str(selected))
    check("markers: отчёт содержит сколько строк отброшено",
          info.get("dropped") == 2, str(info))
    flat = to_flat_table([(w, m, d) for w, m, d, _l in selected])
    first = (flat.splitlines() or [""])[0]
    check("markers: плоская таблица для tNavigator без заголовка (первая строка — данные)",
          first.split("\t")[0] not in ("Well", "well") and first == "1\tM1\t100.00",
          repr(first))


def test_physicality_checks() -> None:
    from core.config import load_config
    from agents.checks import CheckRegistry
    from agents.evidence import check_context
    from domain.qc.maps import project_graph

    cfg = load_config()
    project = project_graph(cfg)
    ctx = check_context(project, cfg)
    reg = CheckRegistry.from_data(cfg)
    stats = {"PORO": {"min": -0.01, "max": 0.2},
             "PERM": {"min": -1.0, "max": 10.0},
             "SWAT": {"min": 0.2, "max": 1.3},
             "SO": {"min": -0.05, "max": 0.9}}
    ev = {"property_stats": stats,
          "grid_properties": ["PORO", "PERM", "SWAT", "SO"]}
    for role, gate in (("poro", "G-PETRO"), ("perm", "G-PETRO"),
                       ("swat", "G-SAT"), ("so", "G-SAT")):
        findings = reg.run(gate, ev, ctx, include_runtime=True)
        hit = next((f for f in findings if f.id == f"phys.{role}_range"), None)
        check(f"QA: физичность куба {role} ловит нарушение min/max",
              hit is not None and hit.passed is False, str(hit))
    clean = {"property_stats": {
        "PORO": {"min": 0.0, "max": 0.2}, "PERM": {"min": 0.0, "max": 10.0},
        "SWAT": {"min": 0.2, "max": 1.0}, "SO": {"min": 0.0, "max": 0.9}}}
    findings = reg.run("G-SAT", clean, ctx, include_runtime=True)
    hit = next((f for f in findings if f.id == "phys.so_range"), None)
    check("QA: физичность куба — чистая статистика проходит",
          hit is not None and hit.passed is True, str(hit))
    no_stats = reg.run("G-SAT", {}, ctx, include_runtime=True)
    hit = next((f for f in no_stats if f.id == "phys.so_range"), None)
    check("QA: без статистики физичность не применима (не ложный passed)",
          hit is None, str(hit))


def test_render_physicality_and_tie() -> None:
    import numpy as np
    from domain.map_geology import FieldGrid
    from domain.map_render import render_map_detailed
    from domain import physicality as phys
    from core.config import load_config
    from domain.qc.maps import geology_style, style_for

    cfg = load_config()
    style_on = style_for(geology_style(cfg), "saturation", "SYN_SO")
    style_on["smooth_scale_m"] = 100.0
    style_on["hard_well_tie"] = True
    rules = phys.load_rules({
        "physicality": {"method": "clip", "ranges": {"SYN_SO": [0.0, 1.0]}}
    }, None)
    base = _workdir()
    try:
        ny, nx = 20, 20
        values = np.full((ny, nx), 0.5)
        values[:, 0:4] = -0.2                     # физически невозможно
        values[:, 16:] = 1.4
        src = base / "so.txt"
        src.write_text(_irap(values.tolist()), encoding="utf-8")
        samples = [{"well": "W1", "x": 7 * 50.0 + 13.0, "y": 9 * 50.0 + 21.0,
                    "value": 0.3, "source": "synthetic"}]
        res = render_map_detailed(
            src, base / "so.png", title="SYN", style=style_on, kind="saturation",
            well_samples=samples, physicality=rules, name="SYN_SO")
        geo = (res or {}).get("geology") or {}
        rng = geo.get("range_after") or [None, None, None]
        check("render: скейлер применён к карте (диапазон в границах)",
              rng[0] is not None and rng[0] >= 0.0 and rng[1] <= 1.0,
              str(rng))
        check("render: отчёт физичности содержит нарушения до скейлера",
              (geo.get("physicality") or {}).get("applied") is True
              and (geo.get("physicality") or {}).get("violations", 0) > 0,
              str(geo.get("physicality"))[:240])
        wd = geo.get("well_deviation") or {}
        check("render: карта точно совпадает со скважиной после скейлера",
              wd.get("max_abs") is not None and wd.get("max_abs") < 1e-9,
              str(wd)[:240])
        check("render: отчёт привязки показывает источник наблюдения",
              (geo.get("well_source") or {}).get("source") == "synthetic"
              or wd.get("sources") == ["synthetic"], str(geo.get("well_source")))
        # по умолчанию жёсткая привязка выключена: карта гладкая, отклонение
        # от скважины измеряется, но не «дожимается» локальными выбросами
        style_off = dict(style_on)
        style_off["hard_well_tie"] = False
        res_off = render_map_detailed(
            src, base / "so_off.png", title="SYN-off", style=style_off,
            kind="saturation", well_samples=samples, physicality=rules,
            name="SYN_SO")
        geo_off = (res_off or {}).get("geology") or {}
        wd_off = geo_off.get("well_deviation") or {}
        check("render: по умолчанию hard_well_tie выключен, отклонение измеряется",
              (geo_off.get("well_pin") or {}).get("applied") is False
              and wd_off.get("max_abs") is not None
              and wd_off.get("max_abs") > 1e-9,
              str((geo_off.get("well_pin"), wd_off))[:240])
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_smooth_well_tie() -> None:
    import numpy as np
    from domain.map_geology import (FieldGrid, tie_wells_smooth,
                                    tie_categorical_smooth, bilinear_value)

    ny, nx = 40, 40
    yy, xx = np.mgrid[0:ny, 0:nx]
    base = 0.001 * xx + 0.002 * yy
    field = FieldGrid(values=base, x0=0.0, y0=0.0, dx=50.0, dy=50.0)
    samples = [
        {"well": "W1", "x": 7 * 50.0 + 17.0, "y": 9 * 50.0 + 23.0,
         "value": 0.45, "source": "synthetic"},
        {"well": "W2", "x": 12 * 50.0 + 5.0, "y": 4 * 50.0 + 30.0,
         "value": 0.02, "source": "synthetic"},
    ]
    tied, info = tie_wells_smooth(
        base, samples, field=field, range_m=400.0, kernel="matern32")
    check("smooth tie: значение в точке скважины точно равно наблюдению",
          info.get("exact") is True and float(info.get("max_abs") or 1.0) < 1e-9,
          str(info)[:240])
    check("smooth tie: поправка распределена по площади, а не в 4 узлах",
          int(np.sum(np.abs(tied - base) > 1e-12)) > 100,
          str(int(np.sum(np.abs(tied - base) > 1e-12))))
    tied_b, info_b = tie_wells_smooth(
        base, samples, field=field, range_m=400.0, kernel="matern32",
        bounds=type("B", (), {"lo": 0.0, "hi": 1.0})())
    check("smooth tie: физические границы и точность у скважин",
          info_b.get("exact") is True
          and float(np.min(tied_b)) >= -1e-9 and float(np.max(tied_b)) <= 1.0 + 1e-9,
          str(info_b)[:240])
    cats = np.full((ny, nx), 2.0)
    tc, ic = tie_categorical_smooth(
        cats, [{"well": "W1", "x": 7 * 50.0 + 17.0, "y": 9 * 50.0 + 23.0,
                "value": 3.0, "source": "synthetic"}],
        field=field, range_m=400.0, smooth_sigma_m=100.0)
    check("smooth tie: категориальный класс в скважине равен наблюдению",
          float(tc[9, 7]) == 3.0 and ic.get("exact") is True,
          str(ic)[:240])
    check("smooth tie: класс не превращается в одиночную клетку",
          int(np.sum(tc == 3.0)) >= 3, str(int(np.sum(tc == 3.0))))


def main() -> int:
    test_read_grids()
    test_smoothing_removes_bump()
    test_categorical()
    test_quantize_codes_and_blanks()
    test_cps_blank_from_header()
    test_render_and_style()
    test_physicality_scaler()
    test_exact_well_tie()
    test_smooth_well_tie()
    test_marker_selection()
    test_physicality_checks()
    test_render_physicality_and_tie()
    print("\n=== ИТОГ ===")
    print(f"пройдено: {len(_PASS)} | провалено: {len(_FAIL)}")
    if _FAIL:
        print("Проваленные: " + ", ".join(_FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
