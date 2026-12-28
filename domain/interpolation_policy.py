"""Передача параметров интерполяции свойства из данных в шаблон tNavigator.

Модуль не содержит имён свойств, кубов и параметров проекта: имена аргументов
шаблона и источники значений приходят из данных (``property_interpolation``).
Здесь только общая сборка патча ``{function: {argument: value}}``.
"""
from __future__ import annotations

from collections.abc import Mapping

_PATCH_SECTION = "property_interpolation"


def build_property_patch(section, *, method: str, variogram: Mapping) -> tuple[dict, list[str]]:
    """Собрать патч параметров функции интерполяции по данным проекта.

    ``section`` — данные ``property_interpolation``:
      * ``function`` — имя функции tNavigator;
      * ``patch_codes`` — {аргумент шаблона: источник значения};
      * ``interpolators`` — допустимые значения метода (необязательно).

    Источники значений: ``method`` (метод интерполяции) и ключи ``variogram``.
    Нет функции/маппинга/значений → пустой патч и честный список пробелов.
    """
    spec = section if isinstance(section, Mapping) else {}
    function = str(spec.get("function") or "").strip()
    codes = spec.get("patch_codes")
    unknown: list[str] = []
    if not function or not isinstance(codes, Mapping) or not codes:
        return {}, [f"{_PATCH_SECTION}: не задана функция/карта параметров — "
                    "параметры интерполяции в воркфлоу не переданы"]
    values: dict[str, object] = {"method": method}
    for key, value in (variogram or {}).items():
        if value is not None:
            values[str(key)] = value
    allowed = {str(x).strip().lower() for x in (spec.get("interpolators") or []) if str(x)}
    patch: dict[str, object] = {}
    for argument, source in codes.items():
        source = str(source)
        value = values.get(source)
        if value is None or value == "":
            continue
        if source == "method" and allowed and str(value).strip().lower() not in allowed:
            unknown.append(f"{_PATCH_SECTION}: метод «{value}» не входит в допустимые "
                           f"({', '.join(sorted(allowed))}) — параметр {argument} не передан")
            continue
        patch[str(argument)] = value
    if not patch:
        unknown.append(f"{_PATCH_SECTION}: ни одно значение не сопоставлено параметрам шаблона")
        return {}, unknown
    return {function: patch}, unknown
