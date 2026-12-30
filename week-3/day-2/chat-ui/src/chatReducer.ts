// Folds everything that happens in the chat into one state. Pure: same input, same output.
import type { StreamEvent } from "./contract";

export type ToolCall = { name: string; arguments: string; validJson: boolean };

export type Failure = {
  // The contract's codes, plus the ones only the browser can notice.
  code:
    | Extract<StreamEvent, { type: "error" }>["code"]
    | "network"
    | "cut_off"
    | "bad_event"
    | "unauthorized";
  message: string;
  retryable: boolean;
  retryAfterSeconds: number | null;
};

export type UserMessage = { role: "user"; id: string; text: string };

export type AssistantMessage = {
  role: "assistant";
  id: string;
  text: string;
  toolCalls: ToolCall[];
  status: "waiting" | "streaming" | "done" | "stopped" | "failed";
  failure: Failure | null;
  usage: { inputTokens: number; outputTokens: number } | null;
  stopReason: Extract<StreamEvent, { type: "message_end" }>["stop_reason"] | null;
};

export type ChatMessage = UserMessage | AssistantMessage;
export type ChatState = { messages: ChatMessage[] };

export type ChatAction =
  | { type: "sent"; userId: string; replyId: string; text: string }
  | { type: "event"; replyId: string; event: StreamEvent }
  | { type: "stopped"; replyId: string } // the user pressed Stop
  | { type: "failed"; replyId: string; failure: Failure } // never got a usable stream
  | { type: "closed"; replyId: string }; // the connection ended

export const initialState: ChatState = { messages: [] };

export function chatReducer(state: ChatState, action: ChatAction): ChatState {
  if (action.type === "sent") {
    return {
      messages: [
        ...state.messages,
        { role: "user", id: action.userId, text: action.text },
        {
          role: "assistant",
          id: action.replyId,
          text: "",
          toolCalls: [],
          status: "waiting",
          failure: null,
          usage: null,
          stopReason: null,
        },
      ],
    };
  }

  return {
    messages: state.messages.map((message) =>
      message.role === "assistant" && message.id === action.replyId
        ? updateReply(message, action)
        : message,
    ),
  };
}

function updateReply(
  reply: AssistantMessage,
  action: Exclude<ChatAction, { type: "sent" }>,
): AssistantMessage {
  // A finished reply never changes, so events that arrive after Stop are dropped.
  if (reply.status !== "waiting" && reply.status !== "streaming") return reply;

  switch (action.type) {
    case "event":
      return applyEvent(reply, action.event);
    case "stopped":
      return { ...reply, status: "stopped" };
    case "failed":
      return { ...reply, status: "failed", failure: action.failure };
    case "closed":
      // Still open here means neither message_end nor error ever arrived.
      return {
        ...reply,
        status: "failed",
        failure: {
          code: "cut_off",
          message: "The connection ended before the answer was complete.",
          retryable: true,
          retryAfterSeconds: null,
        },
      };
  }
}

function applyEvent(reply: AssistantMessage, event: StreamEvent): AssistantMessage {
  switch (event.type) {
    case "message_start":
      return reply; // still waiting: no text yet
    case "text_delta":
      return { ...reply, status: "streaming", text: reply.text + event.text };
    case "tool_call":
      return {
        ...reply,
        status: "streaming",
        toolCalls: [
          ...reply.toolCalls,
          {
            name: event.name,
            arguments: event.arguments,
            validJson: isJson(event.arguments),
          },
        ],
      };
    case "error":
      return {
        ...reply,
        status: "failed",
        failure: {
          code: event.code,
          message: event.message,
          retryable: event.retryable,
          retryAfterSeconds: event.retry_after_seconds,
        },
      };
    case "message_end":
      return {
        ...reply,
        status: "done",
        usage: { inputTokens: event.input_tokens, outputTokens: event.output_tokens },
        stopReason: event.stop_reason,
      };
  }
}

function isJson(text: string): boolean {
  try {
    JSON.parse(text);
    return true;
  } catch {
    return false;
  }
}
