import { FlowRunDetailPage } from "@/components/flows/FlowRunDetail";

export default async function FlowRunPage({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = await params;
  return <FlowRunDetailPage runId={runId} />;
}
