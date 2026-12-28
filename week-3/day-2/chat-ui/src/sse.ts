export type SseEvent = { event: string; data: string };

export function removeOneSpace(text: string): string{
	if (text.startsWith(" ")){
		return text.slice(1)
	}
	return text
}

export function createSseParser() {
  const decoder = new TextDecoder();
  let buffer = "";
  let eventType = "";
  let dataLines: string[] = [];

  return {
    push(chunk: Uint8Array): SseEvent[] {
      const events: SseEvent[] = [];

      buffer += decoder.decode(chunk, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() ?? "";

      for (const rawLine of lines) {
        const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
        if (line === "") {
			if (dataLines.length){
				events.push({event: eventType || "message", data: dataLines.join("\n")})
			}
			eventType = "";
			dataLines = [];
			continue;
        }
		if (line.startsWith("event:")){
			eventType = removeOneSpace(line.slice(6))
		}
		if (line.startsWith("data:")){
			dataLines.push(removeOneSpace(line.slice(5)))
		}
      }
      return events;
    },
  };
}
