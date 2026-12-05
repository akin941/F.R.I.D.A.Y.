"use client";

import { Badge } from "@/components/ui/badge";
import { VERDICT_LABELS, scanRuleLabel, type SkillScan } from "@/lib/api/skills";
import { cn } from "@/lib/utils";

/**
 * Phase 18 D2: a skill version's static scan -- the verdict and each
 * finding as `file:line · rule (Friday words) · excerpt`. Excerpts are
 * third-party-shaped text: rendered as plain React text (escaped), never
 * as HTML or Markdown.
 */
export function ScanFindings({ scan, testId = "skill-scan" }: { scan: SkillScan | null; testId?: string }) {
  if (!scan) {
    return (
      <p className="text-xs text-muted-foreground" data-testid={testId}>
        Bu sürüm henüz taranmadı; günlük tarama dolduracak.
      </p>
    );
  }
  return (
    <section aria-label="Güvenlik taraması" data-testid={testId} className="flex flex-col gap-1 text-sm">
      <div className="flex items-center gap-2">
        <Badge
          variant={scan.verdict === "dangerous" ? "destructive" : "secondary"}
          data-testid={`${testId}-verdict`}
        >
          {VERDICT_LABELS[scan.verdict] ?? scan.verdict}
        </Badge>
        {scan.current === false ? (
          <span className="text-xs text-muted-foreground">eski kurallarla tarandı</span>
        ) : null}
      </div>
      {scan.findings.length > 0 ? (
        <ul className="flex flex-col gap-1 text-xs">
          {scan.findings.map((finding, index) => (
            <li
              key={`${finding.file}-${finding.line}-${finding.rule}-${index}`}
              className={cn(finding.severity === "dangerous" && "text-red-700 dark:text-red-400")}
            >
              <span className="font-mono">
                {finding.file}:{finding.line}
              </span>{" "}
              · {scanRuleLabel(finding.rule)}
              {finding.excerpt ? (
                <code className="ml-1 break-all rounded bg-muted px-1">{finding.excerpt}</code>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
