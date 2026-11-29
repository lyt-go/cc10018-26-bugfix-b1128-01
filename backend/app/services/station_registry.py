"""站点注册与归属解析：跨模块分析只认站号，不拿站名前缀当归属。

站点记录里可以带上可选的归属字段：

* ``辖区``：现场复查的受理辖区，缺省用 ``<所属海域>辖区``。
* ``曾用名``：历史记录只写了旧站名时仍能回查到当前站号。
* ``简称``：日常口头简称；若多个站共用同一个简称，解析结果会标成待核。
* ``上级站号``：分站与主站的隶属关系，只用于展示，不用于推断观测归属。

解析顺序固定为 站号 → 正式站名 → 曾用名 → 简称，绝不使用前缀匹配。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from app.store import store

STATION_MODULE = "station_register"

# 模块里记录"某个具体站点"的字段；这些记录必须按站号归属，不能按前缀。
STATION_FIELD_BY_MODULE: dict[str, str] = {
    "water_quality": "监测站点",
    "nutrient_monitor": "监测站点",
    "plankton_survey": "调查站点",
    "benthos_survey": "调查站点",
    "sediment_analysis": "采样站点",
    "meteorological_obs": "观测站点",
    "current_measure": "测量站点",
    "equipment_deploy": "部署站点",
}

STATION_FIELDS: set[str] = set(STATION_FIELD_BY_MODULE.values()) | {"站点名称"}

# 模块里的"区域/海域"字段；这些证据按所属海域独立关联，绝不能混入站点观测。
SEA_AREA_FIELD_BY_MODULE: dict[str, str] = {
    "red_tide_alert": "发生海域",
    "biodiversity_index": "评估区域",
    "pollution_source": "排查区域",
    "habitat_map": "覆盖海域",
    "research_voyage": "调查海域",
    "assessment_report": "评价海域",
}

SEA_AREA_KEYWORDS = ("渤海", "黄海", "东海", "南海", "北部湾")

_NAME_SPLIT = re.compile(r"[、,，;；/|\s]+")
_EVENT_COVERAGE_FIELDS = ("覆盖站号", "影响站号", "涉及站号")


def split_names(value: Any) -> list[str]:
    """把 ``"旧站名、简称"`` 或字符串列表拆成去重后的名字列表。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw: Iterable[Any] = value
    else:
        raw = _NAME_SPLIT.split(str(value))
    seen: set[str] = set()
    names: list[str] = []
    for item in raw:
        name = str(item or "").strip()
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            names.append(name)
    return names


def _first(row: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def station_from_row(row: dict[str, Any]) -> dict[str, Any]:
    """把一条站点登记记录整理成归属解析需要的站档。"""
    code = _first(row, "站点编号", "站号", "站点代码")
    name = _first(row, "站点名称", "站名")
    sea_area = _first(row, "所属海域", "海域")
    jurisdiction = _first(row, "辖区", "受理辖区")
    if not jurisdiction and sea_area:
        jurisdiction = f"{sea_area}辖区"
    return {
        "row_id": row.get("id"),
        "code": code,
        "name": name,
        "sea_area": sea_area,
        "jurisdiction": jurisdiction,
        "former_names": split_names(row.get("曾用名") or row.get("旧站名") or row.get("曾用站名")),
        "aliases": split_names(row.get("简称") or row.get("别名")),
        "parent_code": _first(row, "上级站号", "主站站号"),
        "station_type": _first(row, "站点类型"),
        "status": row.get("status"),
    }


def all_stations() -> list[dict[str, Any]]:
    return [station_from_row(row) for row in store.rows(STATION_MODULE) if row.get("站点名称") or row.get("站点编号")]


def _public(station: dict[str, Any]) -> dict[str, Any]:
    return {
        "code": station["code"],
        "name": station["name"],
        "sea_area": station["sea_area"],
        "jurisdiction": station["jurisdiction"],
        "former_names": list(station["former_names"]),
        "aliases": list(station["aliases"]),
        "parent_code": station["parent_code"],
        "station_type": station["station_type"],
        "status": station["status"],
        "row_id": station["row_id"],
    }


def _dedupe(stations: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for station in stations:
        key = station["code"] or station["name"]
        if key and key.casefold() not in seen:
            seen.add(key.casefold())
            result.append(station)
    return result


def resolve_station(value: Any) -> dict[str, Any]:
    """解析用户输入的站点。

    返回 ``status`` 为 ``resolved`` / ``ambiguous`` / ``unknown``。
    ``ambiguous`` 表示这个简称被多个站共用，必须列入待核，不能默认归属任何一个站。
    任何情况下都不做站名前缀匹配。
    """
    query = str(value or "").strip()
    if not query:
        return {"status": "unknown", "query": query, "matched_by": None, "station": None, "candidates": [], "suggestions": []}

    key = query.casefold()
    stations = all_stations()

    matches = [s for s in stations if s["code"] and s["code"].casefold() == key]
    if matches:
        stations_matched = _dedupe(matches)
        return _resolution(query, "站点编号", stations_matched)

    matches = [s for s in stations if s["name"] and s["name"].casefold() == key]
    if matches:
        return _resolution(query, "站点名称", _dedupe(matches))

    matches = [s for s in stations if any(name.casefold() == key for name in s["former_names"])]
    if matches:
        return _resolution(query, "曾用名", _dedupe(matches))

    matches = [s for s in stations if any(name.casefold() == key for name in s["aliases"])]
    if matches:
        return _resolution(query, "简称", _dedupe(matches))

    suggestions = [
        _public(s) for s in stations
        if s["name"] and (key in s["name"].casefold() or s["name"].casefold() in key)
    ][:5]
    return {
        "status": "unknown",
        "query": query,
        "matched_by": None,
        "station": None,
        "candidates": [],
        "suggestions": suggestions,
    }


def _resolution(query: str, matched_by: str, stations: list[dict[str, Any]]) -> dict[str, Any]:
    if len(stations) == 1:
        return {
            "status": "resolved",
            "query": query,
            "matched_by": matched_by,
            "station": _public(stations[0]),
            "candidates": [],
            "suggestions": [],
        }
    return {
        "status": "ambiguous",
        "query": query,
        "matched_by": matched_by,
        "station": None,
        "candidates": [_public(s) for s in stations],
        "suggestions": [],
    }


def station_by_code(code: str) -> dict[str, Any] | None:
    key = str(code or "").strip().casefold()
    if not key:
        return None
    for station in all_stations():
        if station["code"].casefold() == key:
            return station
    return None


def record_station_value(row: dict[str, Any], module: str) -> str:
    field = STATION_FIELD_BY_MODULE.get(module)
    if not field:
        return ""
    return str(row.get(field) or "").strip()


def record_station_resolution(row: dict[str, Any], module: str) -> dict[str, Any]:
    return resolve_station(record_station_value(row, module))


def same_sea_area(left: str, right: str) -> bool:
    """海域匹配只用于全海域证据关联，不用于站点观测归属。"""
    a = str(left or "").strip().casefold()
    b = str(right or "").strip().casefold()
    if not a or not b:
        return False
    return a == b or a in b or b in a


def infer_sea_area(value: str) -> str:
    text = str(value or "")
    for keyword in SEA_AREA_KEYWORDS:
        if keyword in text:
            return keyword
    return text.strip()


def event_coverage_codes(event: dict[str, Any]) -> list[str] | None:
    """返回事件明确覆盖的站号；``None`` 表示未限定，按事件海域推导。"""
    for field in _EVENT_COVERAGE_FIELDS:
        if field in event and event.get(field) is not None:
            raw = event.get(field)
            if isinstance(raw, str) and not raw.strip():
                return []
            return split_names(raw)
    return None


def event_scope_codes(event: dict[str, Any]) -> list[str]:
    explicit = event_coverage_codes(event)
    if explicit is not None:
        return explicit
    area = str(event.get("发生海域") or event.get("海域") or "")
    return [s["code"] for s in all_stations() if same_sea_area(s["sea_area"], area)]


def event_scope_version(event: dict[str, Any]) -> int:
    try:
        return int(event.get("范围版本") or 1)
    except (TypeError, ValueError):
        return 1


def event_actual_jurisdiction(event: dict[str, Any], codes: list[str] | None = None) -> str:
    explicit = str(event.get("实际辖区") or "").strip()
    if explicit:
        return explicit
    scope = event_scope_codes(event) if codes is None else codes
    for code in scope:
        station = station_by_code(code)
        if station and station["jurisdiction"]:
            return station["jurisdiction"]
    sea_area = str(event.get("发生海域") or event.get("海域") or "").strip()
    return f"{sea_area}辖区" if sea_area else ""


def event_scope_info(event: dict[str, Any]) -> dict[str, Any]:
    codes = event_scope_codes(event)
    return {
        "event_id": event.get("id"),
        "sea_area": str(event.get("发生海域") or event.get("海域") or ""),
        "station_codes": codes,
        "version": event_scope_version(event),
        "actual_jurisdiction": event_actual_jurisdiction(event, codes),
        "explicit_coverage": event_coverage_codes(event) is not None,
    }


def event_in_scope(event: dict[str, Any], code: str) -> bool:
    key = str(code or "").strip().casefold()
    return bool(key) and any(str(item).strip().casefold() == key for item in event_scope_codes(event))


def event_station_refs(event: dict[str, Any]) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    for code in event_scope_codes(event):
        station = station_by_code(code)
        if station:
            refs.append(_public(station))
        else:
            refs.append({"code": code, "name": "", "sea_area": "", "jurisdiction": ""})
    return refs
