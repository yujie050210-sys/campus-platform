# h9a-real-replay-sample.json 来源与复现

2026-12-22 用 H9A 导出的真实 outbox 请求，在后端临时合成库里重放抓到的**真实响应**（非伪造、非手写）。

## 生成步骤

1. 生成 H9A 导出（真实 outbox → projectWireOp）：

   ```bash
   cd frontend
   M3A_WIRE_OUT=/tmp/h9a-export.json npx vitest run src/offline/__tests__/h9a-wire-export.test.ts
   ```

2. 在 backend 的临时测试（conftest 合成 SQLite，不碰个人库）里，用 `tests.owner_support.launch_response` 登录后按顺序
   `POST /api/v1/sync/push`，请求体为 `conflict_scenario.create_plan`、`other_device_v2`、`stale_client_op`、`stale_client_op`（重复）：
   - `create_plan` → `created`（server_id 1，server_version 1，sync_seq 1）
   - `other_device_v2` → `applied`（server_version 2，sync_seq 2）
   - `stale_client_op` → `conflict_server_won`
   - `stale_client_op` 再推一次 → `replayed`（server_id 1，sync_seq 2，server_version 2，无 server_snapshot）

3. `GET /api/v1/sync/pull?cursor=1&limit=200` → `raw_targeted_pull_response`
   （items：study_plan v2「其他设备胜出V2」、user_preference）。

4. 组装样本：
   - `stale_client_op` = H9A 导出的 `conflict_scenario.stale_client_op`
   - `raw_replay_push_response` = 第 2 步 replayed 响应
   - `targeted_pull_cursor` = 1
   - `raw_targeted_pull_response` = 第 3 步响应

`targeted_pull_cursor = 1` 的来历：前端 plays 到 replayed 后走 reconciler，
`reconcileCursor = max(-1, min(localCursor, sync_seq - 1))`，其中 first pull 后 localCursor = 2、replay 的 sync_seq = 2 → 1。

## 环境

- 仓库提交 f7fb4d7（2026-12-22），Python 3.13.18，SQLite 3.55.0。
- 文件 SHA-256：`0c4b35bc7dba02e3f41f7aef4429181acad408fcb9a888b21d6cfabf3f6c9e29`

仅用于离线回归的 fetch stub（不声称真实 HTTP），测试仍可用 `M3A_H9A_SAMPLE_PATH` 指向其他样本。
