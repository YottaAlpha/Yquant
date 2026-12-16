// harness/src/tui/PitfallCard.tsx
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

import React from "react";
import { Box, Text } from "ink";
import type { DiagnoseResponse } from "../bridge/schemas.js";
import { renderSparkline } from "./sparkline.js";

function severityColor(sev: "pass" | "warn" | "fail"): "green" | "yellow" | "red" {
  if (sev === "pass") return "green";
  if (sev === "warn") return "yellow";
  return "red";
}

export interface PitfallCardProps {
  diagnosis: DiagnoseResponse;
}

export const PitfallCard: React.FC<PitfallCardProps> = ({ diagnosis }) => {
  const { report } = diagnosis;
  const m = report.metrics;
  const spark = renderSparkline(diagnosis.equity_sparkline);

  return (
    <Box
      flexDirection="column"
      borderStyle="round"
      borderColor={severityColor(report.overall_severity)}
      paddingX={1}
      marginY={1}
    >
      <Box justifyContent="space-between">
        <Text bold color="cyan">
          7-Point Pitfall Scorecard · {report.strategy_name} ({report.profile_name})
        </Text>
        <Text bold color={severityColor(report.overall_severity)}>
          [{report.overall_severity.toUpperCase()}] Pass:{report.passed_count} Warn:{report.warn_count} Fail:{report.fail_count}
        </Text>
      </Box>

      <Box marginTop={1} flexDirection="column">
        <Text>
          Return: <Text bold color={m.total_return_pct >= 0 ? "green" : "red"}>{m.total_return_pct >= 0 ? "+" : ""}{m.total_return_pct.toFixed(2)}%</Text>
          {"  "}| B&amp;H: {m.benchmark_return_pct >= 0 ? "+" : ""}{m.benchmark_return_pct.toFixed(2)}%
          {"  "}| Sharpe: <Text bold>{m.sharpe_ratio.toFixed(2)}</Text>
          {"  "}| MaxDD: <Text color="red">-{m.max_drawdown_pct.toFixed(2)}%</Text>
          {"  "}| Trades: {m.total_trades}
          {"  "}| Friction: {m.fee_drag_pct.toFixed(2)}%
        </Text>
        {spark ? (
          <Text color="cyan">
            Equity Curve: {spark} ({diagnosis.start_date} .. {diagnosis.end_date})
          </Text>
        ) : null}
        {report.multiple_testing_warning ? (
          <Text color="yellow">! {report.multiple_testing_warning}</Text>
        ) : null}
      </Box>

      <Box marginTop={1} flexDirection="column">
        {report.checks.map((chk) => (
          <Box key={chk.check_name} flexDirection="column">
            <Text>
              <Text bold color={severityColor(chk.severity)}>
                [{chk.severity.toUpperCase().padEnd(4)}]
              </Text>{" "}
              <Text bold>{chk.title}:</Text> {chk.summary}
            </Text>
            {chk.severity !== "pass" && chk.suggestion ? (
              <Text dimColor>       Tip: {chk.suggestion}</Text>
            ) : null}
          </Box>
        ))}
      </Box>
    </Box>
  );
};
