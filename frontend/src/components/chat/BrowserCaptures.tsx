import { browserCaptureUrl } from "@/lib/api/browser";
import { tr } from "@/lib/i18n/tr";
import type { ApiConnectorRead } from "@/types/api";

/**
 * Screenshots `browser_screenshot` took (Phase 17 D4), shown to the owner
 * beside the follow-up. Only Friday's own `browser_capture` references with
 * a UUID id render; the image comes from the BFF (own workspace only, kept
 * 7 days) and is never sent to a model.
 */
export function BrowserCaptures({ reads }: { reads: ApiConnectorRead[] | undefined }) {
  const urls: string[] = [];
  for (const read of reads ?? []) {
    for (const attachment of read.attachments ?? []) {
      if (attachment.kind !== "browser_capture") continue;
      const url = browserCaptureUrl(attachment.id);
      if (url && !urls.includes(url)) urls.push(url);
    }
  }
  if (urls.length === 0) return null;
  return (
    <div className="flex flex-col gap-2" data-testid="browser-captures">
      {urls.map((url) => (
        <a key={url} href={url} target="_blank" rel="noopener noreferrer" className="block max-w-full">
          {/* eslint-disable-next-line @next/next/no-img-element -- a private, uncached BFF image */}
          <img
            src={url}
            alt={tr.chat.browserCapture}
            loading="lazy"
            referrerPolicy="no-referrer"
            className="max-h-96 max-w-full rounded-md border"
          />
        </a>
      ))}
    </div>
  );
}
