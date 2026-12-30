import { afterEach, expect, test, vi } from "vitest";
import { streamChat } from "./api";
import { chatReducer, initialState, type ChatAction } from "./chatReducer";

afterEach(() => vi.unstubAllGlobals());

const event = (value: object) => `data: ${JSON.stringify(value)}\n\n`;
const hel = event({ type: "text_delta", text: "Hel" });
const end = event({ type: "message_end", input_tokens: 1, output_tokens: 1, stop_reason: "end_turn" });

/** Runs streamChat against a pretend server and returns the reply the user would see. */
async function ask(fetchImpl: typeof fetch, controller = new AbortController()) {
  vi.stubGlobal("fetch", fetchImpl);
  const sent: ChatAction = { type: "sent", userId: "u", replyId: "r", text: "q" };
  let state = chatReducer(initialState, sent);
  await streamChat({
    message: "q",
    replyId: "r",
    token: "t",
    signal: controller.signal,
    dispatch: (action) => { state = chatReducer(state, action); },
  });
  return state.messages[1];
}

const answers = (body: string, init?: ResponseInit) => async () => new Response(body, init);

test("a full reply", async () => {
  expect(await ask(answers(`: hb\n\n${hel}${end}`))).toMatchObject({ text: "Hel", status: "done" });
});

test("a stream that just stops is reported as cut off", async () => {
  expect(await ask(answers(hel))).toMatchObject({ text: "Hel", failure: { code: "cut_off" } });
});

test("an event that breaks the contract is a failure", async () => {
  expect(await ask(answers(hel + event({ type: "surprise" })))).toMatchObject({
    failure: { code: "bad_event" },
  });
});

test.each([
  [401, "unauthorized", false],
  [422, "upstream_error", false],
  [429, "rate_limited", true],
  [503, "upstream_error", true],
])("status %i", async (status, code, retryable) => {
  const body = JSON.stringify({ error: { message: "Why" } });
  const reply = await ask(answers(body, { status, headers: { "Retry-After": "7" } }));
  expect(reply).toMatchObject({ failure: { code, retryable, message: "Why" } });
});

test("no connection", async () => {
  const reply = await ask(async () => { throw new TypeError("Failed to fetch"); });
  expect(reply).toMatchObject({ failure: { code: "network", retryable: true } });
});

test("Stop keeps the text so far and is not an error", async () => {
  const controller = new AbortController();
  const reply = await ask(async (_url, init) => {
    const body = new ReadableStream<Uint8Array>({
      start(stream) {
        stream.enqueue(new TextEncoder().encode(hel));
        init?.signal?.addEventListener("abort", () => stream.error(init.signal?.reason));
        setTimeout(() => controller.abort(), 20);
      },
    });
    return new Response(body);
  }, controller);
  expect(reply).toMatchObject({ text: "Hel", status: "stopped", failure: null });
});
