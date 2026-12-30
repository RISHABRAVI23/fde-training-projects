// The stream contract, mirrored from ../../stream_contract.py.
// contract.test.ts fails if the two sides stop matching.
import { z } from "zod";
import type { SseEvent } from "./sse";

export const messageStart = z.object({
  type: z.literal("message_start"),
  message_id: z.string(),
});

export const textDelta = z.object({
  type: z.literal("text_delta"),
  text: z.string(),
});

export const toolCall = z.object({
  type: z.literal("tool_call"),
  name: z.string(),
  arguments: z.string(), // raw JSON text from the model: may be malformed
});

export const streamError = z.object({
  type: z.literal("error"),
  code: z.enum(["rate_limited", "timeout", "upstream_error", "internal"]),
  message: z.string(),
  retryable: z.boolean(),
  retry_after_seconds: z.number().min(0).nullable(),
});

export const messageEnd = z.object({
  type: z.literal("message_end"),
  input_tokens: z.int().min(0),
  output_tokens: z.int().min(0),
  stop_reason: z.enum(["end_turn", "max_tokens", "refusal", "other"]),
});

export const streamEvent = z.discriminatedUnion("type", [
  messageStart,
  textDelta,
  toolCall,
  streamError,
  messageEnd,
]);

// The TypeScript type is worked out from the runtime check, so they cannot disagree.
export type StreamEvent = z.infer<typeof streamEvent>;

/** Turn the text of one SSE event into a checked StreamEvent, or null if it breaks the contract. */
export function parseStreamEvent(sse: SseEvent): StreamEvent | null {
  let value: unknown;
  try {
    value = JSON.parse(sse.data);
  } catch {
    return null;
  }
  const result = streamEvent.safeParse(value);
  return result.success ? result.data : null;
}
