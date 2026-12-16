// harness/src/tui/App.tsx
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * React + Ink Interactive Terminal UI for the Yquant Dual-MCP Agent Harness.
 * Connects simultaneously to yquant-server (13 quant/risk/paper tools) and
 * yquoter-server (17 symbol-search/quote/profile/filings/news/report tools).
 */

import fs from "node:fs";
import path from "node:path";
import React, { useEffect, useState } from "react";
import { Box, Text, useApp, useInput } from "ink";
import {
  type DiagnoseResponse,
  FederatedBridge,
  type QuantEngineBridge,
  type StatusData,
  type YquoterBridge,
  type YquoterStatusData,
} from "../bridge/index.js";
import {
  BudgetTracker,
  type HarnessTraceEvent,
  ScopedToolExecutor,
  SessionStore,
} from "../core/index.js";
import type { LLMProvider } from "../llm/types.js";
import { type ResearchState, runResearchWorkflow } from "../workflows/research.js";
import { PitfallCard } from "./PitfallCard.js";

export interface AppProps {
  bridge: QuantEngineBridge;
  yquoterBridge?: YquoterBridge | null;
  llm: LLMProvider | null;
  initialProfile: string;
  initialSymbols: string;
  useMockData: boolean;
}

interface LogLine {
  id: string;
  kind: "info" | "event" | "error" | "success" | "coach";
  text: string;
}

function parseMarketCode(
  raw: string | undefined,
  fallbackUniverse: string,
  profile: string
): [string, string] {
  const token = (raw || fallbackUniverse.split(",")[0] || "us:AAPL").trim();
  if (token.includes(":")) {
    const [m, c] = token.split(":", 2);
    return [m.toLowerCase(), c.toUpperCase()];
  }
  if (/^\d{6}$/.test(token)) return ["cn", token];
  if (/^\d{5}$/.test(token)) return ["hk", token];
  const mkt = profile.startsWith("cn") ? "cn" : profile.startsWith("hk") ? "hk" : "us";
  return [mkt, token.toUpperCase()];
}

export const App: React.FC<AppProps> = ({
  bridge,
  yquoterBridge = null,
  llm,
  initialProfile,
  initialSymbols,
  useMockData,
}) => {
  const { exit } = useApp();
  const [statusData, setStatusData] = useState<StatusData | null>(null);
  const [yquoterStatus, setYquoterStatus] = useState<YquoterStatusData | null>(null);
  const [profile, setProfile] = useState<string>(initialProfile);
  const [symbols, setSymbols] = useState<string>(initialSymbols);
  const [busy, setBusy] = useState<boolean>(true);
  const [activePhase, setActivePhase] = useState<string>("Connecting dual MCP servers...");
  const [inputValue, setInputValue] = useState<string>("");
  const [logs, setLogs] = useState<LogLine[]>([]);
  const [latestDiagnosis, setLatestDiagnosis] = useState<DiagnoseResponse | null>(null);
  const [latestResearch, setLatestResearch] = useState<ResearchState | null>(null);
  const [tokensUsed, setTokensUsed] = useState<number>(0);
  const [costUsd, setCostUsd] = useState<number>(0);

  const sessionStore = React.useMemo(() => new SessionStore(), []);
  const federated = React.useMemo(
    () => new FederatedBridge(bridge, yquoterBridge),
    [bridge, yquoterBridge]
  );
  const scoped = React.useMemo(
    () => new ScopedToolExecutor(bridge, undefined, yquoterBridge),
    [bridge, yquoterBridge]
  );

  const appendLog = (kind: LogLine["kind"], text: string) => {
    setLogs((prev) => [...prev.slice(-18), { id: `${Date.now()}_${Math.random()}`, kind, text }]);
  };

  useEffect(() => {
    let mounted = true;
    (async () => {
      try {
        const fed = await federated.connectAll();
        if (!mounted) return;
        setStatusData(fed.yquant);
        setYquoterStatus(fed.yquoter);
        setActivePhase("Ready");
        setBusy(false);
        appendLog(
          "success",
          `yquant-server v${fed.yquant.yquant_version} connected (Python ${fed.yquant.python_version}) | ` +
            (fed.yquoter
              ? `yquoter-server federated (${fed.yquoter.available_sources.join(", ")})`
              : `yquoter-server unavailable (${fed.yquoterError ?? "disabled"})`)
        );
        appendLog(
          "info",
          "Try: /search NVIDIA | /filings us:AAPL | /news us:AAPL | /diagnose sma_cross | /paper | or type a strategy idea."
        );
      } catch (err) {
        if (!mounted) return;
        const msg = err instanceof Error ? err.message : String(err);
        setActivePhase("Connection Failed");
        setBusy(false);
        appendLog("error", `Failed to connect to Python MCP bridge: ${msg}`);
      }
    })();
    return () => {
      mounted = false;
      void federated.closeAll();
    };
  }, [federated]);

  const handleCommand = async (raw: string) => {
    const trimmed = raw.trim();
    if (!trimmed) return;

    if (trimmed === "/quit" || trimmed === "/exit") {
      await federated.closeAll();
      exit();
      return;
    }

    if (trimmed === "/help") {
      appendLog(
        "info",
        "Yquoter Research: /search <q> [mkt] | /quote <sym> | /info <sym> | /filings <sym> | /news <sym> | /report <sym>"
      );
      appendLog(
        "info",
        "Yquant Strategy & Paper: /research <idea> | /diagnose <strat> [syms] | /profiles | /profile <name> | " +
          "/symbols <list> | /save [file.py] | /paper create|status|step | /approve <id> | /reject <id> | /quit"
      );
      return;
    }

    // --- Federated Yquoter Research Commands ---
    if (
      trimmed.startsWith("/search ") ||
      trimmed.startsWith("/quote") ||
      trimmed.startsWith("/info") ||
      trimmed.startsWith("/filings") ||
      trimmed.startsWith("/news") ||
      trimmed.startsWith("/report")
    ) {
      if (!yquoterBridge || !yquoterStatus) {
        appendLog("error", "yquoter-server is not connected. Verify yquoter[server] is installed in Python env.");
        return;
      }
      const parts = trimmed.split(/\s+/);
      const cmd = parts[0];
      setBusy(true);
      setActivePhase(`Yquoter MCP: ${cmd}...`);
      try {
        if (cmd === "/search") {
          const query = parts[1] ?? "";
          const mkt = parts[2];
          const rows = await yquoterBridge.search(query, mkt, 6);
          if (rows.length === 0) appendLog("info", `No symbols found for '${query}'.`);
          for (const r of rows.slice(0, 6)) {
            appendLog("info", `• ${r.market}:${r.code} — ${r.name ?? ""} (${r.exchange ?? ""})`);
          }
        } else if (cmd === "/quote") {
          const [mkt, code] = parseMarketCode(parts[1], symbols, profile);
          const rows = await yquoterBridge.quote(mkt, code);
          appendLog("info", `${mkt}:${code} quote -> ${JSON.stringify(rows[0] ?? {})}`);
        } else if (cmd === "/info") {
          const [mkt, code] = parseMarketCode(parts[1], symbols, profile);
          const rows = await yquoterBridge.profile(mkt, code);
          appendLog("info", `${mkt}:${code} profile -> ${JSON.stringify(rows[0] ?? {})}`);
        } else if (cmd === "/filings") {
          const [mkt, code] = parseMarketCode(parts[1], symbols, profile);
          const rows = await yquoterBridge.filings(mkt, code, "10-K,10-Q,8-K", 5);
          if (rows.length === 0) appendLog("info", `No filings returned for ${mkt}:${code}.`);
          for (const f of rows.slice(0, 5)) {
            appendLog(
              "info",
              `• [${f.form_type ?? ""}] filed ${f.filing_date ?? ""} (period ${f.report_date ?? ""}) ${f.url ?? ""}`
            );
          }
        } else if (cmd === "/news") {
          const [mkt, code] = parseMarketCode(parts[1], symbols, profile);
          const rows = await yquoterBridge.news(mkt, code, 5);
          if (rows.length === 0) appendLog("info", `No news returned for ${mkt}:${code}.`);
          for (const n of rows.slice(0, 5)) {
            appendLog("info", `• [${n.published_at ?? ""}] ${n.title ?? ""} (${n.source ?? ""})`);
          }
        } else if (cmd === "/report") {
          const [mkt, code] = parseMarketCode(parts[1], symbols, profile);
          const rep = await yquoterBridge.report(mkt, code);
          appendLog("success", `Yquoter report generated for ${mkt}:${code} (${rep.length} chars).`);
        }
      } catch (err) {
        appendLog("error", err instanceof Error ? err.message : String(err));
      } finally {
        setBusy(false);
        setActivePhase("Ready");
      }
      return;
    }

    if (trimmed === "/profiles") {
      setBusy(true);
      setActivePhase("Loading profiles...");
      try {
        const profs = await bridge.listProfiles();
        for (const p of profs) {
          appendLog("info", `• ${p.name} (${p.currency}): ${p.description}`);
        }
      } catch (err) {
        appendLog("error", err instanceof Error ? err.message : String(err));
      } finally {
        setBusy(false);
        setActivePhase("Ready");
      }
      return;
    }

    if (trimmed.startsWith("/profile ")) {
      const nextProf = trimmed.slice(9).trim();
      setProfile(nextProf);
      appendLog("success", `Active MarketAccountProfile switched to '${nextProf}'.`);
      return;
    }

    if (trimmed.startsWith("/symbols ")) {
      const nextSyms = trimmed.slice(9).trim();
      setSymbols(nextSyms);
      appendLog("success", `Active universe switched to '${nextSyms}'.`);
      return;
    }

    if (trimmed === "/sessions") {
      const list = sessionStore.listSessions().slice(0, 6);
      if (list.length === 0) {
        appendLog("info", "No persisted research sessions found yet.");
      } else {
        for (const s of list) {
          appendLog("info", `• ${s.sessionId} (${s.updatedAt}, ${s.sizeBytes}B)`);
        }
      }
      return;
    }

    if (trimmed.startsWith("/save")) {
      const code = latestResearch?.currentDraft?.source_code;
      if (!code) {
        appendLog("error", "No generated strategy in current session yet. Run /research first.");
        return;
      }
      const targetName =
        trimmed.slice(5).trim() ||
        `${(latestResearch.currentDraft?.strategy_name ?? "my_strategy").toLowerCase()}.py`;
      const outPath = path.resolve(targetName);
      fs.writeFileSync(outPath, code, "utf-8");
      appendLog("success", `Saved strategy code to ${outPath}`);
      return;
    }

    if (trimmed.startsWith("/diagnose")) {
      const parts = trimmed.split(/\s+/);
      const strat = parts[1] ?? "sma_cross";
      const syms = parts[2] ?? symbols;
      setBusy(true);
      setActivePhase(`Running 7-point pitfall audit on ${strat}...`);
      try {
        const diag = await bridge.diagnoseStrategy({
          strategy: strat,
          symbols: syms,
          start_date: "2024-01-02",
          end_date: "2025-06-30",
          profile,
          use_mock: useMockData,
        });
        setLatestDiagnosis(diag);
        appendLog("success", `Diagnostic complete: ${diag.report.overall_severity.toUpperCase()}.`);
      } catch (err) {
        appendLog("error", err instanceof Error ? err.message : String(err));
      } finally {
        setBusy(false);
        setActivePhase("Ready");
      }
      return;
    }

    if (trimmed.startsWith("/approve ") || trimmed.startsWith("/reject ")) {
      const isApprove = trimmed.startsWith("/approve ");
      const approvalId = trimmed.slice(isApprove ? 9 : 8).trim();
      setBusy(true);
      setActivePhase(`Human HITL ${isApprove ? "approving" : "rejecting"} ${approvalId}...`);
      try {
        await scoped.invoke("human_operator", "paper_approve", {
          approval_id: approvalId,
          approve: isApprove,
          decided_by: "human_tui",
        });
        appendLog(
          "success",
          `HITL order ${approvalId} ${isApprove ? "APPROVED & executed" : "REJECTED"} by human operator.`
        );
      } catch (err) {
        appendLog("error", err instanceof Error ? err.message : String(err));
      } finally {
        setBusy(false);
        setActivePhase("Ready");
      }
      return;
    }

    if (trimmed.startsWith("/paper ")) {
      const parts = trimmed.split(/\s+/);
      const action = parts[1];
      const acct = parts[2] ?? "demo";
      setBusy(true);
      setActivePhase(`PaperBroker: ${action} ${acct}...`);
      try {
        if (action === "create") {
          await bridge.paperCreateAccount(acct, profile, 10000);
          appendLog("success", `Created SQLite PaperBroker account '${acct}' (${profile}, 10,000).`);
        } else if (action === "status") {
          const st = await bridge.paperStatus(acct);
          appendLog(
            "info",
            `Paper '${acct}': Equity=${st.equity.toFixed(2)} ${st.base_currency} | Settled=${st.settled_cash.toFixed(2)} | ` +
              `Unsettled=${st.unsettled_cash.toFixed(2)} | PendingApprovals=${st.pending_approvals.length}`
          );
        } else if (action === "step") {
          const strat = parts[3] ?? "sma_cross";
          const stepRes = await bridge.paperStep({
            account_id: acct,
            strategy: strat,
            symbols,
            start_date: "2024-01-02",
            require_approval: true,
            use_mock: useMockData,
          });
          appendLog(
            "success",
            `Paper step '${acct}' (${stepRes.trade_date}): intents=${stepRes.intents_emitted}, ` +
              `fills=${stepRes.fills.length}, pendingApprovals=${stepRes.pending_approvals.length}`
          );
          for (const req of stepRes.pending_approvals) {
            const id = String((req as Record<string, unknown>).approval_id ?? "");
            appendLog("coach", `HITL Required -> run '/approve ${id}' or '/reject ${id}' to decide.`);
          }
        } else {
          appendLog("error", "Usage: /paper create <acct> | /paper status <acct> | /paper step <acct> <strategy>");
        }
      } catch (err) {
        appendLog("error", err instanceof Error ? err.message : String(err));
      } finally {
        setBusy(false);
        setActivePhase("Ready");
      }
      return;
    }

    // Default / /research -> launch full Federated Multi-Agent Research & Coaching Workflow!
    const idea = trimmed.startsWith("/research ") ? trimmed.slice(10).trim() : trimmed;
    if (!llm) {
      appendLog(
        "error",
        "No LLM API key configured (set DEEPSEEK_API_KEY, OPENAI_API_KEY, CLAUDE_API_KEY, or GEMINI_API_KEY). " +
          "Deterministic commands (/search, /filings, /diagnose, /paper) work without an LLM key!"
      );
      return;
    }

    setBusy(true);
    setActivePhase("Running Federated Multi-Agent Research Graph...");
    const budget = new BudgetTracker();
    try {
      const outcome = await runResearchWorkflow(
        {
          idea,
          symbols,
          startDate: "2024-01-02",
          endDate: "2025-06-30",
          profile,
          useMockData,
        },
        {
          bridge,
          yquoter: yquoterStatus ? yquoterBridge : null,
          llm,
          budget,
          sessionStore,
          onEvent: (ev: HarnessTraceEvent) => {
            if (ev.type === "node_enter" && ev.node) {
              setActivePhase(`Agent Node: ${ev.node}`);
            } else if (ev.type !== "llm_delta") {
              appendLog("event", `[${ev.node ?? ev.role ?? ev.type}] ${ev.summary}`);
            }
          },
        }
      );
      const snap = budget.snapshot();
      setTokensUsed(snap.totalTokens);
      setCostUsd(snap.estimatedCostUsd);
      setLatestResearch(outcome.state);
      if (outcome.state.lastDiagnostic) {
        setLatestDiagnosis(outcome.state.lastDiagnostic);
      }
      if (outcome.state.lastCritique) {
        appendLog(
          "coach",
          `Coach [${outcome.state.lastCritique.verdict}]: ${outcome.state.lastCritique.beginner_feedback}`
        );
      }
      appendLog(
        "success",
        `Session ${outcome.sessionId} finished (${outcome.state.finalStatus ?? outcome.status}). Type /save to export Python code.`
      );
    } catch (err) {
      appendLog("error", err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
      setActivePhase("Ready");
    }
  };

  useInput((input, key) => {
    if (key.ctrl && input === "c") {
      void federated.closeAll().finally(() => exit());
      return;
    }
    if (busy) return;
    if (key.return) {
      const cmd = inputValue;
      setInputValue("");
      void handleCommand(cmd);
      return;
    }
    if (key.backspace || key.delete) {
      setInputValue((prev) => prev.slice(0, -1));
      return;
    }
    if (!key.ctrl && !key.meta && input) {
      setInputValue((prev) => prev + input);
    }
  });

  return (
    <Box flexDirection="column" padding={1}>
      <Box borderStyle="double" borderColor="cyan" paddingX={1} justifyContent="space-between">
        <Text bold color="cyan">
          Yquant Dual-MCP Agent Harness v0.1.0
        </Text>
        <Text>
          Profile: <Text color="yellow">{profile}</Text> | Universe: <Text color="green">{symbols}</Text> | LLM:{" "}
          <Text color={llm ? "green" : "gray"}>{llm ? `${llm.name}/${llm.model}` : "none"}</Text>
        </Text>
      </Box>

      <Box justifyContent="space-between" marginTop={1}>
        <Text dimColor>
          MCP: yquant <Text color={statusData ? "green" : "yellow"}>{statusData ? "OK" : "..."}</Text>
          {" · "}yquoter <Text color={yquoterStatus ? "green" : "gray"}>{yquoterStatus ? "OK" : "off"}</Text>
          {" · "}Phase: <Text color={busy ? "yellow" : "green"}>{activePhase}</Text>
        </Text>
        <Text dimColor>
          Tokens: {tokensUsed} · Est Cost: ${costUsd.toFixed(4)}
        </Text>
      </Box>

      {latestDiagnosis ? <PitfallCard diagnosis={latestDiagnosis} /> : null}

      <Box flexDirection="column" marginY={1}>
        {logs.map((line) => (
          <Text
            key={line.id}
            color={
              line.kind === "error"
                ? "red"
                : line.kind === "success"
                  ? "green"
                  : line.kind === "coach"
                    ? "magenta"
                    : line.kind === "event"
                      ? "blue"
                      : undefined
            }
          >
            {line.text}
          </Text>
        ))}
      </Box>

      <Box borderStyle="single" borderColor={busy ? "gray" : "green"} paddingX={1}>
        <Text color={busy ? "gray" : "green"} bold>
          {busy ? "... " : "yquant> "}
        </Text>
        <Text>{inputValue}</Text>
      </Box>
    </Box>
  );
};
