/* Wish Engine intake (Module 2): wish -> why and prior attempts -> three generated follow-up questions. Classification
   runs in the background while the student keeps going; the keyword classifier answers if every model fails.
   Questions are written ahead (pilot: the questionnaire was slow): once for the bare wish as soon as it is saved, and
   again with the student's "why" when they pause typing. Continue uses whichever matches what they finally entered.
   D-57: with WISH_CHAT on, the same steps run as a guided chat (each step is the guide's message, each answer the
   student's), and the student can type questions to the guide (Guide). Off shows the separate screens. */
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { Button, Chip, ChipRow, ErrorNote, Field, Input, Panel, Skeleton, TextArea } from "@/components/ui";
import { ApiError, get, post } from "@/lib/api";
import { useConfig } from "@/lib/config";
import { track } from "@/lib/track";
import { uuid } from "@/lib/uuid";
import { Bubble, Guide } from "./Guide";

type Classified = { type: string; focus: string[]; domains: string[]; source: string };
type Question = { id: string; prompt: string; note: string; answers: { id: string; label: string }[] };
type Questions = { source: string; questions: Question[] };
type Answer = { question: string; answer: string; note: string; id: string };
const PRIOR_CHIPS = ["Online course", "YouTube", "A club", "Nothing yet"];
const NONE = "None of these";
/** Most background question requests per wish while the student types "why" (each is a model call). */
const MAX_AHEAD = 4;
/** Answers stay disabled this long after a question appears, so a tap aimed at the loading screen can't pick one. */
const TAP_GUARD_MS = 400;

export default function NewWish() {
  const nav = useNavigate();
  const { policy } = useConfig();
  const chat = policy("WISH_CHAT") !== "off";
  const wishId = useRef(uuid());
  const [screen, setScreen] = useState<"intake" | "why" | "questions">("intake");
  const [text, setText] = useState("");
  const [chips, setChips] = useState<{ id: string; text: string; chip?: boolean }[]>([]);
  const [fromChip, setFromChip] = useState(false);
  const [why, setWhy] = useState("");
  const [prior, setPrior] = useState<string[]>([]);
  const [tried, setTried] = useState("");
  const [qs, setQs] = useState<Question[] | null>(null);
  const [qi, setQi] = useState(0);
  const [answers, setAnswers] = useState<(Answer | undefined)[]>([]);
  const [own, setOwn] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const classified = useRef<Promise<Classified> | null>(null);
  const ahead = useRef(new Map<string, Promise<Questions>>());
  const [armed, setArmed] = useState(false);
  useEffect(() => {
    if (!qs) return;
    setArmed(false);
    const t = setTimeout(() => setArmed(true), TAP_GUARD_MS);
    return () => clearTimeout(t);
  }, [qs, qi]);

  useEffect(() => { get<{ chips: { id: string; text: string; chip?: boolean }[] }>("/api/v1/chips").then((r) => setChips(r.chips.filter((c) => c.chip).slice(0, 8))).catch(() => {}); }, []);

  const save = (fields: Record<string, unknown>) => post("/api/v1/wishes", { id: wishId.current, ...fields }, 4).catch(() => {});

  /** The context the questions are written for; skipping or leaving everything blank is the bare wish. */
  const context = (skip: boolean) => {
    const w = why.trim(), t = tried.trim();
    return skip || (!w && !t && !prior.length) ? { why: undefined, prior: { chips: [] as string[] } } : { why: w || undefined, prior: { chips: prior, text: t || undefined } };
  };
  /** Questions for one context, started at most once per distinct context (and at most MAX_AHEAD + 1 times). */
  const questionsFor = (ctx: ReturnType<typeof context>, force = false): Promise<Questions> | null => {
    const key = JSON.stringify(ctx);
    const have = ahead.current.get(key);
    if (have) return have;
    if (!force && ahead.current.size > MAX_AHEAD) return null;
    const p = (async () => {
      const c = await classified.current!;
      return post<Questions>("/api/v1/questions", { wishText: text.trim(), type: c.type, focus: c.focus, domains: c.domains, ...ctx }, 2);
    })();
    p.catch(() => ahead.current.delete(key));
    ahead.current.set(key, p);
    return p;
  };

  // Write questions for what the student has typed so far once they pause, so Continue rarely waits.
  useEffect(() => {
    if (screen !== "why") return;
    const ctx = context(false);
    if (!ctx.why && !ctx.prior.chips.length && !ctx.prior.text) return;
    const t = setTimeout(() => void questionsFor(ctx), 1200);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [screen, why, tried, prior]);

  const submitWish = async () => {
    const t = text.trim();
    if (!t) return;
    setError(null);
    try {
      await post("/api/v1/wishes", { id: wishId.current, text: t, fromChip }, 3);
    } catch (e) { setError(e instanceof ApiError ? e.message : "Couldn't save your wish."); return; }
    track("wish_submitted", { text_length: t.length, from_chip: fromChip }, null, wishId.current);
    classified.current = post<Classified>("/api/v1/classify", { wishText: t }, 2).then((c) => {
      track("classification_guessed", { focus: c.focus, domains: c.domains, type: c.type, source: c.source }, null, wishId.current);
      void save({ type: c.type, focus: c.focus, domains: c.domains, guessedType: c.type, guessedFocus: c.focus, guessedDomains: c.domains });
      return c;
    }).catch(() => ({ type: "open_ended", focus: [], domains: [], source: "none" }));
    void questionsFor(context(true));
    setScreen("why");
  };

  const submitWhy = async (skip: boolean) => {
    const priorAttempts = skip ? { chips: [] } : { chips: prior, text: tried.trim() || undefined };
    if (!skip) {
      void save({ why: why.trim() || undefined, priorAttempts });
      track("why_submitted", { length: why.trim().length }, null, wishId.current);
    }
    setScreen("questions");
    const ctx = context(skip);
    const started = Date.now();
    try {
      const r = await questionsFor(ctx, true)!;
      track("questions_shown", { source: r.source, questions: r.questions.map((q) => q.prompt), wait_ms: Date.now() - started, with_why: !!ctx.why }, null, wishId.current);
      setQs(r.questions);
    } catch { finish([]); }
  };

  const goTo = (i: number) => { setOwn(null); setQi(i); };
  const answer = (q: Question, a: { id: string; label: string }) => {
    const next = [...answers];
    next[qi] = { question: q.prompt, answer: a.label.slice(0, 80), note: q.note, id: a.id };
    setAnswers(next);
    track("quiz_answered", { q: q.id, answer: a.id, question: q.prompt, answer_text: a.label, changed: !!answers[qi] }, null, wishId.current);
    if (qi + 1 < (qs?.length ?? 0)) goTo(qi + 1); else finish(next);
  };

  const finish = async (followUps: (Answer | undefined)[]) => {
    const done = followUps.filter((a): a is Answer => !!a).map(({ question, answer, note }) => ({ question, answer, note }));
    if (done.length) await save({ followUps: done });
    nav(`/moves/${wishId.current}`, { replace: true });
  };

  const answerButtons = qs && (
    <div className="flex flex-col gap-2.5">
      {[...qs[qi].answers, { id: "none", label: NONE }].map((a) => {
        const on = answers[qi]?.id === a.id;
        return (
          <button key={a.id} type="button" aria-pressed={on} disabled={!armed} onClick={() => answer(qs[qi], a)}
            className={`min-h-14 rounded-lg disabled:opacity-60 px-4 py-3 text-left text-base font-semibold text-navy transition-colors hover:border-primary hover:bg-chip-active ${on ? "border-2 border-primary bg-chip-active" : "border border-border bg-white"}`}>{a.label}</button>
        );
      })}
      {own === null ? (
        <Button kind="text" className="self-start" onClick={() => setOwn(answers[qi]?.id === "own" ? answers[qi]!.answer : "")}>Type my own answer</Button>
      ) : (
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (own.trim()) answer(qs[qi], { id: "own", label: own.trim() }); }}>
          <Input aria-label="Your answer" autoFocus maxLength={80} value={own} placeholder="Your answer" onChange={(e) => setOwn(e.target.value)} />
          <Button type="submit" disabled={!own.trim()}>Next</Button>
        </form>
      )}
    </div>
  );
  const questionNav = qs && (
    <div className="mt-5 flex flex-wrap items-center justify-between gap-3">
      {qi > 0 ? <Button kind="secondary" onClick={() => goTo(qi - 1)}>Back</Button> : <span />}
      <Button kind="text" onClick={() => { track("quiz_skipped", { answered: answers.filter(Boolean).length }, null, wishId.current); finish(answers); }}>Skip these questions</Button>
    </div>
  );
  const whyFields = (
    <>
      <Field label="Why do you want this?"><TextArea rows={2} maxLength={400} value={why} placeholder="One or two sentences" onChange={(e) => setWhy(e.target.value)} /></Field>
      <h3 className="mt-4 text-sm font-semibold text-navy">Have you already tried something for this that you didn't like?</h3>
      <ChipRow>{PRIOR_CHIPS.map((c) => { const k = c.toLowerCase(); return <Chip key={c} on={prior.includes(k)} onClick={() => setPrior((p) => p.includes(k) ? p.filter((x) => x !== k) : [...p, k])}>{c}</Chip>; })}</ChipRow>
      <div className="mt-3"><Field label="What happened? (optional)"><TextArea rows={2} maxLength={400} value={tried} onChange={(e) => setTried(e.target.value)} /></Field></div>
    </>
  );
  const stage = screen === "intake" ? "wish" : screen;

  if (chat) {
    const whyGiven = why.trim() || prior.length || tried.trim();
    return (
      <div className="mx-auto max-w-[720px]">
        <Panel>
          <p className="text-xs font-semibold text-primary">Plan your next move</p>
          <ol className="mt-3 flex flex-col gap-3" aria-label="Conversation">
            <Bubble from="guide">
              {screen === "intake"
                ? <h1 className="text-xl font-bold tracking-[-0.6px] text-navy">What do you want to make happen?</h1>
                : <p>What do you want to make happen?</p>}
              <p className="text-sm text-secondary">Tell me one goal. I'll ask a few quick questions, then you'll get three first moves sized for this week, and you pick one.</p>
            </Bubble>
            {screen === "intake" ? (
              <li className="flex flex-col gap-3">
                <Field label="Your wish"><TextArea rows={3} maxLength={300} value={text} placeholder="e.g. Land an engineering co-op" onChange={(e) => { setText(e.target.value); setFromChip(false); }} /></Field>
                {chips.length > 0 && <ChipRow label="Popular with students">{chips.map((c) => <Chip key={c.id} on={text === c.text} onClick={() => { setText(c.text); setFromChip(true); }}>{c.text}</Chip>)}</ChipRow>}
                {error && <ErrorNote>{error}</ErrorNote>}
                <Button className="self-end" disabled={!text.trim()} onClick={submitWish}>Continue</Button>
              </li>
            ) : <Bubble from="student" label="Your wish">{text}</Bubble>}

            {screen !== "intake" && (
              <Bubble from="guide">
                {screen === "why"
                  ? <h2 className="text-lg font-bold text-navy">A bit of context</h2>
                  : <p className="font-semibold">A bit of context</p>}
                <p className="text-sm text-secondary">Why do you want this, and have you tried anything already? Both are optional, and both help the moves fit.</p>
              </Bubble>
            )}
            {screen === "why" && (
              <li className="flex flex-col gap-1">
                {whyFields}
                <div className="mt-3 flex items-center justify-between gap-3">
                  <Button kind="text" onClick={() => submitWhy(true)}>Skip</Button>
                  <Button onClick={() => submitWhy(false)}>Continue</Button>
                </div>
              </li>
            )}
            {screen === "questions" && (
              <Bubble from="student">
                {whyGiven ? <>
                  {why.trim() && <p>{why.trim()}</p>}
                  {(prior.length > 0 || tried.trim()) && <p className="text-sm">Tried: {[...prior, tried.trim()].filter(Boolean).join("; ")}</p>}
                </> : <p className="text-sm">Skipped</p>}
              </Bubble>
            )}

            {screen === "questions" && !qs && (
              <Bubble from="guide">
                <div aria-busy="true" className="flex w-72 max-w-full flex-col gap-2">
                  <p className="text-sm text-secondary">Writing three quick questions for your wish...</p>
                  <Skeleton className="h-5 w-4/5" /><Skeleton className="h-5 w-3/5" />
                </div>
              </Bubble>
            )}
            {screen === "questions" && qs && qs.slice(0, qi).map((q, n) => (
              <li key={q.id} className="flex flex-col gap-3">
                <ol className="flex flex-col gap-3">
                  <Bubble from="guide" label={`You answered question ${n + 1}`}>{q.prompt}</Bubble>
                  <Bubble from="student">
                    <span>{answers[n]?.answer ?? "No answer"}</span>
                    <Button kind="text" className="ml-3 px-0 text-xs" onClick={() => goTo(n)}>Change</Button>
                  </Bubble>
                </ol>
              </li>
            ))}
            {screen === "questions" && qs && (
              <li className="flex flex-col gap-3">
                <ol><Bubble from="guide" label={`Question ${qi + 1} of ${qs.length}`}><h2 className="text-lg font-bold text-navy">{qs[qi].prompt}</h2></Bubble></ol>
                {answerButtons}
                {questionNav}
              </li>
            )}
          </ol>
          {screen !== "intake" && (
            <div className="mt-6 border-t border-border pt-4">
              <Guide wishId={wishId.current} wishText={text.trim()} stage={stage as "why" | "questions"}
                onScreen={{
                  why: why.trim() || undefined,
                  question: qs?.[qi]?.prompt, answers: qs?.[qi]?.answers.map((a) => a.label),
                  followUps: answers.filter((a): a is Answer => !!a).map(({ question, answer, note }) => ({ question, answer, note })),
                }} actions={qs ? ["edit_answer"] : []}
                onAction={(a) => { if (a === "edit_answer" && qs) goTo(0); }}
                placeholder="Ask about your wish or these questions" />
            </div>
          )}
        </Panel>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-[680px]">
      {screen === "intake" && (
        <Panel>
          <h1 className="mb-1 text-2xl font-bold tracking-[-0.72px] text-navy">What do you want to make happen?</h1>
          <p className="mb-5 text-[15px] text-secondary">Tell us one goal. You'll get three first moves sized for this week, and you pick.</p>
          <Field label="Your wish"><TextArea rows={3} maxLength={300} value={text} placeholder="e.g. Land an engineering co-op" onChange={(e) => { setText(e.target.value); setFromChip(false); }} /></Field>
          {chips.length > 0 && <>
            <h2 className="mt-5 text-sm font-semibold text-navy">Popular with students</h2>
            <ChipRow>{chips.map((c) => <Chip key={c.id} on={text === c.text} onClick={() => { setText(c.text); setFromChip(true); }}>{c.text}</Chip>)}</ChipRow>
          </>}
          {error && <div className="mt-4"><ErrorNote>{error}</ErrorNote></div>}
          <Button className="mt-6 w-full" disabled={!text.trim()} onClick={submitWish}>Continue</Button>
        </Panel>
      )}
      {screen === "why" && (
        <Panel>
          <p className="mb-3 rounded-lg bg-chip-active px-4 py-3 text-sm"><span className="block text-xs font-semibold text-primary">Your wish</span><strong>{text}</strong></p>
          <h1 className="mb-1 text-2xl font-bold tracking-[-0.72px] text-navy">A bit of context</h1>
          <p className="mb-5 text-[15px] text-secondary">Both are optional. Skip if you like.</p>
          {whyFields}
          <div className="mt-6 flex items-center justify-between gap-3">
            <Button kind="text" onClick={() => submitWhy(true)}>Skip</Button>
            <Button onClick={() => submitWhy(false)}>Continue</Button>
          </div>
        </Panel>
      )}
      {screen === "questions" && (
        <Panel>
          {!qs ? (
            <div aria-busy="true">
              <h1 className="mb-1 text-2xl font-bold tracking-[-0.72px] text-navy">A few questions about your wish</h1>
              <p className="mb-5 text-[15px] text-secondary">Writing three quick questions for your wish...</p>
              <div className="flex flex-col gap-2.5"><Skeleton className="h-7 w-4/5" />{[0, 1, 2].map((n) => <Skeleton key={n} className="h-14 w-full" />)}</div>
            </div>
          ) : (
            <>
              <div className="mb-4 grid gap-1.5" style={{ gridTemplateColumns: `repeat(${qs.length}, 1fr)` }}>{qs.map((q, n) => <span key={q.id} className={`h-1.5 rounded-full ${n <= qi ? "bg-primary" : "bg-white"}`} />)}</div>
              <span className="text-xs font-semibold text-secondary">Question {qi + 1} of {qs.length}</span>
              <h1 className="mb-5 mt-1 text-xl font-bold tracking-[-0.6px] text-navy">{qs[qi].prompt}</h1>
              {answerButtons}
              {questionNav}
            </>
          )}
        </Panel>
      )}
    </div>
  );
}
