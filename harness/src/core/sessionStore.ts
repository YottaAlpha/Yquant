// harness/src/core/sessionStore.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Append-only JSONL Session Checkpoint & Trace Store under ~/.yquant/sessions/.
 * Enables crash recovery (/resume), replay, and transparent multi-agent audit trails.
 */

import fs from "node:fs";
import os from "node:os";
import path from "node:path";

export interface HarnessTraceEvent {
  timestamp: string;
  sessionId: string;
  type:
    | "node_enter"
    | "node_exit"
    | "llm_delta"
    | "llm_complete"
    | "tool_call"
    | "safety_check"
    | "diagnostic_complete"
    | "grounding_check"
    | "checkpoint"
    | "human_interrupt"
    | "error"
    | "complete";
  node?: string;
  role?: string;
  summary: string;
  data?: Record<string, unknown>;
}

export interface SessionRecord<TState = Record<string, unknown>> {
  kind: "event" | "checkpoint";
  timestamp: string;
  event?: HarnessTraceEvent;
  node?: string;
  state?: TState;
}

export function resolveSessionsDir(customRoot?: string): string {
  if (customRoot) return path.resolve(customRoot);
  const yquantHome = process.env.YQUANT_HOME?.trim() || path.join(os.homedir(), ".yquant");
  return path.join(yquantHome, "sessions");
}

export class SessionStore {
  public readonly dir: string;

  constructor(sessionsDir?: string) {
    this.dir = resolveSessionsDir(sessionsDir);
  }

  private filePath(sessionId: string): string {
    const safe = sessionId.replace(/[^A-Za-z0-9._-]+/g, "_");
    return path.join(this.dir, `${safe}.jsonl`);
  }

  private appendRecord(sessionId: string, record: SessionRecord): void {
    fs.mkdirSync(this.dir, { recursive: true });
    fs.appendFileSync(this.filePath(sessionId), `${JSON.stringify(record)}\n`, "utf-8");
  }

  appendEvent(event: HarnessTraceEvent): void {
    // Skip high-frequency token deltas from disk log to keep JSONL traces compact and crisp.
    if (event.type === "llm_delta") return;
    this.appendRecord(event.sessionId, {
      kind: "event",
      timestamp: event.timestamp,
      event,
    });
  }

  saveCheckpoint<TState extends Record<string, unknown>>(
    sessionId: string,
    node: string,
    state: TState
  ): void {
    this.appendRecord(sessionId, {
      kind: "checkpoint",
      timestamp: new Date().toISOString(),
      node,
      state,
    });
  }

  loadLatestCheckpoint<TState>(sessionId: string): { node: string; state: TState } | null {
    const fp = this.filePath(sessionId);
    if (!fs.existsSync(fp)) return null;
    const lines = fs.readFileSync(fp, "utf-8").split(/\r?\n/).filter(Boolean);
    let latest: { node: string; state: TState } | null = null;
    for (const line of lines) {
      try {
        const rec = JSON.parse(line) as SessionRecord<TState>;
        if (rec.kind === "checkpoint" && rec.node && rec.state) {
          latest = { node: rec.node, state: rec.state };
        }
      } catch {
        continue;
      }
    }
    return latest;
  }

  readTraces(sessionId: string): HarnessTraceEvent[] {
    const fp = this.filePath(sessionId);
    if (!fs.existsSync(fp)) return [];
    const lines = fs.readFileSync(fp, "utf-8").split(/\r?\n/).filter(Boolean);
    const events: HarnessTraceEvent[] = [];
    for (const line of lines) {
      try {
        const rec = JSON.parse(line) as SessionRecord;
        if (rec.kind === "event" && rec.event) {
          events.push(rec.event);
        }
      } catch {
        continue;
      }
    }
    return events;
  }

  listSessions(): Array<{ sessionId: string; updatedAt: string; sizeBytes: number }> {
    if (!fs.existsSync(this.dir)) return [];
    const files = fs.readdirSync(this.dir).filter((f) => f.endsWith(".jsonl"));
    return files
      .map((f) => {
        const st = fs.statSync(path.join(this.dir, f));
        return {
          sessionId: f.replace(/\.jsonl$/, ""),
          updatedAt: st.mtime.toISOString(),
          sizeBytes: st.size,
        };
      })
      .sort((a, b) => (a.updatedAt < b.updatedAt ? 1 : -1));
  }
}
