import { expect, test } from "vitest";
import { createSseParser } from "./sse";
import type { SseEvent } from "./sse";

const bytes = (text: string) => new TextEncoder().encode(text);

test("one whole event", () => {
  const parser = createSseParser();
  expect(parser.push(bytes("event: greet\ndata: hi\n\n"))).toEqual([
    { event: "greet", data: "hi" },
  ]);
});


test("heartbeat gives no event", () => {
  const parser = createSseParser();
  expect(parser.push(bytes(": keep alive\n\n"))).toEqual([]);
});

test("two datalines", () => {
  const parser = createSseParser();
  expect(parser.push(bytes("data: one\ndata: two\n\n"))).toEqual([{event: "message", data: "one\ntwo"}]);
});

test("event split across three chunks", () => {
	const parser = createSseParser();
	expect(parser.push(bytes('event: text_delta\ndata: {"te'))).toEqual([]);
	expect(parser.push(bytes('xt": "Hel"}\n'))).toEqual([]);
	expect(parser.push(bytes('\n: keep-alive\n\nevent: text_delta\nda'))).toEqual([{event:"text_delta", data:'{"text": "Hel"}'}]);
	// chunk 2: 'xt": "Hel"}\n'                          
	// chunk 3: '\n: keep-alive\n\nevent: text_delta\nda'
  });
  
test("whole stream, one byte at a time", () => {
	const stream = bytes('event: text_delta\ndata: {"text": "café नमस्ते"}\n\n: keep-alive\n\ndata: bye\n\n');
	const parser = createSseParser();
	const events: SseEvent[] = [];

	for (const byte of stream) {
		events.push(...parser.push(Uint8Array.of(byte)));
	}

	expect(events).toEqual([{event:"text_delta", data:'{"text": "café नमस्ते"}'}, {event:"message", data: "bye"}]);
});

test("the space after the colon is optional", () => {
	const parser = createSseParser();
	expect(parser.push(bytes("data:hi\n\n"))).toEqual([{event: "message", data: "hi"}]);
});
