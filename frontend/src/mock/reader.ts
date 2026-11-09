import type { ReaderDoc, GapRow } from "./demo";

export const demoReaderDoc: ReaderDoc = {
  id: 1, title: "重庆文理学院本科生学籍管理规定", versionNo: 1, publisher: "教务处", effectiveAt: "2023-09-01", grades: ["2023"], locator: "教务〔2023〕12 号",
  sections: [
    { id: "s1", heading: "毕业要求", paragraphs: [
      { id: "p1", text: "学生修完培养方案规定内容，成绩合格，达到毕业要求学分者，准予毕业。", page: 3, anchor: "#s1-p1", hit: true },
      { id: "p2", text: "毕业要求总学分不低于 160 学分。", page: 3, anchor: "#s1-p2", hit: true },
    ] },
    { id: "s2", heading: "学位授予", paragraphs: [
      { id: "p3", text: "平均学分绩点不低于 2.0 且无未解除处分者，授予学士学位。", page: 5, anchor: "#s2-p3", hit: true },
    ] },
  ],
};
export const demoGaps: GapRow[] = [
  { question: "第二课堂怎么加分？", asked: 42, refused: 6, lastAsked: "2026-11-08", suggestion: "补充第二课堂分值认定细则" },
  { question: "毕业设计查重率要求？", asked: 31, refused: 4, lastAsked: "2026-11-07", suggestion: "补充论文查重与答辩规定" },
  { question: "学位证和毕业证区别？", asked: 25, refused: 2, lastAsked: "2026-11-06", suggestion: "补充学位授予细则解读" },
];
export const demoSchools = [
  { name: "重庆大学", line: 320, ratio: "8:1", subject: "408 统考" },
  { name: "西南大学", line: 310, ratio: "6:1", subject: "自命题 808" },
  { name: "重庆邮电大学", line: 300, ratio: "5:1", subject: "自命题 801" },
];
export const demoVersionChanges = [
  { field: "总学分要求", old: "150", new: "160" },
  { field: "学位绩点", old: "1.8", new: "2.0" },
  { field: "生效日期", old: "2021-09-01", new: "2023-09-01" },
];
const clone = <T>(v: T): Promise<T> => Promise.resolve(structuredClone(v));
export const loadReaderDoc = (_id: number) => clone(demoReaderDoc);
export const loadGaps = () => clone(demoGaps);
export const loadSchools = () => clone(demoSchools);