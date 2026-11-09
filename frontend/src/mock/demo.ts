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
