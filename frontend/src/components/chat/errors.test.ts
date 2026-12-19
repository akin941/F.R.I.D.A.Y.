import { describe, expect, it } from "vitest";
import {
  attachmentRefusal,
  isAttachmentRefusal,
  mapAttachmentErrorType,
  mapErrorType,
  privateAckEffects,
} from "@/components/chat/errors";
import { tr } from "@/lib/i18n/tr";
import type { ApiMessageAttachment } from "@/types/api";

const copy = tr.chat.attachments;

function file(kind: "image" | "document"): ApiMessageAttachment {
  return {
    id: "x",
    kind,
    label: "a",
    width: null,
    height: null,
    page_count: null,
    truncated: false,
    cloud_allowed: false,
    available: true,
  };
}

describe("attachmentRefusal", () => {
  it.each([
    [400, "attachment_not_supported_here", copy.commandsNotSupported],
    [400, "attachment_too_many", "Bu mesajda çok fazla ek var; birkaçını kaldır."],
    [403, "attachment_personal_only", "Dosya yalnızca kişisel alanında eklenebilir."],
    [404, "attachments_disabled", "Sohbet ekleri kapalı."],
    [404, "attachment_not_found", "Bu ek bulunamadı; silinmiş olabilir. Dosyayı yeniden ekle."],
    [409, "attachment_vision_required", "Bu görsele bakabilecek bir model yok."],
    [409, "attachment_local_model_required", "Bu belgeyi okuyabilecek yerel bir model yok."],
    [
      409,
      "attachment_personal_model_required",
      "Bu sohbet kişisel; kişisel veriye izinli uygun bir model yok.",
    ],
    [409, "attachment_model_cooling", "Model art arda hata verdi; bir dakika sonra tekrar dene."],
    [409, "no_provider", copy.models.imageNone],
    [500, undefined, tr.chat.sendFailed],
  ])("%i %s", (status, code, text) => {
    expect(attachmentRefusal(status, { code }, [file("document"), file("image")])).toBe(text);
  });

  it("offers consent only where the server says it helps", () => {
    const helps = { cloud_consent_helps: true };
    expect(attachmentRefusal(409, { code: "attachment_vision_required", ...helps }, [])).toBe(
      copy.models.imageNeedsConsent,
    );
    expect(attachmentRefusal(409, { code: "attachment_local_model_required", ...helps }, [])).toBe(
      copy.models.documentNeedsConsent,
    );
    expect(attachmentRefusal(409, { code: "no_provider" }, [file("document")])).toBe(
      copy.models.documentNone,
    );
  });

  it("knows a refusal about files from one about the conversation", () => {
    expect(isAttachmentRefusal({ code: "attachment_not_found" })).toBe(true);
    expect(isAttachmentRefusal({ code: "attachments_disabled" })).toBe(true);
    expect(isAttachmentRefusal({ code: "not_found" })).toBe(false);
    expect(isAttachmentRefusal({})).toBe(false);
  });
});

describe("mapAttachmentErrorType", () => {
  it.each([
    ["timeout", copy.timeout],
    ["budget_exceeded", copy.budget],
    ["attachment_vision_required", "Bu görsele bakabilecek bir model yok."],
    ["attachment_local_model_required", "Bu belgeyi okuyabilecek yerel bir model yok."],
    [
      "attachment_personal_model_required",
      "Bu sohbet kişisel; kişisel veriye izinli uygun bir model yok.",
    ],
    ["attachment_model_cooling", "Model art arda hata verdi; bir dakika sonra tekrar dene."],
    ["no_provider", tr.chat.streamErrors.no_provider],
    ["something_new", tr.chat.streamFailed],
  ])("%s", (type, text) => {
    expect(mapAttachmentErrorType(type)).toBe(text);
  });

  it("leaves ordinary turns as they were", () => {
    expect(mapErrorType("timeout")).toBe(tr.chat.streamFailed);
  });
});

describe("privateAckEffects", () => {
  it("reads counts and flags, and nothing it does not know", () => {
    expect(
      privateAckEffects({
        already_private: true,
        memories_to_archive: 3,
        suggestions_to_reject: 1,
        personal_data_effect: "unavailable",
      }),
    ).toEqual({
      already_private: true,
      memories_to_archive: 3,
      suggestions_to_reject: 1,
      personal_data_effect: "unavailable",
    });
    expect(privateAckEffects({ memories_to_archive: "<b>", suggestions_to_reject: -1 })).toEqual({
      already_private: false,
      memories_to_archive: 0,
      suggestions_to_reject: 0,
      personal_data_effect: "limited",
    });
  });
});
