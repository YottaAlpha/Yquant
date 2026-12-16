// harness/src/llm/providers.ts
// Copyright 2026 YottaAlpha
// Licensed under the Apache License, Version 2.0

/**
 * Multi-provider streaming tool-calling LLM adapters sharing Yquoter's env var conventions.
 *
 * Supports OpenAI-compatible (DeepSeek, OpenAI, Qwen, Kimi), Anthropic (Claude),
 * and Google Gemini via native Node fetch + AbortSignal with zero heavy SDK bloat.
 */

import type {
  LLMCompletion,
  LLMProvider,
  LLMRequest,
  LLMStreamHandlers,
  LLMToolCall,
  LLMUsage,
} from "./types.js";

export interface ProviderDescriptor {
  name: string;
  apiType: "openai_compat" | "anthropic" | "gemini";
  apiKeyEnvs: string[];
  apiBaseEnv: string;
  modelEnv: string;
  defaultApiBase: string;
  defaultModel: string;
  chatPath: string;
  inputCostPer1M: number;
  outputCostPer1M: number;
}

export const REGISTERED_PROVIDERS: ProviderDescriptor[] = [
  {
    name: "deepseek",
    apiType: "openai_compat",
    apiKeyEnvs: ["DEEPSEEK_API_KEY"],
    apiBaseEnv: "DEEPSEEK_API_BASE",
    modelEnv: "DEEPSEEK_MODEL",
    defaultApiBase: "https://api.deepseek.com",
    defaultModel: "deepseek-chat",
    chatPath: "/v1/chat/completions",
    inputCostPer1M: 0.27,
    outputCostPer1M: 1.1,
  },
  {
    name: "openai",
    apiType: "openai_compat",
    apiKeyEnvs: ["OPENAI_API_KEY"],
    apiBaseEnv: "OPENAI_API_BASE",
    modelEnv: "OPENAI_MODEL",
    defaultApiBase: "https://api.openai.com",
    defaultModel: "gpt-4.1-mini",
    chatPath: "/v1/chat/completions",
    inputCostPer1M: 0.4,
    outputCostPer1M: 1.6,
  },
  {
    name: "claude",
    apiType: "anthropic",
    apiKeyEnvs: ["CLAUDE_API_KEY", "ANTHROPIC_API_KEY"],
    apiBaseEnv: "CLAUDE_API_BASE",
    modelEnv: "CLAUDE_MODEL",
    defaultApiBase: "https://api.anthropic.com",
    defaultModel: "claude-haiku-4-5",
    chatPath: "/v1/messages",
    inputCostPer1M: 0.8,
    outputCostPer1M: 4.0,
  },
  {
    name: "gemini",
    apiType: "gemini",
    apiKeyEnvs: ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
    apiBaseEnv: "GEMINI_API_BASE",
    modelEnv: "GEMINI_MODEL",
    defaultApiBase: "https://generativelanguage.googleapis.com/v1beta",
    defaultModel: "gemini-2.5-flash",
    chatPath: "",
    inputCostPer1M: 0.15,
    outputCostPer1M: 0.6,
  },
  {
    name: "qwen",
    apiType: "openai_compat",
    apiKeyEnvs: ["QWEN_API_KEY"],
    apiBaseEnv: "QWEN_API_BASE",
    modelEnv: "QWEN_MODEL",
    defaultApiBase: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    defaultModel: "qwen-plus",
    chatPath: "/v1/chat/completions",
    inputCostPer1M: 0.4,
    outputCostPer1M: 1.2,
  },
  {
    name: "kimi",
    apiType: "openai_compat",
    apiKeyEnvs: ["KIMI_API_KEY"],
    apiBaseEnv: "KIMI_API_BASE",
    modelEnv: "KIMI_MODEL",
    defaultApiBase: "https://api.moonshot.cn",
    defaultModel: "moonshot-v1-8k",
    chatPath: "/v1/chat/completions",
    inputCostPer1M: 0.8,
    outputCostPer1M: 0.8,
  },
];

function joinChatUrl(apiBase: string, endpoint: string): string {
  const base = apiBase.replace(/\/+$/, "");
  const ep = endpoint.replace(/^\/+/, "");
  const baseLast = base.split("/").pop() ?? "";
  const epFirst = ep.split("/")[0] ?? "";
  if (baseLast && baseLast === epFirst) {
    const rest = ep.slice(epFirst.length).replace(/^\/+/, "");
    return rest ? `${base}/${rest}` : base;
  }
  return `${base}/${ep}`;
}

function estimateUsage(
  promptTokens: number,
  completionTokens: number,
  desc: ProviderDescriptor
): LLMUsage {
  const cost =
    (promptTokens / 1_000_000) * desc.inputCostPer1M +
    (completionTokens / 1_000_000) * desc.outputCostPer1M;
  return {
    promptTokens,
    completionTokens,
    totalTokens: promptTokens + completionTokens,
    estimatedCostUsd: Number(cost.toFixed(6)),
  };
}

function safeParseJsonObject(raw: string): Record<string, unknown> {
  try {
    const parsed = JSON.parse(raw);
    return typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : { value: parsed };
  } catch {
    return {};
  }
}

export class OpenAICompatProvider implements LLMProvider {
  public readonly name: string;
  public readonly model: string;
  private readonly apiKey: string;
  private readonly apiBase: string;
  private readonly desc: ProviderDescriptor;

  constructor(desc: ProviderDescriptor, apiKey: string, apiBase: string, model: string) {
    this.desc = desc;
    this.name = desc.name;
    this.apiKey = apiKey;
    this.apiBase = apiBase;
    this.model = model;
  }

  async complete(request: LLMRequest, stream?: LLMStreamHandlers): Promise<LLMCompletion> {
    const started = Date.now();
    const url = joinChatUrl(this.apiBase, this.desc.chatPath);

    const messages: Array<Record<string, unknown>> = [
      { role: "system", content: request.systemPrompt },
      ...request.messages.map((m) => {
        if (m.role === "tool") {
          return {
            role: "tool",
            tool_call_id: m.toolCallId ?? "tool_0",
            content: m.content,
          };
        }
        if (m.role === "assistant" && m.toolCalls && m.toolCalls.length > 0) {
          return {
            role: "assistant",
            content: m.content || null,
            tool_calls: m.toolCalls.map((tc) => ({
              id: tc.id,
              type: "function",
              function: { name: tc.name, arguments: JSON.stringify(tc.arguments) },
            })),
          };
        }
        return { role: m.role, content: m.content };
      }),
    ];

    const wantStream = Boolean(stream?.onTextDelta) && (!request.tools || request.tools.length === 0);
    const body: Record<string, unknown> = {
      model: this.model,
      messages,
      temperature: request.temperature ?? 0.2,
      max_tokens: request.maxTokens ?? 2048,
      stream: wantStream,
    };
    if (request.jsonMode) {
      body.response_format = { type: "json_object" };
    }
    if (request.tools && request.tools.length > 0) {
      body.tools = request.tools.map((t) => ({
        type: "function",
        function: {
          name: t.name,
          description: t.description,
          parameters: t.parameters,
        },
      }));
    }

    const resp = await fetch(url, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${this.apiKey}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(body),
      signal: request.signal,
    });
    if (!resp.ok) {
      const errBody = await resp.text().catch(() => "");
      throw new Error(`LLM provider '${this.name}' HTTP ${resp.status}: ${errBody.slice(0, 300)}`);
    }

    if (wantStream && resp.body) {
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let fullText = "";
      let promptTokens = 0;
      let completionTokens = 0;

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const rawLine of lines) {
          const line = rawLine.trim();
          if (!line.startsWith("data:")) continue;
          const dataStr = line.slice(5).trim();
          if (!dataStr || dataStr === "[DONE]") continue;
          try {
            const chunk = JSON.parse(dataStr) as {
              choices?: Array<{ delta?: { content?: string } }>;
              usage?: { prompt_tokens?: number; completion_tokens?: number };
            };
            const delta = chunk.choices?.[0]?.delta?.content;
            if (delta) {
              fullText += delta;
              stream?.onTextDelta?.(delta);
            }
            if (chunk.usage) {
              promptTokens = chunk.usage.prompt_tokens ?? promptTokens;
              completionTokens = chunk.usage.completion_tokens ?? completionTokens;
            }
          } catch {
            // Ignore malformed SSE comment fragments.
          }
        }
      }
      if (promptTokens === 0) {
        promptTokens = Math.ceil((request.systemPrompt.length + JSON.stringify(request.messages).length) / 4);
      }
      if (completionTokens === 0) {
        completionTokens = Math.ceil(fullText.length / 4);
      }
      return {
        text: fullText.trim(),
        toolCalls: [],
        usage: estimateUsage(promptTokens, completionTokens, this.desc),
        provider: this.name,
        model: this.model,
        latencyMs: Date.now() - started,
        finishReason: "stop",
      };
    }

    const data = (await resp.json()) as {
      choices?: Array<{
        finish_reason?: string;
        message?: {
          content?: string | null;
          tool_calls?: Array<{ id?: string; function?: { name?: string; arguments?: string } }>;
        };
      }>;
      usage?: { prompt_tokens?: number; completion_tokens?: number };
    };
    const choice = data.choices?.[0];
    const msg = choice?.message;
    const text = (msg?.content ?? "").trim();
    if (text && stream?.onTextDelta) {
      stream.onTextDelta(text);
    }
    const toolCalls: LLMToolCall[] = (msg?.tool_calls ?? []).map((tc, idx) => ({
      id: tc.id ?? `call_${idx}`,
      name: tc.function?.name ?? "",
      arguments: safeParseJsonObject(tc.function?.arguments ?? "{}"),
    }));
    const pTok = data.usage?.prompt_tokens ?? Math.ceil(JSON.stringify(body).length / 4);
    const cTok = data.usage?.completion_tokens ?? Math.ceil(text.length / 4);
    return {
      text,
      toolCalls,
      usage: estimateUsage(pTok, cTok, this.desc),
      provider: this.name,
      model: this.model,
      latencyMs: Date.now() - started,
      finishReason: choice?.finish_reason,
    };
  }
}

export class AnthropicProvider implements LLMProvider {
  public readonly name: string;
  public readonly model: string;
  private readonly apiKey: string;
  private readonly apiBase: string;
  private readonly desc: ProviderDescriptor;

  constructor(desc: ProviderDescriptor, apiKey: string, apiBase: string, model: string) {
    this.desc = desc;
    this.name = desc.name;
    this.apiKey = apiKey;
    this.apiBase = apiBase;
    this.model = model;
  }

  async complete(request: LLMRequest, stream?: LLMStreamHandlers): Promise<LLMCompletion> {
    const started = Date.now();
    const url = joinChatUrl(this.apiBase, this.desc.chatPath);

    const messages = request.messages.map((m) => {
      if (m.role === "tool") {
        return {
          role: "user",
          content: [{ type: "tool_result", tool_use_id: m.toolCallId ?? "tool_0", content: m.content }],
        };
      }
      if (m.role === "assistant" && m.toolCalls && m.toolCalls.length > 0) {
        const blocks: Array<Record<string, unknown>> = [];
        if (m.content) blocks.push({ type: "text", text: m.content });
        for (const tc of m.toolCalls) {
          blocks.push({ type: "tool_use", id: tc.id, name: tc.name, input: tc.arguments });
        }
        return { role: "assistant", content: blocks };
      }
      return { role: m.role === "assistant" ? "assistant" : "user", content: m.content };
    });

    const body: Record<string, unknown> = {
      model: this.model,
      system: request.systemPrompt,
      messages,
      max_tokens: request.maxTokens ?? 2048,
      temperature: request.temperature ?? 0.2,
    };
    if (request.tools && request.tools.length > 0) {
      body.tools = request.tools.map((t) => ({
        name: t.name,
        description: t.description,
        input_schema: t.parameters,
      }));
    }

    const resp = await fetch(url, {
      method: "POST",
      headers: {
        "x-api-key": this.apiKey,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
      },
      body: JSON.stringify(body),
      signal: request.signal,
    });
    if (!resp.ok) {
      const errBody = await resp.text().catch(() => "");
      throw new Error(`Anthropic HTTP ${resp.status}: ${errBody.slice(0, 300)}`);
    }

    const data = (await resp.json()) as {
      content?: Array<{ type: string; text?: string; id?: string; name?: string; input?: Record<string, unknown> }>;
      usage?: { input_tokens?: number; output_tokens?: number };
      stop_reason?: string;
    };

    const textParts: string[] = [];
    const toolCalls: LLMToolCall[] = [];
    for (const block of data.content ?? []) {
      if (block.type === "text" && block.text) {
        textParts.push(block.text);
      } else if (block.type === "tool_use" && block.name) {
        toolCalls.push({
          id: block.id ?? `call_${toolCalls.length}`,
          name: block.name,
          arguments: block.input ?? {},
        });
      }
    }
    const text = textParts.join("\n").trim();
    if (text && stream?.onTextDelta) {
      stream.onTextDelta(text);
    }
    return {
      text,
      toolCalls,
      usage: estimateUsage(
        data.usage?.input_tokens ?? 0,
        data.usage?.output_tokens ?? 0,
        this.desc
      ),
      provider: this.name,
      model: this.model,
      latencyMs: Date.now() - started,
      finishReason: data.stop_reason,
    };
  }
}

export class GeminiProvider implements LLMProvider {
  public readonly name: string;
  public readonly model: string;
  private readonly apiKey: string;
  private readonly apiBase: string;
  private readonly desc: ProviderDescriptor;

  constructor(desc: ProviderDescriptor, apiKey: string, apiBase: string, model: string) {
    this.desc = desc;
    this.name = desc.name;
    this.apiKey = apiKey;
    this.apiBase = apiBase.replace(/\/+$/, "");
    this.model = model;
  }

  async complete(request: LLMRequest, stream?: LLMStreamHandlers): Promise<LLMCompletion> {
    const started = Date.now();
    const url = `${this.apiBase}/models/${this.model}:generateContent?key=${encodeURIComponent(this.apiKey)}`;

    const contents = request.messages.map((m) => ({
      role: m.role === "assistant" ? "model" : "user",
      parts: [{ text: m.content }],
    }));

    const generationConfig: Record<string, unknown> = {
      temperature: request.temperature ?? 0.2,
      maxOutputTokens: request.maxTokens ?? 2048,
    };
    if (request.jsonMode) {
      generationConfig.responseMimeType = "application/json";
    }

    const body: Record<string, unknown> = {
      system_instruction: { parts: [{ text: request.systemPrompt }] },
      contents,
      generationConfig,
    };
    if (request.tools && request.tools.length > 0) {
      body.tools = [
        {
          functionDeclarations: request.tools.map((t) => ({
            name: t.name,
            description: t.description,
            parameters: t.parameters,
          })),
        },
      ];
    }

    const resp = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: request.signal,
    });
    if (!resp.ok) {
      const errBody = await resp.text().catch(() => "");
      throw new Error(`Gemini HTTP ${resp.status}: ${errBody.slice(0, 300)}`);
    }

    const data = (await resp.json()) as {
      candidates?: Array<{
        finishReason?: string;
        content?: {
          parts?: Array<{
            text?: string;
            functionCall?: { name?: string; args?: Record<string, unknown> };
          }>;
        };
      }>;
      usageMetadata?: { promptTokenCount?: number; candidatesTokenCount?: number };
    };

    const parts = data.candidates?.[0]?.content?.parts ?? [];
    const texts: string[] = [];
    const toolCalls: LLMToolCall[] = [];
    for (const part of parts) {
      if (part.text) texts.push(part.text);
      if (part.functionCall?.name) {
        toolCalls.push({
          id: `gem_call_${toolCalls.length}`,
          name: part.functionCall.name,
          arguments: part.functionCall.args ?? {},
        });
      }
    }
    const text = texts.join("\n").trim();
    if (text && stream?.onTextDelta) {
      stream.onTextDelta(text);
    }
    return {
      text,
      toolCalls,
      usage: estimateUsage(
        data.usageMetadata?.promptTokenCount ?? 0,
        data.usageMetadata?.candidatesTokenCount ?? 0,
        this.desc
      ),
      provider: this.name,
      model: this.model,
      latencyMs: Date.now() - started,
      finishReason: data.candidates?.[0]?.finishReason,
    };
  }
}

export function listConfiguredProviders(env: NodeJS.ProcessEnv = process.env): string[] {
  const active: string[] = [];
  for (const desc of REGISTERED_PROVIDERS) {
    if (desc.apiKeyEnvs.some((k) => Boolean(env[k]?.trim()))) {
      active.push(desc.name);
    }
  }
  return active;
}

export function createLLMProvider(
  preferredName?: string,
  env: NodeJS.ProcessEnv = process.env
): LLMProvider | null {
  const normalized = preferredName?.trim().toLowerCase();
  const candidates = normalized
    ? REGISTERED_PROVIDERS.filter((p) => p.name === normalized)
    : REGISTERED_PROVIDERS;

  for (const desc of candidates) {
    const key = desc.apiKeyEnvs.map((k) => env[k]?.trim()).find((v): v is string => Boolean(v));
    if (!key) continue;
    const apiBase = env[desc.apiBaseEnv]?.trim() || desc.defaultApiBase;
    const model = env[desc.modelEnv]?.trim() || desc.defaultModel;
    if (desc.apiType === "anthropic") {
      return new AnthropicProvider(desc, key, apiBase, model);
    }
    if (desc.apiType === "gemini") {
      return new GeminiProvider(desc, key, apiBase, model);
    }
    return new OpenAICompatProvider(desc, key, apiBase, model);
  }
  return null;
}
