import { resolvePlace } from "../../campus/catalog";

export function meetingPlace(location?: string | null) {
  const text = location?.trim() ?? "";
  if (/线上|在线|网络授课|腾讯会议|网课/.test(text)) {
    return { label: "线上课", matched: false, needsReview: false };
  }
  const place = resolvePlace(text);
  if (!place) {
    return { label: text ? "未匹配 · 保留原文" : "地点待确认", matched: false, needsReview: true };
  }
  const zone = place.zone === "X" ? "星湖" : `红河 ${place.zone} 区`;
  return { label: `${zone} · ${place.name}`, matched: true, needsReview: false };
}
