# A2 冻结评测

本目录保存可离线复跑的合成 RAG 评测快照、36 道题的金标准和当前报告。评测不读取 backend/data/、演示数据库或真实用户工作区。

## 快照

- 冻结日期 / split date：2026-12-16。
- questions.json 同时包含题目、来源文档元信息、段落语料、切分参数与画像；SHA-256 以快照字段为准。runner 用 UTF-8 JSON、键排序、紧凑分隔符并排除 corpus_sha256 字段后计算摘要，任何题目、金标准、语料或元数据改动都会导致校验失败。
- 语料含 2023 级和 2024 级两版学籍规定、待审核第二课堂资料、其他院系资料和已发布但相似主题的材料。documents[].effective 保存合成文档的历史有效期元数据，本离线实验不按该日期过滤；资格过滤仅使用发布状态、题目年级画像及院系。split_date 是冻结日期，不是查询的有效日期，也不以运行当天日期判定文档过期。题目分别使用 2023/2024 年级 profile。
- 学校/院系/默认年级画像：重庆文理学院（合成画像）/人工智能学院/2023级。无真实学生数据。
- 分块调用现有 rag.chunking.split_hierarchy：parent target/max 1000/1400，child target/overlap/hard limit 320/50/600。
- 候选预算为 36，cross-reference 关闭。排序用所有候选文档计算；可见回答评测另做已发布状态、年级及院系资格过滤。

## 题目构成

| 组别 | 数量 | 计数口径 |
|---|---:|---|
| 12 个事实 | 24 | 每个事实一条直述和一条口语改写；两种问法属于同一个 fact_id + profile_grade 组 |
| 3 个版本冲突 | 6 | 30/32 学分、平时成绩 40%/50%、缺课 1/3 与 1/4；各对 2023 和 2024 年级提问 |
| 负例 | 6 | 待审核、院系不符，以及相似主题但无对应答案 |
| **总计** | **36** | 24 positive paraphrases + 6 conflict profiles + 6 negative |

每题固定 id/group/fact_id/profile_grade/expected_version/expected_locator/expected_keywords。排序指标先在同一事实和年级的改写组内平均，再让事实组等权；改写不当作独立事实样本。冲突事实按事实与年级画像区分组。版本误用统计 rank-1 候选版本不同于金标准版本的正例组数，单独报告，不从过滤后候选计算排序指标。

## 方法与指标

- sparse：现有分词器 + BM25 形式的词项检索。
- hash256：现有 256 维字符 unigram/bigram 哈希嵌入与 cosine 排序。
- rrf：上述两路以固定 RRF 常数 60 融合。
- 三路共享一个语料快照、候选预算 36 与确定性 tie-break；cross-reference 关闭。
- hit_at_1、mrr、recall_at_5 使用未作权限/门控过滤的原始候选排序，避免将可见性收益算成排序收益。
- wrong_version 为原始 rank-1 版本不符的正例事实/画像组数，包含资格过滤会移除的文档；它描述排序的版本混淆，不表示最终回答实际引用了错误版本。negative_false_answer_rate 为负例中有合格已发布证据通过门控的比例；positive_false_refusal_rate 为正例未找到可见且通过门控证据的事实组平均比例。
- 逐题输出保存状态、命中/排名、期望与检出的版本和定位，以及 failure_reason。status/hit/rank 对应原始排序；门控与资格过滤后的回答结果另记 answer_status/answer_failure_reason。负例的 status 是 refused/false_answer，selected_version/selected_locator 与 gate_passed 记录过滤及门控后的证据。金标准段落即使在第 14 位被门控选中，也仍是排序 miss。

门控消融复用 RRF 的原始排序，仅切换 gate。阈值在独立的 development.json 上标定：它含 6 个正、6 个负图书馆/服务问答，与冻结测试集主题分开；其规范化摘要也由 runner 校验。runner 在不读取冻结题集标签的条件下，对 production/strict/lenient 三个预声明阈值预设运行 12 对，按平衡准确率选择，并将每轮逐对判定、误答/误拒数、所选阈值与开发集 SHA-256 写进报告。该小型合成开发集仅确定本次离线实验阈值，不会改写应用生产门控常量。冻结 36 题不用于调参。门控行中的排序指标保持不变，负例误答率单独展示门控影响。

当前 12 对开发样本上 production 与 strict 的平衡准确率均为 1.0，误答和误拒均为 0；按预设声明顺序选择 production。该开发集能区分 lenient，但不能证明 production 优于 strict，亦未验证更广泛主题或真实文档的阈值质量。production 预设与生产检索常量有回归断言，防止二者静默漂移；开发集内容或预设变更必须同步更新其摘要并重生成报告。

## 运行

从仓库根目录执行：

    cd backend
    python -m app.evaluation_a2

可用 --snapshot 指向另一份快照；修改必须提供与内容匹配的新摘要。也可用 --output 和 --frontend-output 覆盖两份报告目的路径。成功运行会写 evaluation/report.json 和 frontend/public/eval-report.json，并在终端打印候选、门控指标和逐题失败原因。

报告 schema 为 a2-v1，对齐 frontend/src/api/evalReport.ts。generation.mock 是本轮实跑的确定性抽取式 MockLLMProvider 结果，不代表真实语义模型能力；generation.real: null 表示真实模型实验未执行。未执行的数据均为 null/unknown，不填猜测值。

mock 的 correctness_avg 对正例要求未拒答且全部金标准关键词出现在答案中，对负例要求拒答。refusal_accuracy 对正例要求未拒答，对负例要求拒答，不评价答案内容。这两项都先对同一 fact_id + profile_grade 的正例改写组取平均，再将 18 个正例组与 6 个单独负例组等权平均，共 24 组，负例拒答也计入 correctness_avg。citation_support_rate 是可复现的关键词代理：正例未拒答、至少一个有效引用，且每个被引段落包含该题全部 expected_keywords 才计 1；拒答或引用不支持计 0，只对 18 个正例事实/画像组按组内平均、组间等权计算，排除负例。三项均不是将 36 行直接等权平均，引用支持代理不替代真实生成的人工逐主张支持性评审。证据头版本号来自冻结文档元信息的 version_no 或版本标识 -vN 后缀，无法确定时标 unknown。

## 复现性

backend/tests/test_evaluation_a2.py 检查快照摘要和 36 题分组、每个正例的金标定位与关键词子串、缺课题的教学周数比例口径、三路各 36 个结果、边界指标、同一快照重复运行结果一致（排除 generated_at）、报告字段契约和真实生成 unknown。它还核对仓库内两份报告字节一致，并与当前快照的重跑结果比较。浮点分数与 tie-break 均由固定实现决定；runner 不请求网络，也不调用应用数据库。

在 backend/ 执行 python -m app.evaluation_a2 --check 可只读检查两份已保存报告：先验证字节一致，再排除 generated_at 与重跑结果比较；报告缺失、内容过期或副本不一致时退出码为 1。GitHub Actions 显式运行此检查；发现过期后运行不带 --check 的命令重新生成，并一起审查题目、摘要及两份报告。
