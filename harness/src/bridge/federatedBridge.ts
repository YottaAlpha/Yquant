// harness/src/bridge/federatedBridge.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Dual-MCP Federation coordinator connecting BOTH yquant-server (13 quant/risk/paper tools)
 * and yquoter-server (17 market-data/filings/financials/news/report tools) cleanly.
 */

import type { QuantEngineBridge } from "./mcpBridge.js";
import type { StatusData } from "./schemas.js";
import {
  YQUOTER_TOOL_NAMES,
  type YquoterBridge,
  type YquoterStatusData,
} from "./yquoterBridge.js";

export interface FederationStatus {
  yquant: StatusData;
  yquoter: YquoterStatusData | null;
  yquoterError?: string;
}

export class FederatedBridge {
  public readonly yquant: QuantEngineBridge;
  public readonly yquoter: YquoterBridge | null;

  constructor(yquant: QuantEngineBridge, yquoter: YquoterBridge | null = null) {
    this.yquant = yquant;
    this.yquoter = yquoter;
  }

  /**
   * Connect to yquant-server (required) and yquoter-server (optional, graceful fallback).
   */
  async connectAll(): Promise<FederationStatus> {
    const yquantPromise = this.yquant.connect();
    const yquoterPromise = this.yquoter
      ? this.yquoter
          .connect()
          .then((data) => ({ data, error: undefined as string | undefined }))
          .catch((err) => ({
            data: null as YquoterStatusData | null,
            error: err instanceof Error ? err.message : String(err),
          }))
      : Promise.resolve({ data: null as YquoterStatusData | null, error: undefined });

    const [yquantStatus, yquoterRes] = await Promise.all([yquantPromise, yquoterPromise]);
    return {
      yquant: yquantStatus,
      yquoter: yquoterRes.data,
      yquoterError: yquoterRes.error,
    };
  }

  async closeAll(): Promise<void> {
    await Promise.all([
      this.yquant.close().catch(() => {}),
      this.yquoter ? this.yquoter.close().catch(() => {}) : Promise.resolve(),
    ]);
  }

  async callTool(toolName: string, args: Record<string, unknown> = {}): Promise<unknown> {
    if (YQUOTER_TOOL_NAMES.has(toolName)) {
      if (!this.yquoter) {
        throw new Error(`Yquoter MCP bridge is not attached; cannot call '${toolName}'.`);
      }
      return this.yquoter.callRawTool(toolName, args);
    }
    return this.yquant.callRawTool(toolName, args);
  }
}
