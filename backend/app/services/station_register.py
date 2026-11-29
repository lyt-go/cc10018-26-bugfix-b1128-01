"""__NAME__领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class StationRegisterService(BaseModuleService):
    MODULE = "station_register"
    ENTITY = "监测站点"
    OPERATION_TERM = "确认建站"
    LIST_FIELDS = ["站点编号", "站点名称", "所属海域", "经纬坐标", "站点类型", "建站日期", "登记人", "备注说明"]
    OPTIONAL_FIELDS = ["辖区", "曾用名", "简称", "上级站号"]
    REQUIRED_FIELDS = ["站点编号", "站点名称", "所属海域"]
    STATUS_ORDER = ["待建站", "已建站", "运行中", "已停用"]
    ACTION_RULES = {"确认建站": "已建站", "启用站点": "运行中", "停用站点": "已停用"}
    NEGATIVE_ACTIONS = ["停用站点"]
