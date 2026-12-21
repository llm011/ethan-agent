/** Shared shapes for the history-import endpoints (Web + Desktop). */

export interface HistoryImportSession {
  session_id: string;
  title: string;
  session_title?: string;
  snippet?: string;
  source: string;
  mode: string;
  model: string;
  created_at: number;
  updated_at: number;
  message_count: number;
  status: "new" | "changed" | "unchanged" | "empty";
  imported: boolean;
  source_path?: string;
}

export interface HistoryImportFilter {
  session_ids?: string[];
  start?: string;
  end?: string;
  source?: string;
  mode?: string;
  limit?: number;
  scene?: string;
  overwrite?: boolean;
}

export interface HistoryImportPreviewResult {
  sessions: HistoryImportSession[];
  missing?: { session_id: string; error: string }[];
  limit: number;
  has_more?: boolean;
  max_chars?: number;
}

export interface HistoryImportResult {
  imported: { session_id: string; title: string; source_path: string; truncated?: boolean }[];
  updated: { session_id: string; title: string; source_path: string; truncated?: boolean }[];
  skipped: { session_id: string; title: string; reason: string }[];
  errors: { session_id: string; title?: string; error: string }[];
  total: number;
}
