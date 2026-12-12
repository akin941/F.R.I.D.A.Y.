import { WorkshopView } from "@/components/workshop/WorkshopView";
import { isValidUuid } from "@/lib/uuid";

// Phase 7 D12: the Workshop pack's page. With the pack off the status
// probe answers 404 and the view says so (the nav item is hidden too).
// Phase 7b D12: `?draft=<uuid>` (a voice draft's "Atölyede aç" card) puts
// that draft's text in the prompt box -- never sent until "Gönder".
export default async function WorkshopPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { draft } = await searchParams;
  const draftId = typeof draft === "string" && isValidUuid(draft) ? draft : null;
  return <WorkshopView draftId={draftId} />;
}
