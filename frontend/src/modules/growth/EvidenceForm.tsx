/* Module 3: submit evidence for a selected move, or past work toward a wish. For a move, skill, activity type and
   difficulty come from the move (D-11); with MOVE_TAGS_SOURCE=user the form shows them as choices, starting from the
   move's tags (Growth-Validation original). Past work has no move, so the user always picks them (skill required).
   D-56: one submission holds a write-up plus files and links. The write-up and links autosave to a server draft, and
   files upload into it as soon as they are chosen, so leaving the page loses nothing. A new version of earlier evidence
   (revise) starts from that version and can keep its files. */
import { useEffect, useRef, useState } from "react";
import { Button, ConfirmButton, ErrorNote, Field, Input, Select, TextArea } from "@/components/ui";
import { api, ApiError, get, post, put, upload } from "@/lib/api";
import { useConfig } from "@/lib/config";
import { track } from "@/lib/track";
import type { DraftFile, Evidence, EvidenceDraft } from "@/lib/types";
import { limitMessage } from "@/modules/wish/Guide";

type Tags = { skillId: string; activityType: string; difficulty: string };
const ACTIVITY_TYPES = ["explore", "create", "test", "share", "connect", "enable"];
const DIFFICULTIES = ["easy", "moderate", "hard"];
const ACCEPT = ".pdf,.docx,.pptx,.xlsx,.txt,.png,.jpg,.jpeg";
const MAX_FILE = 10 * 1024 * 1024;
const MAX_TOTAL = 25 * 1024 * 1024;
const SAVE_AFTER_MS = 1000;
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const size = (n: number | null | undefined) => n == null ? "" : n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`;
const isUrl = (s: string) => /^https?:\/\/\S+\.\S+/.test(s.trim());

/** What happens after submitting, worded for VALIDATION_MODE (D-13). */
function afterSubmit(mode: string | undefined) {
  if (mode === "ai_only") return "It's scored right away.";
  if (mode === "buddy_required") return "The rubric gives written feedback right away; points come once your reviewer rates it.";
  return "It's scored right away, then your reviewer confirms it.";
}

type Props = { revise?: Evidence; tags?: Tags; onSubmitted: (e: Evidence) => void; onCancel?: () => void } & (
  | { selectedMoveId: string; wishId?: undefined; skillChoices?: undefined }
  /** Past work toward a wish: skillChoices are the skills the user tracks (the server only accepts those). */
  | { selectedMoveId?: undefined; wishId: string; skillChoices: { value: string; label: string }[] });

export function EvidenceForm({ selectedMoveId, wishId, skillChoices, revise, tags, onSubmitted, onCancel }: Props) {
  const { policy, catalog } = useConfig();
  const pastWork = !!wishId;
  const userTags = pastWork || policy("MOVE_TAGS_SOURCE") === "user";
  const maxFiles = Number(policy("EVIDENCE_MAX_FILES") ?? 5);
  const maxLinks = Number(policy("EVIDENCE_MAX_LINKS") ?? 3);
  const target = selectedMoveId ? `selectedMoveId=${selectedMoveId}` : `wishId=${wishId}`;

  const [t, setT] = useState<Tags>(tags ?? (revise
    ? { skillId: revise.skillId, activityType: revise.activityType, difficulty: revise.difficulty }
    : { skillId: pastWork && skillChoices?.length === 1 ? skillChoices[0].value : "", activityType: "create", difficulty: "moderate" }));
  const careers = catalog?.careers ?? [];
  const skills = (careers.find((c) => c.skills.some((s) => s.id === t.skillId)) ?? null)?.skills ?? careers.flatMap((c) => c.skills);
  const skillOptions = skillChoices ?? [...(t.skillId && !skills.some((s) => s.id === t.skillId) ? [{ value: t.skillId, label: t.skillId.replace(/_/g, " ") }] : []),
    ...skills.map((s) => ({ value: s.id, label: s.name }))];

  const prevFiles = (revise?.items ?? []).filter((i) => i.kind === "file");
  const [loaded, setLoaded] = useState(false);
  const [summary, setSummary] = useState("");
  const [links, setLinks] = useState<string[]>([""]);
  const [files, setFiles] = useState<DraftFile[]>([]);
  const [keep, setKeep] = useState<Set<string>>(() => new Set(prevFiles.map((i) => i.id)));
  const [saved, setSaved] = useState<"idle" | "saving" | "saved" | "failed">("idle");
  const [uploading, setUploading] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const lastSaved = useRef("");
  // D-57: the guide checks the write-up and says what is missing; it never writes any of it.
  const [check, setCheck] = useState<{ missing: string[]; questions: string[] } | null>(null);
  const [checking, setChecking] = useState(false);
  const canCheck = policy("CHAT_FREE_TEXT") !== false;

  // Load the draft. A new version with an empty draft starts from the version it replaces.
  useEffect(() => {
    let live = true;
    get<{ draft: EvidenceDraft }>(`/api/v1/evidence-drafts?${target}`).then(({ draft }) => {
      if (!live) return;
      const empty = !draft.summary && draft.links.length === 0 && draft.files.length === 0;
      const s = empty && revise ? revise.summary : draft.summary;
      const l = empty && revise ? (revise.items ?? []).filter((i) => i.kind === "link").map((i) => i.url ?? "") : draft.links;
      setSummary(s); setLinks(l.length ? l : [""]); setFiles(draft.files);
      lastSaved.current = JSON.stringify([draft.summary, draft.links]);
      if (draft.updatedAt) setSaved("saved");
      setLoaded(true);
    }).catch(() => { if (live) { setLoaded(true); setSaved("failed"); } });
    return () => { live = false; };
    // Reload only when the target or the version being replaced changes, not on every parent render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target, revise?.id]);

  // Autosave the write-up and links a second after the last keystroke.
  const cleanLinks = links.map((l) => l.trim()).filter(Boolean);
  const snapshot = JSON.stringify([summary, cleanLinks]);
  useEffect(() => {
    if (!loaded || snapshot === lastSaved.current) return;
    const id = setTimeout(async () => {
      setSaved("saving");
      try {
        await put("/api/v1/evidence-drafts", { selectedMoveId, wishId, summary, links: cleanLinks });
        lastSaved.current = snapshot; setSaved("saved");
      } catch { setSaved("failed"); }
    }, SAVE_AFTER_MS);
    return () => clearTimeout(id);
    // cleanLinks is derived from snapshot.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [snapshot, loaded, selectedMoveId, wishId]);

  const keptFiles = prevFiles.filter((i) => keep.has(i.id));
  const fileCount = keptFiles.length + files.length;
  const totalSize = keptFiles.reduce((n, i) => n + (i.size ?? 0), 0) + files.reduce((n, f) => n + f.size, 0);

  const addFiles = async (chosen: File[]) => {
    setError(null);
    let count = fileCount, total = totalSize;
    for (const f of chosen) {
      if (count >= maxFiles) { setError(`Up to ${maxFiles} files per submission.`); break; }
      if (f.size > MAX_FILE) { setError(`${f.name} is over 10 MB.`); continue; }
      if (total + f.size > MAX_TOTAL) { setError("Files can add up to 25 MB per submission."); break; }
      const form = new FormData();
      if (selectedMoveId) form.append("selectedMoveId", selectedMoveId);
      if (wishId) form.append("wishId", wishId);
      form.append("file", f);
      setUploading((n) => n + 1);
      try {
        const r = await upload<{ file: DraftFile }>("/api/v1/evidence-drafts/files", form);
        setFiles((fs) => [...fs, r.file]); count += 1; total += f.size; setSaved("saved");
      } catch (e) { setError(e instanceof ApiError ? `${f.name}: ${e.message}` : `Couldn't upload ${f.name}.`); }
      finally { setUploading((n) => n - 1); }
    }
  };

  const removeFile = async (id: string) => {
    setError(null);
    try { await api(`/api/v1/evidence-drafts/files/${id}?${target}`, { method: "DELETE", tries: 1 }); setFiles((fs) => fs.filter((f) => f.id !== id)); }
    catch (e) { setError(e instanceof ApiError ? e.message : "Couldn't remove that file."); }
  };

  const runCheck = async () => {
    setChecking(true); setError(null);
    try {
      const r = await post<{ check: { missing: string[]; questions: string[] } }>("/api/v1/chat/evidence-check",
        { selectedMoveId, wishId: selectedMoveId ? undefined : wishId, summary: summary.trim(), files: fileCount, links: cleanLinks.length });
      setCheck(r.check);
      track("evidence_checked", { missing: r.check.missing.length, past_work: pastWork });
    } catch (e) { setError(limitMessage(e, "The check isn't available right now. You can still submit.")); } finally { setChecking(false); }
  };

  const badLink = cleanLinks.find((l) => !isUrl(l));
  const ready = loaded && summary.trim() && !badLink && uploading === 0 && (!pastWork || t.skillId);

  const submit = async () => {
    setBusy(true); setError(null);
    const f = new FormData();
    if (selectedMoveId) f.append("selectedMoveId", selectedMoveId);
    if (wishId) f.append("wishId", wishId);
    f.append("summary", summary.trim());
    cleanLinks.forEach((l) => f.append("links", l));
    f.append("fromDraft", "true");
    if (revise) { f.append("revisionOf", revise.id); keptFiles.forEach((i) => f.append("keepItemIds", i.id)); }
    if (userTags) { f.append("skillId", t.skillId); f.append("activityType", t.activityType); f.append("difficulty", t.difficulty); }
    try {
      const r = await upload<{ evidence: Evidence }>("/api/v1/evidence", f);
      track("evidence_submitted", { artifact_type: r.evidence.artifactType, files: fileCount, links: cleanLinks.length, revision: !!revise, past_work: pastWork });
      onSubmitted(r.evidence);
    } catch (e) { setError(e instanceof ApiError ? e.message : "Couldn't submit. Try again."); throw e; } finally { setBusy(false); }
  };
  const submitQuietly = () => submit().catch(() => undefined);

  const savedNote = saved === "saving" ? "Saving..." : saved === "saved" ? "Draft saved. You can leave and come back." : saved === "failed" ? "Couldn't save the draft. Keep this page open." : "";

  return (
    <div className="flex flex-col gap-4 rounded-lg bg-white p-5">
      <div>
        <h3 className="text-base font-bold text-navy">{revise ? "Edit and resubmit" : pastWork ? "Log past work" : "Add your evidence"}</h3>
        <p className="text-sm text-secondary">
          {revise && "Your new version replaces the one above, and it is scored again. "}
          {pastWork && "Work you did before counts toward this wish's skills and unlocks. It doesn't complete your current move. "}
          {afterSubmit(policy("VALIDATION_MODE"))}
        </p>
      </div>
      {userTags && (
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label="Skill"><Select value={t.skillId} onChange={(v) => setT({ ...t, skillId: v })} options={skillOptions} placeholder={pastWork ? "Choose a skill" : undefined} /></Field>
          <Field label="Activity type"><Select value={t.activityType} onChange={(v) => setT({ ...t, activityType: v })} options={ACTIVITY_TYPES.map((a) => ({ value: a, label: cap(a) }))} /></Field>
          <Field label="Difficulty"><Select value={t.difficulty} onChange={(v) => setT({ ...t, difficulty: v })} options={DIFFICULTIES.map((d) => ({ value: d, label: cap(d) }))} /></Field>
        </div>
      )}
      <Field label="Write-up" hint={<>
        Answer three things: what you did, what came of it, and what you'd do next. Two to five sentences is enough.
        The rubric reads this and the text inside your files. It can't open links or see images, so say what they show.
      </>}>
        <TextArea rows={5} maxLength={4000} value={summary} disabled={!loaded} aria-label="Write-up"
          placeholder={"What I did: ...\nWhat came of it: ...\nWhat I'd do next: ..."} onChange={(e) => setSummary(e.target.value)} />
      </Field>
      {canCheck && (
        <div className="flex flex-col gap-2">
          <Button kind="text" className="self-start text-sm" busy={checking} disabled={summary.trim().length < 10} onClick={runCheck}>Check my write-up</Button>
          {check && (
            <div className="rounded-lg bg-subpanel p-3 text-sm text-text" aria-live="polite">
              {check.missing.length > 0
                ? <><p className="font-semibold text-navy">Not covered yet</p><ul className="mb-2 list-disc pl-5">{check.missing.map((m) => <li key={m}>{m}</li>)}</ul></>
                : <p className="mb-1 font-semibold text-navy">It covers the basics.</p>}
              <p className="font-semibold text-navy">Questions your write-up could answer</p>
              <ul className="list-disc pl-5">{check.questions.map((q) => <li key={q}>{q}</li>)}</ul>
              <p className="mt-2 text-xs text-secondary">The check doesn't score your evidence or write it for you. Submit whenever you're ready.</p>
            </div>
          )}
        </div>
      )}

      <section className="flex flex-col gap-2">
        <h4 className="text-sm font-bold text-navy">Files <span className="font-normal text-secondary">(optional, up to {maxFiles}, 10 MB each)</span></h4>
        {prevFiles.length > 0 && (
          <ul className="flex flex-col gap-1">
            {prevFiles.map((i) => (
              <li key={i.id}>
                <label className="flex items-center gap-2 text-sm text-text">
                  <input type="checkbox" checked={keep.has(i.id)} onChange={(e) => setKeep((k) => { const n = new Set(k); if (e.target.checked) n.add(i.id); else n.delete(i.id); return n; })} />
                  <span className="truncate">Keep {i.fileName}</span><span className="text-xs text-secondary">{size(i.size)}</span>
                </label>
              </li>
            ))}
          </ul>
        )}
        {files.length > 0 && (
          <ul className="flex flex-col gap-1">
            {files.map((f) => (
              <li key={f.id} className="flex items-center gap-2 rounded-lg bg-subpanel px-3 py-2 text-sm">
                <span className="min-w-0 flex-1 truncate text-text">{f.name}</span>
                <span className="text-xs text-secondary">{size(f.size)}</span>
                <Button kind="text" className="text-xs" aria-label={`Remove ${f.name}`} onClick={() => void removeFile(f.id)}>Remove</Button>
              </li>
            ))}
          </ul>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <input ref={input} type="file" multiple className="hidden" accept={ACCEPT} aria-label="Choose files"
            onChange={(e) => { const chosen = Array.from(e.target.files ?? []); e.target.value = ""; void addFiles(chosen); }} />
          <Button kind="secondary" disabled={!loaded || fileCount >= maxFiles} busy={uploading > 0} onClick={() => input.current?.click()}>Add files</Button>
          <span className="text-xs text-secondary">PDF, Word, slides, spreadsheet, text or image. 25 MB in all.</span>
        </div>
      </section>

      {maxLinks > 0 && (
        <section className="flex flex-col gap-2">
          <h4 className="text-sm font-bold text-navy">Links <span className="font-normal text-secondary">(optional, up to {maxLinks})</span></h4>
          {links.map((l, i) => (
            <div key={i} className="flex items-center gap-2">
              <Input type="url" aria-label={`Link ${i + 1}`} value={l} placeholder="https://..." disabled={!loaded}
                onChange={(e) => setLinks(links.map((x, j) => j === i ? e.target.value : x))} />
              {links.length > 1 && <Button kind="text" className="text-xs" aria-label={`Remove link ${i + 1}`} onClick={() => setLinks(links.filter((_, j) => j !== i))}>Remove</Button>}
            </div>
          ))}
          {badLink && <p className="text-xs text-impact">Links start with http:// or https://.</p>}
          {links.length < maxLinks && <Button kind="text" className="self-start text-sm" onClick={() => setLinks([...links, ""])}>Add another link</Button>}
          <p className="text-xs text-secondary">A report, CAD model, video, repo, post, or anything public.</p>
        </section>
      )}

      {error && <ErrorNote>{error}</ErrorNote>}
      <div className="flex flex-wrap items-center justify-end gap-3">
        <span className="mr-auto text-xs text-secondary" aria-live="polite">{savedNote}</span>
        {onCancel && <Button kind="secondary" onClick={onCancel}>Not now</Button>}
        {revise ? (
          <ConfirmButton kind="primary" label="Submit new version" disabled={!ready} title="Replace your evidence?"
            body="Your new version replaces the earlier one. The earlier one stops counting, and the new one is scored again. If a reviewer was asked to look at it, they'll see the new version."
            confirmLabel="Replace it" onConfirm={submit} />
        ) : (
          <Button disabled={!ready} busy={busy} onClick={submitQuietly}>Submit evidence</Button>
        )}
      </div>
    </div>
  );
}
