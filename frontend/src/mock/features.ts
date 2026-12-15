export type GraduationItem = { key: string; name: string; detail: string; current: string; target: string; status: "ok" | "doing" | "todo"; sourceRef: string };
export type GraduationSummary = { credits: [number, number]; gpa: [number, number]; secondClass: [number, number]; items: GraduationItem[] };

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

const clone = <T>(v: T): Promise<T> => Promise.resolve(structuredClone(v));
export const loadGraduation = () => clone(demoGraduation);