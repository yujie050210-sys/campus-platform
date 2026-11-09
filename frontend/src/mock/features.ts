export type GraduationItem = { key: string; name: string; detail: string; current: string; target: string; status: "ok" | "doing" | "todo"; sourceRef: string };
export type GraduationSummary = { credits: [number, number]; gpa: [number, number]; secondClass: [number, number]; items: GraduationItem[] };
export type TrackSubject = { code: string; name: string; scope: string; progress: number; source: string };
export type CertTarget = { name: string; tag: string; scope: string; progress: number; ddl: string; btn: string };
export type ServiceCategory = { icon: string; name: string; det: string; tag: string };
export type ServiceStep = { name: string; det: string; meta: string; state: "done" | "cur" | "todo" };

export const demoGraduation: GraduationSummary = {
  credits: [112, 160], gpa: [2.8, 2.0], secondClass: [6.5, 10],
  items: [
    { key: "credits", name: "总学分", detail: "培养方案要求 ≥ 160 学分", current: "112 / 160", target: "160", status: "doing", sourceRef: "学籍管理规定 v1" },
    { key: "gpa", name: "学分绩点（GPA）", detail: "学位授予要求 ≥ 2.0", current: "2.8 / 2.0", target: "2.0", status: "ok", sourceRef: "学位授予细则 v2" },
    { key: "second", name: "第二课堂学分", detail: "素质拓展要求 ≥ 10 分", current: "6.5 / 10", target: "10", status: "doing", sourceRef: "学籍管理规定 v1" },
    { key: "pe", name: "体质健康测试", detail: "毕业要求 ≥ 50 分", current: "62 / 50", target: "50", status: "ok", sourceRef: "学籍管理规定 v1" },
    { key: "required", name: "必修课程", detail: "全部必修课程考核合格", current: "已通过", target: "合格", status: "ok", sourceRef: "培养方案 2023" },
    { key: "thesis", name: "毕业设计（论文）", detail: "完成并通过答辩", current: "待完成", target: "答辩", status: "todo", sourceRef: "培养方案 2023" },
    { key: "discipline", name: "纪律处分", detail: "无未解除的处分", current: "无", target: "无", status: "ok", sourceRef: "学籍管理规定 v1" },
    { key: "english", name: "学位外语", detail: "CET-4 ≥ 425", current: "468 / 425", target: "425", status: "ok", sourceRef: "学位授予细则 v2" },
  ],
};
export const demoKaoyan = { school: "重庆大学", major: "计算机科学与技术 · 学硕", days: 47, progress: 38, done: 14, total: 36,
  subjects: [
    { code: "101", name: "思想政治理论", scope: "全国统考 · 马原 / 毛中特 / 史纲 / 思修", progress: 45, source: "统考大纲" },
    { code: "201", name: "英语（一）", scope: "全国统考 · 阅读 / 写作 / 翻译 / 完型", progress: 52, source: "统考大纲" },
    { code: "301", name: "数学（一）", scope: "全国统考 · 高数 / 线代 / 概率论", progress: 30, source: "统考大纲" },
    { code: "408", name: "计算机学科专业基础", scope: "目标院校选定 · 数据结构 / 计组 / OS / 网络", progress: 26, source: "重大招生目录" },
  ] as TrackSubject[] };
export const demoCompetition = { days: 86, progress: 45, done: 5, total: 12,
  competitions: [
    { name: "蓝桥杯 · 软件类", level: "国家级", meta: "算法 / 编程 · 个人赛", match: 92, ddl: "报名截止 12-20", joined: true },
    { name: "全国大学生数学建模", level: "国家级", meta: "建模 / 论文 · 3 人组队", match: 88, ddl: "校选报名 03-01", joined: true },
    { name: "天池 · 大数据竞赛", level: "企业级", meta: "数据挖掘 / ML · 线上", match: 85, ddl: "滚动报名", joined: false },
    { name: "互联网+ 创新创业", level: "国家级", meta: "项目 / 路演 · 团队", match: 70, ddl: "校赛 05-10", joined: false },
  ] };
export const demoCert = { days: 33, progress: 60, done: 18, total: 30, streak: 12, heat: [2, 3, 1, 3, 2, 3, 1],
  targets: [
    { name: "大学英语六级 CET-6", tag: "进行中", scope: "听力 / 阅读 / 写作 / 翻译 · 12-12 笔试", progress: 60, ddl: "33 天后笔试", btn: "今日打卡" },
    { name: "计算机等级 · 二级", tag: "已通过", scope: "Python 程序设计 · 2025-09 获证", progress: 100, ddl: "证书已入库", btn: "查看证书" },
    { name: "软考 · 软件设计师", tag: "计划中", scope: "中级 · 2027-05 · 与专业课互补", progress: 0, ddl: "2027-05", btn: "制定计划" },
    { name: "雅思 IELTS", tag: "计划中", scope: "学术类 · 目标 6.5 · 交换 / 保研加分", progress: 0, ddl: "待定", btn: "制定计划" },
  ] as CertTarget[],
  checks: [ { name: "听力 1 套（真题 2025-06）", meta: "25 min", done: true }, { name: "阅读 2 篇（长篇匹配 + 仔细）", meta: "30 min", done: true }, { name: "单词 100（核心词 List 12）", meta: "20 min", done: false }, { name: "翻译 1 段 + 对照复盘", meta: "15 min", done: false } ] };
export const demoServices = {
  categories: [
    { icon: "calendar", name: "请假销假", det: "病假 / 事假审批与销假", tag: "线上" },
    { icon: "file-text", name: "在读证明", det: "中英文在读证明开具", tag: "线上+自助" },
    { icon: "printer", name: "成绩单打印", det: "中文 / 英文成绩单", tag: "线上+自助" },
    { icon: "receipt", name: "费用报销", det: "医保 / 活动经费报销", tag: "线下" },
    { icon: "credit-card", name: "补办学生证", det: "遗失补办 / 火车优惠卡", tag: "线上+线下" },
    { icon: "wrench", name: "宿舍报修", det: "水电 / 家具 / 网络报修", tag: "线上" },
    { icon: "map-pin", name: "户口迁移", det: "迁入 / 迁出办理", tag: "线下" },
    { icon: "award", name: "奖学金申请", det: "评优评奖申报与公示", tag: "线上" },
  ] as ServiceCategory[],
  flow: { name: "开具在读证明（中文）", sourceRef: "教务处办事指南 v2", steps: [
    { name: "登录教务系统提交申请", det: "进入「证明开具」模块，选择在读证明并填写用途。", meta: "线上 · 需统一身份认证", state: "done" },
    { name: "学院教务审核", det: "辅导员 / 教务秘书在线审核学籍状态。", meta: "1-2 工作日 · 审核中短信通知", state: "cur" },
    { name: "自助打印终端取件", det: "审核通过后到自助终端刷身份证打印，自动加盖教务公章。", meta: "行政楼 1 楼大厅 · 工作日 8:30-17:30", state: "todo" },
    { name: "完成 · 英文版另申请", det: "英文版需教务处人工盖章，另走翻译审核流程。", meta: "英文版 +2 工作日", state: "todo" },
  ] as ServiceStep[] },
  cases: [ { name: "在读证明（中文）", state: "审核中" }, { name: "请假 3 天（事假）", state: "已办结" }, { name: "活动经费报销", state: "待提交" } ] };

const clone = <T>(v: T): Promise<T> => Promise.resolve(structuredClone(v));
export const loadGraduation = () => clone(demoGraduation);
export const loadKaoyan = () => clone(demoKaoyan);
export const loadCompetition = () => clone(demoCompetition);
export const loadCert = () => clone(demoCert);
export const loadServices = () => clone(demoServices);