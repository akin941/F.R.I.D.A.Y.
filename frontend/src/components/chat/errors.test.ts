import { describe, expect, it } from "vitest";
import {
  attachmentRefusal,
  isAttachmentRefusal,
  mapAttachmentErrorType,
  mapErrorType,
  privateAckEffects,
  turnErrorText,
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

describe("turnErrorText (Phase 23 D9)", () => {
  const month = {
    spent_usd: "10.02",
    limit_usd: "10.00",
    percent: 100,
    warning: true,
    exhausted: true,
    resets_on: "2027-01-01",
  };
  const total = { error_type: "budget_exceeded", budget: "total_monthly" };

  it("names the limit, the reset day and the command when the month is spent", () => {
    const status = { brain: "connected" as const, month };
    for (const attachments of [false, true]) {
      const text = turnErrorText(total, { attachments, status });
      expect(text).toContain("(10 $)");
      expect(text).toContain("1 Ocak");
      expect(text).toContain("make friday-brain");
    }
    expect(turnErrorText(total, { attachments: false })).toBe(tr.brain.exhaustedPlain);
  });

  it("does not call another budget the monthly limit", () => {
    const other = { error_type: "budget_exceeded", budget: "attachments" };
    expect(turnErrorText(other, { attachments: true })).toBe(copy.budget);
    expect(turnErrorText(other, { attachments: false })).toBe(tr.chat.streamErrors.budget_exceeded);
  });

  it("explains a missing brain", () => {
    const error_type = "no_provider";
    const none = { brain: "none" as const, month: null };
    expect(turnErrorText({ error_type }, { attachments: false, status: none })).toBe(
      tr.brain.notConnected,
    );
    const connected = { brain: "connected" as const, month: null };
    expect(turnErrorText({ error_type }, { attachments: false, status: connected })).toBe(
      mapErrorType(error_type),
    );
    expect(turnErrorText({ error_type }, { attachments: true, status: none })).toBe(
      mapAttachmentErrorType(error_type),
    );
  });

  it("never blames a missing brain for a local model's silence", () => {
    const at = (brain: "local" | "none" | "connected") =>
      turnErrorText({ error_type: "timeout" }, { attachments: false, status: { brain, month: null } });
    expect(at("local")).toBe(tr.brain.localSilent);
    expect(at("none")).toBe(tr.chat.streamFailed);
    expect(at("connected")).toBe(tr.chat.streamFailed);
  });

  it.each(["no_credit", "key_limit", "no_route", "upstream_trouble"])(
    "says what to do about %s",
    (reason) => {
      const event = { error_type: "provider_error", reason };
      for (const attachments of [false, true]) {
        expect(turnErrorText(event, { attachments })).toBe(tr.chat.streamReasons[reason]);
      }
    },
  );

  it("names the command for a refused key and an unknown refusal", () => {
    for (const error_type of ["auth_error", "provider_error"]) {
      const text = turnErrorText({ error_type, reason: "new_one" }, { attachments: false });
      expect(text).toContain("make friday-brain");
    }
  });

  it("says why a conversation with a file kept from the cloud stops", () => {
    for (const attachments of [false, true]) {
      const text = turnErrorText({ error_type: "conversation_local_only" }, { attachments });
      expect(text).toMatch(/buluta göndermemeyi seçtiğin bir dosya var.*Yeni bir sohbet başlat/);
    }
  });
});
