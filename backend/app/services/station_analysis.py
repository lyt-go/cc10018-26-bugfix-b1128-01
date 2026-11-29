"""站点分析：按站号归属采集观测，按海域独立关联赤潮与区域证据。

一次分析会固化一份“站点分析回执”（receipt）：

* ``observations``：明确归属到本站号的个体观测，逐条带模块、记录号和归属依据；
* ``low_oxygen``：同一份已核实站点范围内的低氧计数与样本列表；
* ``red_tide_evidence``：按事件实际覆盖范围关联的赤潮证据，标明是站内覆盖
  还是全海域关联；
* ``chain`` 里 ``scope: "sea_area"`` 的节点：生物多样性、评价报告、污染排查等
  区域级证据，只按海域关联，不能冒充任何站点的个体观测。

回执一旦生成就保留当时的站点范围、事件范围和海域，供赤潮详情回查“原事件
与当时海域”；后续范围更正不会改写历史回执。
"""
from __future__ import annotations

import itertools
from datetime import datetime, timezone
from typing import Any

from app.services.runtime_lock import DOMAIN_LOCK
from app.services.station_registry import (
    STATION_FIELD_BY_MODULE,
    all_stations,
    event_scope_codes,
    event_scope_info,
    event_scope_version,
    event_station_refs,
    infer_sea_area,
    same_sea_area,
    station_by_code,
    resolve_station,
)
from app.store import store

LOW_OXYGEN_THRESHOLD = 4.0

MODULE_NAMES = {
    "water_quality": "水质监测",
    "nutrient_monitor": "营养盐监测",
    "plankton_survey": "浮游生物调查",
    "benthos_survey": "底栖生物调查",
    "sediment_analysis": "沉积物分析",
    "meteorological_obs": "海气观测",
    "current_measure": "海流测量",
    "equipment_deploy": "设备部署",
    "red_tide_alert": "赤潮预警",
    "biodiversity_index": "生物多样性评估",
    "pollution_source": "污染源排查",
    "assessment_report": "评价报告",
}

RECEIPT_DATA_FIELDS: dict[str, list[str]] = {
    "water_quality": ["水温读数", "盐度读数", "溶解氧", "pH值", "浊度"],
    "nutrient_monitor": ["硝酸盐浓度", "磷酸盐浓度", "硅酸盐浓度", "氨氮浓度", "采样深度"],
    "plankton_survey": ["网具型号", "采样深度", "优势物种", "个体密度"],
    "benthos_survey": ["底质类型", "采样工具", "物种组成", "生物量"],
    "sediment_analysis": ["采样深度", "粒度组成", "有机碳含量", "重金属指标"],
    "meteorological_obs": ["风速读数", "风向数据", "气温读数", "气压读数"],
    "current_measure": ["流速数据", "流向数据", "测量层次", "测量方法"],
    "equipment_deploy": ["设备编号", "设备类型", "部署深度", "设备状态"],
}

_receipt_seq = itertools.count(1)
_receipts: dict[str, dict[str, Any]] = {}


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (ValueError, TypeError):
        return 0.0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _public_station(station: dict[str, Any] | None) -> dict[str, Any] | None:
    if station is None:
        return None
    return {
        "code": station["code"],
        "name": station["name"],
        "sea_area": station["sea_area"],
        "jurisdiction": station["jurisdiction"],
        "parent_code": station["parent_code"],
        "station_type": station["station_type"],
    }


def _row_owner(row: dict[str, Any], module: str) -> dict[str, Any]:
    """返回一条记录的归属解析；只认站号/站名/曾用名/简称的精确匹配。"""
    field = STATION_FIELD_BY_MODULE.get(module, "")
    value = str(row.get(field) or "").strip() if field else ""
    resolution = resolve_station(value) if value else {
        "status": "unknown", "query": "", "matched_by": None,
        "station": None, "candidates": [], "suggestions": [],
    }
    return {"field": field, "value": value, "resolution": resolution}


def _station_observations(station: dict[str, Any]) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]]]:
    """按站号收集全部个体观测。

    返回 ``(按模块分组的观测, 待核记录, 未登记站点值摘要)``。简称被多个站共用
    时记录进入待核，不会被任意一个站静默认领；只写了旧站名的记录会按曾用名
    精确归到当前站号。
    """
    code = str(station["code"] or "").strip().casefold()
    by_module: dict[str, list[dict[str, Any]]] = {}
    pending: list[dict[str, Any]] = []
    unregistered: dict[str, int] = {}

    for module, field in STATION_FIELD_BY_MODULE.items():
        for row in store.rows(module):
            owner = _row_owner(row, module)
            value = owner["value"]
            resolution = owner["resolution"]
            if not value:
                continue
            if resolution["status"] == "resolved":
                resolved_code = str((resolution["station"] or {}).get("code") or "").casefold()
                if resolved_code and resolved_code == code:
                    data_keys = RECEIPT_DATA_FIELDS.get(module, [])
                    by_module.setdefault(module, []).append({
                        "module": module,
                        "module_name": MODULE_NAMES.get(module, module),
                        "record_id": row.get("id"),
                        "status": row.get("status"),
                        "station_value": value,
                        "station_code": resolution["station"]["code"],
                        "station_name": resolution["station"]["name"],
                        "matched_by": resolution["matched_by"],
                        "scope": "station",
                        "data": {key: row.get(key) for key in data_keys},
                    })
            elif resolution["status"] == "ambiguous":
                pending.append({
                    "module": module,
                    "module_name": MODULE_NAMES.get(module, module),
                    "record_id": row.get("id"),
                    "station_value": value,
                    "reason": "简称被多个站点共用，归属待核",
                    "candidates": [
                        {"code": item.get("code"), "name": item.get("name")}
                        for item in resolution.get("candidates", [])
                    ],
                })
            else:
                # 只提示同海域里未登记的站点值；跨海域的值与本次站点分析无关。
                if same_sea_area(station["sea_area"], infer_sea_area(value)):
                    unregistered[value] = unregistered.get(value, 0) + 1

    return by_module, pending, [
        {"station_value": value, "record_count": count, "reason": "站点名未登记，未按前缀套用到本站"}
        for value, count in sorted(unregistered.items())
    ]


def _red_tide_evidence(station: dict[str, Any]) -> list[dict[str, Any]]:
    """赤潮证据按事件覆盖范围/所属海域独立关联，绝不混入站点个体观测。"""
    code = str(station["code"] or "").strip().casefold()
    evidence: list[dict[str, Any]] = []
    for event in store.rows("red_tide_alert"):
        scope_codes = event_scope_codes(event)
        explicit = "覆盖站号" in event or "影响站号" in event or "涉及站号" in event
        in_scope = any(str(item).strip().casefold() == code for item in scope_codes)
        sea_area = str(event.get("发生海域") or event.get("海域") or "")
        area_match = same_sea_area(station["sea_area"], sea_area)
        if explicit:
            if not in_scope:
                continue
            association = "event_coverage"
        else:
            if not area_match:
                continue
            association = "sea_area_wide"
        evidence.append({
            "event_id": event.get("id"),
            "association": association,
            "sea_area_at_analysis": sea_area,
            "event_status_at_analysis": event.get("status"),
            "scope_codes_at_analysis": list(scope_codes),
            "scope_version_at_analysis": event_scope_version(event),
            "event_coverage_explicit": "覆盖站号" in event or "影响站号" in event or "涉及站号" in event,
            "actual_jurisdiction_at_analysis": event_scope_info(event)["actual_jurisdiction"],
            "event_status": event.get("status"),
            "species": event.get("优势藻种"),
            "density": event.get("藻密度"),
            "affected_area": event.get("影响面积"),
            "discovered_on": event.get("发现日期"),
            "active": event.get("status") in ("持续中", "已上报"),
            "event_snapshot": {
                key: event.get(key)
                for key in ("id", "发生海域", "优势藻种", "藻密度", "影响面积", "持续天数", "发现日期", "status")
            },
        })
    return evidence


def _area_rows(module: str, field: str, station: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in store.rows(module):
        area = str(row.get(field) or "")
        if same_sea_area(station["sea_area"], area):
            rows.append(row)
    return rows


def _issues_for_water(row: dict[str, Any], alerts: list[str]) -> list[str]:
    ph = _safe_float(row.get("pH值"))
    do_val = _safe_float(row.get("溶解氧"))
    turbidity = _safe_float(row.get("浊度"))
    issues: list[str] = []
    if ph < 6.5 or ph > 8.5:
        issues.append(f"pH值{ph}超出正常范围[6.5,8.5]")
        alerts.append(f"水质异常(pH={ph})")
    if do_val < LOW_OXYGEN_THRESHOLD:
        issues.append(f"溶解氧{do_val}mg/L低于4.0mg/L阈值")
        alerts.append(f"低氧预警(DO={do_val})")
    if turbidity > 25.0:
        issues.append(f"浊度{turbidity}NTU超过25NTU阈值")
    return issues


def _nutrient_issues(row: dict[str, Any], alerts: list[str]) -> tuple[list[str], str]:
    nitrate = _safe_float(row.get("硝酸盐浓度"))
    phosphate = _safe_float(row.get("磷酸盐浓度"))
    ammonia = _safe_float(row.get("氨氮浓度"))
    issues: list[str] = []
    if nitrate > 0.5:
        issues.append(f"硝酸盐{nitrate}mg/L超过0.5mg/L富营养化阈值")
        alerts.append(f"营养盐超标(硝酸盐={nitrate})")
    if phosphate > 0.03:
        issues.append(f"磷酸盐{phosphate}mg/L超过0.03mg/L阈值")
        alerts.append(f"营养盐超标(磷酸盐={phosphate})")
    if ammonia > 0.1:
        issues.append(f"氨氮{ammonia}mg/L超过0.1mg/L阈值")
    return issues, "高" if (nitrate > 0.5 or phosphate > 0.03) else "低"


def _chain_from_data(
    station: dict[str, Any],
    observations: dict[str, list[dict[str, Any]]],
    red_tide_evidence: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    chain: list[dict[str, Any]] = []
    alerts: list[str] = []

    for obs in observations.get("water_quality", []):
        issues = _issues_for_water(obs["data"], alerts)
        chain.append({
            "module": "water_quality", "name": "水质监测", "record_id": obs["record_id"],
            "status": obs["status"], "data": obs["data"], "issues": issues,
            "scope": "station", "station_code": obs["station_code"],
        })

    for obs in observations.get("nutrient_monitor", []):
        issues, risk = _nutrient_issues(obs["data"], alerts)
        chain.append({
            "module": "nutrient_monitor", "name": "营养盐监测", "record_id": obs["record_id"],
            "status": obs["status"], "data": obs["data"], "issues": issues,
            "eutrophication_risk": risk, "scope": "station", "station_code": obs["station_code"],
        })

    for item in red_tide_evidence:
        chain.append({
            "module": "red_tide_alert", "name": "赤潮预警", "record_id": item["event_id"],
            "status": item["event_status_at_analysis"],
            "data": {k: item["event_snapshot"].get(k) for k in ["发生海域", "优势藻种", "藻密度", "影响面积", "持续天数"]},
            "active": item["active"],
            "scope": "sea_area",
            "association": item["association"],
            "event_scope": item["scope_codes_at_analysis"],
            "scope_version": item["scope_version_at_analysis"],
            "sea_area_at_analysis": item["sea_area_at_analysis"],
            "issues": [],
        })
        if item["active"]:
            alerts.append(f"赤潮预警({item['species']},{item['sea_area_at_analysis']})")

    for row in _area_rows("biodiversity_index", "评估区域", station):
        shannon = _safe_float(row.get("Shannon指数"))
        simpson = _safe_float(row.get("Simpson指数"))
        issues: list[str] = []
        if shannon < 2.0:
            issues.append(f"Shannon指数{shannon}<2.0，生物多样性偏低")
            alerts.append(f"生物多样性偏低(Shannon={shannon})")
        if simpson > 0.3:
            issues.append(f"Simpson指数{simpson}>0.3，优势种过于集中")
        chain.append({
            "module": "biodiversity_index", "name": "生物多样性评估", "record_id": row.get("id"),
            "status": row.get("status"),
            "data": {k: row.get(k) for k in ["Shannon指数", "Simpson指数", "物种丰富度", "均匀度指数"]},
            "issues": issues, "scope": "sea_area",
        })

    for obs in observations.get("sediment_analysis", []):
        oc = _safe_float(obs["data"].get("有机碳含量"))
        issues = [f"有机碳含量{oc}%超过3.0%阈值"] if oc > 3.0 else []
        chain.append({
            "module": "sediment_analysis", "name": "沉积物分析", "record_id": obs["record_id"],
            "status": obs["status"], "data": obs["data"], "issues": issues,
            "scope": "station", "station_code": obs["station_code"],
        })

    for row in _area_rows("pollution_source", "排查区域", station):
        chain.append({
            "module": "pollution_source", "name": "污染源排查", "record_id": row.get("id"),
            "status": row.get("status"),
            "data": {k: row.get(k) for k in ["污染类型", "疑似来源", "污染程度"]},
            "issues": [f"{row.get('污染类型')}污染({row.get('污染程度')})"] if row.get("污染程度") in ("严重", "中等") else [],
            "scope": "sea_area",
        })

    for row in _area_rows("assessment_report", "评价海域", station):
        chain.append({
            "module": "assessment_report", "name": "评价报告", "record_id": row.get("id"),
            "status": row.get("status"),
            "data": {k: row.get(k) for k in ["报告标题", "监测周期", "评价海域", "环境等级", "主要结论"]},
            "issues": [], "scope": "sea_area",
        })

    return chain, alerts


def _low_oxygen(observations: dict[str, list[dict[str, Any]]], station: dict[str, Any]) -> dict[str, Any]:
    samples: list[dict[str, Any]] = []
    for obs in observations.get("water_quality", []):
        do_val = _safe_float(obs["data"].get("溶解氧"))
        if do_val < LOW_OXYGEN_THRESHOLD:
            samples.append({
                "record_id": obs["record_id"],
                "station_code": obs["station_code"],
                "station_name": obs["station_name"],
                "溶解氧": obs["data"].get("溶解氧"),
                "监测时间": next(
                    (row.get("监测时间") for row in store.rows("water_quality") if row.get("id") == obs["record_id"]),
                    None,
                ),
            })
    return {
        "threshold": LOW_OXYGEN_THRESHOLD,
        "count": len(samples),
        "sample_record_ids": [item["record_id"] for item in samples],
        "samples": samples,
        "scope": {
            "station_code": station["code"],
            "station_name": station["name"],
            "verified_by": "站点编号精确归属",
        },
    }


def collect_station_data(value: Any) -> dict[str, Any]:
    """解析站点并采集一份一致的观测/证据快照。"""
    resolution = resolve_station(value)
    result: dict[str, Any] = {
        "resolution": resolution,
        "station": resolution.get("station"),
        "query": str(value or ""),
        "observations": {},
        "observations_flat": [],
        "pending_review": [],
        "unregistered_station_values": [],
        "red_tide_evidence": [],
        "low_oxygen": {
            "threshold": LOW_OXYGEN_THRESHOLD, "count": 0, "sample_record_ids": [],
            "samples": [], "scope": None,
        },
        "chain": [],
        "alerts": [],
        "warnings": [],
    }
    if resolution["status"] != "resolved":
        if resolution["status"] == "ambiguous":
            result["warnings"].append("输入的站点简称被多个站点共用，结果待核，未套用任何站点记录")
        else:
            result["warnings"].append("未找到该站号或站名的登记记录，未套用任何站点记录")
        return result

    station = resolution["station"]
    observations, pending, unregistered = _station_observations(station)
    evidence = _red_tide_evidence(station)
    low_oxygen = _low_oxygen(observations, station)
    chain, alerts = _chain_from_data(station, observations, evidence)

    result.update({
        "observations": observations,
        "observations_flat": [item for items in observations.values() for item in items],
        "pending_review": pending,
        "unregistered_station_values": unregistered,
        "red_tide_evidence": evidence,
        "low_oxygen": low_oxygen,
        "chain": chain,
        "alerts": alerts,
    })
    if pending:
        result["warnings"].append(f"{len(pending)} 条记录使用了被多个站点共用的简称，归属待核，未计入本站")
    if unregistered:
        result["warnings"].append(
            f"{sum(item['record_count'] for item in unregistered)} 条记录的站点名未登记，未按前缀套用到本站"
        )
    return result


def build_receipt(station_value: Any, persist: bool = True) -> dict[str, Any]:
    """生成站点分析回执；默认固化到内存供赤潮详情回查。"""
    with DOMAIN_LOCK:
        data = collect_station_data(station_value)
        station = data["station"]
        receipt_id = f"RCPT-{next(_receipt_seq):04d}"
        receipt: dict[str, Any] = {
            "receipt_id": receipt_id,
            "created_at": _now(),
            "query": data["query"],
            "station_resolution": data["resolution"],
            "station": _public_station(station),
            "sea_area": station["sea_area"] if station else "",
            "jurisdiction": station["jurisdiction"] if station else "",
            "observations": data["observations_flat"],
            "observations_by_module": data["observations"],
            "pending_review": data["pending_review"],
            "unregistered_station_values": data["unregistered_station_values"],
            "low_oxygen": data["low_oxygen"],
            "red_tide_evidence": data["red_tide_evidence"],
            "alerts": list(data["alerts"]),
            "alert_count": len(data["alerts"]),
            "chain": data["chain"],
            "warnings": list(data["warnings"]),
            "summary_severity": _severity(data),
        }
        if station:
            receipt["attribution"] = {
                "station_code": station["code"],
                "station_name": station["name"],
                "sea_area": station["sea_area"],
                "observation_count": len(data["observations_flat"]),
                "observation_record_ids": [
                    f"{item['module']}:{item['record_id']}" for item in data["observations_flat"]
                ],
                "red_tide_evidence_count": len(data["red_tide_evidence"]),
                "sea_area_wide_red_tide_event_ids": [
                    item["event_id"] for item in data["red_tide_evidence"]
                    if item["association"] == "sea_area_wide"
                ],
                "event_coverage_red_tide_event_ids": [
                    item["event_id"] for item in data["red_tide_evidence"]
                    if item["association"] == "event_coverage"
                ],
            }
        if persist:
            _receipts[receipt_id] = receipt
        return receipt


def _severity(data: dict[str, Any]) -> str:
    alerts = data["alerts"]
    if len(alerts) >= 3:
        return "严重"
    if alerts:
        return "关注"
    if any(node.get("eutrophication_risk") == "高" for node in data["chain"]):
        return "关注"
    return "正常"


def get_receipt(receipt_id: str) -> dict[str, Any] | None:
    return _receipts.get(str(receipt_id or "").strip())


def station_health(value: Any) -> dict[str, Any]:
    """健康度与列表共用同一份已核实站点范围，不再各自做前缀匹配。"""
    with DOMAIN_LOCK:
        data = collect_station_data(value)
    station = data["station"]
    resolution = data["resolution"]
    if station is None:
        return {
            "station": str(value or ""),
            "station_resolution": resolution,
            "scores": {"water_quality": 100, "nutrient": 100, "biodiversity": 100, "red_tide_risk": 0},
            "overall_health": 100.0,
            "status": "健康",
            "red_tide_active": False,
            "low_oxygen_count": 0,
            "has_station_records": False,
            "scope": None,
            "warnings": data["warnings"],
        }

    observations = data["observations"]
    water_rows = observations.get("water_quality", [])
    nutrient_rows = observations.get("nutrient_monitor", [])
    bio_rows = _area_rows("biodiversity_index", "评估区域", station)

    scores = {"water_quality": 100, "nutrient": 100, "biodiversity": 100, "red_tide_risk": 0}
    low_oxygen_count = 0
    for obs in water_rows:
        ph = _safe_float(obs["data"].get("pH值"))
        do_val = _safe_float(obs["data"].get("溶解氧"))
        if ph < 6.5 or ph > 8.5:
            scores["water_quality"] -= 20
        if do_val < LOW_OXYGEN_THRESHOLD:
            scores["water_quality"] -= 25
            low_oxygen_count += 1
    for obs in nutrient_rows:
        if _safe_float(obs["data"].get("硝酸盐浓度")) > 0.5:
            scores["nutrient"] -= 25
        if _safe_float(obs["data"].get("磷酸盐浓度")) > 0.03:
            scores["nutrient"] -= 25
    for row in bio_rows:
        if _safe_float(row.get("Shannon指数")) < 2.0:
            scores["biodiversity"] -= 30

    total_score = sum(scores.values()) / len(scores)
    return {
        "station": str(value or station["name"]),
        "station_resolution": resolution,
        "scope": _public_station(station),
        "scores": scores,
        "overall_health": round(total_score, 1),
        "status": "健康" if total_score >= 80 else ("一般" if total_score >= 60 else "需要关注"),
        "red_tide_active": any(item["active"] for item in data["red_tide_evidence"]),
        "low_oxygen_count": low_oxygen_count,
        "low_oxygen": data["low_oxygen"],
        "has_station_records": bool(data["observations_flat"]),
        "observation_count": len(data["observations_flat"]),
        "warnings": data["warnings"],
    }


def station_records(value: Any, module: str | None = None) -> dict[str, Any]:
    """跨模块站点记录查询：按站号精确过滤，并列出待核与未登记值。"""
    with DOMAIN_LOCK:
        data = collect_station_data(value)
    observations = data["observations"]
    if module:
        observations = {module: observations.get(module, [])}
    empty_low_oxygen = {
        "threshold": LOW_OXYGEN_THRESHOLD, "count": 0, "sample_record_ids": [],
        "samples": [], "scope": data["low_oxygen"].get("scope"),
    }
    return {
        "query": str(value or ""),
        "station_resolution": data["resolution"],
        "station": _public_station(data["station"]),
        "observations_by_module": observations,
        "observations": [item for items in observations.values() for item in items],
        "pending_review": [
            item for item in data["pending_review"] if not module or item["module"] == module
        ],
        "unregistered_station_values": data["unregistered_station_values"],
        # 低氧只来自水质观测；按其他模块过滤时不带出水质样本。
        "low_oxygen": data["low_oxygen"] if module in (None, "water_quality") else empty_low_oxygen,
        "warnings": data["warnings"],
    }


def stations_for_area(sea_area: str) -> list[dict[str, Any]]:
    return [_public_station(station) for station in all_stations() if same_sea_area(station["sea_area"], sea_area)]


def event_reference(event_id: int) -> dict[str, Any] | None:
    """给赤潮详情用的当前事件与当前范围。"""
    for row in store.rows("red_tide_alert"):
        if int(row.get("id", 0)) == int(event_id):
            info = event_scope_info(row)
            return {
                "event_id": row.get("id"),
                "event": dict(row),
                "sea_area": str(row.get("发生海域") or ""),
                "scope": info,
                "stations": event_station_refs(row),
            }
    return None


# 供 recheck_service 复用，避免循环导入。
__all__ = [
    "build_receipt", "get_receipt", "collect_station_data", "station_health",
    "station_records", "event_reference", "stations_for_area", "LOW_OXYGEN_THRESHOLD",
]
