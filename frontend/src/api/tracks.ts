import { api } from "./client";

export type TrackSchoolItem = {
  id: number;
  school_name: string;
  major_name: string;
  exam_subject: string;
  retest_line: number | null;
  admission_ratio: string | null;
  status: "known" | "unknown";
  reason_code: "source_missing" | "source_blocked" | "field_unpublished" | null;
  source_ref: Record<string, unknown>;
};

export type TrackOverview = {
  done: number;
  total: number;
  progress: number;
  heat: number[];
  streak: number;
};

export const fetchSchools = () => api<{ items: TrackSchoolItem[] }>("/tracks/schools");
export const fetchOverview = () => api<TrackOverview>("/tracks/overview");
