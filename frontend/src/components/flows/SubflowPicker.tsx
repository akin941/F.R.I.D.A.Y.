"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { parseDefinition } from "@/components/flows/FlowsView";
import { fetchSubflowTargets, type SubflowTarget } from "@/lib/api/flows";

/** A step id not yet used at the top level: `call`, `call_2`, ... */
function freeStepId(steps: unknown[]): string {
  const used = new Set(
    steps
      .map((step) => (typeof step === "object" && step !== null ? (step as { id?: unknown }).id : null))
      .filter((value): value is string => typeof value === "string"),
  );
  if (!used.has("call")) return "call";
  let n = 2;
  while (used.has(`call_${n}`)) n += 1;
  return `call_${n}`;
}

/**
 * Appends a top-level `subflow` step calling `target` to the editor's
 * definition: the callee's id and every declared input key (empty, for
 * the owner to fill with a literal or a template). Never saves.
 */
export function insertSubflowStep(
  text: string,
  target: SubflowTarget,
): { text: string } | { error: string } {
  const parsed = parseDefinition(text.trim() ? text : "{}");
  if ("error" in parsed) return parsed;
  const definition = parsed.value;
  if (typeof definition !== "object" || definition === null || Array.isArray(definition)) {
    return { error: "Tanım bir JSON nesnesi olmalı." };
  }
  const current = (definition as { steps?: unknown }).steps ?? [];
  if (!Array.isArray(current)) return { error: "Tanımdaki steps bir liste olmalı." };
  const step = {
    id: freeStepId(current),
    kind: "subflow",
    flow: target.id,
    input: Object.fromEntries(target.inputs.map((name) => [name, ""])),
  };
  const next = { ...(definition as Record<string, unknown>), steps: [...current, step] };
  return { text: `${JSON.stringify(next, null, 2)}\n` };
}

/**
 * "Alt akış ekle" (Phase 21 D6, ADR-025): picks one of the workspace's
 * callable flows (`subflow-targets` only: live, on, approved with the
 * `subflow` trigger) and inserts a step calling it into the draft editor.
 * A plain labelled `select`, usable from the keyboard.
 */
export function SubflowPicker({
  flowId,
  workspaceId,
  editorText,
  disabled,
  onInsert,
  onError,
}: {
  flowId: string;
  workspaceId: string;
  editorText: string;
  disabled: boolean;
  onInsert: (text: string, target: SubflowTarget) => void;
  onError: (message: string) => void;
}) {
  const [targets, setTargets] = useState<SubflowTarget[] | null>(null);
  const [chosen, setChosen] = useState("");

  useEffect(() => {
    let alive = true;
    fetchSubflowTargets(workspaceId)
      .then((data) => {
        if (alive) setTargets(data.targets.filter((target) => target.id !== flowId));
      })
      .catch(() => {
        if (alive) setTargets([]);
      });
    return () => {
      alive = false;
    };
  }, [workspaceId, flowId]);

  const target = targets?.find((option) => option.id === chosen) ?? null;

  function insert() {
    if (target === null) return;
    const result = insertSubflowStep(editorText, target);
    if ("error" in result) {
      onError(result.error);
      return;
    }
    onInsert(result.text, target);
    setChosen("");
  }

  const empty = targets !== null && targets.length === 0;
  return (
    <div className="flex flex-col gap-2" data-testid="flow-subflow-picker">
      <Label htmlFor="flow-subflow-select">Alt akış ekle</Label>
      <div className="flex flex-wrap items-center gap-2">
        <select
          id="flow-subflow-select"
          aria-describedby="flow-subflow-help"
          className="h-9 max-w-sm rounded-md border bg-background px-2 text-sm"
          value={chosen}
          disabled={disabled || targets === null || empty}
          onChange={(event) => setChosen(event.target.value)}
        >
          <option value="">{empty ? "Çağrılabilir akış yok" : "Bir akış seç"}</option>
          {(targets ?? []).map((option) => (
            <option key={option.id} value={option.id}>
              {`${option.name} (v${option.version})`}
              {option.inputs.length > 0 ? ` · girdiler: ${option.inputs.join(", ")}` : ""}
            </option>
          ))}
        </select>
        <Button type="button" size="sm" variant="outline" disabled={disabled || target === null} onClick={insert}>
          Adımı ekle
        </Button>
      </div>
      <p id="flow-subflow-help" className="text-xs text-muted-foreground">
        Yalnızca onaylı sürümünün tetikleyicisi {'{"kind": "subflow"}'} olan, açık akışlar
        listelenir. Adım taslağın sonuna eklenir; girdileri doldurup taslağı kaydet.
      </p>
    </div>
  );
}
