/**
 * 前端演示状态：命令面板速记、周视图拖拽结果都先存在浏览器里。
 *
 * 后端一旦补上对应接口，只需要把本文件里的 `addCapture` / `reschedule`
 * 换成 `api()` 调用，页面代码不用改。
 */
import { reactive, watch } from "vue";

export type Capture = {
  id: string;
  title: string;
  date: string;
  minutes: number;
  clock: string;
  createdAt: string;
  synced: boolean;
};

export type DemoState = {
  captures: Capture[];
  /** 任务 id → 新日期；只覆盖展示，不写后端 */
  moves: Record<string, string>;
};

const STORAGE_KEY = "campus.frontend-demo.v1";

const blank = (): DemoState => ({ captures: [], moves: {} });

function load(): DemoState {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return blank();
    const parsed = JSON.parse(raw) as Partial<DemoState>;
    return { captures: parsed.captures || [], moves: parsed.moves || {} };
  } catch {
    return blank();
  }
}

export const demoState = reactive<DemoState>(load());

watch(
  demoState,
  (value) => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(value));
    } catch {
      /* 隐私模式下写入失败时忽略，不影响页面使用 */
    }
  },
  { deep: true },
);

const WEEKDAYS = ["日", "一", "二", "三", "四", "五", "六"];

function iso(date: Date): string {
  const offset = date.getTimezoneOffset() * 60000;
  return new Date(date.getTime() - offset).toISOString().slice(0, 10);
}

export type ParsedCapture = {
  title: string;
  date: string;
  minutes: number;
  clock: string;
  matched: boolean;
};

/**
 * 解析中文速记，例如：
 * 「明天 19:00 复习线代 45 分钟」「后天 90 分钟 写开题报告」「周三 晚上 背单词」
 */
export function parseCapture(input: string, now = new Date()): ParsedCapture {
  const text = input.trim();
  const result: ParsedCapture = { title: text, date: iso(now), minutes: 30, clock: "", matched: false };
  let rest = text;

  const dayOffset = (target: number): Date => {
    const copy = new Date(now);
    const current = (copy.getDay() + 6) % 7; // 0=周一
    let delta = target - current;
    if (delta < 0) delta += 7;
    copy.setDate(copy.getDate() + delta);
    return copy;
  };

  const dayRules: { pattern: RegExp; apply: (m: RegExpMatchArray) => Date | null }[] = [
    { pattern: /(今天|今日)/, apply: () => new Date(now) },
    { pattern: /(明天|明日)/, apply: () => { const d = new Date(now); d.setDate(d.getDate() + 1); return d; } },
    { pattern: /(后天)/, apply: () => { const d = new Date(now); d.setDate(d.getDate() + 2); return d; } },
    {
      pattern: /(下)?(?:周|星期)([一二三四五六日天])/,
      apply: (m) => {
        const index = "一二三四五六日天".indexOf(m[2]);
        const target = index === 6 ? 6 : index;
        const date = dayOffset(target);
        if (m[1]) date.setDate(date.getDate() + 7);
        return date;
      },
    },
    {
      pattern: /(\d{1,2})[月/](\d{1,2})[日号]?/,
      apply: (m) => {
        const date = new Date(now);
        date.setMonth(Number(m[1]) - 1, Number(m[2]));
        return date;
      },
    },
  ];

  for (const rule of dayRules) {
    const match = rest.match(rule.pattern);
    if (match) {
      const date = rule.apply(match);
      if (date) result.date = iso(date);
      rest = rest.replace(match[0], " ");
      result.matched = true;
      break;
    }
  }

  const clockMatch = rest.match(/(\d{1,2})[:：](\d{2})|(\d{1,2})\s*[点時时]/);
  if (clockMatch) {
    const hour = Number(clockMatch[1] ?? clockMatch[3]);
    const minute = Number(clockMatch[2] ?? 0);
    result.clock = `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
    rest = rest.replace(clockMatch[0], " ");
    result.matched = true;
  }

  const hourMatch = rest.match(/(\d+(?:\.\d+)?)\s*(?:个)?\s*小时/);
  const minuteMatch = rest.match(/(\d+)\s*(?:分钟|分)/);
  if (hourMatch) {
    result.minutes = Math.round(Number(hourMatch[1]) * 60);
    rest = rest.replace(hourMatch[0], " ");
    result.matched = true;
  } else if (minuteMatch) {
    result.minutes = Number(minuteMatch[1]);
    rest = rest.replace(minuteMatch[0], " ");
    result.matched = true;
  }

  const title = rest.replace(/\s+/g, " ").trim();
  result.title = title || text;
  return result;
}

export function addCapture(parsed: ParsedCapture): Capture {
  const capture: Capture = {
    id: `cap-${Date.now().toString(36)}`,
    title: parsed.title,
    date: parsed.date,
    minutes: parsed.minutes,
    clock: parsed.clock,
    createdAt: new Date().toISOString(),
    synced: false,
  };
  demoState.captures.unshift(capture);
  return capture;
}

export function removeCapture(id: string): void {
  demoState.captures = demoState.captures.filter((item) => item.id !== id);
}

export function reschedule(taskId: number, date: string): void {
  demoState.moves[String(taskId)] = date;
}

export function resetDemo(): void {
  demoState.captures = [];
  demoState.moves = {};
}

export function weekdayLabel(date: string): string {
  const value = new Date(`${date}T00:00:00`);
  return `周${WEEKDAYS[value.getDay()]}`;
}
