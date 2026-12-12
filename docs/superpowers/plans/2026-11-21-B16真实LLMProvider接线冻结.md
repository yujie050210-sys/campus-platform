# B16 冻结（G3：真实 LLM Provider 接线，三路线通吃）

- 冻结日期：2026-11-21
- 版本：**v5.1（最终开工版）** —— v5 经审查判「可派发」后，另把两条非阻断建议落地（主代码块合成单一可抄版本、k9 措辞）。**无契约方向变更**
- 批次：**B16**（兑现 G3）；后继 **B17**（兑现 G5，必须在 B16 之后）
- **用户授权**：2026-11-21 17:52「要把 G3 和 G5 完成」+ 18:02「api key 可以使用中转站的 key，也可以使用官方 key，同时也支持接本地模型」。**本批据此突破原「不调真实模型」硬边界**。
- 方向：agy（Argon high）2026-11-21 18:00 五项裁定 + 18:05 补充确认，见 §六
- 开工前副本：`tmp/b16-20261121-1810-before/`（3 个产品文件 + `SHA256.txt`）
- 基线：后端 **1410 项 / 31 测试文件**；前端 **34 文件 / 199 用例**；迁移 37 表 / head `0008_track_targets`

---

## 零、范围与第一原则

**用一套 OpenAI 兼容三元组（`base_url` + `api_key` + `model`）同时通吃「中转站 Key / 官方 Key / 本地 LM Studio·Ollama」三条路线，零新增依赖。**

**第一原则：默认 `mock` 一字不动。** 既有 1410 项必须 100% 原样全绿、零 SHA 回填。真实 provider 只在**显式配置**时启用。

### 0.1 为什么这不是「填个 key」

勘察实测（见 §一）：**`build_answer` 根本不调用 `llm.generate`** —— 它是纯抽取式；`MockLLMProvider.generate` 带 `# pragma: no cover` 是**死代码**；`settings.model_provider` 此前**只用于回显标签**，从未据此切换 provider。故本批是**真接线**，不是配置开关。

---

## 一、现状（磁盘逐条核过，2026-11-21 17:55–18:10）

| # | 事实 | 位置 |
|---|---|---|
| 1 | `LLMProvider(Protocol)`：`model: str` + `generate(self, system: str, user: str) -> str` | `rag/answering.py:16-19` |
| 2 | `MockLLMProvider.model = "mock-extractive-v1"`；`generate` 带 **`# pragma: no cover - 由 build_answer 直接构造`**，直接 `return user` | `:22-28` |
| 3 | **`llm: LLMProvider = MockLLMProvider()` 模块级硬编码单例** | `:31` |
| 4 | **`build_answer(query, evidence, scope) -> dict` 不调用 llm**：`_tokens` → `_pick_sentences` → 拼 `- {sentence} [{number}]`；无证据返回 `{"status":"refused","reason_code":"NO_EVIDENCE"}`；有证据返回 `{"status":"answered","answer":...,"citation_ids":used,"reason_code":"OK"}` | `:53-85` |
| 5 | `MAX_ANSWER_CHARS = 1200`；header 含 `《title》（版本 version_no，publisher）[1]`；footer 固定；全 demo 时追加演示声明 | `:13, 74-79` |
| 6 | **`validate_citations(result, evidence)` 已存在**：answered 但无引用 → `CITATION_MISSING`；引用越界 → `CITATION_INVALID`；否则原样返回 | `:88-95` |
| 7 | `settings.model_provider: str = "mock"` | `core/config.py:30` |
| 8 | `model_provider` **此前只回显**：`auth/routes.py:270/295/355/383`、`main.py:80/89` | — |
| 9 | **`config_snapshot_json` 硬编码 `"provider": "mock"`** | `conversations/service.py:258` |
| 10 | embedding 仍是 `HashEmbeddingProvider`（`model="mock-hash-bigram-v1"`，**blake2b** 摘要取模，`:46`） | `rag/embedding.py:27-53` |
| 11 | 文件行数：`config.py` **59**、`answering.py` **95**、`conversations/service.py` **392** | — |

### 1.1 三条既有测试红线（**实测原文，破了就 FAIL**）

```
backend/tests/test_test_isolation.py:319   assert settings.model_provider == "mock"
backend/tests/test_registration.py:658     assert response.json() == {"demo_mode": False, "model_provider": "mock"}
backend/tests/test_registration.py:659     assert set(response.json()) == {"demo_mode", "model_provider"}
backend/tests/conftest.py:113              MODEL_PROVIDER="mock"   ← 全局固定注入
```

- **`test_registration.py` 与 `test_test_isolation.py` 都在 17 钉点表里**（逐文件 grep 确认）。
- `:658` **不只钉键集，还钉死值 `"mock"`** → **默认值严禁改动**。
- `:659` 钉键集 → **`llm_base_url`/`llm_model`/`llm_api_key` 绝不能塞进 `/auth/config` 响应**。
- **`conftest.py:113` 全局注入 `MODEL_PROVIDER="mock"`** 是既有 1410 项全绿的根本保障：只要 mock 分支原封不动，问答行为断言（`test_conversation_lifecycle` 26 项、`test_citation_source_ref` 10 项）也不会红。

### 1.2 钉点风险实测（比预想轻）

```bash
$ grep -rln "answering\|build_answer" backend/tests/*.py
（无输出 → 零测试直接 import）
$ grep -c '"test_agent_confirm.py"' backend/tests/test_academics_timetable.py
1        # 在钉点表里
$ grep -c '"test_conversation_lifecycle.py"' ...   → 0
$ grep -c '"test_citation_source_ref.py"' ...      → 0
$ grep -c '"test_source_refs.py"' ...              → 0
```
agy 另核：**`backend/app/agent/*.py` 对 answering/build_answer/model_provider/llm 零引用** → `test_agent_confirm.py` 虽在钉点表，但**不受本批影响、不需改**。

### 1.3 本机模型环境实测

- **LM Studio 已装**：`~/.lmstudio/bin/lms.exe` 存在；但 **`~/.lmstudio/models` 与 `~/.cache/lm-studio/models` 均空/不存在 → 零已下载模型**。
- **Ollama 未装**（`which ollama` 空、两个常见安装目录空）。
- `127.0.0.1:11434` 与 `127.0.0.1:1234` curl 均无响应 → **服务未启动**。
- → **本地路线不是「现成可用」**，需启服务 + 下模型（几 GB）。故本批**不强制下载本地模型**（agy Q2）。

---

## 二、写集（**4 个文件 = 3 改 + 1 新**）

| 文件 | 说明 |
|---|---|
| `backend/app/core/config.py` | **改**：`:30` 默认值**不动**；新增 4 个字段（见 §3.1） |
| `backend/app/rag/answering.py` | **改**：新增 `OpenAICompatibleLLMProvider` + `build_answer` 的 provider 分支（见 §3.2）。**mock 分支逐字保留** |
| `backend/app/conversations/service.py` | **改 1 处**：`:258` 的 `"provider": "mock"` → `"provider": settings.model_provider` |
| `backend/tests/test_llm_provider_g3.py` | **新增**：**恰 10 个 test function**，禁 parametrize |

**严禁改动**：**任何既有测试**（尤其 17 钉点）、`conftest.py`、`rag/embedding.py`（本批不换 embedding）、`auth/routes.py`（**不得给 `/auth/config` 加键**）、`main.py`、`agent/**`、`frontend/**`、`desktop/**`、依赖清单。

**零新增依赖**：HTTP 客户端用**标准库 `urllib.request`**。

---

## 三、契约

### 3.1 `core/config.py` 新增 4 字段（`:30` 默认值不动）

```python
model_provider: str = "mock"          # ← 严禁改动这一行的值
llm_base_url: str = "http://127.0.0.1:1234/v1"
llm_api_key: str = ""
llm_model: str = "gpt-4o-mini"
llm_timeout_seconds: float = 30.0
```

- 四字段均可由**进程环境变量**覆盖（`LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` / `LLM_TIMEOUT_SECONDS`），沿用既有 `BaseSettings` 机制。
- **⚠️ dotenv 事实（v2 更正）**：`config.py:15` 是 `SettingsConfigDict(env_file=".env", extra="ignore")` —— **它也会读本地 `.env` 文件**，不是「只读进程环境变量」。准确口径：**进程环境变量优先；`BaseSettings` 亦会读本地 `.env`，因此 key 绝不得放入任何 `.env` 文件**。（测试底座已把 `DotEnvSettingsSource.env_file` 临时置 `None`，不影响 1410。）
- **凭据处置（v3 与 dotenv 事实对齐，N6）**：**绝不落库、绝不写进任何 `.env` 文件、绝不回显到 `/auth/config` 或 `/health/*`、绝不写日志**。（来源见上条：进程环境变量优先，`BaseSettings` 亦会读本地 `.env`。）
- 三路线的 `llm_base_url` 形态：中转站 `https://<relay>/v1`；官方 `https://api.openai.com/v1`；LM Studio `http://127.0.0.1:1234/v1`；Ollama `http://127.0.0.1:11434/v1`。

### 3.2 `rag/answering.py` 的 provider 分支

**A. mock 分支（`settings.model_provider == "mock"`）**：`build_answer` **原封不动走现有抽取式逻辑**（`:53-85` 逐字保留，含 header/footer/演示声明/`MAX_ANSWER_CHARS`）。

**B. 真实分支（`settings.model_provider != "mock"`）**：支持 `"openai"` / `"relay"` / `"local"` / `"ollama"` / `"lmstudio"`。

```python
class OpenAICompatibleLLMProvider:
    """标准库 urllib 实现的 OpenAI 兼容客户端，通吃中转/官方/本地。"""
    def __init__(self, base_url: str, api_key: str, model: str, timeout: float): ...
    def generate(self, system: str, user: str) -> str:
        # POST {base_url.rstrip('/')}/chat/completions
        # body: {"model": model, "messages":[{"role":"system",...},{"role":"user",...}], "temperature": 0}
        # api_key.strip() 非空 → 带 Authorization: Bearer <key>
        # 返回 choices[0].message.content
```

**凭据传输安全硬规则（v2 新增 M3，破了即 FAIL）**：
1. **传输层限制按「主机 + key」判，不按 provider 名（v3 修正 N1+N5）**：

   > **v2 的错**：按 `model_provider in {openai,relay}` 强制 HTTPS，会让 §5.2 规定的 `http://127.0.0.1:<port>` **本机 HTTP 桩跑不了**（g02/k5 必失败）；且 `local` + 远程 HTTP + 非空 key 仍会明文发 Bearer（N5 漏洞）。

   **写死规则（统一对所有 provider 生效；v5.1 合成单一可抄版本，采纳建议 2）**：
   ```python
   CFG_ERR = lambda: AppError("LLM_CONFIG_INVALID", "模型服务配置无效", 503)

   # ① 解析防御：strip / urlsplit / hostname 整体包 try（畸形 IPv6 会抛 ValueError）
   try:
       raw = base_url.strip()
       parts = urlsplit(raw)
       host = (parts.hostname or "").lower()
   except ValueError:
       raise CFG_ERR()
   if not host:                                   # 空 host（如 "https:///v1"）
       raise CFG_ERR()
   scheme = parts.scheme.lower()
   if scheme not in {"http", "https"}:
       raise CFG_ERR()

   # ② loopback 判定：ip_address 的 try 与上面【分开】，保留 localhost 回退
   try:
       addr = ipaddress.ip_address(host)
       mapped = getattr(addr, "ipv4_mapped", None)
       if mapped is not None:
           addr = mapped                          # 显式取内层 IPv4 再判
       is_loopback = addr.is_loopback
   except ValueError:
       is_loopback = (host == "localhost")        # localhost. 尾点不匹配 → 非 loopback

   # ③ 非 loopback 必须 https（无论 provider 名、无论有无 key）→ 堵 N5
   if not is_loopback and scheme != "https":
       raise CFG_ERR()

   # ④ timeout 与云端 key
   if timeout <= 0:
       raise CFG_ERR()
   if provider in {"openai", "relay"} and not api_key.strip():
       raise CFG_ERR()
   # loopback 允许 http（本机桩 / LM Studio / Ollama 的正常形态）
   # key 只放 Authorization 头，绝不入 URL/query
   ```
   - **解析防御写死（建议 5/6/7）**：`base_url.strip()` / `urlsplit()` / `.hostname` **三步整体包 `try`**，捕获 `ValueError` → 503 `LLM_CONFIG_INVALID`；**`host` 为空串** → 503；**`settings.llm_timeout_seconds <= 0`** → 503。**这三类都属「配置无效」，不得漏成 500 或混入 502 上游失败**。
   - **`openai`/`relay` 缺 key** 仍单独判 → 503 `LLM_CONFIG_INVALID`（原规则不变）。
   - **`local`/`ollama`/`lmstudio` 允许空 key**，但**若 base_url 非 loopback 仍受 ② 约束**（堵住 N5）。
   - **测试桩用 `http://127.0.0.1:<port>` 属 loopback，合法**，g02/g03/g08/g09/g10 均可用任意 provider 名跑 HTTP 桩。
   - **主机归一化（v5 实测更正 —— v4 描述与 Python 行为相反）**：我在 `.venv`（Python 3.13）实跑：
     ```
     127.0.0.1        is_loopback=True
     127.5.5.5        is_loopback=True     # 整个 127.0.0.0/8
     ::1              is_loopback=True
     ::ffff:127.0.0.1 is_loopback=True     # ← v4 误写「按非 loopback」
     ::ffff:127.0.0.2 is_loopback=True
     ::ffff:8.8.8.8   is_loopback=False    # 穿透看内层，远程仍正确判 False
     localhost.       ValueError → 字符串比 → 非 loopback
     ```
     **真实行为**：`ipaddress.is_loopback` 对 IPv4-mapped **会穿透看内层 IPv4**，故 `::ffff:127.x` 判 True、`::ffff:8.8.8.8` 判 False —— **行为本身是安全正确的**，v4 只是**描述写反了**。
     **写死做法（显式归一化，不依赖隐式穿透）**：
     ```python
     addr = ipaddress.ip_address(host)
     mapped = getattr(addr, "ipv4_mapped", None)
     if mapped is not None:
         addr = mapped          # 显式取内层 IPv4 再判，语义清晰
     is_loopback = addr.is_loopback
     ```
     `localhost.`（尾点）**仍按非 loopback**（ValueError → 只比 `"localhost"` 精确串）。**不得为了宽容本地而放宽远程 HTTP 限制**。
2. **禁用 3xx 自动重定向**：`urllib.request` 默认装 `HTTPRedirectHandler`（**我已实测确认**），跨主机重定向会继续携带 `Authorization` → key 泄露路径。**必须自定义 opener 拒绝 3xx**（按上游失败 502 处理），或实现跨 scheme/host 时剥离 `Authorization`。**本批采用「拒绝 3xx」**。
3. **key 只放 Authorization 头**，**绝不放 URL/query**（URL 会进异常与日志）。
4. **异常 message 固定文案（v3 写死，建议 10）**：配置错误统一 **`"模型服务配置无效"`**；上游失败统一 **`"模型服务暂时不可用"`**；**`detail` 一律 `{}`**；`get_llm()` 未知 provider 也用同一配置错误文案。**不得**把 `str(exc)`、上游 body、完整 URL 拼进 message/detail。
5. **错误映射（建议 9）**：上游 **401、403 各一次 → 均 503 `LLM_CONFIG_INVALID`**；**3xx → 502 `GENERATION_ERROR`**；其余 5xx/超时/连接失败/JSON 失败 → 502。g08 内**四类五子例分别断言 code + 固定 message + 空 detail**（401/403 各一次），不只断 code。

**分支纪律（写死）**：
1. **缺 key 的处理**：`model_provider in {"openai","relay"}` 且 `llm_api_key.strip()` 为空 → **直接抛 `AppError("LLM_CONFIG_INVALID", ..., 503)`**，不发请求。
2. **本地允许空 key**：`model_provider in {"local","ollama","lmstudio"}` → 允许空 key 直连本机端口。
3. **分支顺序写死（v2 采纳建议 2）**：**① 先判证据为空 → refused；② 再判缺 key / 非 HTTPS → 503；③ 才发请求**。
   - 证据为空的判据：`not evidence` **或** `not any(item.get("text","").strip() for item in evidence)`（建议 9）→ 返回 `{"status":"refused","answer":"","citation_ids":[],"reason_code":"NO_EVIDENCE"}`，**零外部请求**。
   - 顺序不可颠倒，否则 g07 用 relay + 空 key 会先撞 503，k8 的「无证据零请求」判据不唯一。
4. **prompt 构造**：system 说明「只依据给定资料回答、每个论断必须带 `[n]` 编号、资料未覆盖就拒答」；user 含编号证据列表（`[1] 《title》…正文`）与 query。
5. **引用解析**：从生成文本中用正则提取 `[n]` → `citation_ids`（去重、保序）。**复用既有 `validate_citations(result, evidence)`**（`:88`）的 `CITATION_MISSING` / `CITATION_INVALID`，**不得另写一套校验**。
   - **调用位置说明（建议 3）**：`conversations/service.py:354` **已经**在调 `validate_citations(build_answer(...), evidence)`。**该校验是幂等的**，真实分支内部再调一次无害；**不得删掉 service 的既有调用**。g05/g06 直测时应**显式调用** `validate_citations` 并断言 `status == "error"`。
6. **模型自称拒答**：生成文本含约定标记 `NO_EVIDENCE` → **优先判 refused**（**先于引用解析**，避免「标记 + 引用」产生 answered）；解析后无有效引用 → 由 `validate_citations` 判 `CITATION_MISSING`。
7. **上游失败**：HTTP 5xx / 超时 / 连接失败 / JSON 解析失败 → `AppError("GENERATION_ERROR", ..., 502)`（**响应体不得含 key、不得含上游原始报文**）。
8. **长度（v3 精确化 N9）**：受 `MAX_ANSWER_CHARS = 1200` 约束。**先做安全截断（不切断 `[n]`），再对截断后的最终文本重新解析 `citation_ids`** —— 保证返回的引用编号与最终答案文本一致，不出现「答案里没有但 citation_ids 里有」。
9. **HTTP 健壮性（建议 8）**：请求带 `Content-Type: application/json`、`Accept: application/json`、合理 `User-Agent`；`timeout` 必须 > 0；上游 **4xx（尤其 401/403）映射为 `LLM_CONFIG_INVALID` 503**（配置错），其余 5xx/超时/连接失败/JSON 解析失败 → `GENERATION_ERROR` 502；`choices` 为空或 `content` 非字符串 → 502。

**C. provider 工厂（v2 修正 M2 —— 「单例」表述作废）**：

**问题**：`:31` 的 `llm: LLMProvider = MockLLMProvider()` 是 **import 期求值**。而 §5.2 要求测试在 **runtime** 用 `monkeypatch.setattr(settings, "model_provider", ...)` 切换 —— 静态单例会让所有真实分支用例永远走 mock，k5–k10 必失败。

**写死机制**：
```python
def get_llm() -> LLMProvider:
    """每次调用都读当前 settings，按需构造；不做缓存、不在 import 期发网络请求。"""
    provider = settings.model_provider
    if provider == "mock":
        return MockLLMProvider()
    if provider in {"openai", "relay", "local", "ollama", "lmstudio"}:
        return OpenAICompatibleLLMProvider(
            base_url=settings.llm_base_url, api_key=settings.llm_api_key,
            model=settings.llm_model, timeout=settings.llm_timeout_seconds,
        )
    raise AppError("LLM_CONFIG_INVALID", "模型服务配置无效", 503)   # 未知 provider
```
- **`build_answer` 的真实分支必须调 `get_llm()`**，**不得**用静态 `llm`。
- **不做缓存**（避免 key 生命周期与测试清理问题）；同一测试内可多次切换 provider，工厂每次重新读取。
- `:31` 的 `llm` 可保留为 `MockLLMProvider()` 兼容符号（全仓仅定义处一个引用，无外部负担），但**契约明确 `build_answer` 用工厂**。
- **测试纪律**：只 monkeypatch `settings` 字段，**绝不 monkeypatch `llm`**。
- `OpenAICompatibleLLMProvider` **必须设 `self.model = model`** 以满足 Protocol 的 `model` 属性。

### 3.3 `conversations/service.py:258`

`"provider": "mock"` → **`"provider": settings.model_provider`**。其余键（`top_k`/`chunk_target`/`scope`）与整段 SQL 一字不动。

> B12 的两段式短事务、`BEGIN IMMEDIATE` 写锁内重验、取消/来源撤回逻辑**全部不动** —— 真实 provider 的外部等待天然发生在「无事务生成」阶段，符合既有设计。

---

## 四、不做

1. **不改默认 `model_provider`**（死保 `"mock"`）。
2. **不给 `/auth/config` 或 `/health/*` 加任何键**。
3. **不改任何既有测试**、不改 `conftest.py`、不回填任何 SHA。
4. **不换 embedding**（`HashEmbeddingProvider` 保留；真实 embedding 属后续批次）。
5. **不加依赖**（只用标准库 `urllib.request`）。
6. **不下载本地模型**（几 GB，非本批必需）。
7. **不做 60 例人工主观评测**（诚实标未执行）。
8. **不把 key 写进任何文件/日志/响应**（含异常 message/detail、`latency_json`、`config_snapshot_json`）。
9. **不改 `main.py` 的 `model_calls`**：它是**历史静态 liveness 字段，不是调用计数器**，B16 后仍为 `0`。**不得用它证明真实调用次数**（签账时也不得误读）。
10. 不做 G5 打包（属 B17）。

---

## 五、验收 k1–k10

| 编号 | 判据 |
|---|---|
| **k1** | 写集恰 4 文件；`config.py:30` 默认值仍 `"mock"`；`/auth/config` 响应仍**恰两键**；既有测试与 conftest **零改动** |
| **k2** | **既有 1410 项原样全绿**（0 failed / 0 skipped / 0 xfailed）；`--collect-only` = **1420**（1410 + 10） |
| **k3** | `test_c14` 单跑 PASS：17 钉点字节未变、`definition_count == 375` |
| **k4** | 新测 `test_llm_provider_g3.py` **恰 10 个 test function**、0 parametrize、0 skip/xfail；用 **`ThreadingHTTPServer` 在 `127.0.0.1:0` 起真实 HTTP 服务**（不依赖外网、不用真实 key） |
| **k5** | **中转 + 官方两模式都实测**（g02 内 `for provider in ("relay","openai")` 环回，**不 parametrize**）：桩收到的请求头含 `Authorization: Bearer <key>`；**API 层断言 `assistant["answer_status"] == "answered"` 且 `assistant["citations"]` 中存在 `citation_no == 1`**（v3 修正 N4：`status`/`citation_ids` 是 `build_answer` 内部形状，**API 层真实字段是 `answer_status` + `citations[]`**，见 `service.py:78/81`） |
| **k6** | **本地三模式都实测**（g03 内 `for provider in ("local","ollama","lmstudio")` 环回）+ 空 key + **loopback HTTP 桩** → **API 层**断 `assistant["answer_status"] == "answered"`，不抛 LLM_CONFIG_INVALID。<br>**非 loopback 拒绝子例改由 direct 层承担（v4 修正 N14）**：`local` + 非 loopback `http://` + 非空 key 的 **503 断言移入 g04**（direct，`pytest.raises(AppError)` 断 `status_code==503`）。**g03 不含 503 子例** —— API 层的 AppError 会被 `service.py:175` 吞成 `answer_status="error"` + HTTP 200，**观测不到 503** |
| **k7** | **配置无效拒答（direct 层，g04 承担）**：直调 `build_answer`，**三种子例** —— ① `openai`/`relay` + **空 key**；② **任意 provider + 非 loopback 的 `http://`**；③ **`local` + 非 loopback `http://` + 非空 key**（原 k6 的 N5 子例，v4 移来此处）→ 全部 `pytest.raises(AppError)`，**`exc.value.status_code == 503`、`code == "LLM_CONFIG_INVALID"`**；**桩服务端零请求**。**不断 HTTP 状态码**（见 §5.0） |
| **k8** | **引用校验三态（direct 层）**：漏引 → `CITATION_MISSING`；越界引用（如 `[9]` 而只有 2 条证据）→ `CITATION_INVALID`（两者显式调 `validate_citations` 断 `status=="error"`）；无证据 → `NO_EVIDENCE` 且**零外部请求** |
| **k9** | **上游失败（direct 层）**：5xx / 超时 / 3xx 重定向 → `pytest.raises(AppError)`，**`exc.value.status_code == 502`、`code == "GENERATION_ERROR"`**；上游 **401、403 各一次 → 均 503 `LLM_CONFIG_INVALID`**。**`exc.value.message` 为固定文案、`detail` 为空、不含 api_key / 上游 body / 完整 URL** |
| **k10** | **B12 生命周期不破**：慢响应期间**并发取消** → `USER_CANCELLED`；**来源撤回** → `SOURCE_UNAVAILABLE`；`config_snapshot_json.provider` 写入真实 provider 名 |

### 5.0 测试层级（**写死，v2 修正 M1 —— 这是 v1 最严重的错**）

**磁盘事实（我已实测）**：`conversations/service.py:173-180` 用 **`except Exception`** 捕获 `_answer` 的**所有**异常，转成 assistant 终态 `{"status":"error","reason_code": exc.code if isinstance(exc, AppError) else "GENERATION_ERROR"}`，`snapshot/evidence` 置空；HTTP 层仍 **200**。`test_conversation_lifecycle.py:567-592`（test_stage2）**已钉死这个行为**。

→ **v1 的 k7/k9 写「HTTP 503/502」在 API 层根本观测不到**，且与 §5.2「断 `response.json()["code"]`」互斥。**必须按层级分开**：

| 层级 | 用例 | 断言方式 |
|---|---|---|
| **direct（直调 `answering.build_answer`）** | **g04 / g05 / g06 / g07 / g08** | `pytest.raises(AppError)` → 断 **`exc.value.status_code == 503/502`** 与 **`exc.value.code == "LLM_CONFIG_INVALID"/"GENERATION_ERROR"`**；g05/g06 另**显式调 `validate_citations`** 断 `status == "error"` + `reason_code`。**不查 Message 表**（direct 不涉及）。桩请求计数：g04/g07 = **0**；**g08 = 5**（5xx / 超时 / 3xx 重定向 / **401** / **403**，**401 与 403 各发一次**，v4 采纳建议 9） |
| **API / service** | **g02 / g03**（正常回答）、**g09 / g10**（取消/撤回） | 断 HTTP 200 + **`assistant["answer_status"]`** / **`assistant["reason_code"]`** / **`assistant["citations"][i]["citation_no"]`**（**JSON dict 下标访问，不是属性访问**） |
| **hybrid** | **g01** | API 部分断 `/auth/config` 恰两键；**另含 direct 部分**验证 mock 分支仍走抽取式（v3 标注 N7） |

**纪律修正**：
- §5.2 原「错误码断 `response.json()["code"]`」**只适用于 API 层的 AppError 直抛场景**；本批 API 层用例按 `assistant["reason_code"]` 断。
- 「拒答/失败不得留脏答复」**只适用于 direct 测试**。**API 层的 error 终态是 B12 有意设计，不是脏答复**，不得据此判 FAIL。
- **不改 `service.py` 让 AppError 透传**（那会推翻 B12 与 test_stage2，超出 4 文件写集）。

### 5.1 十个 test function 清单（禁 parametrize）

| # | 函数名 | 覆盖 |
|---|---|---|
| g01 | `test_g01_default_mock_unchanged_and_config_two_keys` | k1：默认 mock、`/auth/config` 恰两键、mock 分支走抽取式 |
| g02 | `test_g02_relay_bearer_key_and_cited_answer` | k5（**函数内环回 relay + openai 两模式**，函数名保留历史命名，覆盖以本备注为准） |
| g03 | `test_g03_local_no_key_direct_connect` | k6（**API 层环回 local + ollama + lmstudio 三模式**；**非 loopback 拒绝子例已移至 g04**，见 N14） |
| g04 | `test_g04_config_invalid_503_no_request` | k7（**direct 层三子例**：云端缺 key / 任意 provider 非 loopback http / local 非 loopback http + key。**v4 改名**，原名只体现「云缺 key」） |
| g05 | `test_g05_citation_missing_when_no_bracket` | k8 漏引 |
| g06 | `test_g06_citation_invalid_when_out_of_range` | k8 越界 |
| g07 | `test_g07_no_evidence_refused_without_request` | k8 无证据 |
| g08 | `test_g08_upstream_5xx_and_timeout_502_no_secret_leak` | k9（**环回 5xx / 超时 / 3xx / 401 / 403 五子例**，桩计数 **5**；函数名保留历史命名，**报告引用时不得只写 5xx/超时**） |
| g09 | `test_g09_cancel_during_slow_generation_user_cancelled` | k10 取消 |
| g10 | `test_g10_source_withdrawn_during_generation_and_provider_snapshot` | k10 撤回 + snapshot |

### 5.2 测试实现纪律

- **桩服务端**：`ThreadingHTTPServer(("127.0.0.1", 0), Handler)`，取 `server_address[1]` 作端口；`monkeypatch.setattr(settings, "llm_base_url", f"http://127.0.0.1:{port}/v1")`；**`finally` 必须 `shutdown()` + `server_close()`**。
- **切 provider**：`monkeypatch.setattr(settings, "model_provider", "relay")` 等；**不得改 conftest 的全局 mock 注入**。
- **环回隔离（写死；v4 修正 N13 —— 我把社区字段串用了）**：**g02/g03 每次必须用不同的 `client_request_id`（长度 4–64）与不同 conversation** —— 否则 B12 幂等重放会把第二次请求当同一 request 返回旧结果，**测不到第二个 provider**。
  > **⚠️ 字段名实测更正**：conversations 的幂等键是 **`client_request_id`**（`conversations/routes.py:27` `Field(min_length=4, max_length=64)`、`:77` 传入、`service.py:139` 形参）。**`client_message_id` 是社区聊天的字段**（`community/routes.py:20`），**两者不是同一个**。v3 误写社区字段 → 照抄会 **422（缺必填）或 TypeError（无此关键字）**。
  > **g08 是 direct 层**，**五个**失败子例顺序各发一次请求（**5xx / 超时 / 3xx / 401 / 403，401 与 403 各发一次**），**不涉及 conversation / request id**。（v5 修正：v4 此处漏改仍写「四个」，与 §5.0/§5.1 的「五子例、桩计数 5」冲突。）
- **g09/g10 的 provider 写死用 `local`**（配合 loopback HTTP 桩，采纳建议 8），不让执行者自行猜。
- **g02/g03 的 scope 与证据写死（v5 采纳建议 5 —— 这是能否测到 LLM 的前提）**：**必须用 `personal` scope + 合成文档/版本/块**（复用 B12 的 `_source` 造数模式）。
  > **⚠️ 实测控制流**：`conversations/service.py:313` **`if scope == "study"` 会早退走 `study_summary`**（`:314-324`），**根本不到 `build_answer`** → 用 study scope 测不到任何 provider 分支。
  > 也**不要依赖空 campus 数据**（检索为空会在调 LLM 前就 refused）。
- **g08 超时子例参数写死（建议 3）**：用**小的正数** `llm_timeout_seconds`（如 `0.2`）并让桩 `sleep` 更久（如 `0.5`）；**不得用 0**（0 已归为 503 配置无效）。
- **g04 第二/三子例关系（建议 4）**：第二子例「任意 provider + 非 loopback http」逻辑上已覆盖 local；**第三子例保留并标注为 N5 回归用例**（显式证明 local + 远程 HTTP + 非空 key 被拒），不视为重复。
- **g08 报告口径（建议 7）**：函数名保留历史命名，但**交付报告引用时必须写「五子例（5xx / 超时 / 3xx / 401 / 403）」**，不得只写「5xx/超时」。
- **key 注入**：`monkeypatch.setattr(settings, "llm_api_key", "synthetic-test-key")` —— **合成串，不是真实凭据**。
- **零写入验证（v3 按层级改写 N2）**：**仅 direct 层**适用「桩请求计数为 0」这类零调用断言，**不查 Message 表**（direct 不涉及 DB）。**API 层**的 error 终态（`answer_status="error"`）是 **B12 有意设计，不是脏答复**，不得据此判 FAIL；API 层只断言终态字段与 `replayed` 语义正确。
- **断言精确（v2 按层级改，见 §5.0）**：**direct 层**断 `exc.value.status_code` / `exc.value.code`；**API 层**断 `assistant["answer_status"]` / `assistant["reason_code"]`。**不得**用宽泛 `except Exception` 或 `status_code in (...)`。
- **g09/g10 并发纪律（写死，采纳建议 5）**：
  - **g10（来源撤回）可直接复用既有 `service.set_generation_hook`**（`service.py:29/32-34`，`test_conversation_lifecycle.py:125-126` 已用过）—— 它在生成返回后触发，适合撤回场景。
  - **g09（慢 HTTP 期间取消）必须用阻塞 Handler**（`threading.Event` 让桩服务端挂住响应），**不能用 `set_generation_hook`**（后者是生成**返回后**才触发，测不到「生成进行中」）。
  - 用 **`ThreadPoolExecutor`** 发起并发生成 + 取消；**每线程独立 `SessionLocal()`**，**绝不跨线程复用 `db_session` fixture**。
  - **`llm_timeout_seconds` 必须大于等待时长**，否则先撞超时而非取消。
  - **`finally` 必须**：`event.set()` 释放阻塞、`shutdown()` + `server_close()` 关桩、关闭所有独立 Session、**`service.set_generation_hook(None)` 复位**（N8，既有 c3 已用此模式）。

---

## 六、agy 裁定（2026-11-21 18:00 / 18:05，Argon high）

| 问 | 裁定 | 代价 |
|---|---|---|
| **Q1 架构** | **选 A 真接线**：一套 `OpenAICompatibleLLMProvider` + `base_url`/`api_key`/`model` 三元组通吃中转/官方/本地；**默认 `model_provider="mock"` 写死不动**，mock 分支原封不动 | 约 60 行标准库客户端即兑现三条路线，**零新增依赖、零钉点冲突** |
| **Q2 凭据与评测** | **优先中转/官方 OpenAI 兼容形态**，原生兼容本地；**key 只从进程环境变量注入、绝不落盘**。自动化必测用**本机真实 HTTP 桩**（不依赖外网与真 key）；真模型实调为**可选即插即用**（用户现场注入则做 1–2 次单轮探针，**不做 60 例批量刷额度**）；未注入则诚实区分「HTTP 全链路与三模式已实测」与「60 例人工评测未执行」 | 免去几 GB 模型下载与 key 落盘风险；用户给中转/官方/日后开 LM Studio 都能**零改代码**跑通 |
| **Q3 G5 范围** | 真跑完整构建链（frontend build → sidecar:build → **隔离空目录冷启动冒烟** → tauri build 产 NSIS 安装包）；**不做代码签名**（无证书）；诚实标「**本机隔离空目录冷启动验证，非第二台物理干净机**」 | 属 B17，本批不做 |
| **Q4 批次** | **拆 B16（G3）→ B17（G5）严格串行，先 G3 后 G5** | 多一次签收，但确保打进安装包的后端已含真实 Provider，**无需二次重打 PyInstaller** |
| **Q5 钉点保护** | 它替我检索全仓 31 个后端测试文件：`answering.py`/`config.py`/`conversations/service.py` **均不在任何 SHA 钉点**；另核 `agent/*.py` 对 answering 零引用 → `test_agent_confirm.py` 不受影响。**三条红线**：默认值 mock（`test_test_isolation:319`）、`/auth/config` 恰两键（`test_registration:658-659`）、17 钉点与 375 一字不动 | 仅改 3 产品文件 + 1 新测试，即可在 1410 项原样全绿、零 SHA 回填下完成 G3 |
| **18:05 补充** | 我实测补报「`test_registration:658` 还钉死值 `"mock"`」与「本机 LM Studio 零模型」后，它确认**结论不变且更稳**，并指出 **`conftest.py:113` 全局注入 mock** 是既有测试全绿的根本保障 | — |

---

## 七、命令（cwd = 仓库根，严格串行）

```bash
.venv/Scripts/python.exe -m pytest backend/tests/test_llm_provider_g3.py -q
.venv/Scripts/python.exe -m pytest backend/tests/test_academics_timetable.py::test_c14_existing_17_backend_tests_keep_exact_bytes_and_375_definitions -q
.venv/Scripts/python.exe -m pytest backend/tests -q
.venv/Scripts/python.exe -m pytest backend/tests -q --collect-only
```

**先落盘再打印**：argv / cwd / deadline / exit / timed_out / elapsed。
`timeout` / `killed` / `truncated` / 未知 exit **不等于 pass**。
**本批不跑前端测试**（前端零改动）；如需回归可另跑但不得与 pytest 并发。

**可选真模型探针**（用户现场注入环境变量时才做）：只 1–2 次单轮问答，**key 不写任何文件/日志**，报告只记「已实调成功/失败」与 provider 名，**不记 key、不记完整上游报文**。

---

## 八、开工前 SHA

`tmp/b16-20261121-1810-before/`：

| 文件 | SHA-256 | 行数 |
|---|---|---|
| `core/config.py` | `9ca623d48404883b186e47231471175b9f2e3e7fbf3d36e49e14a214a1cfd308` | 59 |
| `rag/answering.py` | `9467970c621f152721674d4dd9cd0f5111b0d6b3d5b4d59a1c81b4bb7930ed46` | 95 |
| `conversations/service.py` | `30245d91dca07935669e0168197a9142fa6ec08f3b40f6a48ba8f2b3805ba813` | 392 |

---

## 九、关系与签收

- **前置**：B15 已签收（1410 / 199 全绿）。
- **后继**：**B17（G5 打包与隔离冷启动）必须在本批之后** —— 否则打进安装包的是旧后端。
- **签收门槛**：k1–k10 全 PASS；4 文件字节与 SHA 齐全；**既有 1410 项原样全绿**；17 钉点与 375 未变；`/auth/config` 仍恰两键；报告与磁盘一一对应，全部实测。
- **⚠️ B15 的 209 基线不再适用（采纳建议 7）**：B16 合法修改了 `config.py` / `answering.py` / `conversations/service.py` 三个文件，**B15 的 `ALL_SRC_SHA256.txt` 必然出现 3 个 FAILED**。**不得把 209 全 OK 当 B16 验收门**；B16 的范围审计改用「**除这 3 个授权文件外，其余 206 行全 OK**」+ 新测试文件为新增。
- **文档更新归属**：`docs/受限项与未验清单_2026-11-21.md` 的 **G3 状态仍是旧值（未验）**。本批坚持 4 文件写集，**故 G3 状态与 G 门签账的更新由 B17 承接**（B17 写集含该文档）。**B16 交付报告须注明「G3 已实测通过，受限清单待 B17 更新」**，避免账目滞后被误读为未完成。
- **G3 签账口径**：本批通过后可签「**OpenAI 兼容真实 Provider 全链路 + 三模式切换已实测（本机真实 HTTP）**」；若用户现场注入了真 key 则另记「真模型单轮实调已验证」；**60 例人工主观评测仍未执行**，不得声称已验。
