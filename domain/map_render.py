"""Отрисовка карт (PNG с изолиниями) из числовых выгрузок тНава / данных поля.

Источники — ДАННЫЕ (`checks.map_sources` в config.yaml) ИЛИ нативная выгрузка
карты, сделанная воркфлоу тНава (шаг `map_2d_export_ascii_format` /
`map_2d_export_cps_format` → файл в каталоге проекта, см. `domain/qc/maps.py`).

Поддерживаются оба формата выгрузки тНава (подтверждено пробой на 26.2):
  * 2D-Карты ASCII — «полный irap» (`-996 nx dx dy`), разбирается `domain.irap`;
  * CPS-3 Grid (ASCII) — `FSASCI/FSATTR/FSLIMI/FSNROW/FSXINC` + значения
    (:func:`read_cps_points`; порядок хранения — по столбцам от ymax к ymin).

Отрисовка — регулярная сетка `contourf/contour` по матрице значений (а не
триангуляция облака точек). Если передан `style` (секция `maps.geology`
конфигурации), перед отрисовкой применяется геологическая обработка
(`domain.map_geology`): регуляризованное сглаживание с мягкой привязкой к
скважинам либо категориальная фильтрация, а метрики «до/после» возвращаются
в отчёте :func:`render_map_detailed`.

Библиотеки опциональны: без `numpy` или `matplotlib` модуль молча возвращает
`None` (карта просто не появится — «неизвестное ≠ ложь», прогон не штрафуется
за отсутствие библиотеки).

Имена карт и их источники в коде НЕ зашиты: списки приходят из конфигурации.
"""
from __future__ import annotations

from pathlib import Path

from .irap import IrapGrid, read_irap

try:                                        # опциональные зависимости
    import numpy as np
    import matplotlib
    matplotlib.use("Agg")                   # headless: без GUI-окна
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection
except Exception:                           # noqa: BLE001 — деградация без библиотек
    np = None
    plt = None
    LineCollection = None


def available() -> bool:
    return np is not None and plt is not None


def read_cps_points(path: Path, *, novalue: float | None = None,
                    blank_abs: float | None = None
                    ) -> tuple[list, list, list] | None:
    """Разобрать CPS-3 Grid (ASCII) из выгрузки тНава → (xs, ys, zs).

    Формат (подтверждён файлом выгрузки `map_2d_export_cps_format`, tNav 26.2)::

        FSASCI 0 1 "Computed" 0 99999.000000 0      ← 6-е поле: значение «нет данных»
        FSATTR 0 0
        FSLIMI x0 x1 y0 y1 z0 z1                    ← экстент сетки
        FSNROW nrows ncols                          ← число строк, столбцов
        FSXINC dx dy                                ← шаги
        -> Surface                                  ← далее значения

    Значения хранятся по столбцам (столбец — сверху вниз от ymax к ymin),
    поэтому разворачиваются в сетку (строка 0 = y0) и только потом отдаются
    точками. Иначе облако точек перемешано и триангуляция рисует мусор.
    """
    path = Path(path)
    if not path.is_file():
        return None
    try:
        from .map_geology import _read_cps_grid
    except Exception:                           # noqa: BLE001
        return None
    parsed = _read_cps_grid(path)
    if parsed is None:
        return None
    arr, x0, y0, dx, dy, header_blank = parsed
    blanks = [b for b in (header_blank, novalue) if b is not None]
    thr = 1.0e6 if blank_abs is None else float(blank_abs)
    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []
    for iy in range(arr.shape[0]):
        for ix in range(arr.shape[1]):
            value = float(arr[iy, ix])
            if not np.isfinite(value):
                continue
            if any(abs(value - float(blank)) < 1.0 for blank in blanks):
                continue
            if abs(value) >= thr:
                continue
            xs.append(x0 + ix * dx)
            ys.append(y0 + iy * dy)
            zs.append(value)
    return xs, ys, zs


def read_ascii_grid(path: Path, *, novalue: float | None = None,
                    blank_abs: float | None = None) -> tuple[list, list, list] | None:
    """Прочитать ascii-сетку (irap / CPS-выгрузка тНава / XYZ) → (xs, ys, zs).

    Формат irap (И «полный», И «простой») разбирает ``domain.irap.read_irap``;
    формат CPS-3 Grid — :func:`read_cps_points`. Если это не сетка (например,
    XYZ-таблица точек) — используется построчный разбор колонок X Y Z.
    """
    path = Path(path)
    if not path.is_file():
        return None
    grid = read_irap(path)
    if grid is not None:
        xs, ys, zs = grid.points(novalue=novalue, blank_abs=blank_abs)
        # Формат распознан: если непустых узлов нет — это ПУСТАЯ карта,
        # а не XYZ-таблица (иначе заголовок был бы разобран как точки).
        return (xs, ys, zs) if zs else None
    cps = read_cps_points(path, novalue=novalue, blank_abs=blank_abs)
    if cps is not None:
        return cps if cps[2] else None
    # XYZ-таблица (точки X Y Z) — только если сетка не распознана вовсе
    lines = [ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines()
             if ln.strip()]
    xs, ys, zs = [], [], []
    for ln in lines:
        parts = ln.replace(",", " ").split()
        if len(parts) < 3 or not all(_is_number(p) for p in parts[:3]):
            continue
        xs.append(float(parts[0]))
        ys.append(float(parts[1]))
        zs.append(float(parts[2]))
    return (xs, ys, zs) if len(zs) >= 3 else None


# Минимум непустых узлов, при котором изолинии вообще строятся (не домен —
# ограничение отрисовки; ниже — карта считается ПУСТОЙ, а не «нарисованной»).
MIN_RENDER_POINTS = 10


def count_points(source: Path, *, novalue: float | None = None,
                 blank_abs: float | None = None) -> int:
    """Число НЕпустых узлов карты (0 — карта пустая/не разобрана) — для диагностики.

    Нужно, чтобы отличать «файл не разобран» от «карта пустая: все значения —
    бланк» (реальный случай F-18: выгрузка STOIIP из тНава целиком бланковая).
    """
    grid = read_ascii_grid(source, novalue=novalue, blank_abs=blank_abs)
    return len(grid[2]) if grid else 0


# -- геологическая обработка и отрисовка по регулярной сетке ---------------------
def _style_value(style: dict | None, key: str, default=None):
    if not isinstance(style, dict):
        return default
    value = style.get(key)
    return default if value is None else value


def _effective_method(values, kind: str, style: dict) -> str:
    """Выбор режима: categorical (категориальное/дискретное) или regularized.

    Режим задаётся ДАННЫМИ (`maps.geology.kinds` / `maps` в конфигурации).
    Автоопределение по значениям не используется: среднее кода по слоям
    (дробное поле фаций) не является дискретным полем, а целочисленные карты
    (например, зоны разломов) должны получать режим явно из конфигурации.
    """
    explicit = str(_style_value(style, "method", "") or "").strip().lower()
    if explicit == "categorical":
        return "categorical"
    if explicit == "regularized":
        return "regularized"
    # авто-детект дискретности: небольшое число ЦЕЛЫХ значений (коды классов,
    # зоны) — категориальное поле; дробные средние кодов сюда НЕ попадают.
    try:
        finite = values[np.isfinite(values)]
        if finite.size:
            uniq = np.unique(finite)
            max_unique = int(_style_value(style, "discrete_max_unique", 12))
            if 0 < uniq.size <= max_unique and np.allclose(uniq, np.round(uniq)):
                return "categorical"
    except Exception:                           # noqa: BLE001
        pass
    return "regularized"


def _render_regular(field, out_png: Path, *, title: str, levels: int,
                    style: dict, method: str, wells=None) -> Path | None:
    """Отрисовать FieldGrid: contourf/contour + фильтр мелких замкнутых петель."""
    values = field.values
    finite = np.isfinite(values)
    if int(finite.sum()) < MIN_RENDER_POINTS:
        return None
    X, Y = field.coordinates()
    fig, ax = plt.subplots(figsize=(9, 6), dpi=120)
    try:
        if method == "categorical":
            classes = [float(c) for c in np.unique(values[finite])]
            if not classes:
                return None
            # цвета — из палитры tab10 (до 10 классов); при большем числе — terrain
            base = plt.get_cmap("tab10" if len(classes) <= 10 else "terrain")
            colors = [base(i / max(len(classes) - 1, 1)) for i in range(len(classes))]
            cmap = matplotlib.colors.ListedColormap(colors)
            # границы классов — середины между соседними значениями
            bounds = [classes[0] - 0.5]
            for a, b in zip(classes[:-1], classes[1:]):
                bounds.append(0.5 * (a + b))
            bounds.append(classes[-1] + 0.5)
            norm = matplotlib.colors.BoundaryNorm(bounds, cmap.N)
            cf = ax.contourf(X, Y, values, levels=bounds, cmap=cmap, norm=norm)
            handles = [plt.Rectangle((0, 0), 1, 1, color=colors[i])
                       for i in range(len(classes))]
            ax.legend(handles, [f"{c:g}" for c in classes], title="класс",
                      loc="upper right", fontsize=8, framealpha=0.9)
            fig.colorbar(cf, ax=ax, shrink=0.85, ticks=classes)
        else:
            vmin, vmax = float(np.nanmin(values)), float(np.nanmax(values))
            if not np.isfinite(vmin) or not np.isfinite(vmax) or vmax <= vmin:
                return None
            lv = np.linspace(vmin, vmax, max(int(levels), 2) + 1)
            cf = ax.contourf(X, Y, values, levels=lv, cmap="terrain")
            cs = ax.contour(X, Y, values, levels=lv, colors="black",
                            linewidths=0.5)
            # фильтр: не рисуем мелкие замкнутые контуры (визуальные «глазки»)
            area_min = float(_style_value(style, "loop_area_min_cells", 20.0)) \
                * field.dx * field.dy
            kept: list[np.ndarray] = []
            for level_segs in (cs.allsegs or []):
                for seg in level_segs:
                    arr = np.asarray(seg, dtype=float)
                    if arr.shape[0] < 2:
                        continue
                    if np.allclose(arr[0], arr[-1]):
                        xs, ys = arr[:, 0], arr[:, 1]
                        area = float(0.5 * abs(np.dot(xs, np.roll(ys, 1))
                                               - np.dot(ys, np.roll(xs, 1))))
                        if area < area_min:
                            continue
                    kept.append(arr)
            cs.remove()
            if kept and LineCollection is not None:
                ax.add_collection(LineCollection(kept, colors="black",
                                                 linewidths=0.5))
            fig.colorbar(cf, ax=ax, shrink=0.85)
        if wells and bool(_style_value(style, "show_wells", False)):
            wx = [float(w[0]) for w in wells]
            wy = [float(w[1]) for w in wells]
            ax.scatter(wx, wy, s=14, c="black", marker="o", linewidths=0.6,
                       edgecolors="white", zorder=5)
        ax.set_title(title or out_png.stem)
        ax.set_aspect("equal", adjustable="box")
        ax.set_xlabel("X, м")
        ax.set_ylabel("Y, м")
        fig.tight_layout()
        fig.savefig(out_png)
        return out_png
    except Exception:                           # noqa: BLE001 — карта не критична
        return None
    finally:
        plt.close(fig)


def _geology_process(field, *, style: dict, kind: str, wells_xy: list,
                     well_samples: list | None = None,
                     physicality=None, name: str = "") -> tuple[object, dict, str]:
    """Применить обработку из `style` → (FieldGrid, отчёт, метод).

    Порядок: обработка (сглаживание/категориальная фильтрация) → заполнение
    внутренних бланков → ФИЗИЧНОСТЬ (скейлер из данных) → при необходимости
    гладкая привязка к скважинам. По умолчанию точная привязка ВЫКЛЮЧЕНА
    (`hard_well_tie: false`): она даёт локальные аномалии у скважин, если
    скважинное среднее по интервалу не соответствует вертикальному среднему
    карты. `hard_well_tie: true` возвращает точное совпадение ценой таких
    аномалий; отклонение сглаженной карты от скважин всё равно пишется в
    отчёт (`well_deviation`).
    """
    from . import map_geology as geo
    from . import physicality as phys
    values = field.values
    method = _effective_method(values, kind, style)
    if not str(kind or "").strip():
        # неизвестный вид карты: не трогаем значения (правило 6)
        return field, {"method": "none", "applied": False,
                       "reason": "вид карты не классифицирован"}, "none"
    use_wells = bool(_style_value(style, "use_wells", True))
    hard_tie = bool(_style_value(style, "hard_well_tie", False))
    # Мягкая привязка — по НЕЗАВИСИМЫМ скважинным значениям в точках ствола,
    # если они есть; иначе (совместимость) — по устьям. Гладкая привязка ниже
    # всё равно доводит значение в точке скважины до наблюдения точно.
    if well_samples:
        cells = geo.sample_cells(field, well_samples) if use_wells else []
    else:
        cells = geo.well_cells(field, wells_xy) if use_wells else []
    well_points = [(float(s.get("x")), float(s.get("y")))
                   for s in (well_samples or [])
                   if isinstance(s, dict) and s.get("x") is not None
                   and s.get("y") is not None
                   and np.isfinite(float(s["x"])) and np.isfinite(float(s["y"]))]
    report: dict = {"method": method}
    if method == "categorical":
        codes = _style_value(style, "quantize_codes", None)
        out, info = geo.categorical_filter(
            values,
            majority_radius=int(_style_value(style, "majority_radius", 2)),
            min_component_area=float(_style_value(style, "min_component_area", 40.0)),
            quantize=bool(_style_value(style, "quantize", True)),
            max_passes=int(_style_value(style, "max_passes", 4)),
            quantize_codes=(list(codes) if isinstance(codes, (list, tuple)) else None),
        )
    else:
        tol_sigma = _style_value(style, "well_tolerance_sigma", None)
        tol_m = _style_value(style, "well_tolerance_m", None)
        if tol_m is not None:
            tolerance = float(tol_m)
        elif tol_sigma is not None:
            std = float(np.nanstd(values))
            tolerance = float(tol_sigma) * std
        else:
            tolerance = None
        # Мягкую привязку к скважинам в самом сглаживателе по умолчанию НЕ
        # включаем: иначе он подтягивает поле к скважинам локально, а гладкая
        # привязка ниже всё равно должна довести до точного значения. Явное
        # `smooth_well_tie: true` возвращает прежнее поведение.
        smooth_wells = cells if bool(_style_value(style, "smooth_well_tie", False)) else []
        out, info = geo.regularized_smooth(
            field,
            scale_m=float(_style_value(style, "smooth_scale_m", 200.0)),
            data_weight=float(_style_value(style, "data_weight", 1.0)),
            wells=smooth_wells, well_tolerance=tolerance,
            well_weight=float(_style_value(style, "well_weight", 1000.0)),
            max_iterations=int(_style_value(style, "max_iterations", 300)),
            tolerance=float(_style_value(style, "tolerance", 1.0e-10)),
        )
    report.update(info)
    new_field = type(field)(values=out, x0=field.x0, y0=field.y0,
                            dx=field.dx, dy=field.dy)
    # внутренние бланки (дыры маски внутри контура данных) заполняются для
    # отрисовки, чтобы карта не имела белого разрыва; если скважина лежит ВНЕ
    # исходного контура — добавляем её точку в выпуклую оболочку, и карта
    # доходит до неё плавным продолжением (а не заплатой из 4 узлов).
    if bool(_style_value(style, "fill_blanks", True)):
        fill_method = "nearest" if method == "categorical" else "harmonic"
        new_field, fill_info = geo.fill_internal_blanks(
            new_field, method=fill_method,
            extra_points=(well_points if use_wells and hard_tie else None))
        report["fill"] = fill_info
    # -- ФИЗИЧНОСТЬ: скейлер из данных (диапазоны — проектный YAML) -----------
    rules = physicality if physicality is not None else phys.load_rules({}, None)
    bounds = rules.bounds(name) if rules else None
    if bounds is not None and method != "categorical":
        clipped, clip_info = phys.apply_bounds(
            new_field.values, bounds, method=str(rules.method or "clip"),
            name=name)
        new_field = type(field)(values=clipped, x0=field.x0, y0=field.y0,
                                dx=field.dx, dy=field.dy)
        report["physicality"] = clip_info
    elif bounds is not None:
        report["physicality"] = {
            "method": str(rules.method or "clip"), "applied": False,
            "bounds": bounds.to_dict(),
            "reason": "категориальное поле: числовые границы не применяются"}
    else:
        report["physicality"] = {
            "method": str(getattr(rules, "method", "clip") or "clip"),
            "applied": False,
            "reason": "физический диапазон величины не задан в данных"}
    # -- ПРИВЯЗКА К СКВАЖИНАМ (после скейлера) --------------------------------
    if use_wells and well_samples and hard_tie:
        corr_range = float(_style_value(style, "well_correction_range_m", 800.0))
        corr_kernel = str(_style_value(style, "well_correction_kernel",
                                       "matern32") or "matern32")
        tie_tol = float(_style_value(style, "well_tie_tolerance", 1.0e-7))
        if method == "categorical":
            pinned, pin_info = geo.tie_categorical_smooth(
                new_field.values, well_samples, field=new_field,
                smooth_sigma_m=float(_style_value(style, "smooth_scale_m", 400.0)),
                tolerance=tie_tol)
            if not pin_info.get("applied"):
                # деградация без scipy: старая точечная привязка (хотя бы класс
                # в узле), причина остаётся в отчёте
                fallback, fb_info = geo.pin_well_values(
                    new_field.values, well_samples, field=new_field,
                    categorical=True)
                pinned, pin_info = fallback, {**fb_info,
                                              "fallback_reason": pin_info.get("reason")}
        else:
            pinned, pin_info = geo.tie_wells_smooth(
                new_field.values, well_samples, field=new_field,
                bounds=(bounds if bounds is not None else None),
                range_m=corr_range, kernel=corr_kernel, tolerance=tie_tol)
        new_field = type(field)(values=pinned, x0=field.x0, y0=field.y0,
                                dx=field.dx, dy=field.dy)
        report["well_pin"] = {k: v for k, v in pin_info.items()
                              if k not in ("cells", "wells")}
        report["well_pin"]["cells"] = pin_info.get("cells")
        # Если наблюдение было вне физических границ — фиксируем честно, а не
        # прячем: карта в точке скважины равна наблюдению (требование заказчика).
        phys_report = report.get("physicality") or {}
        if isinstance(phys_report, dict) and phys_report.get("bounds"):
            b = phys_report["bounds"]
            out_of_range = []
            for item in (well_samples or []):
                raw = item.get("value")
                if not isinstance(raw, (int, float)):
                    continue
                if (b.get("lo") is not None and float(raw) < float(b["lo"])) \
                        or (b.get("hi") is not None and float(raw) > float(b["hi"])):
                    out_of_range.append({"well": item.get("well"),
                                         "value": float(raw)})
            if out_of_range:
                phys_report["wells_out_of_range"] = out_of_range
    else:
        report["well_pin"] = {
            "applied": False, "enabled": False,
            "reason": ("жёсткая привязка к скважинам отключена "
                       "(hard_well_tie=false): карта — сглаженная модель; "
                       "отклонения в скважинах — в well_deviation"),
        }
    return new_field, report, method


def render_map_detailed(source: Path, out_png: Path, *,
                        novalue: float | None = None,
                        blank_abs: float | None = None, title: str = "",
                        levels: int = 12, style: dict | None = None,
                        kind: str = "", wells: list | None = None,
                        well_samples: list | None = None,
                        physicality=None, name: str = ""
                        ) -> dict | None:
    """Отрисовать карту и вернуть отчёт ``{path, geology}`` (или None).

    Если `style` задан и включён — значения обрабатываются `domain.map_geology`,
    метрики «до/после» пишутся в ``geology``. ``well_samples`` — независимые
    скважинные наблюдения (``domain.map_wells``): при `hard_well_tie: true`
    они фиксируются в точках карты точно; по умолчанию — только измеряются
    (``well_deviation``). Без `style` — прежнее поведение (триангуляция
    облака точек), обратная совместимость сохраняется.
    """
    if not available():
        return None
    out_png = Path(out_png)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    use_style = isinstance(style, dict) and bool(style.get("enabled"))
    if not use_style:
        grid = read_ascii_grid(source, novalue=novalue, blank_abs=blank_abs)
        if not grid or len(grid[2]) < MIN_RENDER_POINTS:
            return None
        xs, ys, zs = grid
        fig, ax = plt.subplots(figsize=(9, 6), dpi=120)
        try:
            cf = ax.tricontourf(xs, ys, zs, levels=levels, cmap="terrain")
            ax.tricontour(xs, ys, zs, levels=levels, colors="black", linewidths=0.5)
            fig.colorbar(cf, ax=ax, shrink=0.85)
            ax.set_title(title or out_png.stem)
            ax.set_aspect("equal", adjustable="box")
            ax.set_xlabel("X, м")
            ax.set_ylabel("Y, м")
            fig.tight_layout()
            fig.savefig(out_png)
            return {"path": out_png, "geology": {"method": "legacy"}}
        except Exception:                       # noqa: BLE001 — карта не критична
            return None
        finally:
            plt.close(fig)

    from . import map_geology as geo
    field = geo.read_field(source, novalue=novalue, blank_abs=blank_abs)
    if field is None:
        return None
    finite = np.isfinite(field.values)
    if int(finite.sum()) < MIN_RENDER_POINTS:
        return None
    wells_xy = [(float(w[0]), float(w[1])) for w in (wells or [])
                if isinstance(w, (list, tuple)) and len(w) >= 2]
    well_cells = geo.well_cells(field, wells_xy)
    # Метрику «бычьих глаз» считаем в точках ПРИВЯЗКИ (середина ствола), а не
    # только по устьям: именно там раньше возникали одиночные цветные клетки.
    tie_cells = geo.sample_cells(field, well_samples) if well_samples else []
    cells = tie_cells or well_cells
    threshold = _style_value(style, "bullseye_threshold", None)
    if threshold is None:
        sigma = _style_value(style, "bullseye_threshold_sigma", None)
        if sigma is not None:
            threshold = float(sigma) * float(np.nanstd(field.values))
    before = geo.diagnose(
        field, wells=cells,
        radius=int(_style_value(style, "extrema_radius", 1)),
        loop_levels=int(levels),
        loop_area_min_cells=float(_style_value(style, "loop_area_min_cells", 20.0)),
        bullseye_radius=int(_style_value(style, "bullseye_radius", 3)),
        bullseye_threshold=(float(threshold) if threshold is not None else None),
    )
    new_field, report, method = _geology_process(
        field, style=style, kind=kind, wells_xy=wells_xy,
        well_samples=well_samples, physicality=physicality, name=name)
    after = geo.diagnose(
        new_field, wells=cells,
        radius=int(_style_value(style, "extrema_radius", 1)),
        loop_levels=int(levels),
        loop_area_min_cells=float(_style_value(style, "loop_area_min_cells", 20.0)),
        bullseye_radius=int(_style_value(style, "bullseye_radius", 3)),
        bullseye_threshold=(float(threshold) if threshold is not None else None),
    )
    if well_samples:
        report["well_deviation"] = geo.well_tie_stats(
            new_field.values, well_samples, field=new_field,
            categorical=(method == "categorical"))
        report["wells"] = len(well_samples)
    else:
        # независимых скважинных значений нет: сравниваем с исходной картой
        # (это НЕ привязка к данным скважины — помечено source)
        report["well_deviation"] = {
            **geo.well_deviation_stats(new_field.values, well_cells),
            "source": "map_cell"}
        report["wells"] = len(wells_xy)
    report["cells"] = len(cells)
    report["range_before"] = [float(np.nanmin(field.values)),
                              float(np.nanmax(field.values)),
                              float(np.nanmean(field.values))]
    report["range_after"] = [float(np.nanmin(new_field.values)),
                             float(np.nanmax(new_field.values)),
                             float(np.nanmean(new_field.values))]
    report["extrema_before"] = before["extrema"].get("share")
    report["extrema_after"] = after["extrema"].get("share")
    report["loops_before"] = before["loops"]
    report["loops_after"] = after["loops"]
    report["correlation_before"] = before["correlation"]
    report["correlation_after"] = after["correlation"]
    report["bullseye_before"] = before.get("bullseye")
    report["bullseye_after"] = after.get("bullseye")
    if method == "categorical":
        finite = np.isfinite(new_field.values)
        classes = [float(c) for c in np.unique(new_field.values[finite])]
        total = max(int(finite.sum()), 1)
        report["classes_after"] = classes
        report["shares_after"] = {
            f"{float(c):g}": float(np.sum(finite & (new_field.values == c))) / total
            for c in classes}
    report["kind"] = kind
    if report.get("well_pin") and report.get("well_deviation"):
        wd = report["well_deviation"]
        report["well_pin"].update({"checked": wd.get("checked"),
                                   "max_abs": wd.get("max_abs"),
                                   "exact": (wd.get("max_abs") is not None
                                             and float(wd.get("max_abs")) <= 1.0e-9),
                                   "conflicts": wd.get("conflicts") or []})
    out = _render_regular(new_field, out_png, title=title, levels=levels,
                          style=style, method=method, wells=wells_xy)
    if out is None:
        return None
    return {"path": out, "geology": report}


def render_map(source: Path, out_png: Path, *, novalue: float | None = None,
               blank_abs: float | None = None, title: str = "",
               levels: int = 12, style: dict | None = None,
               kind: str = "", wells: list | None = None,
               well_samples: list | None = None, physicality=None,
               name: str = "") -> Path | None:
    """Отрисовать карту с изолиниями → PNG. None — если нет данных/библиотек."""
    result = render_map_detailed(
        source, out_png, novalue=novalue, blank_abs=blank_abs, title=title,
        levels=levels, style=style, kind=kind, wells=wells,
        well_samples=well_samples, physicality=physicality, name=name)
    return result["path"] if result else None


def render_missing(run_dir: Path, names: list[str], sources: dict, *,
                   novalue: float | None = None, blank_abs: float | None = None,
                   extra_sources: dict | None = None) -> list[str]:
    """Дорисовать отсутствующие карты по источникам из данных → список имён PNG.

    Источники: `sources` (ДАННЫЕ `checks.map_sources`) и `extra_sources` —
    например, нативные выгрузки карт, снятые с проектного графа
    (`domain.qc.maps.native_sources`). Первое найденное имя файла выигрывает.
    """
    run_dir = Path(run_dir)
    maps_dir = run_dir / "maps"
    done: list[str] = []
    extra = {str(k): str(v) for k, v in (extra_sources or {}).items()}
    for name in names:
        name = str(name)
        if (maps_dir / f"{name}.png").is_file():
            continue
        rel = str((sources or {}).get(name) or "") or extra.get(name, "")
        if not rel:
            continue
        out = render_map(run_dir / rel, maps_dir / f"{name}.png",
                         novalue=novalue, blank_abs=blank_abs, title=name)
        if out is not None:
            done.append(name)
    return done


def _is_number(token: str) -> bool:
    try:
        float(token)
        return True
    except (TypeError, ValueError):
        return False
