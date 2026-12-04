import { Alert, AlertDescription } from "@/components/ui/alert";
import { codeLabel, type Problem } from "@/lib/api/flows";

/** A definition's problems: where (the path) and what, in Turkish. */
export function ProblemList({ problems, title = "Tanımdaki sorunlar" }: { problems: Problem[]; title?: string }) {
  return (
    <Alert variant="destructive" data-testid="flow-problems">
      <AlertDescription>
        <p className="font-medium">{title}</p>
        <ul className="mt-1 flex flex-col gap-0.5">
          {problems.map((problem, index) => (
            <li key={`${problem.path}-${problem.code}-${index}`}>
              <code className="font-mono text-xs">{problem.path}</code>: {codeLabel(problem.code)}
            </li>
          ))}
        </ul>
      </AlertDescription>
    </Alert>
  );
}
