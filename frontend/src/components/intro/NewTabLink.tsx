import { tr } from "@/lib/i18n/tr";

/** Leaves the page as it is: what was typed and not saved lives only there. */
export function NewTabLink({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noopener" className="underline underline-offset-2">
      {children} <span className="sr-only">{tr.intro.newTab}</span>
    </a>
  );
}
