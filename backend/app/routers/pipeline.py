"""跨模块数据流分析：站点归属、分析回执、赤潮详情与现场复查。

所有按站点追溯的环节都走 ``station_analysis`` 的已核实站点范围：
列表、低氧样本、健康度面板共享同一份站号归属，不再按站名前缀模糊匹配。
赤潮与区域级证据单独按事件覆盖范围/所属海域关联，不会混入个体观测。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query

from app.services import recheck_service
from app.services.recheck_service import RecheckConflict
from app.services.station_analysis import (
    RECEIPT_DATA_FIELDS,
    build_receipt,
    get_receipt,
    station_health,
    station_records,
)
from app.services.station_registry import resolve_station, split_names, station_by_code

router = APIRouter(prefix="/api/pipeline", tags=["跨模块数据流"])


def _analysis_payload(receipt: dict[str, Any]) -> dict[str, Any]:
    chain = receipt.get("chain") or []
    return {
        "station": receipt.get("query"),
        "receipt_id": receipt.get("receipt_id"),
        "receipt": receipt,
        "station_resolution": receipt.get("station_resolution"),
        "attribution": receipt.get("attribution"),
        "observations": receipt.get("observations"),
        "observations_by_module": receipt.get("observations_by_module"),
        "pending_review": receipt.get("pending_review"),
        "unregistered_station_values": receipt.get("unregistered_station_values"),
        "low_oxygen": receipt.get("low_oxygen"),
        "red_tide_evidence": receipt.get("red_tide_evidence"),
        "chain": chain,
        "alerts": receipt.get("alerts") or [],
        "alert_count": receipt.get("alert_count") or 0,
        "summary_severity": receipt.get("summary_severity") or "正常",
        "total_modules_analyzed": len({node["module"] for node in chain}),
        "warnings": receipt.get("warnings") or [],
        "sea_area": receipt.get("sea_area"),
    }


@router.get("/analysis-chain")
def analysis_chain(station: str = Query(..., description="监测站点站号或站名")) -> dict[str, Any]:
    """从站点出发追溯：水质→营养盐→赤潮→生物多样性→评价报告。

    返回的 ``receipt_id`` 是本次分析的站点分析回执，后续赤潮详情用它回查
    原事件与当时海域；``attribution`` 说明哪些观测属于本站号、哪些赤潮证据
    来自全海域关联。
    """
    return _analysis_payload(build_receipt(station))


@router.get("/station-analysis")
def station_analysis(station: str = Query(..., description="监测站点站号或站名")) -> dict[str, Any]:
    """生成站点分析回执（与 analysis-chain 同源，突出回执本身）。"""
    receipt = build_receipt(station)
    return {"receipt": receipt, **_analysis_payload(receipt)}


@router.get("/receipts/{receipt_id}")
def receipt_detail(receipt_id: str) -> dict[str, Any]:
    receipt = get_receipt(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"站点分析回执 {receipt_id} 不存在")
    return receipt


@router.get("/station-records")
def station_record_list(
    station: str = Query(..., description="监测站点站号或站名"),
    module: str | None = Query(default=None, description="只看某个模块"),
) -> dict[str, Any]:
    """按站号过滤跨模块记录；输入不明站名时返回空集与待核清单，不套用全部记录。"""
    if module and module not in RECEIPT_DATA_FIELDS:
        raise HTTPException(status_code=400, detail=f"模块 {module} 没有站点级湿化学记录")
    return station_records(station, module)


@router.get("/station-health")
def station_health_summary(station: str = Query(..., description="监测站点站号或站名")) -> dict[str, Any]:
    """站点健康度：与站点分析共用同一份已核实站点范围。"""
    return station_health(station)


def _normalize_codes(value: Any) -> list[str]:
    """站号列表兼容 \`\`["BH-001", "BH-006"]\`\` 与 \`\`"BH-001、BH-006"\`\`。"""
    if value is None:
        return []
    if isinstance(value, str):
        return split_names(value)
    return [str(item) for item in value]


def _validate_scope_codes(codes: list[str]) -> list[str]:
    cleaned: list[str] = []
    for code in codes:
        station = station_by_code(code)
        if station is None:
            raise HTTPException(status_code=400, detail=f"未知站号：{code}")
        if station["code"] not in cleaned:
            cleaned.append(station["code"])
    return cleaned


@router.get("/red-tide/{event_id}")
def red_tide_detail(
    event_id: int,
    receipt_id: str | None = Query(default=None, description="站点分析回执编号"),
    report_id: str | None = Query(default=None, alias="report_id"),
) -> dict[str, Any]:
    """赤潮预警详情：用站点分析回执回查原事件与当时海域，并给出受理状态。"""
    context = recheck_service.event_recheck_context(event_id, report_id=receipt_id or report_id)
    if context is None:
        raise HTTPException(status_code=404, detail=f"赤潮事件 {event_id} 不存在")
    return context


def _recheck_payload(
    *,
    event_id: int,
    report_id: str | None,
    station: str | None,
    actor: str | None,
    jurisdiction: str | None,
    note: str,
) -> dict[str, Any]:
    if not report_id:
        raise HTTPException(status_code=400, detail="发起现场复查需要站点分析回执编号 report_id")
    if not actor:
        actor = "值班员"
    try:
        return recheck_service.create_recheck(
            event_id=event_id,
            report_id=report_id,
            actor=actor,
            station=station,
            request_jurisdiction=jurisdiction,
            note=note,
        )
    except RecheckConflict as error:
        detail: dict[str, Any] = {"message": str(error)}
        detail.update(error.payload)
        raise HTTPException(status_code=409, detail=detail) from error


@router.post("/red-tide/{event_id}/rechecks")
def create_red_tide_recheck(
    event_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """从赤潮详情发起现场复查，按事件与辖区受理。"""
    return _recheck_payload(
        event_id=event_id,
        report_id=payload.get("report_id") or payload.get("receipt_id"),
        station=payload.get("station"),
        actor=payload.get("actor"),
        jurisdiction=payload.get("jurisdiction") or payload.get("request_jurisdiction"),
        note=str(payload.get("note") or ""),
    )


@router.post("/rechecks")
def create_recheck(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    event_id = payload.get("event_id")
    if event_id is None:
        raise HTTPException(status_code=400, detail="缺少赤潮事件 event_id")
    try:
        event_id = int(event_id)
    except (TypeError, ValueError) as error:
        raise HTTPException(status_code=400, detail="赤潮事件 event_id 必须是整数") from error
    return _recheck_payload(
        event_id=event_id,
        report_id=payload.get("report_id") or payload.get("receipt_id"),
        station=payload.get("station"),
        actor=payload.get("actor"),
        jurisdiction=payload.get("jurisdiction") or payload.get("request_jurisdiction"),
        note=str(payload.get("note") or ""),
    )


@router.get("/rechecks")
def list_rechecks(
    event_id: int | None = Query(default=None),
    report_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    records = recheck_service.list_rechecks(event_id=event_id, report_id=report_id, status=status)
    active = [r for r in records if r.get("status") in recheck_service.ACTIVE_STATUSES]
    return {
        "items": records,
        "total": len(records),
        "active": active,
        "active_count": len(active),
    }


@router.get("/rechecks/{recheck_id}")
def recheck_detail(recheck_id: str) -> dict[str, Any]:
    record = recheck_service.get_recheck(recheck_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"现场复查申请 {recheck_id} 不存在")
    return record


@router.post("/rechecks/{recheck_id}/accept")
def accept_recheck(
    recheck_id: str,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """在指定辖区试办理；同一事件只允许一个有效受理。"""
    jurisdiction = payload.get("jurisdiction") or payload.get("辖区")
    if not jurisdiction:
        raise HTTPException(status_code=400, detail="缺少受理辖区 jurisdiction")
    try:
        return recheck_service.accept_recheck(
            recheck_id,
            jurisdiction=str(jurisdiction),
            actor=str(payload.get("actor") or "值班员"),
            note=str(payload.get("note") or ""),
        )
    except RecheckConflict as error:
        detail: dict[str, Any] = {"message": str(error)}
        detail.update(error.payload)
        raise HTTPException(status_code=409, detail=detail) from error


@router.post("/rechecks/{recheck_id}/handover")
def handover_recheck(
    recheck_id: str,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """范围更正后交接已受理的原申请。"""
    target = payload.get("to_jurisdiction") or payload.get("jurisdiction")
    if not target:
        raise HTTPException(status_code=400, detail="缺少交接目标辖区 to_jurisdiction")
    try:
        return recheck_service.handover_recheck(
            recheck_id,
            to_jurisdiction=str(target),
            actor=str(payload.get("actor") or "值班员"),
            note=str(payload.get("note") or ""),
        )
    except RecheckConflict as error:
        detail: dict[str, Any] = {"message": str(error)}
        detail.update(error.payload)
        raise HTTPException(status_code=409, detail=detail) from error


@router.post("/red-tide/{event_id}/scope-update")
def update_red_tide_scope(
    event_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """范围更正：更新事件覆盖站号并重新判定未受理申请。"""
    coverage = payload.get("coverage_codes", payload.get("覆盖站号"))
    add_codes = payload.get("add_codes") or []
    remove_codes = payload.get("remove_codes")
    if remove_codes is None and payload.get("remove_code"):
        remove_codes = [payload["remove_code"]]
    try:
        coverage = _validate_scope_codes(_normalize_codes(coverage)) if coverage is not None else None
        add_codes = _validate_scope_codes(_normalize_codes(add_codes))
        remove_codes = _validate_scope_codes(_normalize_codes(remove_codes))
    except HTTPException:
        raise
    except (TypeError, ValueError) as error:
        raise HTTPException(status_code=400, detail="站号列表格式不正确") from error
    try:
        return recheck_service.apply_scope_update(
            event_id,
            coverage_codes=coverage,
            sea_area=payload.get("sea_area"),
            jurisdiction=payload.get("jurisdiction") or payload.get("实际辖区"),
            remove_codes=remove_codes,
            add_codes=add_codes,
            reason=str(payload.get("reason") or ""),
            actor=str(payload.get("actor") or "值班员"),
        )
    except RecheckConflict as error:
        detail: dict[str, Any] = {"message": str(error)}
        detail.update(error.payload)
        raise HTTPException(status_code=409, detail=detail) from error


@router.get("/recheck-actions")
def recheck_actions(event_id: int | None = Query(default=None)) -> dict[str, Any]:
    """受理/改派/交接的处置轨迹，供值班员核对是否已经受理。"""
    actions = recheck_service.recheck_actions()
    if event_id is not None:
        actions = [item for item in actions if int(item.get("event_id", -1)) == int(event_id)]
    return {"items": actions, "total": len(actions)}


@router.get("/station-name-check")
def station_name_check(name: str = Query(...)) -> dict[str, Any]:
    """站名归属核对：明确回执哪些名字能唯一解析，哪些简称多站共用待核。"""
    return resolve_station(name)


@router.get("/module-dependencies")
def module_dependencies() -> dict[str, Any]:
    """返回模块间数据依赖关系图，供前端展示跨模块交互。"""
    dependencies = [
        {"source": "water_quality", "target": "nutrient_monitor", "relation": "水质数据→营养盐分析", "artifact": "监测站点"},
        {"source": "nutrient_monitor", "target": "red_tide_alert", "relation": "营养盐超标→赤潮预警", "artifact": "海域"},
        {"source": "water_quality", "target": "red_tide_alert", "relation": "水质恶化→赤潮形成", "artifact": "海域"},
        {"source": "plankton_survey", "target": "biodiversity_index", "relation": "浮游生物数据→多样性计算", "artifact": "物种丰度"},
        {"source": "benthos_survey", "target": "biodiversity_index", "relation": "底栖生物数据→多样性计算", "artifact": "物种丰度"},
        {"source": "biodiversity_index", "target": "assessment_report", "relation": "多样性评估→环境评价", "artifact": "评估区域"},
        {"source": "water_quality", "target": "assessment_report", "relation": "水质数据→环境评价", "artifact": "监测站点"},
        {"source": "sediment_analysis", "target": "assessment_report", "relation": "沉积物分析→环境评价", "artifact": "采样站点"},
        {"source": "pollution_source", "target": "assessment_report", "relation": "污染排查→环境评价", "artifact": "排查区域"},
        {"source": "equipment_deploy", "target": "data_calibration", "relation": "设备部署→仪器校准", "artifact": "仪器编号"},
        {"source": "meteorological_obs", "target": "model_simulation", "relation": "气象数据→模型输入", "artifact": "观测站点"},
        {"source": "current_measure", "target": "model_simulation", "relation": "海流数据→模型输入", "artifact": "测量站点"},
        {"source": "research_voyage", "target": "model_simulation", "relation": "航次数据→模型验证", "artifact": "调查海域"},
        {"source": "station_register", "target": "water_quality", "relation": "站点登记→水质监测", "artifact": "站点编号"},
        {"source": "station_register", "target": "equipment_deploy", "relation": "站点登记→设备部署", "artifact": "站点编号"},
        {"source": "habitat_map", "target": "assessment_report", "relation": "栖息地制图→环境评价", "artifact": "覆盖海域"},
        {"source": "cooperation_unit", "target": "research_voyage", "relation": "协作单位→调查航次", "artifact": "联系人"},
        {"source": "research_voyage", "target": "assessment_report", "relation": "航次数据→评价报告编制", "artifact": "调查海域"},
    ]
    return {"dependencies": dependencies, "chain_description": "海洋环境监测数据分析系统跨模块数据流"}


# 兼容旧调用：某些调用方会把赤潮详情参数放在 /red-tide-alert/{id}。
@router.get("/red-tide-alert/{event_id}")
def red_tide_detail_alias(event_id: int, receipt_id: str | None = Query(default=None)) -> dict[str, Any]:
    return red_tide_detail(event_id, receipt_id=receipt_id)


__all__ = ["router"]
