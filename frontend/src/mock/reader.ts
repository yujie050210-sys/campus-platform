/**
 * 选校对比仍为前端演示数据：真实校名 + 虚构分数线/报录比，必须保留「演示模型」标注。
 * 阅读器与知识缺口已接真实后端，数据不再走这里。
 */
export const demoSchools = [
  { name: "重庆大学", line: 320, ratio: "8:1", subject: "408 统考" },
  { name: "西南大学", line: 310, ratio: "6:1", subject: "自命题 808" },
  { name: "重庆邮电大学", line: 300, ratio: "5:1", subject: "自命题 801" },
];

const clone = <T>(v: T): Promise<T> => Promise.resolve(structuredClone(v));
export const loadSchools = () => clone(demoSchools);
