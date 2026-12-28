import { expect, test } from "vitest";
import { z } from "zod";
import exported from "../../stream_contract.schema.json";
import { parseStreamEvent, streamEvent } from "./contract";

const sse = (data: string) => ({ event: "message", data });

// Names, defaults and the wording of number limits differ between the two libraries.
// What must match is each event's fields, their types, and which are required.
type Field = { type?: string; const?: string; enum?: string[]; minimum?: number; anyOf?: Field[] };
type EventSchema = { properties: Record<string, Field>; required: string[] };

const describeField = (f: Field): unknown =>
  f.anyOf
    ? f.anyOf.map(describeField)
    : { type: f.type, const: f.const, enum: f.enum, minimum: f.minimum };

function summarise(events: EventSchema[]) {
  return Object.fromEntries(
    events.map((e) => [
      e.properties.type.const,
      {
        required: [...e.required].sort(),
        fields: Object.fromEntries(
          Object.entries(e.properties).map(([name, f]) => [name, describeField(f)]),
        ),
      },
    ]),
  );
}

test("the Zod schemas match the schema exported from Python", () => {
  const ours = z.toJSONSchema(streamEvent) as unknown as { oneOf: EventSchema[] };
  const python = Object.values(exported.$defs) as unknown as EventSchema[];
  expect(python).toHaveLength(5);
  expect(summarise(ours.oneOf)).toEqual(summarise(python));
});

test("a valid event is parsed", () => {
  expect(parseStreamEvent(sse('{"type": "text_delta", "text": " hi"}'))).toEqual({
    type: "text_delta",
    text: " hi",
  });
});

test.each([
  ["broken JSON", '{"type": '],
  ["empty data", ""],
  ["not an object", "42"],
  ["unknown type", '{"type": "surprise"}'],
  ["missing field", '{"type": "text_delta"}'],
  ["wrong field type", '{"type": "text_delta", "text": 5}'],
])("%s gives null", (_name, data) => {
  expect(parseStreamEvent(sse(data))).toBeNull();
});
