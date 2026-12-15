/* D-57: the guided chat's pieces. Bubble is one line of the conversation; Guide is the box where a student types a
   question about their wish, moves or evidence. The server decides the reply: in scope it answers, otherwise it sends a
   fixed line saying what the guide can help with. With CHAT_FREE_TEXT off there is no box. */
import { useEffect, useState, type ReactNode } from "react";
import { Button, ErrorNote, Input } from "@/components/ui";
import { ApiError, get, post } from "@/lib/api";
import { useConfig } from "@/lib/config";
import { track } from "@/lib/track";

export type ChatMessage = { id: string; role: "student" | "guide"; body: string; inScope: boolean | null; action: string | null };
export type GuideAction = "explain_move" | "new_options" | "edit_answer" | "evidence_check";
const MAX = 500;
export type OnScreen = { why?: string; question?: string; answers?: string[]; followUps?: { question: string; answer: string; note?: string }[] };

/** A refused request (429) says when to try again; anything else shows the server's message. */
export function limitMessage(e: unknown, fallback: string) {
  if (!(e instanceof ApiError)) return fallback;
  if (e.status !== 429) return e.message;
  if (e.body.error) return String(e.body.error);
  const s = Number(e.body.retry_after_s) || 60;
  return `You've asked a lot of questions in a short time. Try again in ${s < 90 ? `${s} seconds` : `${Math.ceil(s / 60)} minutes`}; everything else still works.`;
}

export function Bubble({ from, children, label }: { from: "guide" | "student"; children: ReactNode; label?: ReactNode }) {
  const guide = from === "guide";
  return (
    <li className={`flex ${guide ? "justify-start" : "justify-end"}`}>
      <div className={`max-w-[88%] rounded-2xl px-4 py-3 text-[15px] ${guide ? "rounded-tl-sm bg-subpanel text-text" : "rounded-tr-sm bg-chip-active text-navy"}`}>
        {label && <span className="mb-0.5 block text-xs font-semibold text-secondary">{label}</span>}
        {children}
      </div>
    </li>
  );
}

/** What the app offers next to a reply, per its action. */
const ACTION_LABEL: Partial<Record<GuideAction, string>> = { new_options: "See the options", edit_answer: "Change my answers", evidence_check: "Go to my evidence" };

export function Guide({ wishId, stage, wishText, onScreen, history = false, onAction, actions = [], placeholder }: {
  wishId?: string;
  /** What the student sees but hasn't saved yet, so the guide knows which question they mean. */
  onScreen?: OnScreen; stage: "wish" | "why" | "questions" | "moves" | "evidence"; wishText?: string;
  /** Load earlier questions for this wish (the wish page); a new wish starts empty. */
  history?: boolean;
  onAction?: (a: GuideAction) => void;
  /** Actions this screen can act on; others show no button. */
  actions?: GuideAction[];
  placeholder?: string;
}) {
  const { policy } = useConfig();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!history || !wishId) return;
    get<{ messages: ChatMessage[] }>(`/api/v1/chat?wishId=${wishId}`).then((r) => setMessages(r.messages)).catch(() => {});
  }, [history, wishId]);
  if (policy("CHAT_FREE_TEXT") === false) return null;

  const send = async () => {
    const message = text.trim();
    if (!message) return;
    setBusy(true); setError(null);
    try {
      const r = await post<{ messages: ChatMessage[] }>("/api/v1/chat", { wishId, stage, message, wishText, onScreen }, 1);
      setMessages((m) => [...m, ...r.messages]); setText("");
      const reply = r.messages[r.messages.length - 1];
      track("guide_asked", { stage, in_scope: reply?.inScope ?? null, action: reply?.action ?? null, length: message.length }, null, wishId ?? null);
    } catch (e) { setError(limitMessage(e, "Couldn't send that. Try again.")); } finally { setBusy(false); }
  };

  return (
    <div className="flex flex-col gap-3">
      {messages.length > 0 && (
        <ol className="flex flex-col gap-2" aria-label="Your questions">
          {messages.map((m) => {
            const act = m.action as GuideAction | null;
            const offer = m.role === "guide" && act && actions.includes(act) && ACTION_LABEL[act];
            return (
              <Bubble key={m.id} from={m.role}>
                <p className="whitespace-pre-wrap">{m.body}</p>
                {offer && onAction && <Button kind="text" className="mt-1 px-0 text-sm" onClick={() => onAction(act!)}>{offer}</Button>}
              </Bubble>
            );
          })}
        </ol>
      )}
      <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); void send(); }}>
        <Input aria-label="Ask the guide a question" maxLength={MAX} value={text} disabled={busy}
          placeholder={placeholder ?? "Ask about your wish, your moves or your evidence"} onChange={(e) => setText(e.target.value)} />
        <Button type="submit" kind="secondary" busy={busy} disabled={!text.trim()}>Ask</Button>
      </form>
      {error && <ErrorNote>{error}</ErrorNote>}
      <p className="text-xs text-secondary">The guide only answers questions about your wish, your moves and your evidence. It won't write anything for you.</p>
    </div>
  );
}
