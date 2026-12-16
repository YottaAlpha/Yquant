// harness/src/bridge/yquoterBridge.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Persistent Stdio MCP Client for Yquoter (yquoter-server / python -m yquoter.interfaces.mcp.server).
 *
 * Allows Yquant's TypeScript Agent Harness and Ink TUI to federate Yquoter's
 * 17 financial research tools (symbol search, live quotes, company profiles,
 * PE/PB valuation factors, SEC EDGAR filings, XBRL/CN financials, news, and
 * base reports) directly alongside Yquant's 13 quantitative engine tools with
 * zero code duplication.
 */

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { z } from "zod";
import { resolvePythonExecutable } from "./pythonResolver.js";

export const YquoterStatusSchema = z
  .object({
    default_source: z.string(),
    available_sources: z.array(z.string()).default([]),
    sources_detail: z.record(z.unknown()).default({}),
    llm_available: z.boolean().default(false),
    llm_providers: z.array(z.unknown()).default([]),
  })
  .passthrough();

export const YquoterRecordListSchema = z.array(z.record(z.unknown()));

export type YquoterStatusData = z.infer<typeof YquoterStatusSchema>;

export interface YquoterBridge {
  connect(): Promise<YquoterStatusData>;
  close(): Promise<void>;
  isConnected(): boolean;
  callRawTool(toolName: string, args: Record<string, unknown>): Promise<unknown>;

  status(): Promise<YquoterStatusData>;
  search(query: string, market?: string, limit?: number): Promise<Array<Record<string, unknown>>>;
  quote(market: string, code: string): Promise<Array<Record<string, unknown>>>;
  profile(market: string, code: string): Promise<Array<Record<string, unknown>>>;
  factors(market: string, code: string, tradeDate?: string): Promise<Array<Record<string, unknown>>>;
  financials(
    market: string,
    code: string,
    reportType?: string,
    limit?: number
  ): Promise<Array<Record<string, unknown>>>;
  filings(
    market: string,
    code: string,
    formTypes?: string,
    limit?: number
  ): Promise<Array<Record<string, unknown>>>;
  news(market: string, code: string, limit?: number): Promise<Array<Record<string, unknown>>>;
  report(
    market: string,
    code: string,
    startDate?: string,
    endDate?: string,
    language?: string
  ): Promise<string>;
}

export interface YquoterBridgeOptions {
  pythonPath?: string;
  env?: Record<string, string>;
  cwd?: string;
}

function stripUndefined(input: Record<string, unknown>): Record<string, unknown> {
  const cleaned: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(input)) {
    if (v !== undefined) cleaned[k] = v;
  }
  return cleaned;
}

export const YQUOTER_TOOL_NAMES = new Set<string>([
  "yquoter_status",
  "stock_search",
  "stock_history",
  "stock_realtime",
  "stock_realtime_batch",
  "stock_profile",
  "stock_factors",
  "stock_financials",
  "stock_filings",
  "stock_news",
  "stock_ma",
  "stock_rsi",
  "stock_bollinger",
  "stock_volatility",
  "stock_max_drawdown",
  "stock_report",
]);

export class McpYquoterBridge implements YquoterBridge {
  private client: Client | null = null;
  private transport: StdioClientTransport | null = null;
  private readonly options: YquoterBridgeOptions;
  public readonly pythonExecutable: string;

  constructor(options: YquoterBridgeOptions = {}) {
    this.options = options;
    this.pythonExecutable = resolvePythonExecutable({
      explicitPython: options.pythonPath,
      cwd: options.cwd,
    });
  }

  isConnected(): boolean {
    return this.client !== null;
  }

  async connect(): Promise<YquoterStatusData> {
    if (this.client) {
      return this.status();
    }

    const childEnv: Record<string, string> = {};
    for (const [k, v] of Object.entries(process.env)) {
      if (v !== undefined) childEnv[k] = v;
    }
    if (this.options.env) {
      Object.assign(childEnv, this.options.env);
    }

    this.transport = new StdioClientTransport({
      command: this.pythonExecutable,
      args: ["-m", "yquoter.interfaces.mcp.server"],
      env: childEnv,
      cwd: this.options.cwd,
      stderr: "pipe",
    });

    this.client = new Client(
      { name: "yquant-ts-harness-yquoter-client", version: "0.1.0" },
      { capabilities: {} }
    );
    await this.client.connect(this.transport);
    return this.status();
  }

  async close(): Promise<void> {
    const client = this.client;
    const transport = this.transport;
    this.client = null;
    this.transport = null;
    if (client) await client.close().catch(() => {});
    if (transport) await transport.close().catch(() => {});
  }

  private async invoke<T extends z.ZodTypeAny>(
    toolName: string,
    args: Record<string, unknown>,
    dataSchema: T
  ): Promise<z.infer<T>> {
    if (!this.client) {
      await this.connect();
    }
    const result = await this.client!.callTool({
      name: toolName,
      arguments: stripUndefined(args),
    });

    const contentList = Array.isArray(result.content) ? result.content : [];
    const textBlock = contentList.find(
      (item): item is { type: "text"; text: string } =>
        typeof item === "object" && item !== null && "type" in item && item.type === "text"
    );
    if (!textBlock) {
      throw new Error(`Yquoter MCP tool '${toolName}' returned no text payload.`);
    }

    let parsedJson: unknown;
    try {
      parsedJson = JSON.parse(textBlock.text);
    } catch {
      throw new Error(`Yquoter MCP tool '${toolName}' returned non-JSON: ${textBlock.text.slice(0, 200)}`);
    }

    const base = z
      .object({
        status: z.enum(["ok", "error"]),
        data: z.unknown().optional(),
        error: z.string().optional(),
      })
      .passthrough()
      .parse(parsedJson);

    if (base.status === "error") {
      throw new Error(`Yquoter error in '${toolName}': ${base.error ?? "Unknown error"}`);
    }
    return dataSchema.parse(base.data);
  }

  async callRawTool(toolName: string, args: Record<string, unknown>): Promise<unknown> {
    return this.invoke(toolName, args, z.unknown());
  }

  async status(): Promise<YquoterStatusData> {
    return this.invoke("yquoter_status", {}, YquoterStatusSchema);
  }

  async search(query: string, market?: string, limit = 10): Promise<Array<Record<string, unknown>>> {
    return this.invoke("stock_search", { query, market, limit }, YquoterRecordListSchema);
  }

  async quote(market: string, code: string): Promise<Array<Record<string, unknown>>> {
    return this.invoke("stock_realtime", { market, code, compact: true }, YquoterRecordListSchema);
  }

  async profile(market: string, code: string): Promise<Array<Record<string, unknown>>> {
    return this.invoke("stock_profile", { market, code, compact: true }, YquoterRecordListSchema);
  }

  async factors(
    market: string,
    code: string,
    tradeDate?: string
  ): Promise<Array<Record<string, unknown>>> {
    return this.invoke(
      "stock_factors",
      { market, code, trade_date: tradeDate, compact: true },
      YquoterRecordListSchema
    );
  }

  async financials(
    market: string,
    code: string,
    reportType = "LRB",
    limit = 4
  ): Promise<Array<Record<string, unknown>>> {
    return this.invoke(
      "stock_financials",
      { market, code, report_type: reportType, limit },
      YquoterRecordListSchema
    );
  }

  async filings(
    market: string,
    code: string,
    formTypes = "10-K,10-Q,8-K",
    limit = 8
  ): Promise<Array<Record<string, unknown>>> {
    return this.invoke(
      "stock_filings",
      { market, code, form_types: formTypes, limit },
      YquoterRecordListSchema
    );
  }

  async news(market: string, code: string, limit = 8): Promise<Array<Record<string, unknown>>> {
    return this.invoke("stock_news", { market, code, limit }, YquoterRecordListSchema);
  }

  async report(
    market: string,
    code: string,
    startDate?: string,
    endDate?: string,
    language = "en"
  ): Promise<string> {
    return this.invoke(
      "stock_report",
      { market, code, start_date: startDate, end_date: endDate, language, chart_backend: "svg" },
      z.string()
    );
  }
}

export class MockYquoterBridge implements YquoterBridge {
  public readonly callLog: Array<{ tool: string; args: Record<string, unknown> }> = [];
  private connected = false;

  isConnected(): boolean {
    return this.connected;
  }

  async connect(): Promise<YquoterStatusData> {
    this.connected = true;
    return this.status();
  }

  async close(): Promise<void> {
    this.connected = false;
  }

  async callRawTool(toolName: string, args: Record<string, unknown>): Promise<unknown> {
    this.callLog.push({ tool: toolName, args });
    switch (toolName) {
      case "yquoter_status":
        return this.status();
      case "stock_search":
        return this.search(String(args.query ?? ""), args.market as string | undefined);
      case "stock_realtime":
        return this.quote(String(args.market ?? "us"), String(args.code ?? "AAPL"));
      case "stock_profile":
        return this.profile(String(args.market ?? "us"), String(args.code ?? "AAPL"));
      case "stock_factors":
        return this.factors(String(args.market ?? "us"), String(args.code ?? "AAPL"));
      case "stock_financials":
        return this.financials(String(args.market ?? "us"), String(args.code ?? "AAPL"));
      case "stock_filings":
        return this.filings(String(args.market ?? "us"), String(args.code ?? "AAPL"));
      case "stock_news":
        return this.news(String(args.market ?? "us"), String(args.code ?? "AAPL"));
      case "stock_report":
        return this.report(String(args.market ?? "us"), String(args.code ?? "AAPL"));
      default:
        throw new Error(`Unknown mock Yquoter tool '${toolName}'`);
    }
  }

  async status(): Promise<YquoterStatusData> {
    return {
      default_source: "auto",
      available_sources: ["sec_edgar", "yfinance", "spider"],
      sources_detail: { sec_edgar: { available: true }, yfinance: { available: true } },
      llm_available: false,
      llm_providers: [],
    };
  }

  async search(query: string, market?: string): Promise<Array<Record<string, unknown>>> {
    const q = query.toLowerCase();
    const rows = [
      { market: "us", code: "NVDA", name: "NVIDIA Corporation", exchange: "NASDAQ" },
      { market: "us", code: "AAPL", name: "Apple Inc.", exchange: "NASDAQ" },
      { market: "cn", code: "600519", name: "贵州茅台", exchange: "SSE" },
      { market: "hk", code: "00700", name: "腾讯控股", exchange: "HKEX" },
    ];
    return rows.filter(
      (r) =>
        (!market || r.market === market.toLowerCase()) &&
        (r.code.toLowerCase().includes(q) || r.name.toLowerCase().includes(q))
    );
  }

  async quote(market: string, code: string): Promise<Array<Record<string, unknown>>> {
    return [{ market, code: code.toUpperCase(), latest: 195.4, "change%": 1.25, vol: 45_000_000 }];
  }

  async profile(_market: string, code: string): Promise<Array<Record<string, unknown>>> {
    return [
      {
        CODE: code.toUpperCase(),
        NAME: code.toUpperCase() === "NVDA" ? "NVIDIA Corporation" : "Apple Inc.",
        INDUSTRY: code.toUpperCase() === "NVDA" ? "Semiconductors" : "Technology",
        EXCHANGE: "NASDAQ",
      },
    ];
  }

  async factors(_market: string, code: string): Promise<Array<Record<string, unknown>>> {
    return [{ SECURITY_CODE: code.toUpperCase(), PE_TTM: 28.5, PB_MRQ: 12.1 }];
  }

  async financials(
    _market?: string,
    _code?: string
  ): Promise<Array<Record<string, unknown>>> {
    return [{ report_date: "2025-03-31", filing_date: "2025-05-01", revenue: 95e9, net_income: 24e9 }];
  }

  async filings(_market: string, code: string): Promise<Array<Record<string, unknown>>> {
    return [
      {
        form_type: "10-Q",
        filing_date: "2025-05-01",
        report_date: "2025-03-31",
        title: `${code.toUpperCase()} Q1 10-Q`,
        url: `https://www.sec.gov/Archives/mock/${code}/10q.htm`,
      },
    ];
  }

  async news(_market: string, code: string): Promise<Array<Record<string, unknown>>> {
    return [
      {
        published_at: "2025-06-15",
        title: `${code.toUpperCase()} launches next-gen product cycle`,
        source: "MockWire",
      },
    ];
  }

  async report(_market: string, code: string): Promise<string> {
    return `# Mock Yquoter Report for ${code.toUpperCase()}`;
  }
}
