import { FlowDetailView } from "@/components/flows/FlowDetailView";

export default async function FlowPage({ params }: { params: Promise<{ flowId: string }> }) {
  const { flowId } = await params;
  return <FlowDetailView flowId={flowId} />;
}
