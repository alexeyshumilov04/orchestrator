"""Карты нефтенасыщенности (So) и водонасыщенности (Swat): данные → кубы → карты.

Проверяется ЦЕПОЧКА, а не формулировки:

  1) данные поля описывают кубы насыщения (`saturation.cubes`, `so_from_swat`,
     `thresholds.swat/so`) и пороги физичности;
  2) этап 5 блокирует кривую ГИС на сетку (`create_blocked_well_log`), этап 8
     строит кубы `SWAT` (интерполяция) и `SO` (производное свойство), этап 10
     создаёт карту и выгружает её (map_2d_create_by_grid_property + export);
  3) шаги рендерятся БЕЗ предупреждений и без чужих токенов обучения (правило 7);
     формула производного свойства не использует неподтверждённых операторов;
  4) реестр карт/классификация/фолбэк — из данных (`checks.map_files`,
     `map_kinds.saturation`, `map_sources`);
  5) агент насыщения принимает решение по данным и честно фиксирует пробелы
     (правило 6), а QA/QC-проверки `sat.*` судят по свидетельству, а не по факту
     запуска.

Запуск:  python -X utf8 tests/test_saturation_maps.py
Код возврата: 1 — есть провал.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml                                                   # noqa: E402

from agents.evidence import check_context                     # noqa: E402
from agents.saturation import SaturationAgent                 # noqa: E402
from core.config import load_config                           # noqa: E402
from domain.qc import maps as qc_maps                         # noqa: E402

_PASS: list[str] = []
_FAIL: list[str] = []


def check(title: str, ok: bool, detail: str = "") -> None:
    if ok:
        _PASS.append(title)
        print(f"[OK ] {title}")
    else:
        _FAIL.append(title)
        print(f"[FAIL] {title}  <-- {detail}")


def _cfg():
    return load_config()


def _graph(cfg) -> dict:
    """Проектный граф того же поля — тем же резолвером, что и продовый код."""
    return qc_maps.project_graph(cfg)


def _steps(graph: dict, prefix: str) -> list[dict]:
    out: list[dict] = []
    for stage in graph.get("pipeline") or []:
        if not str(stage.get("stage", "")).startswith(prefix):
            continue
        out += [s for s in (stage.get("steps") or []) if isinstance(s, dict)]
    return out


def _obj(step: dict, role: str) -> str:
    node = (step.get("objects") or {}).get(role) or {}
    return str(node.get("obj_name") or "")


# --- 1. данные поля ---------------------------------------------------------------
def test_field_data() -> None:
    cfg = _cfg()
    graph = _graph(cfg)
    sat = graph.get("saturation") or {}
    cubes = [c for c in (sat.get("cubes") or []) if isinstance(c, dict)]
    check("данные: кубы насыщения описаны (saturation.cubes)", bool(cubes), str(cubes))
    check("данные: куб насыщения = log → blocked → cube (все три роли заданы)",
          all(c.get("log") and c.get("blocked") and c.get("cube") for c in cubes),
          str(cubes))

    so = sat.get("so_from_swat") or {}
    check("данные: правило производного So задано (источник/цель/форма)",
          bool(so.get("source_cube") and so.get("target_cube") and so.get("form")),
          str(so))
    check("данные: источник So входит в список строящихся кубов",
          str(so.get("source_cube")) in {str(c.get("cube")) for c in cubes}, str(so))
    check("данные: статус знания происхождения So указан (не выдуман)",
          bool(so.get("knowledge_status")),
          str(so.get("knowledge_status")))
    check("данные: неизвестный путь (J-функция) зафиксирован как альтернатива",
          any(str(a.get("status")) == "unconfirmed"
              for a in (sat.get("alternatives") or [])),
          str(sat.get("alternatives")))

    thresholds = graph.get("thresholds") or {}
    check("данные: пороги физичности Swat/So заданы (thresholds)",
          isinstance(thresholds.get("swat"), list)
          and isinstance(thresholds.get("so"), list), str(thresholds))
    check("данные: ожидания кривой SW описаны (единицы/диапазон)",
          isinstance((sat.get("expect") or {}).get("SW"), dict),
          str(sat.get("expect")))


# --- 2. шаги пайплайна ------------------------------------------------------------
def test_pipeline_steps() -> None:
    cfg = _cfg()
    graph = _graph(cfg)
    sat = graph.get("saturation") or {}
    cube = (sat.get("cubes") or [{}])[0]
    blocked = str(cube.get("blocked") or "")
    mnem = str(cube.get("log") or "")
    swat_cube = str(cube.get("cube") or "")
    so = sat.get("so_from_swat") or {}
    so_cube = str(so.get("target_cube") or "")

    upscale = _steps(graph, "5.")
    check("этап 5: кривая насыщения блокируется на сетку (create_blocked_well_log)",
          any(s.get("function") == "create_blocked_well_log"
              and _obj(s, "BlockedWells") == blocked and _obj(s, "input_log") == mnem
              for s in upscale), f"blocked={blocked}, log={mnem}")

    stage8 = _steps(graph, "8.")
    interp = [s for s in stage8
              if s.get("function") == "grid_property_interpolate_by_wells_log_3d"]
    check("этап 8: куб водонасыщенности строится интерполяцией ГИС (mesh → blocked → куб)",
          any(_obj(s, "blocked_wells") == blocked
              and _obj(s, "result_grid_property") == swat_cube for s in interp),
          str([(_obj(s, "blocked_wells"), _obj(s, "result_grid_property"))
               for s in interp]))
    check("этап 8: зоны отключены так же, как у проверенных кубов PORO/PERM",
          any(str((s.get("replace") or {}).get("use_zone=True")) == "use_zone=False"
              for s in interp), str([s.get("replace") for s in interp]))

    calc = [s for s in stage8 if s.get("function") == "grid_property_calculator"]
    check("этап 8: куб нефтенасыщенности считается калькулятором (производное свойство)",
          any(_obj(s, "result_grid_property") == so_cube for s in calc),
          str([_obj(s, "result_grid_property") for s in calc]))
    formula = str(((calc[0] if calc else {}).get("parameters") or {}).get("formula") or "")
    check("этап 8: формула So опирается на куб водонасыщенности (SWAT)",
          swat_cube and swat_cube in formula, formula)
    check("этап 8: в формуле нет операторов порядка (не подтверждены пробой)",
          not any(op in formula for op in (">", "<")), formula)
    check("этап 8: чужой объект шаблона погашен (user_cut_for_filter пуст)",
          any(_obj(s, "user_cut_for_filter") == "" for s in calc),
          str([_obj(s, "user_cut_for_filter") for s in calc]))

    stage10 = _steps(graph, "10.")
    creates = [s for s in stage10
               if s.get("function") == "map_2d_create_by_grid_property"]
    exports = [s for s in stage10 if str(s.get("function") or "").startswith(
        "map_2d_export")]
    for name in (so_cube, swat_cube):
        check(f"этап 10: карта {name} создаётся по кубу свойства сетки",
              any(_obj(s, "cube") == name and _obj(s, "map_2d") == name
                  for s in creates), str([_obj(s, "cube") for s in creates]))
        check(f"этап 10: карта {name} выгружается файлом (ASCII)",
              any(_obj(s, "map_2d") == name
                  and str(s.get("function")) == "map_2d_export_ascii_format"
                  for s in exports), str([_obj(s, "map_2d") for s in exports]))


# --- 3. рендер --------------------------------------------------------------------
def test_render() -> None:
    from core.coordinator import Coordinator

    cfg = _cfg()
    coord = Coordinator(cfg)
    field = str(cfg.get("project.default_field") or "")
    nodes = coord.assembler(field).node_genes()
    rules = coord.function_rules()
    rule_map = {n: r for n, r in ((x, rules.read(x)) for x in rules.all_names())
                if r is not None}
    builder = coord.workflow_builder()
    index = 1
    blocks: list[str] = []
    for node in nodes:
        for fg in node.functions:
            block, index = builder.render_block(rule_map[fg.function], fg, index)
            blocks.append(block)
    text = "\n\n".join(blocks)
    check("рендер: предупреждений нет (нет потерянных replace/param/object)",
          builder.warnings == [], str(builder.warnings[:4]))

    graph = _graph(cfg)
    sat = graph.get("saturation") or {}
    swat = str(((sat.get("cubes") or [{}])[0]).get("cube") or "")
    so = str((sat.get("so_from_swat") or {}).get("target_cube") or "")
    check(f"рендер: куб {swat} присутствует в вызовах", swat and swat in text)
    check(f"рендер: производное свойство {so} присутствует", so and so in text)
    foreign = [str(t) for t in (cfg.get("workflow.foreign_tokens") or []) if str(t)]
    hits = [t for t in foreign if t in text]
    check("рендер: чужих токенов обучения нет (правило 7)", not hits, str(hits))


# --- 4. реестр карт ---------------------------------------------------------------
def test_map_registry() -> None:
    cfg = _cfg()
    graph = _graph(cfg)
    sat = graph.get("saturation") or {}
    names = [str((sat.get("so_from_swat") or {}).get("target_cube") or ""),
             str(((sat.get("cubes") or [{}])[0]).get("cube") or "")]
    expected = qc_maps.expected(cfg)
    check("карты: набор ожидаемых карт включает насыщение (checks.map_files)",
          all(n and n in expected for n in names), f"{names} vs {expected}")

    kinds = cfg.get("checks.map_kinds") or {}
    saturation = [str(x) for x in (kinds.get("saturation") or [])]
    check("карты: насыщение классифицировано (checks.map_kinds.saturation)",
          all(n in saturation for n in names), f"{saturation} vs {names}")

    sources = qc_maps.map_sources(cfg)
    check("карты: фолбэк-источник насыщения объявлен в данных (пустой = нет источника)",
          all(n in sources for n in names), str(list(sources)))

    # маршрут «нативная выгрузка» находится по шагам этапа 10
    native = qc_maps.native_sources(graph)
    check("карты: нативный маршрут PNG строится из шагов выгрузки проектного графа",
          all(n in native for n in names), f"{sorted(native)}")


# --- 5. агент и QA/QC -------------------------------------------------------------
def test_agent_and_checks() -> None:
    cfg = _cfg()
    graph = _graph(cfg)
    d = SaturationAgent(cfg).decide(graph, {})
    check("агент: этап включён по данным (кубы насыщения заданы)",
          bool(d.get("enabled")), str(d)[:160])
    check("агент: кубы взяты из данных", bool(d.get("cubes")), str(d.get("cubes")))
    check("агент: правило So зафиксировано (источник → цель)",
          bool((d.get("so_from_swat") or {}).get("source_cube"))
          and bool((d.get("so_from_swat") or {}).get("target_cube")),
          str(d.get("so_from_swat")))

    empty = SaturationAgent(cfg).decide({"contacts": {}}, {})
    check("агент: без данных этап отключён и кубы не выдуманы (правило 6)",
          empty.get("enabled") is False and not (empty.get("cubes") or []),
          str(empty)[:160])

    bad = SaturationAgent(cfg).decide(
        {"saturation": {"cubes": [{"log": "L", "blocked": "B", "cube": "C"}],
                        "so_from_swat": {"source_cube": "ZZZ",
                                         "target_cube": "T", "form": "x"}}}, {})
    check("агент: источник So вне saturation.cubes → честный unknown",
          any("ZZZ" in u for u in (bad.get("unknown") or [])),
          str(bad.get("unknown")))

    ctx = check_context(graph, cfg)
    ranges = ctx.get("sat_ranges") or {}
    check("QA/QC: диапазоны насыщения приходят из данных проекта",
          bool(ranges.get("swat")) and bool(ranges.get("so")), str(ranges))

    from agents.checks.builtin import (check_sat_cubes_policy, check_so_range,
                                       check_swat_range)
    so_cube = str((d.get("so_from_swat") or {}).get("target_cube") or "")
    swat_cube = str(((d.get("cubes") or [{}])[0]).get("cube") or "")
    ok_ev = {"sat_policy": d, "so_mean": 0.5, "swat_mean": 0.5}
    for fn, cid in ((check_so_range, "sat.so_range"),
                    (check_swat_range, "sat.swat_range"),
                    (check_sat_cubes_policy, "sat.cubes")):
        finding = fn(ok_ev, ctx)
        check(f"QA/QC: {cid} — находка строится по свидетельству",
              finding is not None and finding.id == cid and finding.passed,
              str(finding))

    outside = check_so_range({"sat_policy": d, "so_mean": 1.5}, ctx)
    check("QA/QC: sat.so_range ловит значение вне порога (не «прошло» молча)",
          outside is not None and not outside.passed, str(outside))
    check("QA/QC: без свидетельства проверка не применима (не ложный passed)",
          check_so_range({"sat_policy": d}, ctx) is None)
    check("QA/QC: без порога в данных проверка не применима",
          check_so_range({"sat_policy": d, "so_mean": 0.5},
                         {"properties": ctx.get("properties")}) is None)

    from agents.checks.builtin import RESULT_CHECKS
    ids = {c.id for c in RESULT_CHECKS if c.gate == "G-SAT"}
    check("QA/QC: проверки результата кубов насыщения зарегистрированы (G-SAT)",
          {"cube.so_exists", "cube.so_nonempty",
           "cube.swat_exists", "cube.swat_nonempty"} <= ids, str(sorted(ids)))
    print(f"       кубы: {swat_cube} → {so_cube}")


def main() -> int:
    for fn in (test_field_data, test_pipeline_steps, test_render, test_map_registry,
               test_agent_and_checks):
        try:
            fn()
        except Exception as exc:                       # noqa: BLE001
            check(f"{fn.__name__}: без исключений", False, repr(exc))
    print("\n=== ИТОГ ===")
    print(f"пройдено: {len(_PASS)} | провалено: {len(_FAIL)}")
    if _FAIL:
        print("Проваленные: " + ", ".join(_FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
