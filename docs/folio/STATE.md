# Folio 当前状态

**F02-02 已于 2026-12-26 签收并合并。** 下表记录 2026-12-30 交接前的代码基线。三个交付工作树与对应分支已清理。待所有者确认后进入 0017，先收敛项目权限边界，再开放逐轮发送。

## 事实快照

命令从主仓根目录运行。后端使用根目录的 `.venv`，前端使用 Node 24 和已安装的锁定依赖。交接 PR 合入后，`main` 会前进到文档提交，以下 SHA 仍指向本次实测代码。

| 事实 | 验证命令 |
|---|---|
| 主仓干净，`main` 与 `origin/main` 同为 `e530bba8f2edbfd9b107d2d698acaba1f6c13001` | `git status --short --branch`，`git rev-parse HEAD origin/main`，`git ls-remote --heads origin main` |
| 交付工作树与分支已清理 | `git worktree list`，`git branch -a`，`git ls-remote --heads origin` |
| 唯一迁移 head 为 `0016_project`，47 张业务表。准入测试 42 项通过 | `cd backend && ../.venv/bin/python -B -m pytest -q tests/test_schema_admission.py` |
| 119 个单方法路由，121 个挂载的（方法，路径）对。清点测试 2 项通过 | `cd backend && ../.venv/bin/python -B -m pytest -q tests/test_route_inventory.py` |
| 项目接口和迁移回归 17 项通过 | `cd backend && ../.venv/bin/python -B -m pytest -q tests/test_projects.py tests/test_project_migration.py` |
| A2 两份报告字节一致，重新计算结果匹配 | `cd backend && ../.venv/bin/python -B -m app.evaluation_a2 --check` |
| 后端全量 pytest 以 PR #6 CI 为证。Ubuntu 2,129 通过、1 跳过，Windows 和 macOS 任务通过 | `cd backend && ../.venv/bin/python -B -m pytest -q` |
| 前端 Vitest 本地 69 个文件、351 项通过 | `cd frontend && TZ=UTC npm test` |
| PR #6 的 `2b9689a` 通过 8/8。三平台后端、四个前端组合、校园资源全部通过 | `gh run view 51879886072 --repo yujie050210-sys/campus-platform --json headSha,conclusion,jobs` |

[PR #6 CI](https://github.com/yujie050210-sys/campus-platform/actions/runs/51879886072) 测的是合并前的分支提交。交接在 squash 后的 `e530bba` 上重跑了定向后端、A2 和全量前端。[阶段记录](STAGES/F02-02.md) 列出环境、警告和未验项。

## 下一阶段先读

项目归属由 `project_id` 和 `context_mode` 决定。冻结要求中的会话 `scope="project"` 与现行接口有差异，详见[会话契约](CONTRACTS/conversations.md)和 [O-012](OPEN.md#遗留清单)。在所有者确认前，沿用现行请求形状。

## 交接流程

1. 开工时记录基线 SHA，从 [阶段模板](STAGES/_TEMPLATE.md) 复制新阶段文件，写清授权、验收条件和禁止项。
2. 变更契约时更新 [CONTRACTS](CONTRACTS/)，在[决策记录](DECISIONS.md)追加结论和依据。跨阶段问题写入[遗留清单](OPEN.md)，保留编号与关闭证据。
3. 记录每次实测的 SHA、环境、命令、结果和未验项。Foxtrot 独立复核，Alpha 确认签收后更新本页。合并前核对最新 HEAD、CI 与签收对象一致。
