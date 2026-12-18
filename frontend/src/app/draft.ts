/**
 * Carries the request typed while importing over to "Tạo run" (Figma 2.1 → 4.2).
 * Memory only, and tied to the user who typed it, so it never leaks into another session.
 */
export interface RunDraft {
  username: string;
  query: string;
  sessionId?: string;
  importIds: string[];
}

let draft: RunDraft | null = null;

export function saveDraft(next: RunDraft) {
  draft = next;
}

export function readDraft(username: string | undefined): RunDraft | null {
  return draft && draft.username === username ? draft : null;
}

export function clearDraft() {
  draft = null;
}
