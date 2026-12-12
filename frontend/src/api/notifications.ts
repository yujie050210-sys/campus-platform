import { api } from "./client";
import type {
  NotificationKind,
  NotificationListResponse,
  NotificationReadAllResponse,
  NotificationReadResponse,
  NotificationUnreadCountResponse,
} from "./types";

/** List paginated notifications for current actor. */
export function fetchNotifications(params?: {
  cursor?: number | null;
  limit?: number;
  kind?: NotificationKind | null;
  unread_only?: boolean;
}): Promise<NotificationListResponse> {
  const qs = new URLSearchParams();
  if (params?.cursor != null) qs.set("cursor", String(params.cursor));
  if (params?.limit != null) qs.set("limit", String(params.limit));
  if (params?.kind) qs.set("kind", params.kind);
  if (params?.unread_only) qs.set("unread_only", "true");
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return api<NotificationListResponse>(`/notifications${suffix}`);
}

/** Get unread notification count and per-kind breakdown. */
export function fetchUnreadCount(): Promise<NotificationUnreadCountResponse> {
  return api<NotificationUnreadCountResponse>("/notifications/unread-count");
}

/** Mark a single notification as read. */
export function markNotificationRead(id: number): Promise<NotificationReadResponse> {
  return api<NotificationReadResponse>(`/notifications/${id}/read`, {
    method: "POST",
    body: {},
  });
}

/** Mark all notifications (or all of a kind) as read. */
export function markAllNotificationsRead(
  kind?: NotificationKind,
): Promise<NotificationReadAllResponse> {
  return api<NotificationReadAllResponse>("/notifications/read-all", {
    method: "POST",
    body: kind ? { kind } : {},
  });
}
