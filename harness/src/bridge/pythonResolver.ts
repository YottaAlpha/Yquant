// harness/src/bridge/pythonResolver.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Cross-platform Python executable resolver for launching the persistent yquant-server.
 */

import fs from "node:fs";
import os from "node:os";
import path from "node:path";

export interface PythonResolveOptions {
  explicitPython?: string;
  cwd?: string;
  env?: NodeJS.ProcessEnv;
}

/**
 * Locate the Python interpreter containing the installed ``yquant`` package.
 *
 * Resolution precedence:
 *   1. Explicit ``--python`` flag / option
 *   2. ``YQUANT_PYTHON`` environment variable
 *   3. Active ``CONDA_PREFIX`` environment
 *   4. Named conda ``quant`` environment under standard Anaconda/Miniconda roots
 *   5. Repository-local ``.venv``
 *   6. System PATH fallback (``python`` on Windows, ``python3`` on POSIX)
 */
export function resolvePythonExecutable(options: PythonResolveOptions = {}): string {
  const env = options.env ?? process.env;
  const cwd = options.cwd ?? process.cwd();
  const isWin = process.platform === "win32";
  const binRel = isWin ? "python.exe" : path.join("bin", "python");

  if (options.explicitPython && options.explicitPython.trim()) {
    return options.explicitPython.trim();
  }

  if (env.YQUANT_PYTHON && env.YQUANT_PYTHON.trim()) {
    return env.YQUANT_PYTHON.trim();
  }

  const candidates: string[] = [];

  if (env.CONDA_PREFIX) {
    candidates.push(path.join(env.CONDA_PREFIX, binRel));
  }

  const home = os.homedir();
  for (const condaRoot of [
    path.join(home, "anaconda3"),
    path.join(home, "miniconda3"),
    path.join(home, ".conda"),
    path.join(home, "mambaforge"),
    "C:\\ProgramData\\anaconda3",
    "C:\\ProgramData\\miniconda3",
  ]) {
    candidates.push(path.join(condaRoot, "envs", "quant", binRel));
  }

  candidates.push(
    path.join(cwd, ".venv", isWin ? "Scripts" : "bin", isWin ? "python.exe" : "python"),
    path.join(cwd, "..", ".venv", isWin ? "Scripts" : "bin", isWin ? "python.exe" : "python")
  );

  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) {
      return candidate;
    }
  }

  return isWin ? "python" : "python3";
}
