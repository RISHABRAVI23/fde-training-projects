import { expect, test } from "vitest";
import {
  chatReducer,
  initialState,
  type AssistantMessage,
  type ChatAction,
  type ChatState,
} from "./chatReducer";
import { parseStreamEvent, type StreamEvent } from "./contract";
import { createSseParser } from "./sse";

const sent: ChatAction = { type: "sent", userId: "u1", replyId: "r1", text: "Hello" };
const event = (e: StreamEvent): ChatAction => ({ type: "event", replyId: "r1", event: e });
const delta = (text: string) => event({ type: "text_delta", text });
const end = event({ type: "message_end", input_tokens: 3, output_tokens: 2, stop_reason: "end_turn" });

const run = (...actions: ChatAction[]) => actions.reduce(chatReducer, initialState);

function reply(state: ChatState): AssistantMessage {
  const last = state.messages.at(-1);
  if (last?.role !== "assistant") throw new Error("expected a reply");
  return last;
}

test("sending adds the question and a waiting reply", () => {
  const state = run(sent);
  expect(state.messages[0]).toEqual({ role: "user", id: "u1", text: "Hello" });
  expect(reply(state)).toMatchObject({ text: "", status: "waiting" });
});

test("a full reply: deltas are joined and usage is kept", () => {
  const start = event({ type: "message_start", message_id: "m1" });
  expect(reply(run(sent, start)).status).toBe("waiting");
  expect(reply(run(sent, start, delta("Hel"))).status).toBe("streaming");
  expect(reply(run(sent, start, delta("Hel"), delta("lo"), end))).toMatchObject({
    text: "Hello",
    status: "done",
    usage: { inputTokens: 3, outputTokens: 2 },
  });
});

test.each(["max_tokens", "refusal", "other"] as const)("a reply that ended with %s says so", (reason) => {
  const cut = event({ type: "message_end", input_tokens: 3, output_tokens: 2, stop_reason: reason });
  expect(reply(run(sent, delta("Half"), cut))).toMatchObject({
    text: "Half",
    status: "done",
    stopReason: reason,
  });
});

test("an error keeps the text that already arrived", () => {
  const error = event({
    type: "error",
    code: "upstream_error",
    message: "The model stopped.",
    retryable: true,
    retry_after_seconds: null,
  });
  expect(reply(run(sent, delta("Half an ans"), error))).toMatchObject({
    text: "Half an ans",
    status: "failed",
    failure: { code: "upstream_error", retryable: true },
  });
});

test("events that arrive after Stop are ignored", () => {
  const state = run(sent, delta("Hel"), { type: "stopped", replyId: "r1" }, delta("lo"), end);
  expect(reply(state)).toMatchObject({ text: "Hel", status: "stopped", usage: null });
});

test("a connection that ends early is a failure, but a normal close is not", () => {
  const closed: ChatAction = { type: "closed", replyId: "r1" };
  expect(reply(run(sent, delta("Hel"), closed)).failure?.code).toBe("cut_off");
  expect(reply(run(sent, delta("Hel"), end, closed)).status).toBe("done");
});

test("a failure before any stream", () => {
  const failure = { code: "network", message: "Offline", retryable: true, retryAfterSeconds: null } as const;
  expect(reply(run(sent, { type: "failed", replyId: "r1", failure }))).toMatchObject({
    status: "failed",
    failure,
  });
});

test("tool calls say whether their arguments are valid JSON", () => {
  const call = (args: string) => event({ type: "tool_call", name: "search", arguments: args });
  expect(reply(run(sent, call('{"q": 1}'), call('{"q": '))).toolCalls).toEqual([
    { name: "search", arguments: '{"q": 1}', validJson: true },
    { name: "search", arguments: '{"q": ', validJson: false },
  ]);
});

test("only the matching reply changes, and old state is not modified", () => {
  const first = run(sent, delta("one"), end);
  const before = structuredClone(first);
  const second = [
    { type: "sent", userId: "u2", replyId: "r2", text: "Again" } as const,
    { type: "event", replyId: "r2", event: { type: "text_delta", text: "two" } } as const,
  ].reduce(chatReducer, first);
  expect(first).toEqual(before);
  expect(second.messages[1]).toBe(first.messages[1]);
  expect(reply(second).text).toBe("two");
});

test("bytes to chat message, one byte at a time", () => {
  const events: StreamEvent[] = [
    { type: "message_start", message_id: "m1" },
    { type: "text_delta", text: "café " },
    { type: "text_delta", text: "नमस्ते" },
    { type: "message_end", input_tokens: 1, output_tokens: 2, stop_reason: "end_turn" },
  ];
  const stream = events.map((e) => `event: ${e.type}\ndata: ${JSON.stringify(e)}\n\n`).join(": hb\n\n");
  const parser = createSseParser();
  let state = run(sent);
  for (const byte of new TextEncoder().encode(stream)) {
    for (const raw of parser.push(Uint8Array.of(byte))) {
      const parsed = parseStreamEvent(raw);
      if (!parsed) throw new Error("broke the contract");
      state = chatReducer(state, event(parsed));
    }
  }
  expect(reply(state)).toMatchObject({ text: "café नमस्ते", status: "done" });
});
