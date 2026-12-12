# M4-B3 部署与压测脚本交接（2026-12-01）

本批按 M4-B 冻结 v1.5 实现部署配置与合成压测脚本；只执行配置解析、语法和小型合成 harness，不执行 45 分钟压测、镜像构建、业务数据操作或真实云操作。历史 M1-C2 Windows Docker Desktop 结果不能代替本批结果。M4-B4 原生 Linux/真实云、SSH、DNS、证书和真实 rclone 同步必须另获用户明确授权。

2026-12-01 PG 兼容返工将当前 head 缩短为 `0014_m4b_community`，适配 Alembic 默认 `VARCHAR(32)` 版本列；迁移文件名仍为 `0014_m4b_community_and_observability.py`。冻结原文及历史交付中的长 revision id 由本次实现说明取代，不据此宣称真实 PostgreSQL 空库已经复验。历史长 id 数据库不自动 adopt、stamp 或改写版本记录，必须另行核对与授权迁移。

本次还在严格结构比较中归一 PG 的常量数组 `= ANY` / `IN`、已知文本 cast 与冗余括号；保留 WHERE、布尔运算优先级、字符串内容及未知/有损 cast 的差异。默认值的 TRUE/FALSE 与 1/0 等价只对 Boolean 列启用。串行定点共 124 项通过，backup `bash -n` 通过；未运行全量、Docker 或真实 PG，空库建库与 0013 升级仍待 Alma 重新构建并起栈验证。本次命令、19 文件 SHA 与边界审计见 `tmp/m4b3-20261201-pg-compat.md`。

## 1. ICP、域名与安全组

中国大陆公网服务上线前核验域名 ICP 备案与适用的公安备案要求，按实际主体和云厂商流程办理。本批没有申请、验证或宣称取得备案。生产对外只开放 Caddy 的 TCP 80/443；管理入口仅向授权管理网段开放。PostgreSQL、Redis、API 和 worker 不发布宿主端口，五服务仅在自定义 bridge 网络内通信。

本机 `.env.example` 固定 localhost 与 8080/8443；Caddy 本地 CA 仅供测试，curl 验收使用 `-k`。生产改真实域名与 80/443 后，由 Caddy 获取有效证书，客户端恢复证书校验。不要把本机 CA 模式视为公网证书验证。

## 2. 宿主存储、Swap 与资源

Linux 云机准备持久存储，监测容量和 inode；六命名卷为 pg_data、redis_data、files_data、eval_data、caddy_data、caddy_config。数据库、上传文件与 eval 导出必须在停写一致性窗口配套备份。eval_data 同时挂载到 api/worker 的 /data/eval；镜像预建目录为 app:app 0700，文件应为 0600。旧命名卷不会被镜像 chmod 自动修复，必须在隔离演练中核验，禁止通过放宽到 0777 解决。云机规划至少 2 GiB Swap 并单独监控换页；本批没有修改宿主 Swap。容器不设置 memswap_limit，禁止把 Desktop 的宿主内存量当作云机容量承诺。

容器内存上限依次为 Caddy 96 MiB、PostgreSQL 1280 MiB、Redis 192 MiB、API 512 MiB、worker 512 MiB。Redis 应用 maxmemory 为 128mb、noeviction、AOF 开启。M4-B3 判据为 docker stats working set 每个采样五服务合计峰值 per_sample_total_peak <=2592 MiB，各服务不超过自身 mem_limit，零 OOM/重启；不同时间的服务峰值相加仅作描述。压力覆盖 200 WS、20 并发 RAG、5 次 metrics P95<=1000ms、25MB 合成 PDF。M4-B4 原生 Linux 另验 cgroup v2 memory.peak 与宿主总占用 <=2867 MiB（2.8 GiB）、oom=0/oom_kill=0；Desktop 的 Linux VM 数值不能替代原生宿主。stress overlay 五服务 CPU 配额之和为 2.0，4GiB 内存需调用方独立设置/记录，不把容器限制总和当作宿主 4GiB 证明。

## 3. 生产 `.env` 核对与主密钥

由运维在源码与镜像外建立生产 `.env`，限制 Linux 所有者权限为 0600；不要提交、打印或放入构建上下文。`IMAGE_TAG` 由 shell/CI 注入，不加入 `.env.example`。Compose 的 `--env-file` 只用于插值，容器只接收 compose 中显式列出的环境变量。`DATABASE_URL` 在示例中留空，由 POSTGRES_* 组装；生产密码须 URL-safe，或明确做 URL 编码后再核对组装结果。

| 核对组 | 必查项 |
|---|---|
| 产品 | APP_NAME、TARGET_SCHOOL、DEMO_MODE=false |
| 数据与文件 | DATABASE_URL 组装结果、FILE_STORAGE_ROOT=/data/files、EVAL_EXPORT_DIR=/data/eval、REDIS_URL=redis://redis:6379/0 |
| 会话与来源 | SESSION_COOKIE、COOKIE_SECURE=true、SESSION_TTL_HOURS、ALLOWED_ORIGINS 精确生产 HTTPS origin、DESKTOP_ORIGINS |
| 模型与加密 | LLM_KEY_MASTER_SECRET、MODEL_PROVIDER、LLM_BASE_URL、LLM_API_KEY、LLM_MODEL、LLM_TIMEOUT_SECONDS |
| 检索与上传 | EMBEDDING_DIMENSION、RAG_TOP_K、RAG_CANDIDATE_K、UPLOAD_MAX_MB |
| Agent | AGENT_MAX_ROUNDS、AGENT_PREVIEW_TTL_SECONDS |
| 实时与并发 | REQUIRE_REDIS_PUBSUB=true、WORKER_MAX_JOBS（1..4，默认 2；需运行期验 worker 设置） |
| 运维 | SITE_ADDRESS、CADDY_HTTP_PORT、CADDY_HTTPS_PORT、POSTGRES_USER、POSTGRES_PASSWORD、POSTGRES_DB、BACKUP_DIR、RETENTION_DAYS、RCLONE_REMOTE |

示例文件仅允许占位：POSTGRES_PASSWORD 的正则是 `^(|CHANGE_ME_[A-Z0-9_]+)$`，即空串或 URL-safe 的 CHANGE_ME_*；LLM_KEY_MASTER_SECRET、LLM_API_KEY、RCLONE_REMOTE 使用 `^(|CHANGE_ME_[A-Z0-9_]+|<[^>]*>)$`，可另用尖括号占位。四者都禁止匹配 `^[0-9a-fA-F]{32,}$` 的真密钥形态。该要求只约束公开示例；真实生产值放到受控的外部文件。

首次生产配置的主密钥生成命令（生产只在受控终端执行；e11 会在本机生成一次性验证值，仅校验格式与长度，不保存或用于配置）：

```bash
python3 -c 'import base64,secrets; print("v1:" + base64.b64encode(secrets.token_bytes(32)).decode())'
```

主密钥契约是 `v1:<base64>`，冒号后的标准 Base64 必须解码为恰好 32 字节；后续轮换按 `v1:<base64>,v2:<base64>` 保留所需旧版本，版本号不可重复。裸 64 位 hex 不符合 `backend/app/core/crypto.py` 的解析契约，会导致 `LLM_KEY_MASTER_MISSING`（503）。公开示例的占位规则只适用于 `.env.example`，不能用占位值代替生产主密钥。

将受控终端生成的结果存入外部 `LLM_KEY_MASTER_SECRET`，并在异地秘密管理系统保管恢复副本；不要使用 e11 的一次性验证值。丢失主密钥会使已有用户加密模型凭据无法解密；不要原地换密钥后假设旧数据仍可读。模型默认 mock，本批不接入付费模型、真实 API key 或商业模型探针。

`backend/app/core/config.py:21` 的“生产以 DATABASE_URL 指向 MySQL 8”是历史注释，本批实际部署契约是 PostgreSQL 16 + pgvector；源码保留不改。

## 4. DEMO_MODE=false 下首任 admin 初始化

生产不播种演示账户。首任 admin 必须由受信运维在受控终端一次性初始化；先确认迁移已完成、无现存管理员。以下命令必须在交互终端执行，`exec -it` 显式保持标准输入并分配 TTY，供 `input()` / `getpass` 读取且隐藏密码；不得通过管道、重定向或无 TTY 的 CI 执行。命令拒绝重复初始化，调用既有密码哈希函数；不要把密码放入 argv 或 shell history。本批只交接该命令，不创建真实管理员。

```bash
docker compose --env-file /secure/campus.env -f deploy/docker-compose.yml -p campus exec -it api python -c '
import getpass
from sqlalchemy import select, func
from app.auth.routes import _validate_registration
from app.auth.service import hash_password
from app.core.db import SessionLocal
from app.db.models import User
username = input("Admin username: ").strip()
password = getpass.getpass("Admin password: ")
assert password == getpass.getpass("Confirm password: "), "Passwords differ"
normalized = _validate_registration(username, password)
with SessionLocal.begin() as db:
    assert db.scalar(select(func.count()).select_from(User).where(User.role == "admin")) == 0, "Admin already exists"
    assert db.scalar(select(User.id).where(User.username == normalized)) is None, "Username taken"
    db.add(User(username=normalized, password_hash=hash_password(password), role="admin", status="active", display_name="管理员", department="", grade=""))
print("Initial admin created")
'
```

## 5. 定时备份、日志轮转与告警

Bash 脚本从自身路径推导仓库根。默认等价命令为 `docker compose --env-file deploy/.env.example -f deploy/docker-compose.yml -p m1c2`；生产通过 ENV_FILE、COMPOSE_FILE、PROJECT 覆盖，绝对路径避免 cron 工作目录问题。Linux 例：每日 03:15 执行 `ENV_FILE=/secure/campus.env PROJECT=campus BACKUP_DIR=/srv/campus/backups BACKUP_QUIESCENT=1 bash /srv/campus/deploy/scripts/backup.sh --no-remote`，将日志转到受控日志目录并对非零退出告警。先在隔离数据上验证定时任务，再启用生产计划。

backup.sh 从 ENV_FILE 安全读取 POSTGRES_USER/DB，默认 EXPECTED_HEAD=0014_m4b_community、EXPECTED_TABLES=51、EXPECTED_SCHOOLS=2593；均可环境覆写。pg_dump -Fc、pg_restore 在 postgres 容器运行，files 由 API 归档；存在 EVAL_EXPORT_DIR 时归档 eval、保存逐文件 SHA 与权限证据，缺失显式记为 skipped，不伪造 eval 恢复通过。临时产物校验后发布，全部必要产物成功前不清旧备，默认保留 14 天。eval 快照与恢复拒绝 symlink/特殊文件；导出锁只保护 eval 文件操作，不能把多种产物变成跨 DB/卷的原子快照。

调用前必须由运维建立停写窗口（含外部请求、后台写任务/导出/隐私删除）并显式 BACKUP_QUIESCENT=1。API 容器保留运行以便 exec，但停写确认由调用方负责；脚本不自动停止生产服务。--verify-restore 还需 PROBE_TASK_ID、PROBE_FILE_PATH（/data/files 下容器绝对路径）、PROBE_FILE_SHA256；创建独立临时数据库核验 head/表数/学校数/任务，文件探针解包验 SHA，eval 在独立临时目录恢复验 hash/属主/0700/0600。trap 清理临时数据库与解包目录，原业务库/卷不作为恢复目标。此流程尚未对真实 Docker/PG 执行，待后续串行演练。

所有服务 json-file 日志轮转为 max-size=10m / max-file=3；备份任务的宿主日志另配 logrotate。告警至少覆盖健康检查失败、OOM、重启、磁盘/inode、水位、备份超时或失败、最近成功备份时间、恢复演练结果、Redis noeviction 拒写与证书续期。

远端同步默认关闭，配置 RCLONE_REMOTE 也不会隐式同步。--dry-run-remote 仅输出计划，--remote 是另行授权后才可选择的真实远端入口；本批禁止选择 --remote。本地归档成功、远端 dry-run 均不能证明 OSS/COS 联通、权限或恢复。

## 6. 镜像不可变 tag 与回滚红线

CI 为同一 API/worker 镜像设置不可变 tag，并归档镜像 digest、依赖清单、构建日志和前端静态资源版本。worker 只引用 API 构建镜像，不单独 build。Caddy 当前固定 2.11.9-alpine；postgres pg16、redis 7-alpine 与基础镜像标签仍可能漂移，生产应将实测 digest 纳入发布清单后再部署。

发布前配套备份 DB/files/eval 并演练恢复；回滚应用镜像前核对数据库向后兼容。严禁盲跑 `alembic downgrade`，严禁在生产执行验收用 `down -v`；若 schema 不兼容，用已演练的整套 DB/files/eval 恢复方案。M4-B 当前 head 为 0014_m4b_community / 51 业务表（不计 alembic_version）。

容器复验前必须显式 `docker compose -p <project> --env-file <env> -f deploy/docker-compose.yml build`，再 `up -d --wait`；单独 `up` 不会重建镜像。用 `docker image inspect <新tag> --format '{{.Id}}'` 取得构建镜像 ID，并与 `docker inspect <api容器> <worker容器>` 的 `Image` 字段逐一比较，归档 digest 和原始输出。

可选 Embedding 配置为 `EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY`、`EMBEDDING_MODEL`；Rerank 为 `RERANK_BASE_URL`、`RERANK_API_KEY`、`RERANK_MODEL`（默认 `BAAI/bge-reranker-v2-m3`）。它们由 provider 按需读取环境变量，未增加 Settings 字段或公共 env 模板键。现有 Compose 环境是显式白名单，启用时需由外部受控 override 同时传给 api/worker。URL 走 SSRF 校验、禁止重定向，生产禁止内网与环回；Rerank 3 秒超时或错误降级原序。未配置或 `MODEL_PROVIDER=mock` 时使用本地 hash/Identity，零网络。

当前仍为 256 维；1024 维 `BAAI/bge-m3` 不在本批授权写集。未来另行授权后才可考虑：先在隔离库演练并备份 DB+files，停写；确认新 provider 对全部正文输出恰好 1024 维，批量重算 JSON 与 embedding_model；删除 HNSW 索引，清空旧向量后 `ALTER TABLE document_chunk ALTER COLUMN embedding_vec TYPE vector(1024) USING NULL::vector(1024)`，分批从新 JSON 回填新向量，再按 m=16/ef_construction=64 重建 HNSW 并 ANALYZE。该变更须另立迁移和相应专属结构校验，将查询/provider/部署维度同步为 1024；核验全量非空、模型身份、检索质量与性能后复写。不能把 256 维向量补零冒充 bge-m3，也不能直接启动 1024 维 provider 写入当前 vector(256) 列。

## 7. 当前阶段诚实边界

M4-B1 已实现 Redis PubSub 与房间持久事件对账，当前 Compose 保留 2 API worker，REQUIRE_REDIS_PUBSUB=true 使 /health/ready 检查实时依赖，禁止把“容器已启动”当作双 worker 广播成功。Caddy /ws 单独 reverse_proxy、无压缩；SSE 单独 flush_interval -1，安全头继续保留。本批配置解析不证明运行时跨 worker、撤权 <=3s、PUBLISH 失败 30s 补偿或 Redis 断连自愈，必须在合成环境另验。

smoke 保留 arq ping，增加 ready、eval 权限、WS 首帧及 rag-metrics。无合成 admin token 时只允许明确的 401 认证门禁结果，不能标作指标验收；缺 WS 合成会话为未执行。仅使用专用合成账户，令牌通过受控环境输入，不写 URL、命令行或证据。模型保持 mock、embedding 256；不接真实 Key/学校资料/业务库。未经执行的压测与备份恢复均未验收。

后续本机合成环境的串行操作入口（本批仅记录，未执行以下负载）：

```bash
# 单独、可丢弃的本地合成项目；env 为受控的合成配置，禁止指向业务项目。
docker compose --env-file /controlled/synthetic.env -f deploy/docker-compose.yml -f deploy/docker-compose.stress-2c4g.yml -p m4b3-synthetic config --quiet
# 启动/构建须由后续压测执行批次负责，本脚本不会自动 up/build。
WS_URL=ws://127.0.0.1:8000/ws bash deploy/scripts/smoke.sh --out-dir tmp/m4b3-smoke
python deploy/scripts/stress_ws.py --url ws://127.0.0.1:8000/ws --out-dir tmp/m4b3-load
# 上行只写计划，rc=2；实际执行时另加 --execute --synthetic-confirm --sample-memory。
# 完整演练恢复另加 --verify-backup --backup-quiescent-confirm，并显式 BACKUP_QUIESCENT=1。
```

WS_URL 必须是可达的 loopback `/ws`（可含明确 room_id）；Compose 默认不暴露 API 宿主端口，需使用 Caddy 的本地受信 wss 地址或另经授权的仅环回转发，禁止误把容器内部 8000 当作宿主已发布端口。stdlib TLS 验证保持开启，本地 CA 由调用方纳入信任，不提供跳过校验开关。跨 worker 验证要记录实际 worker PID/连接路由，client 数不等于 worker 数。

WS_TOKEN / SMOKE_ADMIN_TOKEN / WS_TOKENS（JSON 列表）/ ADMIN_TOKEN 仅从受控环境输入；stress 至少 200 个不同 `m4b3-` 前缀合成学生、合成 admin，服务端及每个学生 LLM 均 mock。先准备 >10000 合成房间事件；脚本只校验分页，不替调用方写库造数。--allow-shared-token 只供缩小 harness，不能用来证明 200 人去重。--metrics-clients 默认 5 为一次 5 个并发请求。--pdf-bytes 默认 26214400，生成精确 25MiB PDF 并轮询摄取任务；未完成保持 PARTIAL。

Windows 的 stress 子进程通过 --bash 或 BASH_BIN 指定 Git Bash；默认自动查找 Git Bash，跳过 System32 的 WSL shim，Linux 使用已安装 bash。

--sample-memory 等待 sampler ready 后开始 idle，保留 stats/cgroup/inspect 白名单证据；Windows cgroup 不可用为 null，内存阈值通过也只能 partial（rc=3）。smoke 缺合成鉴权同样 rc=3；stress 的人工验收项目始终保留，执行完成 rc=3，不自行转为整体通过。观察到失败 rc=1，门禁/仅计划 rc=2。

故障注入由单独的本地合成 Python fixture 提供，--fault-plan tmp/m4b3-*.json 和 --allow-fault-hooks 双开关；计划格式为 `{"synthetic_local_only":true,"hooks":[{"case":"reconcile|revoke|redis","argv":["当前Python绝对路径","tmp/m4b3-fixture.py"],"report":"相对输出文件.json"}]}`，不经过 shell。reconcile/revoke 在 WS 阶段使用独立合成房间/可撤销会话，避免持续负载污染“零后续消息”或销毁负载 token；redis 在 mixed 阶段；报告必须为同 case 的 synthetic_local_only/restored=true，并分别记录 1 次 PUBLISH 失败/零后续消息/<=30000ms补达，或 <=3000ms/4001或4003/跨worker，或 >=30s中断/ready503/degraded/已恢复。只有 fixture 自报断言，不提升为独立验收。Redis 显式有界故障窗口内仅把白名单网络/特定 WS 关闭/503 标为 fault_observed，401/403/结构错误和窗口外故障仍失败；窗口结束强制 ready200、独立 WS 首帧/同步/pong、RAG 及所有负载客户端的新进度恢复，再启动 5 次 metrics/PDF。未恢复必失败；保守地无法区分的握手拒绝仍失败。正式注入/回滚、presence 零误差、故障期准备态与真实内存/恢复均待后续执行。

Windows/Linux 七项差异全部留待 M4-B4 原生 Linux 复验：

| # | 差异 | Linux 复验要求 |
|---|---|---|
| 1 | NTFS ACL 与 POSIX UID/GID/umask | stat /data/eval 为 app:app 0700，文件 0600，验证非特权访问与恢复 |
| 2 | 文件名大小写/符号链接 | 大小写敏感路径、拒绝 symlink/路径穿越、归档安全 |
| 3 | CRLF、可执行位与 shell | LF、bash -n、实际 bash/cron 入口及退出码 |
| 4 | Windows 盘符/路径/绑定挂载 | Linux 绝对路径、命名卷持久化、文件锁/原子替换/fsync |
| 5 | Desktop VM 与原生 cgroup v2 | memory.current/peak/events、宿主 2867MiB、oom/oom_kill=0 |
| 6 | CPU/内存/Swap 调度 | 实际 2vCPU/4GiB、Swap 策略、五服务配额与零重启、WORKER_MAX_JOBS 生效 |
| 7 | TZ、网络与 TLS/代理 | UTC/上海自然日边界、DNS/TLS/Origin、WS/SSE 实时链路与 Redis 故障恢复 |

部署、真实云操作、备案/证书、rclone、真实公网模型均无本批验证证据。

| Q11 章节核对 | 本文件章节 |
|---|---|
| ICP / 安全组 | 1 |
| 宿主存储 / Swap | 2 |
| 生产 env / 主密钥与异地保管 | 3 |
| 首任 admin | 4 |
| 定时备份 / 日志轮转 / 告警 | 5 |
| 不可变镜像 / 回滚红线 | 6 |
| 诚实边界 | 7 |
