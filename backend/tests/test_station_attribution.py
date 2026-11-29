"""站点归属、分析回执与现场复查的回归测试。

覆盖任务里的三类问题：
1. 站名前缀导致分站读数计入主站；
2. 站点分析回执要说明观测归属与全海域赤潮证据；
3. 现场复查与范围更正交错到达时，同一事件只有一个有效受理。
"""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.seed import SEED_ROWS
from app.services import recheck_service
from app.services.station_analysis import build_receipt
from app.store import store

client = TestClient(app)


@pytest.fixture(autouse=True)
def _fresh_runtime_state():
    """每个用例前重建内存仓库并清空现场复查状态。"""
    store._tables = {name: [dict(row) for row in rows] for name, rows in SEED_ROWS.items()}
    recheck_service.reset_rechecks()
    yield


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


class TestStationAttribution:
    def test_main_station_does_not_count_branch_low_oxygen(self):
        main = client.get("/api/pipeline/analysis-chain", params={"station": "黄海监测站"}).json()
        branch = client.get("/api/pipeline/analysis-chain", params={"station": "黄海监测站东分站"}).json()

        assert main["station_resolution"]["station"]["code"] == "BH-001"
        assert branch["station_resolution"]["station"]["code"] == "BH-006"
        assert main["low_oxygen"]["count"] == 0
        assert branch["low_oxygen"]["count"] == 1
        branch_sample_ids = branch["low_oxygen"]["sample_record_ids"]
        assert branch_sample_ids and all(
            sample["station_code"] == "BH-006" for sample in branch["low_oxygen"]["samples"]
        )
        main_water_ids = {
            item["record_id"] for item in main["observations_by_module"]["water_quality"]
        }
        assert not (set(branch_sample_ids) & main_water_ids)

    def test_low_oxygen_count_and_samples_share_verified_scope(self):
        receipt = build_receipt("黄海监测站东分站")
        sample_ids = receipt["low_oxygen"]["sample_record_ids"]
        assert receipt["low_oxygen"]["count"] == len(receipt["low_oxygen"]["samples"]) == len(sample_ids)
        assert receipt["low_oxygen"]["scope"]["station_code"] == "BH-006"
        water = {
            item["record_id"]: item for item in receipt["observations_by_module"]["water_quality"]
        }
        for record_id in sample_ids:
            assert water[record_id]["station_code"] == "BH-006"

    def test_red_tide_evidence_is_scoped_separately(self):
        branch = client.get("/api/pipeline/analysis-chain", params={"station": "BH-006"}).json()
        attribution = branch["attribution"]
        assert 2 in attribution["event_coverage_red_tide_event_ids"]
        assert 2 not in attribution["sea_area_wide_red_tide_event_ids"]
        assert 1 in attribution["sea_area_wide_red_tide_event_ids"]
        # 赤潮事件永远不会出现在本站个体观测里
        assert all(item["module"] != "red_tide_alert" for item in branch["observations"])
        red_tide_nodes = [node for node in branch["chain"] if node["module"] == "red_tide_alert"]
        assert red_tide_nodes and all(node["scope"] == "sea_area" for node in red_tide_nodes)

    def test_main_health_not_penalized_by_branch_reading(self):
        main = client.get("/api/pipeline/station-health", params={"station": "黄海监测站"}).json()
        branch = client.get("/api/pipeline/station-health", params={"station": "黄海监测站东分站"}).json()
        assert main["low_oxygen_count"] == 0
        assert branch["low_oxygen_count"] == 1
        assert main["scores"]["water_quality"] > branch["scores"]["water_quality"]

    def test_unknown_station_does_not_reuse_all_records(self):
        records = client.get("/api/pipeline/station-records", params={"station": "不存在的站点"}).json()
        assert records["station"] is None
        assert records["observations"] == []
        assert records["low_oxygen"]["count"] == 0
        assert records["warnings"]

    def test_shared_alias_is_pending_not_silently_claimed(self):
        main = client.get("/api/pipeline/analysis-chain", params={"station": "BH-001"}).json()
        values = {item["station_value"] for item in main["pending_review"]}
        assert "黄海站" in values
        pending_ids = {item["record_id"] for item in main["pending_review"] if item["module"] == "water_quality"}
        main_water_ids = {
            item["record_id"] for item in main["observations_by_module"]["water_quality"]
        }
        assert not (pending_ids & main_water_ids)

        alias_lookup = client.get("/api/pipeline/analysis-chain", params={"station": "黄海站"}).json()
        assert alias_lookup["station_resolution"]["status"] == "ambiguous"
        assert alias_lookup["observations"] == []

    def test_former_station_name_still_resolves(self):
        receipt = client.get("/api/pipeline/analysis-chain", params={"station": "黄海中心站"}).json()
        assert receipt["station_resolution"]["matched_by"] == "曾用名"
        assert receipt["station_resolution"]["station"]["code"] == "BH-001"
        historical = {
            item["record_id"]: item for item in receipt["observations_by_module"]["water_quality"]
        }
        assert 8 in historical
        assert historical[8]["station_code"] == "BH-001"


class TestWetChemistryStationFilter:
    def test_list_filter_uses_station_identity(self):
        main = client.get("/api/water_quality", params={"监测站点": "黄海监测站"}).json()
        branch = client.get("/api/water_quality", params={"监测站点": "黄海监测站东分站"}).json()
        former = client.get("/api/water_quality", params={"监测站点": "黄海中心站"}).json()
        assert branch["total"] == 1
        assert branch["items"][0]["监测站点"] == "黄海监测站东分站"
        assert main["total"] >= 2
        assert all(item["监测站点"] != "黄海监测站东分站" for item in main["items"])
        assert any(item["id"] == 8 for item in former["items"])

    def test_unknown_station_filter_returns_nothing(self):
        unknown = client.get("/api/water_quality", params={"监测站点": "完全未知的站"}).json()
        assert unknown["total"] == 0
        assert unknown["items"] == []

    def test_station_records_respect_former_name_and_pending(self):
        records = client.get(
            "/api/pipeline/station-records", params={"station": "BH-001", "module": "water_quality"}
        ).json()
        ids = {item["record_id"] for item in records["observations"]}
        assert 8 in ids  # 旧站名历史记录仍可回查
        assert 6 not in ids  # 分站记录
        assert records["pending_review"]
        assert all(item["station_value"] == "黄海站" for item in records["pending_review"])


class TestRedTideReceiptDetail:
    def test_detail_reads_event_and_sea_area_from_receipt(self):
        analysis = client.get("/api/pipeline/analysis-chain", params={"station": "黄海监测站"}).json()
        detail = client.get(
            f"/api/pipeline/red-tide/2", params={"receipt_id": analysis["receipt_id"]}
        ).json()
        assert detail["receipt"]["receipt_id"] == analysis["receipt_id"]
        assert detail["event_at_analysis"]["event_id"] == 2
        assert detail["event_at_analysis"]["sea_area_at_analysis"] == "黄海"
        assert detail["scope_changed_since_analysis"] is False

    def test_detail_uses_receipt_of_other_station(self):
        branch = client.get("/api/pipeline/analysis-chain", params={"station": "BH-006"}).json()
        detail = client.get(
            "/api/pipeline/red-tide/2", params={"receipt_id": branch["receipt_id"]}
        ).json()
        assert detail["event_at_analysis"]["association"] == "event_coverage"
        assert detail["event_at_analysis"]["scope_codes_at_analysis"] == ["BH-001", "BH-006"]

    def test_missing_receipt_is_reported(self):
        detail = client.get("/api/pipeline/red-tide/2", params={"receipt_id": "RCPT-9999"}).json()
        assert detail["receipt"] is None
        assert "不存在" in detail["receipt_error"]


class TestRecheckInterleaving:
    def _main_receipt(self):
        return client.get("/api/pipeline/analysis-chain", params={"station": "黄海监测站"}).json()

    def _branch_receipt(self):
        return client.get("/api/pipeline/analysis-chain", params={"station": "BH-006"}).json()

    def _create(self, receipt_id: str, jurisdiction: str | None = None, actor: str = "值班员"):
        payload = {"report_id": receipt_id, "actor": actor}
        if jurisdiction:
            payload["jurisdiction"] = jurisdiction
        return client.post("/api/pipeline/red-tide/2/rechecks", json=payload)

    def test_request_then_scope_update_then_accept(self):
        analysis = self._main_receipt()
        created = self._create(analysis["receipt_id"], "黄海主站辖区", "主站值班员")
        assert created.status_code == 200
        recheck_id = created.json()["recheck_id"]
        assert created.json()["status"] == "pending"

        updated = client.post(
            "/api/pipeline/red-tide/2/scope-update",
            json={"remove_codes": ["BH-001"], "reason": "复核后主站划出本次事件"},
        )
        assert updated.status_code == 200
        assert updated.json()["scope"]["station_codes"] == ["BH-006"]
        assert updated.json()["scope"]["actual_jurisdiction"] == "黄海东分站辖区"

        main_attempt = client.post(
            f"/api/pipeline/rechecks/{recheck_id}/accept",
            json={"jurisdiction": "黄海主站辖区", "actor": "主站值班员"},
        )
        assert main_attempt.status_code == 409
        assert "重新办理" in main_attempt.json()["detail"]["message"]

        branch_attempt = client.post(
            f"/api/pipeline/rechecks/{recheck_id}/accept",
            json={"jurisdiction": "黄海东分站辖区", "actor": "东分站值班员"},
        )
        assert branch_attempt.status_code == 200
        assert branch_attempt.json()["status"] == "accepted"

        active = client.get("/api/pipeline/rechecks", params={"event_id": 2}).json()
        assert active["active_count"] == 1

        context = client.get(
            "/api/pipeline/red-tide/2", params={"receipt_id": analysis["receipt_id"]}
        ).json()
        assert "已受理" in context["acceptance_state"]
        assert context["event_at_analysis"]["scope_codes_at_analysis"] == ["BH-001", "BH-006"]
        assert context["scope_changed_since_analysis"] is True

    def test_only_one_valid_acceptance_across_stations(self):
        main = self._main_receipt()
        first = self._create(main["receipt_id"], "黄海主站辖区").json()
        accepted = client.post(
            f"/api/pipeline/rechecks/{first['recheck_id']}/accept",
            json={"jurisdiction": "黄海主站辖区", "actor": "主站值班员"},
        )
        assert accepted.status_code == 200

        second = self._create(main["receipt_id"], "黄海主站辖区", "另一名值班员").json()
        blocked = client.post(
            f"/api/pipeline/rechecks/{second['recheck_id']}/accept",
            json={"jurisdiction": "黄海主站辖区", "actor": "另一名值班员"},
        )
        assert blocked.status_code == 409
        assert "不能重复受理" in blocked.json()["detail"]["message"]

        repeated = client.post(
            f"/api/pipeline/rechecks/{first['recheck_id']}/accept",
            json={"jurisdiction": "黄海主站辖区"},
        )
        assert repeated.status_code == 409

        items = client.get("/api/pipeline/rechecks", params={"event_id": 2}).json()["items"]
        assert sum(1 for item in items if item["status"] == "accepted") == 1

    def test_scope_update_after_acceptance_allows_handover(self):
        analysis = self._main_receipt()
        created = self._create(analysis["receipt_id"], "黄海主站辖区").json()
        accepted = client.post(
            f"/api/pipeline/rechecks/{created['recheck_id']}/accept",
            json={"jurisdiction": "黄海主站辖区"},
        )
        assert accepted.status_code == 200

        client.post(
            "/api/pipeline/red-tide/2/scope-update",
            json={"remove_codes": ["BH-001"], "reason": "主站划出"},
        )
        context = client.get(
            "/api/pipeline/red-tide/2", params={"receipt_id": analysis["receipt_id"]}
        ).json()
        assert context["acceptance_state"].startswith("已受理")
        assert context["redispatch_to"] == "黄海东分站辖区"

        handover = client.post(
            f"/api/pipeline/rechecks/{created['recheck_id']}/handover",
            json={"to_jurisdiction": "黄海东分站辖区", "actor": "主站值班员"},
        )
        assert handover.status_code == 200
        assert handover.json()["status"] == "handover"

        # 交接后仍只有一个有效受理，其他站的新申请不能受理
        branch = self._branch_receipt()
        blocked = self._create(branch["receipt_id"], "黄海东分站辖区").json()
        attempt = client.post(
            f"/api/pipeline/rechecks/{blocked['recheck_id']}/accept",
            json={"jurisdiction": "黄海东分站辖区"},
        )
        assert attempt.status_code == 409
        assert client.get("/api/pipeline/rechecks", params={"event_id": 2}).json()["active_count"] == 1

    def test_branch_still_in_scope_can_accept_after_scope_change(self):
        branch = self._branch_receipt()
        created = self._create(branch["receipt_id"], "黄海东分站辖区").json()
        client.post(
            "/api/pipeline/red-tide/2/scope-update",
            json={"remove_codes": ["BH-001"], "reason": "主站划出"},
        )
        accepted = client.post(
            f"/api/pipeline/rechecks/{created['recheck_id']}/accept",
            json={"jurisdiction": "黄海东分站辖区", "actor": "东分站值班员"},
        )
        assert accepted.status_code == 200
        assert accepted.json()["status"] == "accepted"

    def test_recheck_requires_known_receipt_and_station(self):
        bad = client.post(
            "/api/pipeline/red-tide/2/rechecks", json={"report_id": "RCPT-9999"}
        )
        assert bad.status_code == 409

        unknown_station = client.post(
            "/api/pipeline/red-tide/2/rechecks",
            json={"report_id": self._main_receipt()["receipt_id"], "station": "不存在的站点"},
        )
        assert unknown_station.status_code == 409


class TestRecheckConcurrency:
    def test_parallel_accept_only_one_wins(self):
        """主站、东分站同时办理同一起申请，只能有一个成功。"""
        import threading

        analysis = client.get(
            "/api/pipeline/analysis-chain", params={"station": "黄海监测站"}
        ).json()
        created = client.post(
            "/api/pipeline/red-tide/2/rechecks",
            json={"report_id": analysis["receipt_id"], "actor": "值班员"},
        ).json()
        recheck_id = created["recheck_id"]
        # 两条站都仍在事件范围内，两个辖区都具备受理资格，靠互斥保证只受理一次。
        results: list[int] = []
        lock = threading.Lock()

        def attempt(jurisdiction: str) -> None:
            response = client.post(
                f"/api/pipeline/rechecks/{recheck_id}/accept",
                json={"jurisdiction": jurisdiction, "actor": jurisdiction},
            )
            with lock:
                results.append(response.status_code)

        workers = [
            threading.Thread(target=attempt, args=("黄海主站辖区",)),
            threading.Thread(target=attempt, args=("黄海东分站辖区",)),
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

        assert results.count(200) == 1, results
        items = client.get("/api/pipeline/rechecks", params={"event_id": 2}).json()
        assert items["active_count"] == 1
