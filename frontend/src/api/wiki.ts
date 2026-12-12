import { api, newIdempotencyKey } from "./client";
import type {
  AgentRunResult,
  PersonalWikiPage,
  WikiCompileInput,
  WikiCompileResponse,
  WikiCompileTask,
  WikiCreateInput,
  WikiPatchInput,
  WikiPlanPreviewInput,
  WikiResolveCandidateInput,
} from "./types";

export async function listPersonalWiki(params?: {
  q?: string;
  status?: string;
  document_id?: number;
}): Promise<{ items: PersonalWikiPage[] }> {
  const query = new URLSearchParams();
  if (params?.q && params.q.trim()) query.set("q", params.q.trim());
  if (params?.status && params.status.trim()) query.set("status", params.status.trim());
  if (params?.document_id != null && Number.isFinite(params.document_id)) {
    query.set("document_id", String(params.document_id));
  }
  const suffix = query.toString() ? `?${query.toString()}` : "";
  return api<{ items: PersonalWikiPage[] }>(`/personal-wiki${suffix}`);
}

export async function getPersonalWiki(wikiId: number | string): Promise<PersonalWikiPage> {
  return api<PersonalWikiPage>(`/personal-wiki/${encodeURIComponent(String(wikiId))}`);
}

export async function createPersonalWiki(
  input: WikiCreateInput,
  idempotencyKey: string = newIdempotencyKey(),
): Promise<PersonalWikiPage> {
  return api<PersonalWikiPage>("/personal-wiki", {
    method: "POST",
    body: input,
    headers: { "X-Idempotency-Key": idempotencyKey },
  });
}

export async function patchPersonalWiki(
  wikiId: number,
  input: WikiPatchInput,
): Promise<PersonalWikiPage> {
  return api<PersonalWikiPage>(`/personal-wiki/${encodeURIComponent(String(wikiId))}`, {
    method: "PATCH",
    body: input,
  });
}

export async function deletePersonalWiki(
  wikiId: number,
  expectedVersion?: number,
): Promise<{ ok: boolean; deleted_id?: number }> {
  const qs =
    typeof expectedVersion === "number" && Number.isInteger(expectedVersion)
      ? `?expected_version=${encodeURIComponent(String(expectedVersion))}`
      : "";
  return api<{ ok: boolean; deleted_id?: number }>(
    `/personal-wiki/${encodeURIComponent(String(wikiId))}${qs}`,
    { method: "DELETE" },
  );
}

export async function resolvePersonalWikiCandidate(
  wikiId: number,
  input: WikiResolveCandidateInput,
): Promise<PersonalWikiPage> {
  return api<PersonalWikiPage>(
    `/personal-wiki/${encodeURIComponent(String(wikiId))}/resolve-candidate`,
    {
      method: "POST",
      body: input,
    },
  );
}

export async function compilePersonalWiki(
  input: WikiCompileInput,
  idempotencyKey: string = newIdempotencyKey(),
): Promise<WikiCompileResponse> {
  return api<WikiCompileResponse>("/personal-wiki/compile", {
    method: "POST",
    body: input,
    headers: { "X-Idempotency-Key": idempotencyKey },
  });
}

export async function getWikiCompileTask(taskId: number): Promise<WikiCompileTask> {
  return api<WikiCompileTask>(`/personal-wiki/compile-tasks/${encodeURIComponent(String(taskId))}`);
}

export async function previewWikiReviewPlan(
  wikiId: number,
  input: WikiPlanPreviewInput,
  idempotencyKey: string = newIdempotencyKey(),
): Promise<AgentRunResult> {
  return api<AgentRunResult>(
    `/personal-wiki/${encodeURIComponent(String(wikiId))}/plan-preview`,
    {
      method: "POST",
      body: input,
      headers: { "X-Idempotency-Key": idempotencyKey },
    },
  );
}
