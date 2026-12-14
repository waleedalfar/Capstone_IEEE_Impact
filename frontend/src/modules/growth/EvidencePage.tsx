import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { ErrorNote, PageTitle, Panel, Skeleton } from "@/components/ui";
import { ApiError, get } from "@/lib/api";
import type { Evidence } from "@/lib/types";
import { BuddyPanel } from "@/modules/social/BuddyPanel";
import { EvidenceCard } from "./EvidenceCard";

export default function EvidencePage() {
  const { id = "" } = useParams();
  const nav = useNavigate();
  const [e, setE] = useState<Evidence | null>(null);
  const [role, setRole] = useState<string>("owner");
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    get<{ evidence: Evidence; role: string }>(`/api/v1/evidence/${id}`).then((r) => { setE(r.evidence); setRole(r.role); })
      .catch((x) => setError(x instanceof ApiError ? x.message : "Couldn't load."));
  }, [id]);
  useEffect(load, [load]);
  if (error) return <ErrorNote>{error}</ErrorNote>;
  if (!e) return <Skeleton className="h-64 w-full" />;
  return (
    <div className="mx-auto flex max-w-[820px] flex-col gap-4">
      <Link to={role === "owner" ? "/growth" : "/buddies"} className="text-sm font-semibold text-primary hover:opacity-60">Back</Link>
      <PageTitle sub={`${e.selectedMoveId ? "" : "Past work · "}${e.activityType} · ${e.difficultyFinal ?? e.difficulty} · ${e.skillId.replace(/_/g, " ")}`}>Evidence</PageTitle>
      <Panel>
        {/* A move's evidence is edited from the move, where the move's state is known; past work is edited here. */}
        <EvidenceCard e={e} link={false} owner={role === "owner" && !e.selectedMoveId} onChanged={(n) => n ? nav(`/growth/evidence/${n.id}`) : load()} />
      </Panel>
      {/* Past work has no move, so its reviewer is invited here, onto the evidence itself. */}
      {role === "owner" && !e.selectedMoveId && e.status !== "withdrawn" && !e.replacedBy && (
        <BuddyPanel evidenceId={e.id} open={e.status !== "validated"} />
      )}
    </div>
  );
}
