import { useEffect, useReducer, useRef, useState, type SubmitEvent } from "react";
import { login, streamChat } from "./api";
import { chatReducer, initialState, type AssistantMessage } from "./chatReducer";
import { SafeMarkdown } from "./SafeMarkdown";
import "./App.css";

export default function App() {
  // Kept in memory only: a reload signs you out, but no script can find it in storage.
  const [token, setToken] = useState<string | null>(null);
  return (
    <main>
      <h1>Notes assistant</h1>
      {token === null ? (
        <LoginForm onLogin={setToken} />
      ) : (
        <Chat token={token} onSignOut={() => setToken(null)} />
      )}
    </main>
  );
}

function LoginForm({ onLogin }: { onLogin: (token: string) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: SubmitEvent) {
    event.preventDefault(); // otherwise the browser reloads the page
    setBusy(true);
    setError(null);
    try {
      onLogin(await login(email, password));
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "Could not sign in.");
      setBusy(false);
    }
  }

  return (
    <form className="login" onSubmit={submit}>
      <label>
        Email
        <input type="email" autoComplete="username" required value={email}
          onChange={(e) => setEmail(e.target.value)} />
      </label>
      <label>
        Password
        <input type="password" autoComplete="current-password" required value={password}
          onChange={(e) => setPassword(e.target.value)} />
      </label>
      <button disabled={busy}>Sign in</button>
      {error && <p role="alert" className="failure">{error}</p>}
    </form>
  );
}

function Chat({ token, onSignOut }: { token: string; onSignOut: () => void }) {
  const [state, dispatch] = useReducer(chatReducer, initialState);
  const [draft, setDraft] = useState("");
  // A ref, not state: changing it must not redraw anything.
  const current = useRef<AbortController | null>(null);

  // Leaving the chat must also end the call.
  useEffect(() => () => current.current?.abort(), []);

  const last = state.messages.at(-1);
  const busy =
    last?.role === "assistant" && (last.status === "waiting" || last.status === "streaming");

  function send(text: string) {
    if (busy || text.trim() === "") return;
    const controller = new AbortController();
    current.current = controller;
    const replyId = crypto.randomUUID();
    dispatch({ type: "sent", userId: crypto.randomUUID(), replyId, text });
    void streamChat({ message: text, replyId, token, signal: controller.signal, dispatch });
  }

  function submit(event: SubmitEvent) {
    event.preventDefault();
    if (busy || draft.trim() === "") return;
    send(draft);
    setDraft("");
  }

  return (
    <>
      {/* role="log" + aria-live: screen readers read new text out without moving the focus */}
      <section className="messages" role="log" aria-live="polite" aria-label="Conversation">
        {state.messages.map((message, index) => {
          if (message.role === "user") {
            return <p key={message.id} className="user">{message.text}</p>;
          }
          const question = state.messages[index - 1];
          const retry =
            message === last && question?.role === "user"
              ? () => send(question.text)
              : null;
          return (
            <Reply key={message.id} reply={message} onRetry={retry} onSignOut={onSignOut} />
          );
        })}
      </section>
      <form className="ask" onSubmit={submit}>
        <label htmlFor="question">Your question</label>
        <input id="question" value={draft} maxLength={2000} autoComplete="off"
          onChange={(e) => setDraft(e.target.value)} />
        <button disabled={busy || draft.trim() === ""}>Send</button>
        <button type="button" disabled={!busy} onClick={() => current.current?.abort()}>
          Stop
        </button>
      </form>
    </>
  );
}

// The stream ended normally, but the answer is not a complete one.
const STOP_NOTICES = {
  max_tokens: "This answer was cut off because it reached the length limit.",
  refusal: "The assistant declined to answer this.",
  other: "This answer may be incomplete.",
};

type ReplyProps = {
  reply: AssistantMessage;
  onRetry: (() => void) | null;
  onSignOut: () => void;
};

function Reply({ reply, onRetry, onSignOut }: ReplyProps) {
  const { failure, usage, stopReason } = reply;
  return (
    <article className="reply" data-status={reply.status}>
      {reply.status === "waiting" && <p className="note">Thinking…</p>}
      {reply.toolCalls.map((call, index) => (
        <p key={index} className={call.validJson ? "note" : "failure"}>
          {call.validJson
            ? `Wants to use the tool "${call.name}".`
            : `Tried to use the tool "${call.name}" with broken arguments, so it was not run.`}
        </p>
      ))}
      <SafeMarkdown text={reply.text} />
      {reply.status === "stopped" && <p className="note">Stopped. This answer is incomplete.</p>}
      {stopReason && stopReason !== "end_turn" && (
        <p className="note">{STOP_NOTICES[stopReason]}</p>
      )}
      {failure && (
        <div className="failure" role="alert">
          <p>
            {failure.message}
            {reply.text !== "" && " The answer above is incomplete."}
            {failure.retryAfterSeconds !== null &&
              ` Try again in ${Math.ceil(failure.retryAfterSeconds)} seconds.`}
          </p>
          {failure.code === "unauthorized" && (
            <button type="button" onClick={onSignOut}>Sign in again</button>
          )}
          {failure.retryable && onRetry && (
            <button type="button" onClick={onRetry}>Try again</button>
          )}
        </div>
      )}
      {usage && (
        <p className="note">{usage.inputTokens} tokens in, {usage.outputTokens} out</p>
      )}
    </article>
  );
}
