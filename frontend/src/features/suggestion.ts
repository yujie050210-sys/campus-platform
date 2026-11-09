export type Activity = { id: string; name: string; points: number; month: string };
export type Suggestion = { gap: number; body: string; picks: Activity[] };

const round1 = (n: number) => Math.round(n * 10) / 10;

export function computeGap(current: number, target: number): number {
  return Math.max(0, round1(target - current));
}

export function pickActivities(gap: number, activities: Activity[]): Activity[] {
  if (gap <= 0) return [];
  const sorted = [...activities].sort((a, b) => b.points - a.points);
  const picks: Activity[] = [];
  let sum = 0;
  for (const a of sorted) {
    if (sum >= gap) break;
    picks.push(a);
    sum = round1(sum + a.points);
  }
  return picks;
}

export function buildSecondClassSuggestion(current: number, target: number, activities: Activity[]): Suggestion {
  const gap = computeGap(current, target);
  const picks = pickActivities(gap, activities);
  const body =
    gap <= 0
      ? "第二课堂已达标，保持即可。"
      : `第二课堂还差 ${gap} 分。本月可参加${picks.map((p) => `${p.name}（+${p.points}）`).join(" 与 ")}，建议优先补齐。`;
  return { gap, body, picks };
}