"""Тесты передачи интерполяции и проверки «бычьих глаз».

Запуск: python -X utf8 tests/test_property_interpolation.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_PASS: list[str] = []
_FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    (_PASS if cond else _FAIL).append(name)
    print(f"[{'OK ' if cond else 'FAIL'}] {name}" + ("" if cond else f"  <-- {detail}"))


def test_policy_patches() -> None:
    from agents.petrophysics import decide_petrophysics
    from agents.saturation import SaturationAgent
    from core.config import load_config
    from core.coordinator import Coordinator

    cfg = load_config()
    graph = Coordinator(cfg).project_graph("Герасимовское")
    fn = str((graph.get("property_interpolation") or {}).get("function") or "")
    patch = (decide_petrophysics(graph, {}).get("parameters") or {}).get(fn) or {}
    check("petro: параметры интерполяции переданы в воркфлоу",
          patch.get("interpolator_type") == "sgs"
          and patch.get("nugget_effect") == 0.7
          and patch.get("range_main") == 3500.0
          and patch.get("range_vertical") == 10.0
          and patch.get("sill") == 1.0, str(patch))
    sat = SaturationAgent(cfg).decide(graph, {}).get("parameters") or {}
    sat_patch = sat.get(fn) or {}
    check("sat: параметры интерполяции переданы в воркфлоу",
          sat_patch.get("interpolator_type") == "sgs"
          and sat_patch.get("nugget_effect") == 0.7
          and sat_patch.get("range_vertical") == 10.0
          and sat_patch.get("range_main") == 3500.0, str(sat_patch))

    coord = Coordinator(cfg)
    rules = coord.function_rules()
    rule_map = {n: rules.read(n) for n in rules.all_names()}
    nodes = coord.assembler("Герасимовское").node_genes()
    builder = coord.workflow_builder()
    index = 1
    blocks = []
    for node in nodes:
        for gene in node.functions:
            if gene.function != fn:
                continue
            patched = {**patch, **sat_patch}
            variant = coord._variant_gene(gene, rule_map[fn], {fn: patched})
            text, index = builder.render_block(rule_map[fn], variant, index)
            blocks.append(text)
    rendered = "\n".join(blocks)
    check("render: метод/вариограмма политики в вызове",
          'interpolator_type="sgs"' in rendered
          and "nugget_effect=0.7" in rendered
          and "range_vertical=10.0" in rendered
          and "sill=1.0" in rendered, rendered[:500])
    check("render: чужие значения шаблона не просочились",
          "sill=5.5847" not in rendered and "nugget_effect=0," not in rendered,
          str(builder.warnings))
    check("render: без предупреждений", not builder.warnings, str(builder.warnings))


def _field(values: np.ndarray):
    from domain.map_fields import FieldGrid

    return FieldGrid(values, 0.0, 0.0, 50.0, 50.0)


def test_map_filter_and_spikes() -> None:
    from domain.map_fields import FieldGrid
    from domain.map_filter import median_filter_field
    from domain.qc.map_quality import spike_report

    ny, nx = 40, 40
    yy, xx = np.mgrid[0:ny, 0:nx]
    base = 0.1 + 0.001 * xx + 0.0005 * yy
    base[10, 10] = 0.9                       # одиночная «иголка»
    base[20, 20] = np.nan
    field = FieldGrid(base, 0.0, 0.0, 50.0, 50.0)
    before = spike_report(field, sigma_threshold=2.0)
    check("точки: одиночная ячейка-выброс распознана",
          before.get("spikes", 0) >= 1 and before.get("verdict") == "failed",
          str(before)[:200])
    filtered = median_filter_field(field, size=3)
    after = spike_report(filtered, sigma_threshold=2.0)
    check("фильтр 3×3 убирает одиночный выброс",
          after.get("spikes") == 0 and after.get("verdict") == "passed",
          str(after)[:200])
    check("фильтр сохраняет бланки и геометрию",
          np.isnan(filtered.values[20, 20]) and filtered.x0 == field.x0
          and filtered.dx == field.dx, str(filtered.values[20, 20]))


def test_bullseye_detector() -> None:
    from domain.qc.map_quality import bullseye_report

    ny, nx = 80, 80
    yy, xx = np.mgrid[0:ny, 0:nx]
    flat = np.full((ny, nx), 100.0)
    positions = [{"well": "flat", "x": 40 * 50.0, "y": 40 * 50.0}]
    flat_report = bullseye_report(_field(flat), positions,
                                  sigma_threshold=2.5, max_share=0.0)
    check("детектор: плоская карта не даёт «глаз»",
          flat_report.get("bullseyes") == 0 and flat_report.get("verdict") == "passed",
          str(flat_report)[:200])

    eye = flat + 20.0 * np.exp(-((xx - 40) ** 2 + (yy - 40) ** 2) / (2.0 * 2.0 ** 2))
    eye_report = bullseye_report(_field(eye), positions,
                                 sigma_threshold=2.5, max_share=0.0)
    check("детектор: локальный купол у скважины найден",
          eye_report.get("bullseyes", 0) >= 1
          and eye_report.get("verdict") == "failed", str(eye_report)[:200])
    check("детектор: позиция и превышение сохранены",
          bool(eye_report.get("worst"))
          and eye_report["worst"][0].get("well") == "flat", str(eye_report.get("worst")))


def test_bullseye_gate() -> None:
    from agents.checks.builtin import check_maps_bullseye

    failed = check_maps_bullseye({"map_quality": {"enabled": True, "maps": {
        "MAP": {"checked": 10, "bullseyes": 2, "share": 0.2, "verdict": "failed",
                "threshold": 1.0, "worst": []}}}}, {})
    check("гейт: карта с «глазами» не проходит",
          failed is not None and not failed.passed, str(failed)[:160])
    passed = check_maps_bullseye({"map_quality": {"enabled": True, "maps": {
        "MAP": {"checked": 10, "bullseyes": 0, "share": 0.0, "verdict": "passed",
                "threshold": 1.0, "worst": []}}}}, {})
    check("гейт: чистая карта проходит",
          passed is not None and passed.passed, str(passed)[:160])
    missing = check_maps_bullseye({}, {})
    check("гейт: без свидетельства не выдумывает passed",
          missing is None or getattr(missing, "state", None), str(missing)[:160])


def test_geological_controls() -> None:
    """Физические ограничения и сглаживание горизонтов заданы в данных проекта."""
    from core.config import load_config
    from core.coordinator import Coordinator

    graph = Coordinator(load_config()).project_graph("Герасимовское")
    steps = [step for stage in (graph.get("pipeline") or [])
             for step in (stage.get("steps") or []) if isinstance(step, dict)]
    formulas = {str((step.get("parameters") or {}).get("formula") or "")
                for step in steps if step.get("function") == "grid_property_calculator"}
    check("данные: кубы PORO/PERM/SWAT ограничены физическими формулами",
          "max(0,min(1,PORO))" in formulas
          and "max(0,min(5000,PERM))" in formulas
          and "max(0,min(1,SWAT))" in formulas, str(formulas))
    smooth = []
    for step in steps:
        if step.get("function") != "horizon_smooth":
            continue
        params = step.get("parameters") or {}
        objs = step.get("objects") or {}
        inp = str((objs.get("input_horizon") or {}).get("obj_name") or "")
        out = str((objs.get("output_horizon") or {}).get("obj_name") or "")
        if inp == out and inp in {"U1_top", "U1_bot"}:
            smooth.append((inp, params.get("radius")))
    check("данные: итоговые горизонты сглаживаются перед сеткой/томами",
          {name for name, _ in smooth} == {"U1_top", "U1_bot"}
          and all(float(radius or 0) >= 500.0 for _, radius in smooth), str(smooth))
    variation_radii = []
    for var in graph.get("variations") or []:
        radius = ((var.get("parameters") or {}).get("horizon_smooth") or {}).get("radius")
        if radius is not None:
            variation_radii.append(float(radius))
    check("данные: ансамблевые вариации не снижают сглаживание горизонтов ниже 500 м",
          bool(variation_radii) and all(r >= 500.0 for r in variation_radii),
          str(variation_radii))


def main() -> int:
    for fn in (test_policy_patches, test_geological_controls,
               test_map_filter_and_spikes, test_bullseye_detector,
               test_bullseye_gate):
        fn()
    print(f"\n=== ИТОГ ===\nпройдено: {len(_PASS)} | провалено: {len(_FAIL)}")
    if _FAIL:
        print("Проваленные: " + ", ".join(_FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
