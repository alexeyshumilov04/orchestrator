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

from pathlib import Path

from domain.map_render import (MIN_RENDER_POINTS, count_points, render_map,
                               render_map_detailed)

_EXPORT_PREFIXES = ("map_2d_export", "horizon_export")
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


def map_kinds(cfg) -> dict[str, str]:
    """Классификация карт по видам (ДАННЫЕ `checks.map_kinds`): имя → вид."""
    out: dict[str, str] = {}
    if cfg is None:
        return out
    kinds = cfg.get("checks.map_kinds") or {}
    if isinstance(kinds, dict):
        for kind, names in kinds.items():
            for name in (names or []):
                out[str(name)] = str(kind)
    return out


def geology_style(cfg) -> dict:
    """Секция `maps.geology` конфигурации (пустая, если не задана)."""
    if cfg is None:
        return {}
    value = cfg.get("maps.geology") or {}
    return dict(value) if isinstance(value, dict) else {}


def style_for(style: dict, kind: str, name: str) -> dict:
    """Параметры обработки карты: default + вид + переопределение по имени."""
    if not isinstance(style, dict) or not style.get("enabled"):
        return {}
    out = dict(style.get("default") or {})
    kinds = style.get("kinds") or {}
    if isinstance(kinds, dict) and kind:
        out.update(kinds.get(kind) or {})
    per_map = style.get("maps") or {}
    if isinstance(per_map, dict) and name:
        out.update(per_map.get(name) or {})
    out["enabled"] = True
    return out


def _wells_from_run(run_dir: Path, project: dict) -> list[tuple[float, float]]:
    """Устья скважин из ДАННЫХ прогона (`inputs.wellhead`) → [(x, y)]."""
    inputs = (project or {}).get("inputs") or {}
    rel = str(inputs.get("wellhead") or "")
    if not rel:
        return []
    path = Path(run_dir) / rel
    if not path.is_file():
        return []
    try:
        from domain.trajectories import read_wellheads
        heads = read_wellheads(path)
    except Exception:                           # noqa: BLE001 — карта не критична
        return []
    return [(float(v.get("x")), float(v.get("y"))) for v in heads.values()
            if v.get("x") is not None and v.get("y") is not None]


def facies_codes(run_dir: Path) -> list[float] | None:
    """Коды классов фаций из ДАННЫХ прогона (`agents/progress.json`).

    Берётся `facies_policy.classes_from_data` (коды литологии из LAS, а не
    выдуманные значения). Нет файла/поля → None (квантование округлением).
    """
    import json
    path = Path(run_dir) / "agents" / "progress.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        codes = (data.get("facies_policy") or {}).get("classes_from_data") or []
        out = [float(c) for c in codes if str(c).strip() != ""]
    except (OSError, ValueError, TypeError):
        return None
    return out if len(out) >= 2 else None


def map_sources(cfg) -> dict:
    """Фолбэк-источники (ДАННЫЕ `checks.map_sources`)."""
    if cfg is None:
        return {}
    value = cfg.get("checks.map_sources") or {}
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}


def export_steps(project: dict) -> list[dict]:
    """Шаги выгрузки карт и горизонтов из проектного графа: имя, файл, формат.

    Имя берётся из роли объекта (`map_2d` / `horizon`) или из подстановки
    `__MAP__`; файл — из `parameters.file_name` (или подстановки `file_name`);
    формат — из имени функции тНава (схема, а не домен). Выгрузки горизонтов
    (`horizon_export_cps_format`) входят в тот же маршрут: для структурных
    поверхностей это ЕДИНСТВЕННЫЙ источник, а не только фолбэк.
    """
    out: list[dict] = []
    for stage in (project or {}).get("pipeline") or []:
        for step in (stage or {}).get("steps") or []:
            fn = str((step or {}).get("function") or "")
            if not fn.startswith(_EXPORT_PREFIXES):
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


def native_candidates(project: dict) -> dict:
    """«Имя карты → упорядоченный список файлов выгрузки» из проектного графа.

    Одну и ту же карту могут выгружать НЕСКОЛЬКО шагов (например, CPS из этапа
    структур и ASCII из этапа карт). Формат ASCII («полный irap») ставится первым:
    он канонический для `domain/map_render`, но если файла нет — берётся следующий
    существующий (порядок объявления шагов сохраняется).
    """
    ascii_files: dict[str, list[str]] = {}
    other_files: dict[str, list[str]] = {}
    for step in export_steps(project):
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
                  blank_abs: float | None = None, names: list[str] | None = None,
                  style: dict | None = None, kinds: dict | None = None,
                  wells: list | None = None,
                  geology: dict | None = None,
                  data_codes: list[float] | None = None,
                  well_samples: dict | None = None,
                  physicality=None
                  ) -> tuple[list[str], list[str], list[str], list[str]]:
    """Нарисовать PNG по нативным выгрузкам.

    Возвращает ``(готовые, отсутствующие, пустые, ошибки)``. «Пустая» карта —
    отдельная категория (реальный случай F-18: выгрузка карты из тНава содержит
    ТОЛЬКО бланковое значение, рисовать нечего) — это не ошибка чтения файла,
    поэтому причина формулируется точно: сколько непустых ячеек найдено.
    ``style`` (секция `maps.geology`) включает геологическую обработку; метрики
    «до/после» дописываются в переданный словарь ``geology``. ``well_samples``
    (данные `domain.map_wells`) — независимые скважинные значения для ТОЧНОЙ
    привязки; ``physicality`` — правила скейлера из данных проекта.
    """
    run_dir = Path(run_dir)
    maps_dir = run_dir / "maps"
    candidates = native_candidates(project)
    want = [str(n) for n in (names if names is not None else sorted(candidates))]
    done: list[str] = []
    missing: list[str] = []
    empty: list[str] = []
    errors: list[str] = []
    kinds = dict(kinds or {})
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
        kind = str(kinds.get(name) or "")
        map_style = style_for(style or {}, kind, name)
        if map_style.get("use_data_codes") and data_codes \
                and not map_style.get("quantize_codes"):
            map_style["quantize_codes"] = list(data_codes)
        sample_info = (well_samples or {}).get(name) or {}
        result = render_map_detailed(
            run_dir / rel, maps_dir / f"{name}.png", novalue=novalue,
            blank_abs=blank_abs, title=name, style=map_style or None,
            kind=kind, wells=wells,
            well_samples=sample_info.get("samples"),
            physicality=physicality, name=name)
        if result is None:
            errors.append(f"{name}: файл {rel} не разобран/не отрисован")
        else:
            done.append(name)
            if geology is not None:
                report = result.get("geology") or {}
                report["well_source"] = {
                    "kind": sample_info.get("kind"),
                    "source": sample_info.get("source"),
                    "reason": (sample_info.get("reason")
                               or (None if sample_info.get("samples")
                                   else "нет независимого скважинного измерения")),
                }
                geology[name] = report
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
    style = geology_style(cfg)
    kinds = map_kinds(cfg)
    wells = _wells_from_run(run_dir, project)
    data_codes = facies_codes(run_dir)
    geology: dict = {}
    well_samples: dict = {}
    physicality = None
    try:
        from domain.map_wells import build_samples
        well_samples = build_samples(run_dir, project, cfg)
    except Exception:                           # noqa: BLE001 — привязка опциональна
        well_samples = {}
    try:
        from domain import physicality as _phys
        physicality = _phys.load_rules(project, cfg)
    except Exception:                           # noqa: BLE001 — скейлер опционален
        physicality = None

    native_done: list[str] = []
    missing: list[str] = []
    empty: list[str] = []
    errors: list[str] = []
    if project:
        # Сначала ВСЕ объявленные шаги выгрузки (набор карт может быть шире
        # ожидаемого списка PNG), затем — фолбэк только по ожидаемым именам.
        native_done, missing, empty, errors = render_native(
            run_dir, project, novalue=novalue, blank_abs=blank_abs, names=None,
            style=style, kinds=kinds, wells=wells, geology=geology,
            data_codes=data_codes, well_samples=well_samples,
            physicality=physicality)

    fallback_done: list[str] = []
    sources = map_sources(cfg)
    maps_dir = run_dir / "maps"
    style_on = bool(style.get("enabled"))
    for name in want:
        if name in native_done:
            continue
        if not style_on and (maps_dir / f"{name}.png").is_file():
            # без геологической обработки — обратная совместимость: не перерисовываем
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
        kind = str(kinds.get(name) or "")
        map_style = style_for(style, kind, name)
        if map_style.get("use_data_codes") and data_codes \
                and not map_style.get("quantize_codes"):
            map_style["quantize_codes"] = list(data_codes)
        result = render_map_detailed(
            run_dir / rel, maps_dir / f"{name}.png", novalue=novalue,
            blank_abs=blank_abs, title=name, style=map_style or None,
            kind=kind, wells=wells,
            well_samples=((well_samples or {}).get(name) or {}).get("samples"),
            physicality=physicality, name=name)
        if result is None:
            errors.append(f"{name}: источник {rel} не разобран/не отрисован")
        else:
            fallback_done.append(name)
            report = result.get("geology") or {}
            sample_info = (well_samples or {}).get(name) or {}
            report["well_source"] = {
                "kind": sample_info.get("kind"),
                "source": sample_info.get("source"),
                "reason": (sample_info.get("reason")
                           or (None if sample_info.get("samples")
                               else "нет независимого скважинного измерения")),
            }
            geology[name] = report

    produced = sorted({*native_done, *fallback_done})
    present = (sorted(p.stem for p in maps_dir.glob("*.png"))
               if maps_dir.is_dir() else [])
    return {"produced": produced, "present": present,
            "native": sorted(native_done), "fallback": sorted(fallback_done),
            "missing": sorted(missing), "empty": sorted(empty),
            "errors": sorted(errors),
            "sources": native_sources(project), "expected": want,
            "geology": geology}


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
