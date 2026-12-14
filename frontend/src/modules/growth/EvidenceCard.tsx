import { useState } from "react";
import { Link } from "react-router";
import { Button, ConfirmButton, ErrorNote, Progress, Tag } from "@/components/ui";
import { ApiError, get, post } from "@/lib/api";
import { useConfig } from "@/lib/config";
import { track } from "@/lib/track";
import { ago, pts, STATUS_LABEL } from "@/lib/format";
import type { Evidence, EvidenceItem } from "@/lib/types";
import { EvidenceForm } from "./EvidenceForm";

const CRITERIA = ["relevance", "completeness", "quality", "clarity"];

export function RubricBars({ criteria }: { criteria: Record<string, number> }) {
  return (
    <div className="grid gap-2 sm:grid-cols-2">
      {CRITERIA.filter((k) => k in criteria).map((k) => (
        <div key={k} className="flex flex-col gap-1">
          <span className="flex justify-between text-xs text-secondary"><span className="capitalize">{k}</span><span>{criteria[k].toFixed(2)}</span></span>
          <Progress value={criteria[k]} label={k} />
        </div>
      ))}
    </div>
  );
}

/** D-45 suggest: validated evidence is offered as a verified contribution on the owner's profile. onProfile is only
    present in the owner's own evidence list, so buddies never see the offer. */
function AddToProfile({ e }: { e: Evidence }) {
  const { policy } = useConfig();
  const [added, setAdded] = useState(false);
  const [busy, setBusy] = useState(false);
  if (e.status !== "validated" || e.onProfile !== false || policy("CONTRIBUTION_FROM_EVIDENCE") !== "suggest") return null;
  if (added) return <p className="text-sm text-growth">Added to your profile as a verified contribution.</p>;
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-lg bg-growth-bg p-3 text-sm">
      <span className="flex-1 text-text">Feature this on your profile as a verified contribution?</span>
      <Button kind="secondary" busy={busy} onClick={async () => { setBusy(true); try { await post(`/api/v1/evidence/${e.id}/add-to-profile`); setAdded(true); } finally { setBusy(false); } }}>Add to profile</Button>
    </div>
  );
}

/** D-56: the statuses a new version can replace, per RESUBMIT_UNTIL (mirrors ResubmitRule on the server). */
function replaceable(status: string, rule: string | undefined) {
  return rule === "needs_work" ? status === "needs_work" : ["ai_scored", "awaiting_review", "needs_work", "ai_error"].includes(status);
}

/** Every file and link in this version. Files open through a short-lived signed URL. */
function Items({ e }: { e: Evidence }) {
  const [error, setError] = useState<string | null>(null);
  const items: EvidenceItem[] = e.items ?? (e.artifactUrl ? [{ id: "", kind: "link", url: e.artifactUrl, fileName: null, size: null }] : []);
  if (!items.length && !e.hasFile) return null;
  const open = async (i: EvidenceItem | null) => {
    setError(null);
    try {
      const r = await get<{ url: string }>(i?.id ? `/api/v1/evidence/${e.id}/items/${i.id}/file-url` : `/api/v1/evidence/${e.id}/file-url`);
      window.open(r.url, "_blank", "noopener");
    } catch (x) { setError(x instanceof ApiError ? x.message : "Couldn't open the file."); }
  };
  return (
    <div className="flex flex-col gap-1">
      <ul className="flex flex-col gap-1">
        {items.map((i, n) => (
          <li key={i.id || n} className="min-w-0 text-sm">
            {i.kind === "link"
              ? <a className="block truncate text-primary hover:opacity-60" href={i.url ?? undefined} target="_blank" rel="noreferrer noopener">{i.url}</a>
              : <button type="button" className="truncate text-left font-semibold text-primary hover:opacity-60" onClick={() => void open(i)}>Open {i.fileName ?? "file"}</button>}
          </li>
        ))}
        {!e.items && e.hasFile && <li><button type="button" className="text-sm font-semibold text-primary hover:opacity-60" onClick={() => void open(null)}>Open the file</button></li>}
      </ul>
      {error && <ErrorNote>{error}</ErrorNote>}
    </div>
  );
}

/** Evidence status, rubric and points. Text from the rubric is shown as plain text, never HTML. With owner, the
    student can withdraw it or submit a new version (D-56); canEdit is false once the move has moved on. */
export function EvidenceCard({ e, link = true, owner = false, canEdit = true, onChanged }: {
  e: Evidence; link?: boolean; owner?: boolean; canEdit?: boolean; onChanged?: (next?: Evidence) => void;
}) {
  const { policy } = useConfig();
  const [revising, setRevising] = useState(false);
  const replaced = !!e.replacedBy;
  const label = replaced ? "Replaced" : STATUS_LABEL[e.status] ?? e.status;
  const tone = e.status === "validated" ? "growth" : e.status === "needs_work" || e.status === "ai_error" ? "impact" : "neutral";
  const latest = !replaced && e.status !== "withdrawn";
  const canRevise = owner && canEdit && latest && replaceable(e.status, policy("RESUBMIT_UNTIL"));
  const canWithdraw = owner && canEdit && latest && !["validated", "scoring"].includes(e.status);
  const withdraw = async () => {
    try { await post(`/api/v1/evidence/${e.id}/withdraw`); track("evidence_withdrawn", { status: e.status, past_work: !e.selectedMoveId }); onChanged?.(); }
    catch (x) { throw new Error(x instanceof ApiError ? x.message : "Couldn't withdraw it.", { cause: x }); }
  };
  return (
    <div className={`flex flex-col gap-3 rounded-lg bg-white p-5 ${latest ? "" : "opacity-70"}`}>
      <div className="flex flex-wrap items-center gap-2">
        <Tag tone={tone}>{label}</Tag>
        {e.status === "validated" && <Tag tone="growth">{pts(e.points)} points{e.peerConfirmed === false ? " · not peer-confirmed" : e.peerConfirmed ? " · peer-confirmed" : ""}</Tag>}
        {e.status === "awaiting_review" && e.pendingPoints != null && <Tag tone="pro">{pts(e.pendingPoints)} pending</Tag>}
        <span className="ml-auto text-xs font-semibold text-time">{ago(e.createdAt)}</span>
      </div>
      {replaced && <p className="text-sm text-secondary">You replaced this with a newer version{link ? <> (<Link className="text-primary" to={`/growth/evidence/${e.replacedBy}`}>open it</Link>)</> : ""}. It no longer counts.</p>}
      {!replaced && e.status === "withdrawn" && <p className="text-sm text-secondary">You withdrew this. It no longer counts.</p>}
      <p className="whitespace-pre-wrap text-[15px] text-text">{e.summary}</p>
      <Items e={e} />
      {e.status === "scoring" && <p className="text-sm text-secondary">Scoring... this takes a few seconds.</p>}
      {e.aiScore != null && latest && <>
        <RubricBars criteria={e.aiCriteria} />
        {e.aiFeedback && <p className="whitespace-pre-wrap rounded-lg bg-subpanel p-3 text-sm text-text">{e.aiFeedback}</p>}
      </>}
      <AddToProfile e={e} />
      {revising ? (
        e.selectedMoveId
          ? <EvidenceForm selectedMoveId={e.selectedMoveId} revise={e} tags={{ skillId: e.skillId, activityType: e.activityType, difficulty: e.difficulty }}
              onCancel={() => setRevising(false)} onSubmitted={(n) => { setRevising(false); onChanged?.(n); }} />
          : <EvidenceForm wishId={e.wishId ?? ""} revise={e} skillChoices={[{ value: e.skillId, label: e.skillId.replace(/_/g, " ") }]}
              onCancel={() => setRevising(false)} onSubmitted={(n) => { setRevising(false); onChanged?.(n); }} />
      ) : (canRevise || canWithdraw || link) && (
        <div className="flex flex-wrap items-center gap-3">
          {link && <Link to={`/growth/evidence/${e.id}`} className="text-sm font-semibold text-primary hover:opacity-60">Open</Link>}
          {canRevise && <Button kind="secondary" onClick={() => setRevising(true)}>Edit and resubmit</Button>}
          {canWithdraw && (
            <ConfirmButton kind="text" className="text-sm" label="Withdraw" title="Withdraw this evidence?"
              body={<>It stops counting toward your points{e.selectedMoveId ? ", and the move goes back to In progress so you can add new evidence" : ""}. This can't be undone.</>}
              confirmLabel="Withdraw it" onConfirm={withdraw} />
          )}
        </div>
      )}
    </div>
  );
}
