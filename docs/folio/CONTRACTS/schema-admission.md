# 迁移准入与路由清点

## 0017_turn_context 准入

[准入契约](../../../backend/app/core/schema_contract.py) 集中维护以下值。新增迁移时追加版本并重算对应指纹，保留已冻结版本。

| 符号 | F02-02 基线 |
|---|---|
| `APPROVED_REVISIONS` | 从 `0001_baseline` 到 `0017_turn_context` 的有序链，末两项为 `0016_project`、`0017_turn_context` |
| `HEAD_REVISION` | `APPROVED_REVISIONS[-1]`，唯一 head 为 `0017_turn_context` |
| `HEAD_TABLE_COUNT` | 48 张业务表，排除 `alembic_version` |
| `SCHEMA_FINGERPRINTS` | 从 0009 到 0017 的规范化结构指纹。0016 为 `e81df1291688a6f82d6127b1d2938e495d1720b63b485f74fe52edb885f08668`。0017 为 `1800e0ba33c0f93c2e7d6977f1d05a8e17cac477fbc882c3de8891d745f4a6df` |

`serve` 对既有 SQLite 库先只读检查版本、结构、所有者和工作区，再在锁内复核。迁移前创建一致备份，失败即停止。空库可初始化。`0009` 至 `0014` 仅允许符合条件的个人旧库升级。`0015` 已绑定工作区，升级须保留 UUID、generation 和 demo 标记。`0016` 已绑定库升级保留身份及存量范围。`0017` 当前库须通过结构指纹和约束校验。未知版本、结构漂移、错误所有者或工作区类型不符均拒绝。包操作和就绪检查只接受当前版本。

[0017 迁移](../../../backend/migrations/versions/0017_turn_context.py) 新增 `conversation_turn`。存在逐轮数据、回执或新范围会话时阻断降级。仅空结构可回退至 0016。

[0016 迁移](../../../backend/migrations/versions/0016_project.py) 新增 `project`、`project_source` 以及会话归属和模式。降级移除这两张表与会话新增字段，项目关系会丢失。恢复使用独立新路径，见[部署与恢复手册](../../部署与恢复手册.md)第 2、3 节。

## C13、C4、C14 复核入口

历史编号按原文档定位。下面给出当前复核入口，避免将旧表数直接套用到新 head。

| 编号 | 原冻结依据 | 当前验证 |
|---|---|---|
| C13 | [M1-A 双引擎底座冻结单 v2.2](../../superpowers/plans/2026-11-22-M1A双引擎底座冻结v2.md) §四 C13，默认 SQLite 测试与 PG 探针分开 | [准入测试](../../../backend/tests/test_schema_admission.py) 覆盖指纹、空库、升级、绑定与拒绝路径。PG 实库单列未验 |
| C4 | 同一冻结单 §四 C4 的迁移链与表数，以及 [B01-02 迁移冻结验收](../../superpowers/plans/2026-11-15-B01迁移底座分步与冻结验收.md) c4 | [迁移回归](../../../backend/tests/test_project_migration.py) 核对 0015 往返、数据保留、外键和约束漂移 |
| C14 | [现有方案可行性评估](../../现有方案可行性评估_2026-11-15.md) §四 C14，检查失败须有明确退出状态 | [路由清点](../../../backend/tests/test_route_inventory.py)独立比对声明与挂载。浏览器脚本结果不能替代 CI |

准入与兼容契约见 [F02-01 PR #3](https://github.com/yujie050210-sys/campus-platform/pull/3)，0016 与冻结断言回填见 [F02-02 PR #4](https://github.com/yujie050210-sys/campus-platform/pull/4)。同名编号在不同冻结单中可能含义不同，引用时保留文件与章节。

## 路由计数

单方法计数为 GET 56、POST 42、PATCH 10、DELETE 6、PUT 5，合计 119。另有 `/api/v1/library/{document_id}/file` 同时挂载 GET 和 HEAD，共 121 个（方法，路径）对。清点以实际挂载和源码声明双向核对，新增项目入口共 7 条。
