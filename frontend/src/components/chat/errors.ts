import { ApiError, errorMessage } from "@/lib/api-client";
import { isKnownErrorCode, messageForError } from "@/lib/i18n/error-codes";
import { formatDay, formatUsd } from "@/lib/format/money";
import { tr } from "@/lib/i18n/tr";
import type {
  ApiBrainStatus,
  ApiErrorBody,
  ApiMessageAttachment,
  ApiPrivateAckRequired,
} from "@/types/api";

/** The backend's name of the limit over every paid call (Phase 23 D3). */
const TOTAL_BUDGET = "total_monthly";

/** Turkish text for an SSE `error` event's `error_type`. */
export function mapErrorType(errorType: string): string {
  return tr.chat.streamErrors[errorType] ?? tr.chat.streamFailed;
}

/** The same for a turn with attachments (Phase 22 D6, D11). */
export function mapAttachmentErrorType(errorType: string): string {
  const copy = tr.chat.attachments;
  if (errorType === "timeout") return copy.timeout;
  if (errorType === "budget_exceeded") return copy.budget;
  if (errorType.startsWith("attachment_") && isKnownErrorCode(errorType)) {
    return messageForError(errorType, 409);
  }
  return mapErrorType(errorType);
}

/**
 * Phase 23 D9: the banner of a failed turn. The month's limit and a missing
 * brain are explained with what the page already knows (`status`), a refusal by
 * its reason; everything else keeps its own words. When only models on this Mac
 * answer, a timeout is about them, not about a missing brain.
 */
export function turnErrorText(
  event: { error_type: string; budget?: string; reason?: string },
  { attachments, status }: { attachments: boolean; status?: ApiBrainStatus },
): string {
  if (event.error_type === "budget_exceeded" && event.budget === TOTAL_BUDGET) {
    const month = status?.month;
    return month
      ? tr.brain.exhausted(formatUsd(month.limit_usd), formatDay(month.resets_on))
      : tr.brain.exhaustedPlain;
  }
  const reason = event.reason ? tr.chat.streamReasons[event.reason] : undefined;
  if (reason) return reason;
  if (attachments) return mapAttachmentErrorType(event.error_type);
  if (status?.brain === "none" && event.error_type === "no_provider") return tr.brain.notConnected;
  if (status?.brain === "local" && event.error_type === "timeout") return tr.brain.localSilent;
  return mapErrorType(event.error_type);
}

/** Does a refusal say something about the attachments, not the conversation? */
export function isAttachmentRefusal(body: ApiErrorBody): boolean {
  return typeof body.code === "string" && /^attachments?_/.test(body.code);
}

/**
 * Turkish text for a refused message with attachments. When no model may
 * answer, the server says whether cloud consent would help (D6).
 */
export function attachmentRefusal(
  status: number,
  body: ApiErrorBody,
  attachments: ApiMessageAttachment[],
): string {
  const copy = tr.chat.attachments;
  const consentHelps = body.cloud_consent_helps === true;
  if (body.code === "attachment_vision_required" && consentHelps) return copy.models.imageNeedsConsent;
  if (body.code === "attachment_local_model_required" && consentHelps) {
    return copy.models.documentNeedsConsent;
  }
  if (body.code === "no_provider") {
    return attachments.some((a) => a.kind === "image")
      ? copy.models.imageNone
      : copy.models.documentNone;
  }
  // On this page only a typed command can cause it.
  if (body.code === "attachment_not_supported_here") return copy.commandsNotSupported;
  return errorMessage(new ApiError(status, body), tr.chat.sendFailed);
}

/** The counts and flags of a 409 `attachment_private_ack_required` (D6). */
export function privateAckEffects(body: ApiErrorBody): ApiPrivateAckRequired {
  const count = (value: unknown) =>
    typeof value === "number" && Number.isSafeInteger(value) && value > 0 ? value : 0;
  return {
    already_private: body.already_private === true,
    memories_to_archive: count(body.memories_to_archive),
    suggestions_to_reject: count(body.suggestions_to_reject),
    personal_data_effect: body.personal_data_effect === "unavailable" ? "unavailable" : "limited",
  };
}
