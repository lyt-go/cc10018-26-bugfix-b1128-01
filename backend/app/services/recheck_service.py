"""现场复查：从赤潮详情发起，按事件与辖区受理，跨辖区自动转办。

关键约束：

* 申请绑定发起时的 **事件 + 范围版本 + 发起站号**，受理时再按事件 **当前**
  范围与实际辖区判定，避免用陈旧范围抢占受理名额；
* 同一个事件同一时间只允许一个有效受理（``accepted`` / ``handover``）；
* 范围更正只影响之后的判定：已受理的原申请仍可交接，尚未受理的跨界申请
  转成 ``reassigned``，必须由实际辖区接办；
* 每次创建、改派、受理、交接都写入处置轨迹，值班员能确认这次复查到底受理
  了没有，还是应交实际辖区重新办理。
"""
from __future__ import annotations

import itertools
from datetime import datetime, timezone
from typing import Any

from app.services.runtime_lock import DOMAIN_LOCK
from app.services.station_registry import (
    event_scope_codes,
    event_scope_info,
    event_scope_version,
    station_by_code,
    resolve_station,
)
from app.store import store

ACTIVE_STATUSES = ("accepted", "handover")

_recheck_seq = itertools.count(1)
# 应答暂扣钩子：测试里可替换成阻塞函数，模拟第一次应答到达前的并发窗口。
response_gate: Any = None
_rechecks: dict[str, dict[str, Any]] = {}
_actions: list[dict[str, Any]] = []


class RecheckConflict(Exception):
    def __init__(self, message: str, payload: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.payload = payload or {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hold_response() -> None:
    """在写操作返回前留出并发窗口；默认不做任何事。"""
    if response_gate is not None:
        response_gate()


def reset_rechecks() -> None:
    """仅测试用：清空现场复查状态。"""
    global _recheck_seq
    _rechecks.clear()
    _actions.clear()
    _recheck_seq = itertools.count(1)
# 应答暂扣钩子：测试里可替换成阻塞函数，模拟第一次应答到达前的并发窗口。
response_gate: Any = None


def _event(event_id: int) -> dict[str, Any] | None:
    for row in store.rows("red_tide_alert"):
        if int(row.get("id", 0)) == int(event_id):
            return row
    return None


def _public_station(station: dict[str, Any] | None) -> dict[str, Any] | None:
    if not station:
        return None
    return {
        "code": station["code"],
        "name": station["name"],
        "sea_area": station["sea_area"],
        "jurisdiction": station["jurisdiction"],
    }


def _find_recheck(value: str) -> dict[str, Any] | None:
    key = str(value or "").strip()
    if key in _rechecks:
        return _rechecks[key]
    for item in _rechecks.values():
        if str(item.get("id")) == key:
            return item
    return None


def _event_jurisdiction(event: dict[str, Any]) -> str:
    """事件当前的实际受理辖区，只按事件范围推导，不采用申请方自报辖区。"""
    return event_scope_info(event)["actual_jurisdiction"]


def _in_scope(recheck: dict[str, Any], event: dict[str, Any]) -> bool:
    key = str(recheck["station_code"]).casefold()
    return any(str(code).casefold() == key for code in event_scope_codes(event))


def _jurisdiction_from_codes(event: dict[str, Any], codes: list[str]) -> str:
    for code in codes:
        station = station_by_code(code)
        if station and station["jurisdiction"]:
            return station["jurisdiction"]
    sea_area = str(event.get("发生海域") or "").strip()
    return f"{sea_area}辖区" if sea_area else ""


def _acceptance_summary(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "recheck_id": record.get("recheck_id"),
        "event_id": record.get("event_id"),
        "status": record.get("status"),
        "decision": record.get("decision"),
        "station_code": record.get("station_code"),
        "handling_jurisdiction": record.get("handling_jurisdiction"),
        "assigned_to": record.get("assigned_to"),
        "accepted": record.get("status") in ACTIVE_STATUSES,
        "accepted_by": record.get("accepted_by"),
        "superseded_by": record.get("superseded_by"),
        "handover_suggested_to": record.get("handover_suggested_to"),
        "message": record.get("message"),
        "updated_at": record.get("updated_at"),
    }


def _active_for_event(event_id: int, exclude: str | None = None) -> list[dict[str, Any]]:
    active: list[dict[str, Any]] = []
    for record in _rechecks.values():
        if int(record.get("event_id", 0)) != int(event_id):
            continue
        if exclude and record["recheck_id"] == exclude:
            continue
        if record.get("status") in ACTIVE_STATUSES:
            active.append(record)
    return active


def _log(recheck: dict[str, Any], action: str, detail: str) -> None:
    entry = {
        "recheck_id": recheck["recheck_id"],
        "event_id": recheck["event_id"],
        "action": action,
        "status": recheck["status"],
        "detail": detail,
        "at": _now(),
    }
    recheck["history"].append(entry)
    _actions.append(entry)


def _refresh_scope_snapshot(record: dict[str, Any], event: dict[str, Any]) -> None:
    record["scope_version_checked"] = event_scope_version(event)
    record["event_scope_at_check"] = list(event_scope_codes(event))
    record["current_jurisdiction"] = _event_jurisdiction(event)


def _reassess_pending(record: dict[str, Any], event: dict[str, Any]) -> None:
    """范围更正后重新判定尚未受理的申请（调用方必须持锁）。"""
    if record["status"] != "pending":
        return
    _refresh_scope_snapshot(record, event)
    current_jurisdiction = record["current_jurisdiction"]
    blockers = _active_for_event(event["id"], exclude=record["recheck_id"])

    if blockers:
        blocker = blockers[0]
        record["status"] = "superseded"
        record["decision"] = "superseded"
        record["superseded_by"] = blocker["recheck_id"]
        record["handling_jurisdiction"] = blocker.get("handling_jurisdiction") or current_jurisdiction
        record["message"] = f"事件已由 {blocker['recheck_id']} 受理，本次申请未获受理"
        _log(record, "superseded", record["message"])
        return

    if not _in_scope(record, event):
        record["status"] = "reassigned"
        record["decision"] = "reassigned"
        record["handling_jurisdiction"] = current_jurisdiction
        record["assigned_to"] = current_jurisdiction
        record["message"] = (
            f"范围更正后 {record['station_code']} 不在该事件范围内，"
            f"本次申请未受理，应交 {current_jurisdiction} 重新办理"
        )
        _log(record, "reassigned", record["message"])
        return

    if record["jurisdiction_at_request"] != current_jurisdiction:
        record["handling_jurisdiction"] = current_jurisdiction
        record["assigned_to"] = current_jurisdiction
        record["message"] = f"事件实际辖区为 {current_jurisdiction}，本次申请待该辖区受理"
        _log(record, "jurisdiction_changed", record["message"])


def create_recheck(
    *,
    event_id: int,
    report_id: str,
    actor: str,
    station: str | None = None,
    request_jurisdiction: str | None = None,
    note: str = "",
) -> dict[str, Any]:
    """从赤潮详情发起现场复查；只登记申请，不预先占用受理名额。"""
    from app.services.station_analysis import get_receipt

    with DOMAIN_LOCK:
        event = _event(event_id)
        if event is None:
            raise RecheckConflict(f"赤潮事件 {event_id} 不存在")
        scope_info = event_scope_info(event)

        station_info: dict[str, Any] | None = None
        if station:
            resolution = resolve_station(station)
            if resolution["status"] != "resolved":
                raise RecheckConflict(
                    f"发起站点「{station}」无法唯一确定，不能发起现场复查",
                    {"station_resolution": resolution},
                )
            station_info = resolution["station"]

        receipt = get_receipt(report_id)
        if receipt is None:
            raise RecheckConflict(f"站点分析回执 {report_id} 不存在")

        if station_info is None:
            receipt_station = receipt.get("station") or {}
            if receipt_station.get("code"):
                station_info = station_by_code(receipt_station["code"])
        if station_info is None:
            raise RecheckConflict("站点分析回执里没有可核实的发起站点")

        requested = str(request_jurisdiction or "").strip()
        if not requested:
            requested = station_info["jurisdiction"]
        if not requested:
            raise RecheckConflict("缺少发起辖区，无法按辖区登记申请")

        recheck_id = f"FH-{next(_recheck_seq):04d}"
        record: dict[str, Any] = {
            "recheck_id": recheck_id,
            "id": recheck_id,
            "event_id": event["id"],
            "event_snapshot": {
                key: event.get(key)
                for key in ("id", "发生海域", "优势藻种", "藻密度", "影响面积", "持续天数", "发现日期", "status")
            },
            "report_id": report_id,
            "receipt_id": report_id,
            "status": "pending",
            "decision": "pending",
            "station_code": station_info["code"],
            "station_name": station_info["name"],
            "jurisdiction_at_request": requested,
            "scope_version": event_scope_version(event),
            "scope_version_checked": event_scope_version(event),
            "event_scope_at_request": list(event_scope_codes(event)),
            "event_scope_at_check": list(event_scope_codes(event)),
            "sea_area_at_request": scope_info["sea_area"],
            "handling_jurisdiction": scope_info["actual_jurisdiction"],
            "assigned_to": scope_info["actual_jurisdiction"],
            "requested_by": actor,
            "note": note,
            "created_at": _now(),
            "updated_at": _now(),
            "history": [],
        }
        _rechecks[recheck_id] = record
        _log(record, "created", f"从回执 {report_id} 发起现场复查，申请辖区 {requested}")

        _refresh_scope_snapshot(record, event)
        record["in_scope_at_request"] = _in_scope(record, event)
        if record["in_scope_at_request"]:
            record["message"] = f"现场复查申请已登记，等待 {record['handling_jurisdiction']} 受理"
        else:
            # 发起时范围更正已经落地：直接转实际辖区，不占用受理名额。
            record["status"] = "reassigned"
            record["decision"] = "reassigned"
            record["handling_jurisdiction"] = record["current_jurisdiction"]
            record["assigned_to"] = record["current_jurisdiction"]
            record["message"] = (
                f"发起时 {station_info['code']} 已不在事件范围内，本次申请未受理，"
                f"应交 {record['current_jurisdiction']} 重新办理"
            )
            _log(record, "reassigned", record["message"])
        return record


def list_rechecks(
    event_id: int | None = None,
    report_id: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    records = list(_rechecks.values())
    if event_id is not None:
        records = [r for r in records if int(r["event_id"]) == int(event_id)]
    if report_id:
        key = str(report_id).strip()
        records = [r for r in records if r["report_id"] == key]
    if status:
        records = [r for r in records if r["status"] == status]
    return records


def get_recheck(recheck_id: str) -> dict[str, Any] | None:
    return _find_recheck(recheck_id)


def recheck_actions() -> list[dict[str, Any]]:
    return list(_actions)


def accept_recheck(recheck_id: str, *, jurisdiction: str, actor: str, note: str = "") -> dict[str, Any]:
    """在某个辖区试办理：事件范围内、辖区一致且无其他有效受理才成功。"""
    record = _accept_recheck_locked(recheck_id, jurisdiction=jurisdiction, actor=actor, note=note)
    # 状态已经落盘、锁已释放；暂扣应答不会让其他办理读到半成品。
    _hold_response()
    return record


def _accept_recheck_locked(recheck_id: str, *, jurisdiction: str, actor: str, note: str = "") -> dict[str, Any]:
    with DOMAIN_LOCK:
        record = _find_recheck(recheck_id)
        if record is None:
            raise RecheckConflict(f"现场复查申请 {recheck_id} 不存在")

        if record["status"] in ACTIVE_STATUSES:
            raise RecheckConflict(
                f"现场复查申请 {recheck_id} 已由 {record.get('accepted_by') or record.get('handling_jurisdiction')} 受理，不能重复受理",
                {"recheck": record, "active_recheck": _acceptance_summary(record)},
            )
        if record["status"] == "superseded":
            raise RecheckConflict(
                f"现场复查申请 {recheck_id} 未获受理，事件已由 {record.get('superseded_by')} 受理",
                {"recheck": record, "active_recheck": _acceptance_summary(record)},
            )

        event = _event(record["event_id"])
        if event is None:
            raise RecheckConflict("对应赤潮事件已不存在")

        _refresh_scope_snapshot(record, event)
        effective = _event_jurisdiction(event)
        requested_jurisdiction = str(jurisdiction or "").strip()

        if record["status"] == "reassigned":
            target = str(record.get("assigned_to") or effective)
            if requested_jurisdiction != target:
                raise RecheckConflict(
                    f"现场复查申请 {recheck_id} 未受理，应转 {target} 重新办理",
                    {"recheck": record, "expected_jurisdiction": target, "not_accepted": True},
                )
        else:
            if not _in_scope(record, event):
                record["status"] = "reassigned"
                record["decision"] = "reassigned"
                record["handling_jurisdiction"] = effective
                record["assigned_to"] = effective
                record["message"] = (
                    f"范围更正后 {record['station_code']} 不在该事件范围内，"
                    f"本次申请未受理，应交 {effective} 重新办理"
                )
                _log(record, "reassigned", record["message"])
                raise RecheckConflict(
                    record["message"],
                    {"recheck": record, "expected_jurisdiction": effective, "not_accepted": True},
                )
            if requested_jurisdiction != effective:
                record["handling_jurisdiction"] = effective
                record["assigned_to"] = effective
                record["message"] = f"该事件当前应由 {effective} 受理"
                raise RecheckConflict(
                    record["message"],
                    {"recheck": record, "expected_jurisdiction": effective},
                )

        blockers = _active_for_event(event["id"], exclude=record["recheck_id"])
        if blockers:
            blocker = blockers[0]
            if record["status"] == "pending":
                record["status"] = "superseded"
                record["decision"] = "superseded"
                record["superseded_by"] = blocker["recheck_id"]
                record["message"] = f"事件已由 {blocker['recheck_id']} 受理，本次申请未获受理"
                _log(record, "superseded", record["message"])
            raise RecheckConflict(
                f"事件已由 {blocker['recheck_id']} 受理，{recheck_id} 不能重复受理",
                {"recheck": record, "active_recheck": _acceptance_summary(blocker)},
            )

        took_over = record["status"] == "reassigned"
        record["status"] = "accepted"
        record["decision"] = "accepted"
        record["handling_jurisdiction"] = effective
        record["assigned_to"] = effective
        record["accepted_by"] = actor
        record["accepted_at"] = _now()
        record["updated_at"] = _now()
        record["message"] = (
            f"按事件与辖区受理，受理辖区 {effective}"
            + ("（接办转办申请）" if took_over else "")
        )
        _log(record, "accepted", record["message"])
        return record


def apply_scope_update(
    event_id: int,
    *,
    coverage_codes: list[str] | None = None,
    sea_area: str | None = None,
    jurisdiction: str | None = None,
    remove_codes: list[str] | None = None,
    add_codes: list[str] | None = None,
    reason: str = "",
    actor: str = "",
) -> dict[str, Any]:
    """范围更正：更新事件覆盖站号，并重新判定所有尚未受理的申请。"""
    with DOMAIN_LOCK:
        event = _event(event_id)
        if event is None:
            raise RecheckConflict(f"赤潮事件 {event_id} 不存在")

        if coverage_codes is None:
            coverage_codes = list(event_scope_codes(event))
        else:
            coverage_codes = list(coverage_codes)
        if add_codes:
            for code in add_codes:
                if code not in coverage_codes:
                    coverage_codes.append(code)
        if remove_codes:
            remove_keys = {str(code).strip().casefold() for code in remove_codes}
            coverage_codes = [
                code for code in coverage_codes if str(code).strip().casefold() not in remove_keys
            ]

        event["覆盖站号"] = coverage_codes
        event["范围版本"] = event_scope_version(event) + 1
        if sea_area is not None:
            event["发生海域"] = sea_area
        if jurisdiction:
            event["实际辖区"] = jurisdiction
        else:
            # 范围一变就按新的覆盖站号重算实际辖区，不能沿用旧辖区。
            event["实际辖区"] = _jurisdiction_from_codes(event, coverage_codes)
        event["辖区来源"] = "范围更正"
        event["范围更正说明"] = reason
        event["范围更正时间"] = _now()
        new_jurisdiction = str(event.get("实际辖区") or "")

        touched: list[dict[str, Any]] = []
        for record in _rechecks.values():
            if int(record["event_id"]) != int(event_id):
                continue
            if record["status"] == "pending":
                _reassess_pending(record, event)
                record["updated_at"] = _now()
            elif record["status"] in ACTIVE_STATUSES:
                _refresh_scope_snapshot(record, event)
                if not _in_scope(record, event):
                    record["handover_suggested_to"] = new_jurisdiction
                    record["message"] = (
                        f"原受理仍有效；范围更正后 {record['station_code']} 已不在事件范围内，"
                        f"可交接至 {new_jurisdiction}"
                    )
                    _log(record, "scope_changed", record["message"])
                record["updated_at"] = _now()
            touched.append(_acceptance_summary(record))

        return {
            "event_id": event["id"],
            "scope": event_scope_info(event),
            "scope_version": event_scope_version(event),
            "rechecks": touched,
            "active_recheck": next(
                (_acceptance_summary(r) for r in _active_for_event(event["id"])), None
            ),
        }


def handover_recheck(recheck_id: str, *, to_jurisdiction: str, actor: str, note: str = "") -> dict[str, Any]:
    """已受理的原申请在范围更正后仍可交接，但不会凭空产生第二个有效受理。"""
    record = _handover_recheck_locked(recheck_id, to_jurisdiction=to_jurisdiction, actor=actor, note=note)
    _hold_response()
    return record


def _handover_recheck_locked(recheck_id: str, *, to_jurisdiction: str, actor: str, note: str = "") -> dict[str, Any]:
    with DOMAIN_LOCK:
        record = _find_recheck(recheck_id)
        if record is None:
            raise RecheckConflict(f"现场复查申请 {recheck_id} 不存在")
        if record["status"] not in ACTIVE_STATUSES:
            raise RecheckConflict(
                f"只有已受理的申请可以交接，{recheck_id} 当前状态为 {record['status']}",
                {"recheck": record},
            )
        event = _event(record["event_id"])
        if event is None:
            raise RecheckConflict("对应赤潮事件已不存在")

        blockers = _active_for_event(event["id"], exclude=record["recheck_id"])
        if blockers:
            raise RecheckConflict(
                f"事件已有其他有效受理 {blockers[0]['recheck_id']}，不能重复交接",
                {"blocking_recheck": _acceptance_summary(blockers[0])},
            )

        target = str(to_jurisdiction or "").strip()
        if not target:
            raise RecheckConflict("缺少交接的目标辖区")

        record["status"] = "handover"
        record["decision"] = "handover"
        record["assigned_to"] = target
        record["handling_jurisdiction"] = target
        record["handover_note"] = note
        record["handover_suggested_to"] = None
        record["updated_at"] = _now()
        record["message"] = f"原受理仍有效，已交接至 {target}"
        _log(record, "handover", record["message"])
        return record


def _acceptance_state(record: dict[str, Any] | None) -> str:
    if record is None:
        return "尚未受理"
    if record.get("status") == "reassigned":
        return f"未受理，应转 {record.get('assigned_to') or record.get('handling_jurisdiction')} 重新办理"
    if record.get("status") == "superseded":
        return f"未受理，事件已由 {record.get('superseded_by')} 受理"
    if record.get("handover_suggested_to"):
        return f"已受理，可交接至 {record['handover_suggested_to']}"
    if record.get("status") == "handover":
        return f"已受理，已交接至 {record.get('assigned_to')}"
    if record.get("status") == "accepted":
        return f"已受理（{record.get('handling_jurisdiction')}）"
    return "尚未受理"


def event_recheck_context(event_id: int, *, report_id: str | None = None) -> dict[str, Any] | None:
    """赤潮详情：用站点分析回执回查原事件与当时海域，并给出受理状态。"""
    from app.services.station_analysis import get_receipt

    event = _event(event_id)
    if event is None:
        return None
    info = event_scope_info(event)
    rechecks = list_rechecks(event_id=event_id, report_id=report_id)
    active = _active_for_event(event_id)
    context: dict[str, Any] = {
        "event": dict(event),
        "event_id": event["id"],
        "sea_area_now": str(event.get("发生海域") or ""),
        "scope_now": info,
        "recheck_count": len(rechecks),
        "rechecks": rechecks,
        "active_recheck": _acceptance_summary(active[0]) if active else None,
        "acceptance_state": _acceptance_state(active[0] if active else (rechecks[-1] if rechecks else None)),
        "can_request_recheck": not active,
        "request_blocked_reason": (
            f"事件已由 {active[0]['recheck_id']} 受理，不能重复发起" if active else ""
        ),
        "redispatch_to": (
            (active[0].get("handover_suggested_to") or active[0].get("assigned_to") or "")
            if active else ""
        ),
    }
    if report_id:
        receipt = get_receipt(report_id)
        if receipt is None:
            context["receipt"] = None
            context["receipt_error"] = f"站点分析回执 {report_id} 不存在"
        else:
            evidence = [
                item for item in receipt.get("red_tide_evidence", [])
                if int(item.get("event_id", -1)) == int(event_id)
            ]
            context["receipt"] = {
                "receipt_id": receipt["receipt_id"],
                "created_at": receipt["created_at"],
                "query": receipt["query"],
                "station": receipt.get("station"),
                "sea_area_at_analysis": receipt.get("sea_area"),
                "attribution": receipt.get("attribution"),
                "low_oxygen": receipt.get("low_oxygen"),
            }
            context["event_at_analysis"] = evidence[0] if evidence else None
            context["event_in_analysis"] = bool(evidence)
            context["analysis_matches_event"] = bool(evidence)
            context["scope_changed_since_analysis"] = bool(
                evidence and evidence[0].get("scope_codes_at_analysis") != info["station_codes"]
            )
    return context
