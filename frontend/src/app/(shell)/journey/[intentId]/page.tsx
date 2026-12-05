import { IntentDetailView } from "@/components/journey/IntentDetailView";

export default async function IntentPage({ params }: { params: Promise<{ intentId: string }> }) {
  const { intentId } = await params;
  return <IntentDetailView intentId={intentId} />;
}
