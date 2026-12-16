# 校园知识与学习平台

面向重庆文理学院单一校内工作区的本机优先学习与校园知识服务平台，包含资料检索问答、学习计划与管理工具。

## 当前支持边界

- Python 3.11+、Node.js 22 LTS（22.12+）或 24 LTS、npm；后端依赖版本见 backend/requirements.txt，前端依赖和锁文件见 frontend/package-lock.json。前端测试依赖 Vitest 5，Node.js 20 不满足其运行要求。
- 正式本机入口使用 SQLite、单进程和 127.0.0.1。PostgreSQL、Redis 与 Compose 配置属于实验部署路径，未作为本机发行方式验证。
- 默认模型为抽取式 mock 问答和 256 维字符哈希向量。配置兼容的真实模型服务时，BYOK 密钥由使用者提供；请求内容将发送到所选的云服务商。
- 桌面目录保留原生壳代码，但目前发行启动不启用桌面原生身份桥。旧版多用户数据库的 migrate-owner 离线激活命令尚未实现。
- 当前迁移 head 为 0015_remove_community，包含 45 张业务表。路由清点为 112 个单方法路由，另有 1 个同时挂载 GET/HEAD 的文件接口，即 112 + 2 = 114 个（方法，路径）对。

## 构建与启动

在仓库根目录安装并构建前端：

    cd frontend
    npm ci
    npm run build

创建并启用 Python 3.11+ 虚拟环境后，在 `backend/` 安装后端依赖：

    cd backend
    python -m pip install -r requirements.txt

启动个人工作区：

    cd backend
    python -m app.cli serve

启动隔离的合成演示工作区：

    cd backend
    python -m app.cli serve --demo

启动前需要先完成前端构建。个人数据和演示数据分别位于 backend/data/personal/ 与 backend/data/demo/；启动器仅接受本机回环地址。首次启动创建本地工作区，之后启动会先检查已有工作区绑定。不要将真实数据库路径交给演示模式。

## A2 离线评测

仓库内冻结的合成评测集由三种候选检索运行，每种对 36 道题输出逐题结果：

    cd backend
    python -m app.evaluation_a2

runner 会校验题目、金标准和语料快照的 SHA-256，输出 evaluation/report.json，并同步到 frontend/public/eval-report.json。报告含 sparse、hash256、RRF 指标、门控消融和 mock 生成结果；真实模型生成没有运行时会标为 null。详细口径、语料与复跑方法见 evaluation/README.md。

## 知识包离线命令

先退出个人库的 serve，再在 backend/ 运行；无需前端构建或联网。仅支持已初始化、单所有者、本校校园库中当前可读、完整的已发布 v2 版本。导出前请逐份核对原件、批注、属性和文件名可公开分享；原件保持原字节，不会自动脱敏。

    python -m app.cli package export --version-id 17 --version-id 28 --out campus.zip
    python -m app.cli package import campus.zip --dry-run
    python -m app.cli package import campus.zip
    python -m app.cli package import campus.zip --append d1=42

包须位于工作区及前端目录之外，导出不覆盖已有文件。可选 --description 与 --include-public-url；默认不含链接。导入先校验全部原件、条件与定位并重建索引，只创建待审版本，之后仍需人工发布。相同字节且语义一致时跳过；同名新内容默认冲突，仅明确指定 --append 后追加，替代旧版由审核人另选。命令输出 JSON 映射或安全错误码。异常退出后再次运行 package 会在独占锁下核对恢复标记，仅回收可证明未被数据库引用的本批文件；PACKAGE_RECOVERY_REQUIRED 时保留原库与标记，停写并按配套 SQLite 与 files 备份恢复到新位置，勿按标题批删。

## 备份与恢复

每次启动时，现有 SQLite 数据库会通过 SQLite 在线备份 API 复制到对应工作区的 backups/，并检查数据库完整性和外键。备份可能含个人数据，请限制其文件访问权限并自行安排保留策略。恢复应写入一个新的、不存在的路径，校验后再显式将工作区指向该副本；不要覆盖原数据库。步骤见 docs/部署与恢复手册.md。deploy/scripts/backup.sh 面向已停用的 PostgreSQL/Compose 实验拓扑，不替代本机 SQLite 备份。

## 目录

    backend/       FastAPI 服务、SQLite 初始化、RAG 与测试
    frontend/      Vue 3 + TypeScript + Vite 客户端
    evaluation/    冻结 A2 合成语料、题目、runner 报告与说明
    deploy/        本机交付辅助及退役云实验配置
    docs/          设计、部署、恢复与维护文档

## API 与数据

当前 API 位于 /api/v1/，包括学习、资料、知识治理、对话、系统工作区、隐私和同步等模块。活跃接口数量和迁移状态以 backend/tests/test_route_inventory.py、迁移文件和 backend/app/core/migrations.py 为准。个人/演示工作区各自绑定单一 owner；不提供注册或多用户云端部署流程。

## 验证

后端完整测试在 backend/ 目录运行 python -m pytest -q；前端运行：

    cd frontend
    npm ci
    npm run typecheck
    npm test
    npm run build

GitHub Actions 对后端全量 pytest（含路由清点和迁移测试）及前端类型检查、测试和构建执行同类检查。测试通过只说明对应自动化检查结果，不代表真实模型质量、PG/Redis 部署或干净设备安装已获验收。

## 限制与隐私

本项目面向单校、单人本机工作区；不支持对公网提供服务。默认 mock 与本地哈希检索不代表语义向量效果。使用 BYOK 云端模型时，问答内容会按所选提供方的服务条款处理。旧库 owner 迁移仍需离线人工处置。

## 许可证

项目源码按 MIT License 授权；第三方依赖及素材说明见 THIRD_PARTY_NOTICES.md 与 ASSET_LICENSES.md。素材来源不明的学校字典许可证仍待核实。
