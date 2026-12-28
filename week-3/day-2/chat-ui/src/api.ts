// Everything that talks to the Notes API.
import { z } from "zod";
import type { ChatAction, Failure } from "./chatReducer";
import { parseStreamEvent } from "./contract";
import { createSseParser } from "./sse";

const loginReply = z.object({ access_token: z.string() });
const errorReply = z.object({ error: z.object({ message: z.string() }) });

/** The access token. Throws an Error whose message can be shown to the user. */
export async function login(email: string, password: string): Promise<string> {
  let response: Response;
  try {
    response = await fetch("/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });
  } catch {
    throw new Error("Could not reach the server.");
  }
  if (!response.ok) throw new Error(await errorMessage(response));
  return loginReply.parse(await response.json()).access_token;
}

async function errorMessage(response: Response): Promise<string> {
  try {
    return errorReply.parse(await response.json()).error.message;
  } catch {
    return `The server answered with status ${response.status}.`;
  }
}

type StreamOptions = {
  message: string;
  replyId: string;
  token: string;
  signal: AbortSignal; // Stop aborts it, which closes the connection
  dispatch: (action: ChatAction) => void;
};

/** Ask one question and dispatch everything that happens. Never throws. */
export async function streamChat(options: StreamOptions): Promise<void> {
  const { message, replyId, token, signal, dispatch } = options;
  const fail = (failure: Failure) => dispatch({ type: "failed", replyId, failure });

  try {
    const response = await fetch("/assistant/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify({ message }),
      signal,
    });
    if (!response.ok || !response.body) {
      fail(await failureFromStatus(response));
      return;
    }

    const parser = createSseParser(); // a new one for every reply
    const reader = response.body.getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      for (const raw of parser.push(value)) {
        const event = parseStreamEvent(raw);
        if (event === null) {
          await reader.cancel();
          fail({
            code: "bad_event",
            message: "The server sent something this app does not understand.",
            retryable: false,
            retryAfterSeconds: null,
          });
          return;
        }
        dispatch({ type: "event", replyId, event });
      }
    }
    dispatch({ type: "closed", replyId });
  } catch {
    if (signal.aborted) {
      dispatch({ type: "stopped", replyId });
      return;
    }
    fail({
      code: "network",
      message: "The connection was lost.",
      retryable: true,
      retryAfterSeconds: null,
    });
  }
}

async function failureFromStatus(response: Response): Promise<Failure> {
  const message = await errorMessage(response);
  if (response.status === 401) {
    return { code: "unauthorized", message, retryable: false, retryAfterSeconds: null };
  }
  const wait = Number(response.headers.get("Retry-After") ?? "");
  return {
    code: response.status === 429 ? "rate_limited" : "upstream_error",
    message,
    retryable: response.status === 429 || response.status >= 500,
    retryAfterSeconds: Number.isFinite(wait) && wait > 0 ? wait : null,
  };
}
