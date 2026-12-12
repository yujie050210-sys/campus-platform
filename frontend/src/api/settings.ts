import { api } from "./client";
import type {
  AcademicCalendarCurrentResponse,
  AuthSessionsResponse,
  LlmPutPayload,
  LlmSettings,
  LlmTestPayload,
  LlmTestResponse,
  SchoolListResponse,
  SettingsProfile,
  SettingsProfilePatch,
  UserPreferences,
  UserPreferencesPatch,
} from "./types";

/** Search active schools directory. */
export function fetchSchools(q = "", limit = 20): Promise<SchoolListResponse> {
  const qs = new URLSearchParams({ q, limit: String(limit) });
  return api<SchoolListResponse>(`/schools?${qs.toString()}`);
}

/** Get current user's settings profile. */
export function fetchProfile(): Promise<SettingsProfile> {
  return api<SettingsProfile>("/settings/profile");
}

/** Update current user's editable profile fields. */
export function patchProfile(patch: SettingsProfilePatch): Promise<SettingsProfile> {
  return api<SettingsProfile>("/settings/profile", {
    method: "PATCH",
    body: patch,
  });
}

/** Get current user's persisted preferences. */
export function fetchPreferences(): Promise<UserPreferences> {
  return api<UserPreferences>("/settings/preferences");
}

/** Partially update current user's preferences. */
export function patchPreferences(patch: UserPreferencesPatch): Promise<UserPreferences> {
  return api<UserPreferences>("/settings/preferences", {
    method: "PATCH",
    body: patch,
  });
}

/** Get masked LLM configuration (never returns plaintext key). */
export function fetchLlmSettings(): Promise<LlmSettings> {
  return api<LlmSettings>("/settings/llm");
}

/** Save LLM configuration. */
export function saveLlmSettings(payload: LlmPutPayload): Promise<LlmSettings> {
  return api<LlmSettings>("/settings/llm", {
    method: "PUT",
    body: payload,
  });
}

/** Delete saved LLM configuration and revert to mock. */
export function deleteLlmSettings(): Promise<{ ok: boolean }> {
  return api<{ ok: boolean }>("/settings/llm", {
    method: "DELETE",
  });
}

/** Test draft or saved LLM configuration without persisting to DB. */
export function testLlmSettings(payload?: LlmTestPayload): Promise<LlmTestResponse> {
  return api<LlmTestResponse>("/settings/llm/test", {
    method: "POST",
    body: payload ?? {},
  });
}

/** Fetch current academic calendar / teaching week status (read-only). */
export function fetchCalendarCurrent(term?: string): Promise<AcademicCalendarCurrentResponse> {
  const trimmed = term?.trim();
  const qs = trimmed ? `?${new URLSearchParams({ term: trimmed }).toString()}` : "";
  return api<AcademicCalendarCurrentResponse>(`/academics/calendar/current${qs}`);
}

/** Change current user's password (revokes all active sessions). */
export function changePassword(
  old_password: string,
  new_password: string,
): Promise<{ ok: boolean; relogin_required?: boolean }> {
  return api<{ ok: boolean; relogin_required?: boolean }>("/auth/password", {
    method: "PATCH",
    body: { old_password, new_password },
  });
}

/** List current user's active sessions. */
export function fetchSessions(): Promise<AuthSessionsResponse> {
  return api<AuthSessionsResponse>("/auth/sessions");
}

/** Revoke a specific session owned by current user. */
export function revokeSession(sessionId: number): Promise<{ ok: boolean }> {
  return api<{ ok: boolean }>(`/auth/sessions/${sessionId}`, {
    method: "DELETE",
  });
}
