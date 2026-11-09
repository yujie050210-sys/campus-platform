/**
 * 前端演示数据：只用于「先把界面和排版做出来」的阶段。
 *
 * 原则：
 * 1. 所有数据确定性生成（同一日期永远同一结果），刷新不会乱跳，方便反复对稿；
 * 2. 形状尽量贴近将来真实接口的返回，后续把 `demoState` 换成 `api()` 调用即可；
 * 3. 不写入后端，不与 PostgreSQL/SQLite 争数据，重置只影响浏览器本地。
 */

export type HeatCell = { date: string; minutes: number; level: 0 | 1 | 2 | 3 | 4 };

export type ReaderParagraph = {
  id: string;
  text: string;
  page: number;
  anchor: string;
  hit?: boolean;
};

export type ReaderSection = {
  id: string;
  heading: string;
  paragraphs: ReaderParagraph[];
};

export type ReaderDoc = {
  id: number;
  title: string;
  versionNo: number;
  publisher: string;
  effectiveAt: string;
  grades: string[];
  locator: string;
  sections: ReaderSection[];
};

export type GapRow = {
  question: string;
  asked: number;
  refused: number;
  lastAsked: string;
  suggestion: string;
};

export type WeekCourse = {
  weekday: number; // 1=周一 … 7=周日
  start: string;
  end: string;
  title: string;
  place: string;
};

/** 稳定的字符串散列，保证同一日期每次生成同一数值。 */
function hash(text: string): number {
  let h = 2166136261;
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return Math.abs(h);
}

function isoDate(date: Date): string {
  const offset = date.getTimezoneOffset() * 60000;
  return new Date(date.getTime() - offset).toISOString().slice(0, 10);
}

function levelOf(minutes: number): HeatCell["level"] {
  if (minutes <= 0) return 0;
  if (minutes < 25) return 1;
  if (minutes < 60) return 2;
  if (minutes < 110) return 3;
  return 4;
}

/**
 * 生成 12 周热力图（按周分列，周一在上）。
 * 周末与考试周给更高权重，让图看起来像真实学习节奏而不是随机噪点。
 */
export function buildHeatmap(today = new Date(), weeks = 12): HeatCell[][] {
  const cells: HeatCell[][] = [];
  const end = new Date(today);
  // 对齐到本周周日，避免最后一列缺格
  const dayOfWeek = (end.getDay() + 6) % 7; // 0=周一
  end.setDate(end.getDate() + (6 - dayOfWeek));

  for (let w = weeks - 1; w >= 0; w -= 1) {
    const column: HeatCell[] = [];
    for (let d = 0; d < 7; d += 1) {
      const date = new Date(end);
      date.setDate(end.getDate() - w * 7 - (6 - d));
      const key = isoDate(date);
      if (date > today) {
        column.push({ date: key, minutes: 0, level: 0 });
        continue;
      }
      const seed = hash(key);
      const weekend = d >= 5;
      const base = (seed % 100) / 100;
      const minutes = Math.round(base * (weekend ? 150 : 105) + (seed % 7) * 4);
      column.push({ date: key, minutes, level: levelOf(minutes) });
    }
    cells.push(column);
  }
  return cells;
}

export const READER_DOC: ReaderDoc = {
  id: 3,
  title: "重庆文理学院本科生学籍管理规定（演示）",
  versionNo: 1,
  publisher: "重庆文理学院（演示）",
  effectiveAt: "2023-09-01",
  grades: ["2023级"],
  locator: "第二章 课程考核与成绩记载 · 章节 #5",
  sections: [
    {
      id: "s1",
      heading: "第一章 入学与注册",
      paragraphs: [
        {
          id: "p1",
          page: 1,
          anchor: "入学与注册",
          text: "新生持录取通知书和学校规定的有关证件，按期到校办理入学手续。因故不能按期入学者，应当向所在二级学院请假，请假时间一般不超过两周。",
        },
        {
          id: "p2",
          page: 1,
          anchor: "入学与注册",
          text: "未请假或者请假逾期者，除因不可抗力等正当事由以外，视为放弃入学资格。新生入学后三个月内，学校按照国家招生规定进行复查。",
        },
      ],
    },
    {
      id: "s2",
      heading: "第二章 课程考核与成绩记载",
      paragraphs: [
        {
          id: "p3",
          page: 3,
          anchor: "课程考核与成绩记载",
          text: "课程考核成绩由平时成绩和期末考试成绩组成。平时成绩根据考勤、作业、实验、课堂讨论等情况评定。",
        },
        {
          id: "p4",
          page: 3,
          anchor: "课程考核与成绩记载",
          hit: true,
          text: "学生每学期修读的课程总学分原则上不超过三十学分。学有余力的学生可以申请修读辅修专业或者双学位。",
        },
        {
          id: "p5",
          page: 4,
          anchor: "课程考核与成绩记载",
          text: "无故缺课累计超过某门课程教学时数四分之一者，不得参加该课程的考核，课程成绩以零分计。",
        },
      ],
    },
    {
      id: "s3",
      heading: "第三章 休学与复学",
      paragraphs: [
        {
          id: "p6",
          page: 6,
          anchor: "休学与复学",
          hit: true,
          text: "休学一般以一年为期，累计不得超过两年。因患病、创业、参军等原因确需延长者，须经学校批准。",
        },
        {
          id: "p7",
          page: 6,
          anchor: "休学与复学",
          text: "休学期满应当于开学前提出复学申请，经学校复查合格后方可复学。休学期间不享受在校学生待遇。",
        },
      ],
    },
    {
      id: "s4",
      heading: "第四章 毕业与学位",
      paragraphs: [
        {
          id: "p8",
          page: 8,
          anchor: "毕业与学位",
          text: "学生在学校规定年限内，修完教育教学计划规定内容，达到毕业要求的，准予毕业并发给毕业证书。",
        },
      ],
    },
  ],
};

export const VERSION_COMPARE = {
  question: "每学期最多可以修多少学分？",
  rows: [
    {
      versionNo: 1,
      grades: ["2023级"],
      effectiveAt: "2023-09-01",
      answer: "学生每学期修读的课程总学分原则上不超过三十学分。",
      locator: "课程考核与成绩记载 · 章节 #5",
      tone: "old" as const,
    },
    {
      versionNo: 2,
      grades: ["2024级"],
      effectiveAt: "2024-09-01",
      answer: "学生每学期修读的课程总学分原则上不超过三十二学分，学业预警学生不超过二十四学分。",
      locator: "课程考核与成绩记载 · 章节 #3",
      tone: "new" as const,
    },
  ],
};

export const KNOWLEDGE_GAPS: GapRow[] = [
  { question: "转专业需要什么条件？", asked: 46, refused: 41, lastAsked: "11-06", suggestion: "缺少《转专业管理办法》，建议上传教务处最新版" },
  { question: "重修费怎么收？", asked: 38, refused: 35, lastAsked: "11-06", suggestion: "财务处收费标准未入库" },
  { question: "辅修双学位的绩点要求", asked: 33, refused: 30, lastAsked: "11-05", suggestion: "学籍规定只提到可申请，未写门槛" },
  { question: "毕业设计查重率上限", asked: 29, refused: 26, lastAsked: "11-05", suggestion: "现有文档写「按学校规定」，缺少具体数值" },
  { question: "缓考怎么申请？", asked: 27, refused: 22, lastAsked: "11-04", suggestion: "考试管理规定缺失" },
  { question: "奖学金什么时候发？", asked: 24, refused: 19, lastAsked: "11-04", suggestion: "评审办法写了标准，未写发放时间" },
  { question: "四六级报名时间", asked: 21, refused: 18, lastAsked: "11-03", suggestion: "属年度通知，建议按学期上传" },
  { question: "图书馆能借几本书", asked: 18, refused: 4, lastAsked: "11-03", suggestion: "已有文档覆盖，命中率偏低，可补充 FAQ" },
];

/** 固定的课程表：周视图需要一点「底噪」才像真实课表，不代表真实排课。 */
export const WEEK_COURSES: WeekCourse[] = [
  { weekday: 1, start: "08:00", end: "09:40", title: "数据结构", place: "知津楼 A302" },
  { weekday: 1, start: "14:30", end: "16:10", title: "大学英语", place: "明德楼 B105" },
  { weekday: 2, start: "10:00", end: "11:40", title: "操作系统", place: "知津楼 A210" },
  { weekday: 3, start: "08:00", end: "09:40", title: "概率论与数理统计", place: "明德楼 B208" },
  { weekday: 3, start: "16:20", end: "18:00", title: "体育（篮球）", place: "田径场" },
  { weekday: 4, start: "10:00", end: "11:40", title: "计算机网络", place: "知津楼 A401" },
  { weekday: 5, start: "08:00", end: "09:40", title: "数据结构实验", place: "实验楼 C202" },
];

export const DESIGN_SWATCHES = [
  { name: "Action Blue", token: "--color-primary", usage: "主操作、链接、进度" },
  { name: "Sky Blue", token: "--color-primary-on-dark", usage: "暗色区块中的强调" },
  { name: "Ink", token: "--color-ink", usage: "标题与正文" },
  { name: "Muted", token: "--color-muted", usage: "次要说明" },
  { name: "Parchment", token: "--color-parchment", usage: "页面留白区" },
  { name: "Peael", token: "--color-pearl", usage: "表头、内嵌块" },
  { name: "Hairline", token: "--color-hairline", usage: "分割线、卡片描边" },
  { name: "Tile", token: "--color-tile", usage: "暗色沉浸区块" },
];
