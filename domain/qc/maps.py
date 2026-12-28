"""Карты свойств/фаций: нативная выгрузка тНава → PNG (console-safe путь, E9).

Цепочка (подтверждена пробой на живой лицензии 26.2, `tools/probe_maps.py`):

    1) воркфлоу тНава: `map_2d_create_by_grid_property` создаёт объект 2D-карты
       (Map2d) из куба свойств сетки — карта видна в дереве проекта;
    2) воркфлоу тНава: `map_2d_export_ascii_format` / `map_2d_export_cps_format`
       выгружает карту файлом в каталог проекта (каталог создаётся шагом);
    3) локально: `domain.map_render` читает файл (`domain.irap` для «полного irap»
       или CPS-разбор) и рисует PNG в `runs/<id>/maps/`.

Здесь — шаг 3 и разрешение имён файлов; шаги 1–2 живут в проектном YAML
(триады шаблон+правило+блок этапа). Имена объектов/карт/путей — ДАННЫЕ: они
берутся из шагов проектного графа, а имена PNG — из `checks.map_files`.

Правило 6: карта без источника не подменяется пустышкой — она попадает в
`missing` с причиной; ошибки чтения файлов копятся в `errors`, а не глушатся.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from domain.map_render import MIN_RENDER_POINTS, count_points, render_map

_EXPORT_PREFIX = "map_2d_export"
_HORIZON_EXPORT_PREFIX = "horizon_export"
_FORMATS = {"cps_format": "cps", "ascii_format": "ascii"}


def project_graph(cfg) -> dict:
    """Проектный граф (ДАННЫЕ `project.graph_dir` + `project.default_field`)."""
    if cfg is None:
        return {}
    import yaml
    graph_dir = cfg.path("project.graph_dir", "ontology_project")
    field = str(cfg.get("project.default_field", "") or "")
    cands = [graph_dir / f"{field}.yaml", graph_dir / f"{field}.yml"]
    cands += sorted([*graph_dir.glob("*.y*ml")])
    for cand in cands:
        if not cand.is_file():
            continue
        try:
            data = yaml.safe_load(cand.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        if isinstance(data, dict) and data:
            if not field or str(data.get("field", "")) == field:
                return data
    return {}


def expected(cfg) -> list[str]:
    """Ожидаемые карты (ДАННЫЕ `checks.map_files`)."""
    if cfg is None:
        return []
    return [str(x) for x in (cfg.get("checks.map_files") or []) if str(x)]


def map_sources(cfg) -> dict:
    """Фолбэк-источники (ДАННЫЕ `checks.map_sources`)."""
    if cfg is None:
        return {}
    value = cfg.get("checks.map_sources") or {}
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}


def export_steps(project: dict) -> list[dict]:
    """Шаги выгрузки карт из проектного графа: имя карты, файл, формат.

    Имя карты берётся из роли объекта (`map_2d`) или из подстановки `__MAP__`;
    файл — из `parameters.file_name` (или подстановки `file_name`); формат — из
    имени функции тНава (схема, а не домен).
    """
    out: list[dict] = []
    for stage in (project or {}).get("pipeline") or []:
        for step in (stage or {}).get("steps") or []:
            fn = str((step or {}).get("function") or "")
            if not fn.startswith(_EXPORT_PREFIX):
                continue
            name = ""
            for role, obj in (step.get("objects") or {}).items():
                if isinstance(obj, dict) and obj.get("obj_name"):
                    name = str(obj["obj_name"])
                    break
            file_name = str((step.get("parameters") or {}).get("file_name") or "")
            for old, new in (step.get("replace") or {}).items():
                if "__MAP__" in str(old):
                    name = str(new)
                if "file_name" in str(old):
                    file_name = str(new)
            fmt = "unknown"
            for suffix, value in _FORMATS.items():
                if fn.endswith(suffix):
                    fmt = value
            out.append({"function": fn, "name": name, "file_name": file_name,
                        "format": fmt})
    return out


def horizon_export_steps(project: dict) -> list[dict]:
    """Шаги выгрузки ГОРИЗОНТОВ (``horizon_export_*``): имя горизонта → файл."""
    out: list[dict] = []
    for stage in (project or {}).get("pipeline") or []:
        for step in (stage or {}).get("steps") or []:
            fn = str((step or {}).get("function") or "")
            if not fn.startswith(_HORIZON_EXPORT_PREFIX):
                continue
            name = ""
            for obj in (step.get("objects") or {}).values():
                if isinstance(obj, dict) and obj.get("obj_name"):
                    name = str(obj["obj_name"])
                    break
            file_name = str((step.get("parameters") or {}).get("file_name") or "")
            fmt = "cps" if fn.endswith("cps_format") else "unknown"
            out.append({"function": fn, "name": name, "file_name": file_name,
                        "format": fmt})
    return out


def native_candidates(project: dict) -> dict:
    """«Имя карты → упорядоченный список файлов выгрузки» из проектного графа.

    Одну и ту же карту могут выгружать НЕСКОЛЬКО шагов (например, CPS из этапа
    структур и ASCII из этапа карт). Формат ASCII («полный irap») ставится первым:
    он канонический для `domain/map_render`, но если файла нет — берётся следующий
    существующий (порядок объявления шагов сохраняется). Экспорт горизонтов
    (``horizon_export_*``) участвует как источник структурных карт модели.
    """
    ascii_files: dict[str, list[str]] = {}
    other_files: dict[str, list[str]] = {}
    for step in export_steps(project) + horizon_export_steps(project):
        name, file_name = str(step.get("name") or ""), str(step.get("file_name") or "")
        if not name or not file_name:
            continue
        bucket = ascii_files if step.get("format") == "ascii" else other_files
        bucket.setdefault(name, [])
        if file_name not in bucket[name]:
            bucket[name].append(file_name)
    return {name: ascii_files.get(name, []) + other_files.get(name, [])
            for name in {*ascii_files, *other_files}}


def native_sources(project: dict) -> dict:
    """Маршрут «имя карты → предпочтительный файл выгрузки» (первый существующий)."""
    return {name: files[0] for name, files in native_candidates(project).items() if files}


def render_native(run_dir: Path, project: dict, *, novalue: float | None = None,
                  blank_abs: float | None = None, names: list[str] | None = None
                  ) -> tuple[list[str], list[str], list[str], list[str]]:
    """Нарисовать PNG по нативным выгрузкам.

    Возвращает ``(готовые, отсутствующие, пустые, ошибки)``. «Пустая» карта —
    отдельная категория (реальный случай F-18: выгрузка карты из тНава содержит
    ТОЛЬКО бланковое значение, рисовать нечего) — это не ошибка чтения файла,
    поэтому причина формулируется точно: сколько непустых ячеек найдено.
    """
    run_dir = Path(run_dir)
    maps_dir = run_dir / "maps"
    candidates = native_candidates(project)
    want = [str(n) for n in (names if names is not None else sorted(candidates))]
    done: list[str] = []
    missing: list[str] = []
    empty: list[str] = []
    errors: list[str] = []
    for name in want:
        files = candidates.get(name) or []
        if not files:
            missing.append(f"{name}: нет шага выгрузки в проектных данных")
            continue
        rel = next((f for f in files if (run_dir / f).is_file()), "")
        if not rel:
            missing.append(f"{name}: файлы выгрузки не найдены ({', '.join(files)})")
            continue
        points = count_points(run_dir / rel, novalue=novalue, blank_abs=blank_abs)
        if points == 0:
            empty.append(f"{name}: карта пустая — 0 непустых ячеек в {rel} "
                         f"(все значения = бланк)")
            continue
        if points < MIN_RENDER_POINTS:
            empty.append(f"{name}: мало данных для изолиний — {points} непустых "
                         f"ячеек в {rel} (нужно >= {MIN_RENDER_POINTS})")
            continue
        out = render_map(run_dir / rel, maps_dir / f"{name}.png", novalue=novalue,
                         blank_abs=blank_abs, title=name)
        if out is None:
            errors.append(f"{name}: файл {rel} не разобран/не отрисован")
        else:
            done.append(name)
    return done, missing, empty, errors


def ensure_maps(run_dir: Path, cfg, project: dict | None = None, *,
                names: list[str] | None = None) -> list[str]:
    """Контур карт, совместимый с `StageRunner._ensure_maps` → список имён PNG.

    Возвращаются ВСЕ карты, которые есть в `runs/<id>/maps/` после прохода
    (нарисованные сейчас и уже существующие) — это и есть критерий полноты.
    Подробный отчёт (что нативно, что фолбэком, что отсутствует и почему) —
    :func:`ensure_maps_report`.
    """
    return ensure_maps_report(run_dir, cfg, project, names=names)["present"]


def apply_filter(run_dir: Path, cfg, project: dict | None = None, *,
                 names: list[str] | None = None,
                 novalue: float | None = None,
                 blank_abs: float | None = None) -> dict:
    """Картографический медианный фильтр (по умолчанию 3×3) по числовым картам.

    Это не глобальное сглаживание: меняется только локальное окно, маска и
    геометрия сохраняются. Обработанные сетки пишутся в ``maps_filtered`` и
    используются как итоговые PNG и как источник для проверки ``maps.bullseye``.
    """
    spec = (cfg.get("maps.filter") or {}) if cfg is not None else {}
    if not isinstance(spec, dict) or not spec.get("enabled"):
        return {"enabled": False,
                "reason": "maps.filter.enabled не задан — картографический фильтр выключен"}
    try:
        from domain.map_fields import read_field, write_irap
        from domain.map_filter import median_filter_field
        from domain.map_render import render_map
    except Exception as exc:                            # noqa: BLE001
        return {"enabled": False, "reason": f"модули фильтра недоступны: {exc}"}
    run_dir = Path(run_dir)
    project = project if project is not None else project_graph(cfg)
    candidates = native_candidates(project or {})
    sources = map_sources(cfg)
    wanted = [str(x) for x in (names if names is not None else spec.get("maps") or [])
              if str(x)]
    if not wanted:
        return {"enabled": True, "maps": {},
                "reason": "maps.filter.maps не задан — обрабатывать нечего"}
    out_dir = run_dir / str(spec.get("dir") or "maps_filtered")
    out_dir.mkdir(parents=True, exist_ok=True)
    palettes = dict((spec.get("palettes") or {}) if isinstance(spec.get("palettes"), dict) else {})
    local_palettes = (((cfg.get("maps.local") or {}) if cfg is not None else {})
                      .get("palettes") or {})
    entries: dict[str, dict] = {}
    for name in wanted:
        rel = next((f for f in (candidates.get(name) or [])
                    if (run_dir / f).is_file()), "")
        if not rel:
            fallback = str((sources or {}).get(name) or "")
            rel = fallback if fallback and (run_dir / fallback).is_file() else ""
        if not rel:
            entries[name] = {"applied": False, "reason": "нет числового источника карты"}
            continue
        field = read_field(run_dir / rel, novalue=novalue, blank_abs=blank_abs)
        if field is None:
            entries[name] = {"applied": False, "source": rel,
                             "reason": "файл не разобран как сетка"}
            continue
        filtered = median_filter_field(
            field, size=int(spec.get("median_size", 3)))
        processed_rel = f"{out_dir.name}/{name}.txt"
        write_irap(filtered, run_dir / processed_rel)
        palette = (palettes.get(name) or local_palettes.get(name) or "terrain")
        png = render_map(run_dir / processed_rel, run_dir / "maps" / f"{name}.png",
                         novalue=9999900.0, blank_abs=blank_abs, title=name,
                         cmap=str(palette))
        before = field.values
        after = filtered.values
        finite = (before == before) & (after == after)
        changed = int(((before != after) & finite).sum())
        entries[name] = {
            "applied": True, "method": "median_window",
            "median_size": max(int(spec.get("median_size", 3)), 3),
            "source": rel, "processed_file": processed_rel,
            "png": f"{name}.png" if png is not None else None,
            "palette": str(palette), "changed_cells": changed,
        }
    payload = {"enabled": True, "version": 1,
               "generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "run_dir": str(run_dir), "method": "median_window",
               "maps": entries}
    try:
        (run_dir / "maps_filter.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8")
    except OSError:
        pass
    return payload


def apply_local(run_dir: Path, cfg, project: dict | None = None, *,
                names: list[str] | None = None,
                novalue: float | None = None,
                blank_abs: float | None = None) -> dict:
    """Локальная правка карт: маленькие патчи вокруг артефактов, без глобального сглаживания."""
    spec = (cfg.get("maps.local") or {}) if cfg is not None else {}
    if not isinstance(spec, dict) or not spec.get("enabled"):
        return {"enabled": False,
                "reason": "maps.local.enabled не задан — локальная правка выключена"}
    try:
        from domain.map_fields import read_field, write_irap
        from domain.map_observations import build_samples
        from domain.map_local import local_cleanup, local_cleanup_positions
        from domain.map_render import render_map
    except Exception as exc:                        # noqa: BLE001
        return {"enabled": False, "reason": f"модули локальной правки недоступны: {exc}"}
    run_dir = Path(run_dir)
    project = project if project is not None else project_graph(cfg)
    observations = build_samples(run_dir, project, cfg)
    candidates = native_candidates(project)
    sources_cfg = map_sources(cfg)
    expected_names = [str(x) for x in (cfg.get("checks.map_files") or [])] \
        if cfg is not None else []
    all_names: list[str] = []
    for item in [*(names or []), *expected_names, *sorted(candidates),
                 *sorted(sources_cfg), *sorted(observations)]:
        if item and item not in all_names:
            all_names.append(item)
    default_style = {k: v for k, v in spec.items()
                     if k not in ("enabled", "clamp", "maps", "exact_wells",
                                  "position_only_maps", "position_passes",
                                  "palettes")}
    clamp_cfg = spec.get("clamp") or {}
    overrides = spec.get("maps") or {}
    palettes = spec.get("palettes") or {}
    exact_wells = {str(x) for x in (spec.get("exact_wells") or [])}
    position_only = {str(x) for x in (spec.get("position_only_maps") or [])}
    # Позиции скважин для карт без наблюдений (объёмные карты): объединение
    # координат из всех имеющихся скважинных наблюдений.
    position_list: list[dict] = []
    seen_pos: set[tuple[float, float]] = set()
    for item in observations.values():
        for sample in item.get("samples") or []:
            try:
                x, y = float(sample["x"]), float(sample["y"])
            except (KeyError, TypeError, ValueError):
                continue
            key = (round(x, 2), round(y, 2))
            if key in seen_pos:
                continue
            seen_pos.add(key)
            position_list.append({"well": sample.get("well"), "x": x, "y": y})
    maps_dir = run_dir / "maps"
    entries: dict[str, dict] = {}

    def _source_rel(name: str) -> str:
        for rel in candidates.get(name) or []:
            if (run_dir / rel).is_file():
                return rel
        rel = str(sources_cfg.get(name) or "")
        return rel if rel and (run_dir / rel).is_file() else ""

    for name in all_names:
        obs_entry = observations.get(name) or {}
        samples = obs_entry.get("samples") or []
        if name in position_only:
            if not position_list:
                entries[name] = {"name": name, "applied": False, "skipped": True,
                                 "reason": "нет позиций скважин для локальной правки"}
                continue
            style = dict(default_style)
            override = overrides.get(name) if isinstance(overrides, dict) else None
            if isinstance(override, dict):
                style.update(override)
            if style.get("enabled") is False:
                entries[name] = {"name": name, "applied": False, "skipped": True,
                                 "reason": "локальная правка отключена в данных"}
                continue
            rel = _source_rel(name)
            if not rel:
                entries[name] = {"name": name, "applied": False, "skipped": True,
                                 "reason": "нет числового источника карты"}
                continue
            field = read_field(run_dir / rel, novalue=novalue,
                               blank_abs=blank_abs)
            if field is None:
                entries[name] = {"name": name, "applied": False, "skipped": True,
                                 "reason": f"файл {rel} не разобран как сетка",
                                 "source": rel}
                continue
            bounds = style.get("clamp")
            if bounds is None and isinstance(clamp_cfg, dict):
                bounds = clamp_cfg.get(name)
            if bounds is not None:
                try:
                    bounds = [None if bounds[0] is None else float(bounds[0]),
                              None if bounds[1] is None else float(bounds[1])]
                except (TypeError, IndexError, ValueError):
                    bounds = None
            passes = int(spec.get("position_passes", 8))
            if isinstance(override, dict) and override.get("position_passes") is not None:
                passes = int(override["position_passes"])
            try:
                cleaned, report = local_cleanup_positions(
                    field, position_list, bounds=bounds,
                    median_size=int(style.get("median_size", 7)),
                    residual_sigma=float(style.get("residual_sigma", 2.0)),
                    detect_radius_cells=int(style.get("detect_radius_cells", 3)),
                    patch_radius_cells=int(style.get("patch_radius_cells", 3)),
                    passes=passes)
            except Exception as exc:                # noqa: BLE001
                entries[name] = {"name": name, "applied": False, "skipped": True,
                                 "reason": f"локальная правка не удалась: {exc}",
                                 "source": rel}
                continue
            processed_rel = f"maps_local/{name}.txt"
            write_irap(cleaned, run_dir / processed_rel)
            palette = style.get("palette") or (
                palettes.get(name) if isinstance(palettes, dict) else None) or "terrain"
            png = render_map(run_dir / processed_rel, maps_dir / f"{name}.png",
                             novalue=9999900.0, blank_abs=blank_abs, title=name,
                             cmap=str(palette))
            report["name"] = name
            report["source"] = rel
            report["kind"] = "continuous"
            report["processed_file"] = processed_rel
            report["png"] = f"{name}.png" if png is not None else None
            entries[name] = report
            continue
        if not samples:
            entries[name] = {"name": name, "applied": False, "skipped": True,
                             "reason": "нет независимых скважинных наблюдений"}
            continue
        if str(obs_entry.get("kind") or "") == "categorical":
            entries[name] = {"name": name, "applied": False, "skipped": True,
                             "reason": "категориальная карта локальной медианой не правится"}
            continue
        style = dict(default_style)
        override = overrides.get(name) if isinstance(overrides, dict) else None
        if isinstance(override, dict):
            style.update(override)
        if style.get("enabled") is False:
            entries[name] = {"name": name, "applied": False, "skipped": True,
                             "reason": "локальная правка отключена в данных"}
            continue
        rel = _source_rel(name)
        if not rel:
            entries[name] = {"name": name, "applied": False, "skipped": True,
                             "reason": "нет числового источника карты"}
            continue
        field = read_field(run_dir / rel, novalue=novalue, blank_abs=blank_abs)
        if field is None:
            entries[name] = {"name": name, "applied": False, "skipped": True,
                             "reason": f"файл {rel} не разобран как сетка",
                             "source": rel}
            continue
        bounds = style.get("clamp")
        if bounds is None and isinstance(clamp_cfg, dict):
            bounds = clamp_cfg.get(name)
        if bounds is not None:
            try:
                bounds = [None if bounds[0] is None else float(bounds[0]),
                          None if bounds[1] is None else float(bounds[1])]
            except (TypeError, IndexError, ValueError):
                bounds = None
        try:
            cleaned, report = local_cleanup(
                field, samples, bounds=bounds,
                median_size=int(style.get("median_size", 7)),
                residual_sigma=float(style.get("residual_sigma", 2.0)),
                detect_radius_cells=int(style.get("detect_radius_cells", 3)),
                patch_radius_cells=int(style.get("patch_radius_cells", 3)),
                exact=name in exact_wells)
        except Exception as exc:                    # noqa: BLE001
            entries[name] = {"name": name, "applied": False, "skipped": True,
                             "reason": f"локальная правка не удалась: {exc}",
                             "source": rel}
            continue
        processed_rel = f"maps_local/{name}.txt"
        write_irap(cleaned, run_dir / processed_rel)
        palette = style.get("palette") or (
            palettes.get(name) if isinstance(palettes, dict) else None) or "terrain"
        png = render_map(run_dir / processed_rel, maps_dir / f"{name}.png",
                         novalue=9999900.0, blank_abs=blank_abs, title=name,
                         cmap=str(palette))
        report["name"] = name
        report["source"] = rel
        report["kind"] = "continuous"
        report["processed_file"] = processed_rel
        report["png"] = f"{name}.png" if png is not None else None
        entries[name] = report

    payload = {"enabled": True, "version": 1,
               "generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "run_dir": str(run_dir), "method": "local_median_patch",
               "maps": entries,
               "observations": {
                   name: {"kind": item.get("kind"),
                          "samples": len(item.get("samples") or []),
                          "reason": item.get("reason")}
                   for name, item in observations.items()}}
    try:
        (run_dir / "maps_local.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8")
    except OSError:
        pass
    return payload


def ensure_maps_report(run_dir: Path, cfg, project: dict | None = None, *,
                       names: list[str] | None = None) -> dict:
    """Полный контур карт: нативные выгрузки, затем фолбэк по `checks.map_sources`.

    Возвращает отчёт: `{produced, present, native, fallback, missing, errors,
    sources, expected}` — годится и для лога, и для свидетельства гейта.
    """
    run_dir = Path(run_dir)
    project = project if project is not None else project_graph(cfg)
    want = [str(n) for n in (names if names is not None else expected(cfg))]
    novalue = novalue_from_project(project)
    blank_abs = cfg.get("checks.blank_abs") if cfg is not None else None

    native_done: list[str] = []
    missing: list[str] = []
    empty: list[str] = []
    errors: list[str] = []
    if project:
        # Сначала ВСЕ объявленные шаги выгрузки (набор карт может быть шире
        # ожидаемого списка PNG), затем — фолбэк только по ожидаемым именам.
        native_done, missing, empty, errors = render_native(
            run_dir, project, novalue=novalue, blank_abs=blank_abs, names=None)

    fallback_done: list[str] = []
    sources = map_sources(cfg)
    maps_dir = run_dir / "maps"
    for name in want:
        if name in native_done or (maps_dir / f"{name}.png").is_file():
            continue
        rel = sources.get(name) or ""
        if not rel:
            if not any(m.startswith(f"{name}:") for m in missing):
                missing.append(f"{name}: нет ни нативной выгрузки, ни источника")
            continue
        if not (run_dir / rel).is_file():
            if not any(m.startswith(f"{name}:") for m in missing):
                missing.append(f"{name}: файл-источник не найден ({rel})")
            continue
        points = count_points(run_dir / rel, novalue=novalue, blank_abs=blank_abs)
        if points < MIN_RENDER_POINTS:
            empty.append(f"{name}: источник {rel} без данных для изолиний "
                         f"({points} непустых ячеек)")
            continue
        out = render_map(run_dir / rel, maps_dir / f"{name}.png", novalue=novalue,
                         blank_abs=blank_abs, title=name)
        if out is None:
            errors.append(f"{name}: источник {rel} не разобран/не отрисован")
        else:
            fallback_done.append(name)

    produced = sorted({*native_done, *fallback_done})
    present = (sorted(p.stem for p in maps_dir.glob("*.png"))
               if maps_dir.is_dir() else [])
    filtered = {}
    try:
        filtered = apply_filter(run_dir, cfg, project, novalue=novalue,
                                blank_abs=blank_abs)
    except Exception as exc:                        # noqa: BLE001 — карты не роняем
        filtered = {"enabled": False, "error": str(exc)}
    local = {}
    try:
        local = apply_local(run_dir, cfg, project, names=want,
                            novalue=novalue, blank_abs=blank_abs)
    except Exception as exc:                        # noqa: BLE001 — карты не роняем
        local = {"enabled": False, "error": str(exc)}
    return {"produced": produced, "present": present,
            "native": sorted(native_done), "fallback": sorted(fallback_done),
            "missing": sorted(missing), "empty": sorted(empty),
            "errors": sorted(errors),
            "sources": native_sources(project), "expected": want,
            "filter": filtered, "local": local}


def novalue_from_project(project: dict) -> float | None:
    """Бланковое значение карт из параметров шагов проектного графа (данные)."""
    for stage in (project or {}).get("pipeline") or []:
        for step in (stage or {}).get("steps") or []:
            params = (step or {}).get("parameters") or {}
            if "novalue" in params:
                try:
                    return float(params["novalue"])
                except (TypeError, ValueError):
                    continue
    return None
