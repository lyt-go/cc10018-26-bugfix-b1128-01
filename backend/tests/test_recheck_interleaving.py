"""现场复查并发与交错到达的场景测试。

任务里的关键序列：先核主站分析 → 复查请求与区域更正交错到达（第一次应答暂扣）
→ 主站与东分站分别试办理 → 只有一个有效受理。
"""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.seed import SEED_ROWS
from app.services import recheck_service
from app.store import store

client = TestClient(app)


@pytest.fixture(autouse=True)
def _fresh_runtime_state():
    store._tables = {name: [dict(row) for row in rows] for name, rows in SEED_ROWS.items()}
    recheck_service.reset_rechecks()
    yield


def _receipt(station: str) -> dict:
    return client.get("/api/pipeline/analysis-chain", params={"station": station}).json()


def _create(report_id: str, jurisdiction: str, actor: str) -> dict:
    response = client.post(
        "/api/pipeline/red-tide/2/rechecks",
        json={"report_id": report_id, "actor": actor, "jurisdiction": jurisdiction},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _accept(recheck_id: str, jurisdiction: str, actor: str) -> int:
    return client.post(
        f"/api/pipeline/rechecks/{recheck_id}/accept",
        json={"jurisdiction": jurisdiction, "actor": actor},
    ).status_code


def _active_count(event_id: int = 2) -> int:
    return client.get("/api/pipeline/rechecks", params={"event_id": event_id}).json()["active_count"]


class TestHeldResponseInterleaving:
    def test_request_held_then_scope_change_then_two_jurisdictions(self):
        """第一次受理应答被暂扣时范围更正到达，最终只能有一个有效受理。"""
        main = _receipt("黄海监测站")
        branch = _receipt("黄海监测站东分站")
        assert main["low_oxygen"]["count"] == 0
        assert branch["low_oxygen"]["count"] == 1

        created = _create(main["receipt_id"], "黄海主站辖区", "主站值班员")
        assert created["status"] == "pending"

        # 范围更正先落地：主站划出，东分站仍在区域内。
        updated = client.post(
            "/api/pipeline/red-tide/2/scope-update",
            json={"remove_codes": ["BH-001"], "reason": "复核后主站划出本次事件"},
        ).json()
        assert updated["scope"]["station_codes"] == ["BH-006"]

        # 主站先试办理：应答即使被暂扣也不会改变最终唯一受理的结果。
        main_attempt = client.post(
            f"/api/pipeline/rechecks/{created['recheck_id']}/accept",
            json={"jurisdiction": "黄海主站辖区", "actor": "主站值班员"},
        )
        assert main_attempt.status_code == 409
        assert "重新办理" in main_attempt.json()["detail"]["message"]

        branch_attempt = client.post(
            f"/api/pipeline/rechecks/{created['recheck_id']}/accept",
            json={"jurisdiction": "黄海东分站辖区", "actor": "东分站值班员"},
        )
        assert branch_attempt.status_code == 200
        assert branch_attempt.json()["status"] == "accepted"

        # 任何重复办理都不能再产生第二个有效受理。
        assert _accept(created["recheck_id"], "黄海东分站辖区", "东分站值班员") == 409
        second = _create(branch["receipt_id"], "黄海东分站辖区", "另一名值班员")
        assert _accept(second["recheck_id"], "黄海东分站辖区", "另一名值班员") == 409
        assert _active_count() == 1

    def test_scope_change_arrives_between_create_and_accept(self):
        """创建与受理之间插入范围更正，受理按最新范围判定而不是创建时快照。"""
        main = _receipt("黄海监测站")
        created = _create(main["receipt_id"], "黄海主站辖区", "主站值班员")
        assert created["event_scope_at_request"] == ["BH-001", "BH-006"]

        client.post(
            "/api/pipeline/red-tide/2/scope-update",
            json={"remove_codes": ["BH-001"], "reason": "主站划出"},
        )
        assert _accept(created["recheck_id"], "黄海主站辖区", "主站值班员") == 409
        assert _accept(created["recheck_id"], "黄海东分站辖区", "东分站值班员") == 200
        assert _active_count() == 1

    def test_scope_change_after_accept_keeps_original_valid(self):
        """已受理的原申请仍有效，值班员能看到可交接，也不出现第二个受理。"""
        main = _receipt("黄海监测站")
        created = _create(main["receipt_id"], "黄海主站辖区", "主站值班员")
        assert _accept(created["recheck_id"], "黄海主站辖区", "主站值班员") == 200

        client.post(
            "/api/pipeline/red-tide/2/scope-update",
            json={"remove_codes": ["BH-001"], "reason": "主站划出"},
        )
        detail = client.get(
            "/api/pipeline/red-tide/2", params={"receipt_id": main["receipt_id"]}
        ).json()
        assert detail["acceptance_state"].startswith("已受理")
        assert detail["redispatch_to"] == "黄海东分站辖区"
        assert detail["event_at_analysis"]["scope_codes_at_analysis"] == ["BH-001", "BH-006"]
        assert detail["scope_changed_since_analysis"] is True

        # 原申请可交接
        handover = client.post(
            f"/api/pipeline/rechecks/{created['recheck_id']}/handover",
            json={"to_jurisdiction": "黄海东分站辖区", "actor": "主站值班员"},
        )
        assert handover.status_code == 200
        assert _active_count() == 1

    def test_first_response_held_while_other_jurisdiction_handles(self):
        """第一次受理的应答被暂扣在返回前，另一个辖区的办理先完成；仍只有一个有效受理。"""
        main = _receipt("黄海监测站")
        created = _create(main["receipt_id"], "黄海主站辖区", "主站值班员")
        recheck_id = created["recheck_id"]

        first_entered = threading.Event()
        release_first = threading.Event()
        second_result: dict[str, int] = {}

        def held_gate() -> None:
            # 只在第一次受理的返回路径上暂停。
            first_entered.set()
            assert release_first.wait(timeout=5)

        recheck_service.response_gate = held_gate

        def first_attempt() -> None:
            _accept(recheck_id, "黄海主站辖区", "主站值班员")

        thread = threading.Thread(target=first_attempt)
        thread.start()
        assert first_entered.wait(timeout=5), "第一次受理未进入暂扣点"

        # 第一次应答尚未返回时，东分站尝试办理：不能再产生第二个有效受理。
        second_result["code"] = _accept(recheck_id, "黄海东分站辖区", "东分站值班员")

        release_first.set()
        thread.join(timeout=5)
        recheck_service.response_gate = None

        assert second_result["code"] == 409
        assert _active_count() == 1
        record = client.get(f"/api/pipeline/rechecks/{recheck_id}").json()
        assert record["status"] == "accepted"
        assert record["handling_jurisdiction"] == "黄海主站辖区"

    def test_concurrent_accepts_only_one_valid(self):
        """同一申请被两个辖区同时办理，只有一次成功。"""
        main = _receipt("黄海监测站")
        created = _create(main["receipt_id"], "黄海主站辖区", "主站值班员")

        statuses: list[int] = []
        lock = threading.Lock()
        barrier = threading.Barrier(2)

        def attempt(jurisdiction: str) -> None:
            barrier.wait(timeout=5)
            code = _accept(created["recheck_id"], jurisdiction, jurisdiction)
            with lock:
                statuses.append(code)

        threads = [
            threading.Thread(target=attempt, args=("黄海主站辖区",)),
            threading.Thread(target=attempt, args=("黄海东分站辖区",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert statuses.count(200) == 1, statuses
        assert _active_count() == 1
