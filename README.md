# 海洋环境监测数据分析系统

海洋学家、监测工程师和数据分析师共同管理海洋监测站点，记录水质与生物多样性数据，分析生态环境变化趋势后按监测周期编制评估报告。

这是一个前后端分离的管理平台：前端 Vue 3 + Vite + TypeScript，后端 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

运行测试需要额外装 `pytest` 和 `httpx`（不写入运行依赖）：

```bash
.venv/bin/pip install pytest httpx
.venv/bin/python -m pytest -q
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 站点登记 | `station_register` | 监测站点 | 站点编号、站点名称、所属海域 |
| 水质监测 | `water_quality` | 水质数据 | 监测站点、水温读数、盐度读数 |
| 浮游生物调查 | `plankton_survey` | 浮游生物记录 | 调查站点、网具型号、采样深度 |
| 底栖生物调查 | `benthos_survey` | 底栖生物记录 | 调查站点、底质类型、采样工具 |
| 沉积物分析 | `sediment_analysis` | 沉积物样品 | 采样站点、采样深度、粒度组成 |
| 营养盐监测 | `nutrient_monitor` | 营养盐数据 | 监测站点、硝酸盐浓度、磷酸盐浓度 |
| 赤潮预警 | `red_tide_alert` | 赤潮记录 | 发生海域、优势藻种、藻密度 |
| 海气观测 | `meteorological_obs` | 气象数据 | 观测站点、风速读数、风向数据 |
| 海流测量 | `current_measure` | 海流数据 | 测量站点、流速数据、流向数据 |
| 生物多样性评估 | `biodiversity_index` | 评估记录 | 评估区域、Shannon指数、Simpson指数 |
| 污染源排查 | `pollution_source` | 排查记录 | 排查区域、污染类型、疑似来源 |
| 栖息地制图 | `habitat_map` | 栖息地图层 | 图层名称、覆盖海域、底质类型 |
| 设备部署 | `equipment_deploy` | 设备记录 | 设备编号、设备类型、部署站点 |
| 数据校准 | `data_calibration` | 校准记录 | 仪器编号、校准项目、标准值 |
| 调查航次 | `research_voyage` | 航次档案 | 航次编号、调查海域、起止日期 |
| 模型模拟 | `model_simulation` | 模拟记录 | 模拟主题、模型类型、输入参数 |
| 评价报告 | `assessment_report` | 报告档案 | 报告标题、监测周期、评价海域 |
| 协作单位 | `cooperation_unit` | 协作档案 | 单位名称、协作内容、协作周期 |

## 站点归属与现场复查

跨模块分析不再按站点名称做前缀匹配，改为按站号核实归属：

- `/api/pipeline/analysis-chain?station=...` 返回 `receipt_id`（站点分析回执），
  `attribution.observation_record_ids` 列出明确属于本站号的观测，
  `attribution.sea_area_wide_red_tide_event_ids` / `event_coverage_red_tide_event_ids`
  分别列出按全海域关联与按事件覆盖范围关联的赤潮事件。
- 回执里的 `low_oxygen.count` 与 `low_oxygen.samples` 来自同一份已核实站点范围；
  赤潮事件始终按所属海域/事件覆盖站号独立关联，不混入个体观测。
- 站点登记支持 `辖区`、`曾用名`、`简称`、`上级站号` 等可选字段，赤潮记录支持
  `覆盖站号`、`实际辖区`、`范围版本`；简称被多个站共用时进入 `pending_review` 待核，
  不会静默归属任何一个站。
- 列表接口对站点字段（`监测站点`、`调查站点`、`采样站点`、`观测站点`、`测量站点`、
  `部署站点`）按站号/站名/曾用名精确过滤；输入不明站名返回空集，不套用全部记录。

现场复查接口：

| 接口 | 用途 |
| --- | --- |
| `GET /api/pipeline/red-tide/{event_id}?receipt_id=...` | 赤潮详情：用回执回查原事件与当时海域，并给出受理状态 |
| `POST /api/pipeline/red-tide/{event_id}/rechecks` | 从详情发起现场复查（`report_id`、`station`、`jurisdiction`） |
| `GET /api/pipeline/rechecks?event_id=...` | 查看申请与当前唯一有效受理 |
| `POST /api/pipeline/rechecks/{id}/accept` | 按实际辖区受理（同一事件只允许一个有效受理） |
| `POST /api/pipeline/rechecks/{id}/handover` | 范围更正后交接已受理的原申请 |
| `POST /api/pipeline/red-tide/{event_id}/scope-update` | 范围更正，未受理的跨界申请自动转实际辖区 |
| `GET /api/pipeline/recheck-actions?event_id=...` | 处置轨迹，确认是否受理或需转办 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 每个模块仍保留独立`backend/app/services/<模块>.py`，用于承载各模块业务逻辑。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
