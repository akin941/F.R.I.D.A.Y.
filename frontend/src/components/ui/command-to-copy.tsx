"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { tr } from "@/lib/i18n/tr";

const copy = tr.setup;

/** A Terminal command the owner types or copies (`/kurulum`, `/enroll`). */
export function CommandToCopy({ command }: { command: string }) {
  const [result, setResult] = useState<"copied" | "failed" | null>(null);

  async function copyCommand() {
    try {
      await navigator.clipboard.writeText(command);
      setResult("copied");
    } catch {
      setResult("failed");
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <code className="rounded-md bg-muted px-2 py-1 font-mono text-sm break-all select-all">
        {command}
      </code>
      <Button type="button" variant="outline" size="sm" onClick={() => void copyCommand()}>
        {copy.copyCommand}
      </Button>
      <span role="status" className="text-xs text-muted-foreground">
        {result === "copied" ? tr.common.copied : result === "failed" ? copy.copyFailed : null}
      </span>
    </div>
  );
}
