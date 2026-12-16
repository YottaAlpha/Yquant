// harness/src/core/graphRunner.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Reusable UI-agnostic typed State Machine GraphRunner with SQLite/JSONL
 * checkpointing, budget enforcement, event streaming, and HITL interrupts.
 */

import type { BudgetTracker } from "./budget.js";
import type { HarnessTraceEvent, SessionStore } from "./sessionStore.js";

export interface HumanInterrupt {
  reason: string;
  prompt: string;
  options: string[];
  payload?: Record<string, unknown>;
}

export interface NodeResult<TState> {
  state: TState;
  nextNode: string | null;
  interrupt?: HumanInterrupt;
}

export interface GraphRunContext {
  sessionId: string;
  budget: BudgetTracker;
  emit: (event: Omit<HarnessTraceEvent, "timestamp" | "sessionId">) => void;
}

export type GraphNodeHandler<TState> = (
  state: TState,
  ctx: GraphRunContext
) => Promise<NodeResult<TState>>;

export interface GraphRunOutcome<TState> {
  sessionId: string;
  status: "completed" | "awaiting_human" | "stopped";
  lastNode: string;
  state: TState;
  interrupt?: HumanInterrupt;
  stopReason?: string;
}

export class GraphRunner<TState extends Record<string, unknown>> {
  private readonly nodes = new Map<string, GraphNodeHandler<TState>>();
  private readonly maxTransitions: number;

  constructor(options: { maxTransitions?: number } = {}) {
    this.maxTransitions = options.maxTransitions ?? 40;
  }

  addNode(name: string, handler: GraphNodeHandler<TState>): this {
    this.nodes.set(name, handler);
    return this;
  }

  async run(options: {
    sessionId: string;
    startNode: string;
    initialState: TState;
    budget: BudgetTracker;
    sessionStore?: SessionStore;
    onEvent?: (event: HarnessTraceEvent) => void;
  }): Promise<GraphRunOutcome<TState>> {
    let currentNode: string | null = options.startNode;
    let state = options.initialState;
    let lastNode = options.startNode;
    let steps = 0;

    const emit = (partial: Omit<HarnessTraceEvent, "timestamp" | "sessionId">) => {
      const ev: HarnessTraceEvent = {
        timestamp: new Date().toISOString(),
        sessionId: options.sessionId,
        ...partial,
      };
      options.sessionStore?.appendEvent(ev);
      options.onEvent?.(ev);
    };

    while (currentNode !== null) {
      steps += 1;
      if (steps > this.maxTransitions) {
        const reason = `Exceeded maxTransitions (${this.maxTransitions}).`;
        emit({ type: "error", node: currentNode, summary: reason });
        return {
          sessionId: options.sessionId,
          status: "stopped",
          lastNode,
          state,
          stopReason: reason,
        };
      }

      const activeNode: string = currentNode;
      const handler = this.nodes.get(activeNode);
      if (!handler) {
        throw new Error(`GraphRunner: unknown node '${activeNode}'.`);
      }

      lastNode = activeNode;
      emit({ type: "node_enter", node: activeNode, summary: `Entering node '${activeNode}'` });

      try {
        options.budget.assertWithinLimits();
        const outcome = await handler(state, {
          sessionId: options.sessionId,
          budget: options.budget,
          emit,
        });
        state = outcome.state;
        options.sessionStore?.saveCheckpoint(options.sessionId, activeNode, state);
        emit({
          type: "node_exit",
          node: activeNode,
          summary: `Completed '${activeNode}' -> ${outcome.nextNode ?? "END"}`,
        });

        if (outcome.interrupt) {
          emit({
            type: "human_interrupt",
            node: activeNode,
            summary: outcome.interrupt.reason,
            data: outcome.interrupt.payload,
          });
          return {
            sessionId: options.sessionId,
            status: "awaiting_human",
            lastNode: activeNode,
            state,
            interrupt: outcome.interrupt,
          };
        }

        currentNode = outcome.nextNode;
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        emit({ type: "error", node: activeNode, summary: msg });
        options.sessionStore?.saveCheckpoint(options.sessionId, activeNode, state);
        return {
          sessionId: options.sessionId,
          status: "stopped",
          lastNode: activeNode,
          state,
          stopReason: msg,
        };
      }
    }

    emit({ type: "complete", node: lastNode, summary: "Workflow completed cleanly." });
    return {
      sessionId: options.sessionId,
      status: "completed",
      lastNode,
      state,
    };
  }
}
