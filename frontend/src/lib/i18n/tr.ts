import type {
  AgentFailureReason,
  AgentStatus,
  AgentStepKind,
  AgentStepStatus,
  ApprovalOrigin,
  ApprovalRequestedChannel,
  ApprovalStatus,
  AttachmentKind,
  CiConclusion,
  CodingSessionStatus,
  ConnectorWriteStatus,
  CoreBlockLabel,
  CoreBlockWriterKind,
  IngestionSourceKind,
  MappingRuleType,
  SelfAnchorGroup,
  DeployRunStatus,
  HarnessAgent,
  HarnessJobStatus,
  ImplFailureReason,
  ImplStatus,
  KnowledgeSensitivity,
  KnowledgeSourceType,
  KnowledgeStatus,
  MessageChannel,
  MemorySensitivity,
  PatKind,
  MemoryStatus,
  MemoryType,
  TaskPriority,
  TaskStatus,
  EvalKind,
  EvalVerdict,
  GraphEntityKind,
  GraphFactPredicate,
  GraphFactStatus,
  GraphifyRunStatus,
  IntroQuestionId,
  SetupItemId,
  SetupReason,
  SetupState,
} from "@/types/api";

/** How to leave out a part Friday works without. */
const SETUP_LEAVE_VOICE_OFF =
  "Ses isteğe bağlı. Kapalı kalsın istersen deploy/docker/.env dosyasına FRIDAY_START_VOICE=false satırını ekle, sonra make friday yaz.";
const SETUP_LEAVE_MAC_OFF =
  "Mac uygulaması isteğe bağlı. Kapalı kalsın istersen deploy/docker/.env dosyasına FRIDAY_START_MAC_APP=false satırını ekle, sonra make friday yaz.";

/** What `/kurulum` says for one reason, and the one step that changes it. */
export interface SetupWords {
  text: string;
  /** Quiet, under the step (or under the text where there is no step). */
  hint?: string;
  step?: { text: string } & ({ command: string } | { href: string; link: string });
}

/**
 * The typed Turkish message catalog (Phase 4 branch 3). Single locale, so
 * no i18n framework: one object, checked by `satisfies` so every domain
 * enum value has a label and every backend error code has a message
 * (`catalog.test.ts` reads backend/core/error_codes.py).
 *
 * The per-feature `labels.ts` modules re-export their maps from here and
 * keep only domain logic (status lists, poll cadences).
 */

type GateStatus = "pending" | "approved" | "rejected" | "expired";

/**
 * One message per stable backend error `code` (backend/core/error_codes.py).
 * `specific: false` marks codes too generic to beat a caller's own
 * context ("Görev oluşturulamadı." says more than "Geçersiz istek.").
 */
export const ERROR_MESSAGES = {
  // Generic (DRF / status fallbacks)
  invalid: { message: "Gönderilen bilgiler geçersiz.", specific: false },
  parse_error: { message: "İstek okunamadı.", specific: false },
  authentication_failed: {
    message: "Oturum doğrulanamadı. Lütfen yeniden giriş yap.",
    specific: true,
  },
  not_authenticated: { message: "Oturumun sona erdi. Lütfen yeniden giriş yap.", specific: true },
  token_not_valid: { message: "Oturumun sona erdi. Lütfen yeniden giriş yap.", specific: true },
  permission_denied: { message: "Bu işlem için yetkin yok.", specific: true },
  channel_forbidden: {
    message: "Bu işlem yalnızca güvenilen bir cihazın web oturumundan yapılabilir.",
    specific: true,
  },
  owner_required: { message: "Bu işlemi yalnızca kurulum sahibi yapabilir.", specific: true },
  token_kind_forbidden: {
    message: "Bu erişim token'ının türü bu işlem için kullanılamaz.",
    specific: true,
  },
  not_found: { message: "Aranan kayıt bulunamadı.", specific: false },
  method_not_allowed: { message: "Bu işlem desteklenmiyor.", specific: false },
  not_acceptable: { message: "Bu işlem desteklenmiyor.", specific: false },
  unsupported_media_type: { message: "Bu dosya ya da içerik türü desteklenmiyor.", specific: true },
  throttled: {
    message: "Çok fazla istek gönderildi. Biraz bekleyip tekrar dene.",
    specific: true,
  },
  throttle_backend_unavailable: {
    message: "Hız sınırlama hizmetine şu anda ulaşılamıyor. Biraz sonra tekrar dene.",
    specific: true,
  },
  conflict: { message: "Kayıt bu arada değişti. Sayfayı yenileyip tekrar dene.", specific: true },
  error: { message: "Sunucuda beklenmeyen bir hata oluştu.", specific: false },
  service_unavailable: {
    message: "Hizmete şu anda ulaşılamıyor. Biraz sonra tekrar dene.",
    specific: true,
  },
  // Approvals
  "approval.permission_denied": {
    message: "Rolün bu onay isteğine karar vermeye yetmiyor.",
    specific: true,
  },
  "approval.agent_forbidden": {
    message: "Ajan hesapları onay kararı veremez.",
    specific: true,
  },
  "approval.channel_forbidden": {
    message: "Onay kararları yalnızca web uygulamasından verilebilir.",
    specific: true,
  },
  "approval.invalid_transition": {
    message: "Bu onay isteği artık bu işleme uygun değil.",
    specific: true,
  },
  "approval.expired": { message: "Bu onay isteğinin süresi doldu.", specific: true },
  // Connectors
  "connector.permission_denied": {
    message: "Bağlantıları yalnızca kurulum sahibi web uygulamasından yönetebilir.",
    specific: true,
  },
  "connector.invalid_transition": {
    message: "Bu bağlantı bu çalışma alanında açılamaz (engelli ya da bu alan türüne uygun değil).",
    specific: true,
  },
  // Phase 17 D4: the owner's browser allowlist.
  "browser_host.invalid": {
    message: "Bu adres tarayıcı izin listesine eklenemez (geçerli bir alan adı değil ya da liste dolu).",
    specific: true,
  },
  "browser_host.conflict": {
    message: "Bu alan adı tarayıcı izin listesinde zaten var (çöp kutusunda da olabilir).",
    specific: true,
  },
  // Agents
  "agent.permission_denied": { message: "Rolün bu ajan işlemine yetmiyor.", specific: true },
  "agent.invalid_transition": {
    message: "Ajan ya da adım artık bu işleme uygun değil.",
    specific: true,
  },
  // Deploys
  "deploy.permission_denied": {
    message: "Dağıtım işlemlerini yalnızca kurulum sahibi yapabilir.",
    specific: true,
  },
  "deploy.invalid_transition": {
    message: "Bu dağıtım hedefi ya da çalıştırması artık bu işleme uygun değil.",
    specific: true,
  },
  "deploy.ci_required": {
    message:
      "Bu hedef, commit için başarılı bir CI sonucu istiyor; CI durumu başarılı değil ya da bilinmiyor.",
    specific: true,
  },
  // Harness
  "harness.permission_denied": { message: "Rolün bu harness işlemine yetmiyor.", specific: true },
  "harness.invalid_transition": {
    message: "Bu harness işi, deposu ya da ajanı artık bu işleme uygun değil.",
    specific: true,
  },
  "harness.skill_not_attachable": {
    message:
      "Seçilen becerilerden biri eklenemez: yalnızca bu çalışma alanının onaylı, etkin beceri sürümleri eklenebilir.",
    specific: true,
  },
  // Phase 18 D4: a learned skill's references are third-party page text.
  "harness.knowledge_skill_not_attachable": {
    message:
      "Öğrenilen (bilgi) becerileri bir harness işine eklenemez: kaynak metinleri güvenilmeyen veridir.",
    specific: true,
  },
  "harness.pull_request_not_ready": {
    message: "Bu iş için PR açılamaz: yalnızca başarıyla tamamlanıp dalı gönderilmiş işler PR alabilir.",
    specific: true,
  },
  "harness.pull_request_exists": {
    message: "Bu iş için zaten bekleyen ya da açılmış bir PR isteği var.",
    specific: true,
  },
  "harness.github_unavailable": {
    message:
      "GitHub bu çalışma alanında kullanılamıyor: bağlantı kapalı, araç doğrulanmamış ya da depo GitHub'da kayıtlı değil.",
    specific: true,
  },
  // Knowledge
  "knowledge.permission_denied": { message: "Rolün bu belge işlemine yetmiyor.", specific: true },
  "knowledge.duplicate": {
    message: "Aynı içerik bu çalışma alanında zaten var.",
    specific: true,
  },
  "knowledge.invalid_upload": {
    message: "Dosya kabul edilmedi (boyut, tür ya da içerik uygun değil).",
    specific: true,
  },
  // Memory
  "memory.permission_denied": { message: "Rolün bu hafıza işlemine yetmiyor.", specific: true },
  "memory.invalid_transition": {
    message: "Bu hafıza kaydı artık bu işleme uygun değil.",
    specific: true,
  },
  "memory.duplicate": {
    message: "Aynı hafıza kaydı bu çalışma alanında zaten var.",
    specific: true,
  },
  "memory.changed": {
    message: "Bu not, sen gördükten sonra değişti. Sayfayı yenileyip yeniden bak.",
    specific: true,
  },
  "memory.seen_required": {
    message: "Bu sayfa eski kalmış; sayfayı yenileyip yeniden dene.",
    specific: true,
  },
  "memory.core_block.permission_denied": {
    message:
      "Çekirdek blokları yalnızca sahip, web oturumundan düzenleyebilir; 'self' bloğu elle düzenlenemez.",
    specific: true,
  },
  "memory.core_block.invalid": {
    message: "Bu çekirdek blok değişikliği geçersiz (etiket, karakter sınırı ya da sürüm uygun değil).",
    specific: true,
  },
  "memory.core_block.stale_version": {
    message: "Blok sen açtıktan sonra değişti; sayfayı yenileyip tekrar dene.",
    specific: true,
  },
  "memory.core_block.weekly_cap": {
    message: "Bu hafta için çekirdek blok önerisi sınırına ulaşıldı.",
    specific: true,
  },
  "memory.graph.invalid": {
    message: "Bu bilgi grafiği değişikliği geçersiz (varlık, yüklem ya da nesne uygun değil).",
    specific: true,
  },
  "memory.graph.permission_denied": {
    message: "Bilgi grafiğini yalnızca sahip, web oturumundan değiştirebilir.",
    specific: true,
  },
  "memory.graph.supersede_order": {
    message: "Yeni bilgi, yerini aldığı bilgiden daha önce başlayamaz; tarihi düzelt.",
    specific: true,
  },
  "memory.graph.supersede_target_changed": {
    message: "Bu önerinin yerini alacağı bilgi değişti; öneriyi reddet ya da düzenle.",
    specific: true,
  },
  "memory.graph.system_row": {
    message: "Kod grafiğinden gelen bilgiler düzenlenemez; bir sonraki içe aktarma onları yeniler.",
    specific: true,
  },
  // Tasks
  "task.permission_denied": { message: "Rolün bu görev işlemine yetmiyor.", specific: true },
  "task.invalid_transition": {
    message: "Bu görev artık bu işleme uygun değil.",
    specific: true,
  },
  "task.draft_already_confirmed": {
    message: "Bu taslaktan zaten bir görev oluşturuldu.",
    specific: true,
  },
  // Standing intents (Phase 18 D6).
  "intent.invalid": {
    message: "Haber isteği geçersiz: etiket kısa düz metin, süre 1-720 saat olmalı.",
    specific: true,
  },
  "intent.permission_denied": {
    message: "Haber isteklerini yalnızca sahibi, kendi kişisel alanında web'den kurabilir.",
    specific: true,
  },
  "intent.subject_invalid": {
    message: "İzlenecek öğe artık yok ya da bu alanda değil. Taslağı yeniden iste.",
    specific: true,
  },
  "intent.limit": {
    message: "Etkin haber isteği sınırına ulaşıldı. Önce birini iptal et.",
    specific: true,
  },
  "intent.invalid_transition": {
    message: "Bu haber isteği bu durumda değiştirilemez.",
    specific: true,
  },
  "intent.draft_already_confirmed": {
    message: "Bu taslaktan zaten bir haber isteği oluşturuldu.",
    specific: true,
  },
  // The learning timeline (Phase 18 D7).
  "journey.invalid": {
    message: "Bu işlem bu öğe için yapılamıyor.",
    specific: true,
  },
  "journey.permission_denied": {
    message: "Yolculuğu yalnızca sahibi, kendi kişisel alanında web'den yönetebilir.",
    specific: true,
  },
  // Voice (Phase 6 branch 2)
  "voice.unsupported_audio": {
    message: "Ses kaydı okunamadı: 16 kHz mono 16-bit PCM WAV bekleniyordu.",
    specific: true,
  },
  "voice.upload_too_large": {
    message: "Konuşma çok uzun. En fazla 30 saniyelik bir cümle söyle.",
    specific: true,
  },
  "voice.no_local_provider": {
    message:
      "Kişisel veriyi işlemeye izinli bir konuşma sunucusu yok. Mac'teki yerel konuşma sunucusunu başlat.",
    specific: true,
  },
  "voice.stt_failed": { message: "Konuşma yazıya dökülemedi. Tekrar dene.", specific: true },
  "voice.tts_failed": { message: "Yanıt seslendirilemedi; metin ekranda.", specific: true },
  "voice.budget_exceeded": {
    message:
      "Ses bütçesi doldu. Bütçe yenilenene kadar sesli mod kullanılamaz; yazarak devam edebilirsin.",
    specific: true,
  },
  // The node voice backstops (Phase 11 D11/D12).
  "voice.trigger_invalid": {
    message: "Mac'teki ses süreci isteğin nasıl başladığını bildirmedi; istek reddedildi.",
    specific: true,
  },
  "voice.always_on_not_permitted": {
    message: "Sürekli dinleme izinli değil: yanlış uyanma değerlendirmesi henüz geçmedi. Kısayol tuşuyla konuş.",
    specific: true,
  },
  "voice.live_muted": {
    message: "Mac'te canlı ses bir uyanma fırtınası yüzünden susturuldu. /voice sayfasından aç.",
    specific: true,
  },
  // SKILL.md instruction skills (Phase 12 D13/D14).
  "skill.invalid": {
    message: "Bu SKILL.md kabul edilmedi: başlık bloğu, ad, açıklama ya da gövde kurallara uymuyor.",
    specific: true,
  },
  "skill.bundle_refused": {
    message: "Paket reddedildi: yalnızca SKILL.md ve references/*.md dosyaları olabilir.",
    specific: true,
  },
  "skill.bundle_too_large": {
    message: "Paket çok büyük ya da bir dosyası beyan edilen boyutuna uymuyor.",
    specific: true,
  },
  "skill.host_execution_refused": {
    message: "Pakette betik ya da çalıştırılabilir dosya var; beceriler yalnızca metindir.",
    specific: true,
  },
  "skill.version_changed": {
    message: "Bu sürüm sen bakarken değişti. Sayfayı yenileyip yeniden incele.",
    specific: true,
  },
  "skill.invalid_state": { message: "Bu beceri ya da sürüm bu işlem için uygun durumda değil.", specific: true },
  "skill.limit": { message: "Etkin beceri sınırına ulaşıldı. Önce birini arşivle.", specific: true },
  "skill.name_mismatch": {
    message: "Bir becerinin adı değiştirilemez; yeni bir ad için yeni beceri yükle.",
    specific: true,
  },
  // The static skill scanner (Phase 18 D2).
  "skill.scan_dangerous": {
    message: "Güvenlik taraması bu metinde tehlikeli bir kalıp buldu; kaydedilmedi. Metni düzeltip yeniden dene.",
    specific: true,
  },
  "skill.scan_unacknowledged": {
    message: "Bu sürümün tarama uyarıları var. Uyarıları okuyup onaylamadan onaylanamaz.",
    specific: true,
  },
  // Knowledge skills from /öğren (Phase 18 D4).
  "skill.knowledge_reference_changed": {
    message:
      "Öğrenilen kaynak metinleri (references) değiştirilemez ya da çıkarılamaz; yalnızca dizin metnini düzenleyebilirsin.",
    specific: true,
  },
  "skill.learn_limit": {
    message: "Bugünlük öğrenme sınırına ulaşıldı. Yarın yeniden dene.",
    specific: true,
  },
  "skill.learn_unsupported_file": {
    message: "Yalnızca en fazla 1 MB'lık UTF-8 .md ya da .txt dosyasından öğrenebilirim.",
    specific: true,
  },
  // Wake-route aliases (Phase 12 D8).
  "wake_alias.unknown_route": { message: "Böyle bir sesli komut yok.", specific: true },
  "wake_alias.invalid_length": {
    message: "Bir takma ad, noktalama ve \"Hey Friday\" atıldıktan sonra 2-40 karakter olmalı.",
    specific: true,
  },
  "wake_alias.conflict": {
    message: "Bu ifade zaten kullanılıyor ya da başka bir komutun ifadesiyle çakışıyor.",
    specific: true,
  },
  "wake_alias.limit": { message: "Bir komutun en fazla 5 takma adı olabilir.", specific: true },
  // Rooms and node labels (Phase 13 D2/D3).
  "label.invalid": {
    message: "Ad harf ya da rakam içermeli (oda 60, düğüm 100 karaktere kadar); takma ad 2-40 karakter olmalı.",
    specific: true,
  },
  "label.limit": { message: "En fazla 5 takma ad eklenebilir.", specific: true },
  "label.conflict": { message: "Bu ad ya da takma ad zaten kullanılıyor.", specific: true },
  "label.unknown_room": { message: "Böyle bir oda yok.", specific: true },
  "room.in_use": {
    message: "Bu oda hâlâ bir düğüme ya da bir Home Assistant varlığına atanmış; önce onu değiştir.",
    specific: true,
  },
  // The Home Assistant entity allowlist (Phase 13 D11).
  "ha_entity.invalid": { message: "Bu bir Home Assistant varlık kimliği değil.", specific: true },
  "ha_entity.not_allowed": {
    message: "Bu varlık türü ya da hizmet hiçbir zaman izin listesine eklenemez.",
    specific: true,
  },
  "ha_entity.conflict": { message: "Bu varlık zaten izin listesinde.", specific: true },
  "credential.invalid": { message: "Kimlik bilgisi geçersiz: bağlayıcı, ad, tür ya da değer uygun değil.", specific: true },
  "credential.conflict": { message: "Bu adla bir kimlik bilgisi zaten var (çöp kutusunda da olabilir).", specific: true },
  credential_key_missing: { message: "Sunucuda FRIDAY_CREDENTIAL_KEY tanımlı değil; kimlik bilgisi saklanamaz.", specific: true },
  "feed.invalid": { message: "Besleme kabul edilmedi: adres https olmalı ve herkese açık bir siteye gitmeli; ad küçük harf, rakam ve alt çizgi.", specific: true },
  "feed.conflict": { message: "Bu adla bir besleme zaten var (çöp kutusunda da olabilir).", specific: true },
  "ha_entity.read_failed": {
    message: "Home Assistant okunamadı; bağlantının açık ve sağlıklı olduğundan emin ol.",
    specific: true,
  },
  // The direct media class (Phase 13b, ADR-018).
  "ha_entity.direct_not_allowed": {
    message:
      "Yalnızca oynatma, duraklatma, durdurma ya da ses hizmeti olan bir medya oynatıcı doğrudan olabilir.",
    specific: true,
  },
  "ha_direct.invalid": { message: "Doğrudan medya ayarı geçerli değil.", specific: true },
  // Channels (Phase 16 D1/D2/D8).
  "channel.invalid": { message: "Kanal isteği geçersiz: tür, alan ya da değer uygun değil.", specific: true },
  "channel.permission_denied": {
    message: "Kanalları yalnızca sahibi, web uygulamasından ve kişisel çalışma alanında yönetebilir.",
    specific: true,
  },
  "channel.conflict": { message: "Bu kayıt zaten var: aynı türde bir kanal hesabı ya da eşleşmiş bir adres.", specific: true },
  "channel.pairing_not_pending": { message: "Bu eşleşme isteği artık beklemede değil (karar verildi ya da süresi doldu).", specific: true },
  "channel.pairing_code_mismatch": { message: "Eşleşme kodu tutmadı.", specific: true },
  "channel.pairing_locked": {
    message: "Çok fazla yanlış kod girildi; bu hesapta eşleşme onayları bir saat kilitli.",
    specific: true,
  },
  // Chat attachments (Phase 22 branch 1)
  attachments_disabled: { message: "Sohbet ekleri kapalı.", specific: true },
  attachment_personal_only: {
    message: "Dosya yalnızca kişisel alanında eklenebilir.",
    specific: true,
  },
  attachment_not_found: {
    message: "Bu ek bulunamadı; silinmiş olabilir. Dosyayı yeniden ekle.",
    specific: true,
  },
  attachment_invalid: {
    message: "Bu dosya okunamadı; bozuk, boş ya da desteklenmeyen biçimde olabilir.",
    specific: true,
  },
  attachment_unsupported_type: {
    message: "Bu dosya türü eklenemiyor; PNG, JPEG, .txt ya da .md dosyası seç.",
    specific: true,
  },
  attachment_too_large: {
    message: "Dosya çok büyük; daha küçük bir dosya seç.",
    specific: true,
  },
  attachment_daily_cap: {
    message: "Bugünkü dosya ekleme sınırına ulaşıldı; yarın tekrar dene.",
    specific: true,
  },
  attachment_storage_full: {
    message: "Ekler için ayrılan alan dolu; çöp kutusundaki ekleri kalıcı olarak silerek yer aç.",
    specific: true,
  },
  // ... in a message (branch 2)
  attachment_not_supported_here: {
    message: "Ekler yalnızca web sohbetinde yazılan bir mesajla gönderilebilir.",
    specific: true,
  },
  attachment_too_many: {
    message: "Bu mesajda çok fazla ek var; birkaçını kaldır.",
    specific: true,
  },
  attachment_private_ack_required: {
    message: "Bu ek sohbeti kalıcı olarak özel yapar; göndermeden önce onayla.",
    specific: true,
  },
  attachment_vision_required: {
    message: "Bu görsele bakabilecek bir model yok.",
    specific: true,
  },
  attachment_local_model_required: {
    message: "Bu belgeyi okuyabilecek yerel bir model yok.",
    specific: true,
  },
  attachment_personal_model_required: {
    message: "Bu sohbet kişisel; kişisel veriye izinli uygun bir model yok.",
    specific: true,
  },
  // Phase 23: the conversation holds a file kept from the cloud (ADR-028).
  conversation_local_only: {
    message:
      "Bu sohbette buluta göndermemeyi seçtiğin bir dosya var; onu yalnızca bu Mac'teki bir model yanıtlayabilir, o da şu an yok. Yeni bir sohbet başlat.",
    specific: true,
  },
  attachment_model_cooling: {
    message: "Model art arda hata verdi; bir dakika sonra tekrar dene.",
    specific: true,
  },
  no_provider: {
    message:
      "Bu isteği yanıtlayabilecek bir yapay zeka modeli yok. Beyin bağlı değilse Mac'te, Friday klasöründe `make friday-brain` yaz.",
    specific: true,
  },
  // Branch 4a: one PDF is read at a time.
  attachment_busy: {
    message: "Şu anda başka bir PDF okunuyor; birazdan tekrar dene.",
    specific: true,
  },
  // Branch 5: into the knowledge base.
  attachment_not_a_document: {
    message: "Bilgi tabanına yalnızca belge eklenebilir, görsel eklenemez.",
    specific: true,
  },
  attachment_cloud_confirm_required: {
    message: "Metnin bulut modellerine gidebileceğini onaylamadan bu seçimle kaydedilemez.",
    specific: true,
  },
  // Workspaces
  "workspace.permission_denied": {
    message: "Rolün bu çalışma alanını düzenlemeye yetmiyor.",
    specific: true,
  },
  // Module packs: Workshop (Phase 7, ADR-026).
  workshop_invalid_output: {
    message: "Modelin çıktısı yapı kurallarına uymadı; hiçbir şey kaydedilmedi.",
    specific: true,
  },
  workshop_no_change: { message: "Değişecek bir şey yok: bu zaten güncel sürüm.", specific: true },
  workshop_stale_base: {
    message: "Yapı bu istekten sonra değişti; isteği güncel sürüm üzerinden yeniden gönder.",
    specific: true,
  },
  workshop_version_limit: {
    message: "Bu yapı sürüm sınırına ulaştı; yeni bir yapıyla devam et.",
    specific: true,
  },
  workshop_busy: {
    message: "Atölyede zaten süren bir istek var; bitmesini bekle.",
    specific: true,
  },
  workshop_classify_failed: {
    message: "İsteğin yeni bir yapı mı yoksa bir değişiklik mi olduğu anlaşılamadı; birini seç.",
    specific: true,
  },
  workshop_build_cap: {
    message: "Bu yapı harcama sınırına ulaştı; yeni bir yapıyla devam et.",
    specific: true,
  },
  workshop_call_over_cap: {
    message: "Bu isteğin en kötü durum maliyeti yapının kalan sınırına sığmıyor.",
    specific: true,
  },
  workshop_daily_cap: {
    message: "Atölyenin bugünkü harcama ya da istek sınırı doldu; yarın tekrar dene.",
    specific: true,
  },
  workshop_budget_exceeded: {
    message: "Atölyeyi kapsayan bir yapay zekâ bütçesi doldu.",
    specific: true,
  },
  workshop_prompt_too_long: {
    message: "İstek metni çok uzun; kısaltıp yeniden gönder.",
    specific: true,
  },
  workshop_unattended_denied: {
    message: "Atölye istekleri yalnızca senin tıklamanla başlar, gözetimsiz çalışmaz.",
    specific: true,
  },
  workshop_provider_unavailable: {
    message: "Şu anda bu isteği karşılayabilecek bir model yok.",
    specific: true,
  },
  workshop_provider_error: {
    message: "Model sağlayıcısı hata verdi; tekrar dene.",
    specific: true,
  },
  workshop_call_lost: {
    message: "İstek yarıda kaldı ve yeniden çalıştırılmayacak; gerekirse yeniden gönder.",
    specific: true,
  },
  // Phase 7b branch 3 (Workshop picture-in, brief D14).
  workshop_reference_invalid: {
    message: "Bu görsel kabul edilmedi; PNG veya JPEG olarak kaydedip tekrar dene.",
    specific: true,
  },
  workshop_reference_too_large: {
    message: "Görsel çok büyük; daha küçük bir görsel seç.",
    specific: true,
  },
  workshop_reference_daily_cap: {
    message: "Bugünkü görsel yükleme sınırına ulaşıldı.",
    specific: true,
  },
  workshop_reference_storage_full: {
    message: "Görseller için ayrılan alan dolu; çöp kutusundaki görseller süresi dolunca silinir.",
    specific: true,
  },
  workshop_vision_unavailable: {
    message: "Bu görseli görebilecek bir model yok; ayarlardan görsel destekli bir model aç.",
    specific: true,
  },
  // Phase 7b branch 5 (Workshop studio finish, brief D14).
  workshop_finish_pending: {
    message: "Bu yapının bir stüdyo fotoğrafı isteği hâlâ bekliyor; önce onu onayla ya da reddet.",
    specific: true,
  },
  workshop_finish_unavailable: {
    message: "Referans görselle çalışabilen bir görsel modeli yok; ayarlardan birini aç.",
    specific: true,
  },
} as const satisfies Record<string, { message: string; specific: boolean }>;

export type ErrorCode = keyof typeof ERROR_MESSAGES;

export const tr = {
  common: {
    retry: "Tekrar dene",
    cancel: "Vazgeç",
    close: "Kapat",
    loading: "Yükleniyor…",
    noWorkspace: "Kullanılabilir çalışma alanı yok.",
    technicalDetails: "Teknik ayrıntılar",
    copy: "Kopyala",
    copied: "Kopyalandı",
    copyCode: "Kodu kopyala",
  },
  errors: {
    generic: "Bir şeyler ters gitti. Lütfen tekrar deneyin.",
    network: "Sunucuya ulaşılamadı. Bağlantını kontrol edip tekrar dene.",
    status: "HTTP durumu",
    code: "Hata kodu",
    detail: "Sunucu mesajı",
  },
  theme: {
    label: "Tema",
    light: "Açık",
    dark: "Koyu",
    system: "Sistem",
  },
  nav: {
    label: "Ana menü",
    openMenu: "Menüyü aç",
    menu: "Menü",
    logout: "Çıkış yap",
    groups: {
      work: "Çalışma",
      memory: "Hafıza",
      firm: "Firma",
      automation: "Otomasyon",
      settings: "Ayarlar",
    },
    items: {
      chat: "Sohbet",
      approvals: "Onaylar",
      harness: "Harness",
      memory: "Hafıza",
      knowledge: "Bilgi",
      tasks: "Görevler",
      today: "Bugün",
      trash: "Çöp kutusu",
      workspaces: "Firma dosyası",
      agents: "Ajanlar",
      devices: "Cihazlar",
      integrations: "Entegrasyonlar",
      connectors: "Bağlantılar",
      deploys: "Deploy hedefleri",
      voice: "Sesli",
      hud: "HUD",
      sessions: "Oturumlar",
      learning: "Sabah kartı",
      ingestion: "Öğrenme kaynakları",
      coreBlocks: "Çekirdek bloklar",
      graph: "Bilgi grafiği",
      skills: "Beceriler",
      flows: "Akışlar",
      journey: "Yolculuk",
      media: "Görseller",
      workshop: "Atölye",
      setup: "Kurulum",
    },
    pendingApprovals: (count: number) => `${count} bekleyen onay`,
    pendingElsewhere: (count: number) => `Diğer çalışma alanlarında ${count} bekleyen onay`,
    liveWork: (count: number) => `${count} çalışan iş`,
  },
  workspace: {
    switchedByLink: (name: string) => `Bağlantı “${name}” çalışma alanını açtı.`,
    unknownFromLink: "Bağlantıdaki çalışma alanına erişimin yok; mevcut çalışma alanında kaldın.",
  },
  time: {
    justNow: "az önce",
  },
  // Phase 23 D9: money is visible, silence is explained.
  brain: {
    heading: "Bu ayın harcaması",
    month: (spent: string, limit: string) => `Bu ay ${spent} / ${limit}`,
    noLimit: "Aylık sınır yok.",
    harnessApart: "Kod işleri (harness) ayrı sayılır.",
    notConnected:
      "Beyin bağlı değil; Friday sorularını yanıtlayamaz. Bağlamak için Mac'te, Friday klasöründe `make friday-brain` yaz.",
    localOnly:
      "Bulut beyni bağlı değil; yalnızca bu Mac'teki bir model yanıtlayabilir. Bağlamak için Mac'te, Friday klasöründe `make friday-brain` yaz.",
    localSilent:
      "Bu Mac'teki model yanıt vermedi. Kapalıysa aç ve tekrar dene; internetteki bir beyni bağlamak istersen Mac'te, Friday klasöründe `make friday-brain` yaz.",
    restricted:
      "Beyin bağlı ama kişisel veriye izinli değil; takvim ve posta gibi bilgileri kullanamaz. Mac'te `make friday-brain` yaz.",
    nearLimit: (percent: number, day: string) =>
      `Aylık sınırın %${percent} kadarı harcandı. ${day} günü sıfırlanır; artırmak için Mac'te \`make friday-brain\` yaz.`,
    exhausted: (limit: string, day: string) =>
      `Bu ayın harcama sınırına (${limit}) gelindi. ${day} günü sıfırlanır; beklemeden artırmak için Mac'te \`make friday-brain\` yaz.`,
    exhaustedPlain:
      "Bu ayın harcama sınırına gelindi. Artırmak için Mac'te, Friday klasöründe `make friday-brain` yaz.",
    setup: "Kurulum sayfası",
  },
  // Phase 23: `/enroll`, the first page a new browser sees. On the Mac Friday
  // runs on, the code comes from `make friday-pair`.
  enroll: {
    title: "Bu cihazı eşleştir",
    intro: "Friday yalnızca eşleştirdiğin tarayıcılarda açılır. Bunun için tek kullanımlık bir kod gerekir.",
    onThisMac: "Mac'te Terminal'i aç, Friday klasöründe bu komutu yaz, çıkan kodu aşağıya gir:",
    command: "make friday-pair",
    code: "Eşleştirme kodu",
    deviceName: "Cihaz adı",
    submit: "Cihazı eşleştir",
    submitting: "Eşleştiriliyor…",
    signedOut: "Oturumu kapattın.",
    resume: "Bu cihazla devam et",
    otherDevice: "Başka bir cihazdan mı bağlanıyorsun?",
    otherDeviceHint:
      "Kodu, daha önce eşleştirdiğin bir tarayıcıdan da alabilirsin: Cihazlar sayfasında “Yeni cihaz eşleştir”. Ev ağının dışındaysan güçlü bir kod ya da jrk_ ile başlayan uzaktan erişim anahtarı gerekir.",
    // The server gives one answer for a wrong, an expired and a used code on
    // purpose (no oracle), so the page names all three.
    invalidCode:
      "Bu kod yanlış, süresi dolmuş ya da daha önce kullanılmış. Rakamları kontrol et; olmazsa yeni bir kod al (Mac'te make friday-pair).",
    pinRefused:
      "PIN kodları yalnızca yerel ağdan kabul edilir. Güçlü bir kod ya da uzaktan erişim anahtarı kullan.",
    // Two limits (backend ENROLL_RATE_*): ten minutes per address, an hour for
    // all together. The page is not told which one it was.
    tooMany:
      "Çok fazla deneme yapıldı. Yeniden deneyebilmen bir saati bulabilir; o zaman yeni bir kod al.",
    // The BFF's own refusal (lib/csrf.ts). It does not say which address it
    // expects, so this names the one of `make friday`.
    wrongAddress:
      "Friday bu adresten eşleştirme kabul etmiyor. Mac'te http://localhost:3001 adresini aç ve kodu orada gir. Başka bir cihazdaysan Friday'i her zaman açtığın adresi kullan.",
    serverDown:
      "Friday şu an yanıt vermiyor. Mac'te, Friday klasöründe make friday yaz; o bitince tekrar dene.",
    failed: "Cihaz eşleştirilemedi. Lütfen tekrar dene.",
    notTrusted: "Bu tarayıcı artık güvenilir bir cihaz değil. Yeni bir kodla eşleştir.",
    wentWrong: "Bir şeyler ters gitti. Lütfen tekrar dene.",
  },
  // Phase 23 D10: `/kurulum`. One sentence per reason the backend can give
  // (backend/config/setup_page.py) and, where the owner can act, one step: a
  // command to copy or a page to open.
  setup: {
    title: "Kurulum",
    intro:
      "Friday'in altı parçasının şu anki durumu. Yapılacak bir şey varsa yalnızca sıradaki adım gösterilir.",
    loadFailed: "Kurulum durumu yüklenemedi.",
    refreshFailed: "Kurulum durumu yenilenemedi; aşağıdaki bilgi eski olabilir.",
    empty: "Gösterilecek bir parça yok.",
    refresh: "Yeniden bak",
    nextIs: (name: string) => `Sıradaki adım: ${name}`,
    allReady: "Hepsi hazır; yapman gereken bir şey yok.",
    nextStep: "Sıradaki adım",
    copyCommand: "Komutu kopyala",
    copyFailed: "Kopyalanamadı; komutu seçip elle kopyala.",
    lastSeen: (when: string) => `Son görülme: ${when}.`,
    neverSeen: "Henüz hiç bağlanmadı.",
    unknown: "Durumu okunamadı; sayfayı yenile.",
    items: {
      brain: "Beyin",
      start: "Çalışma durumu",
      voice: "Ses",
      mac: "Mac uygulaması",
      google: "Google",
      briefing: "Brifing",
    } satisfies Record<SetupItemId, string>,
    states: {
      ready: "Hazır",
      missing: "Eksik",
      trouble: "Sorunlu",
      off: "Kapalı",
      later: "Sonraki aşamada gelecek",
    } satisfies Record<SetupState, string>,
    reasons: {
      "brain.ready": { text: "Beyin bağlı; Friday sorularını yanıtlayabilir." },
      "brain.missing": {
        text: "Beyin bağlı değil; Friday sorularını yanıtlayamaz.",
        step: {
          text: "Beyni bağlamak için Mac'te Terminal'i aç ve Friday klasöründe bu komutu yaz:",
          command: "make friday-brain",
        },
      },
      "brain.local_only": {
        text: "Bulut beyni bağlı değil; yalnızca bu Mac'teki bir model yanıtlayabilir. O modelin çalışıp çalışmadığı buradan görülemez.",
        step: {
          text: "Bulut beynini bağlamak için Mac'te Terminal'i aç ve Friday klasöründe bu komutu yaz:",
          command: "make friday-brain",
        },
      },
      "brain.other": {
        text: "Friday'in kendi beyni bağlı değil; şimdilik başka bir model ya da deneme modeli yanıtlıyor.",
        step: {
          text: "Beyni bağlamak için Mac'te Terminal'i aç ve Friday klasöründe bu komutu yaz:",
          command: "make friday-brain",
        },
      },
      "brain.restricted": {
        text: "Beyin bağlı ama kişisel veriye izinli değil; takvim ve posta gibi bilgileri kullanamaz.",
        step: {
          text: "İzni tamamlamak için Mac'te Terminal'i aç ve Friday klasöründe bu komutu yaz:",
          command: "make friday-brain",
        },
      },
      "brain.limit_spent": {
        text: "Beyin bağlı ama bu ayın harcama sınırına gelindi; ücretli yanıtlar gelecek aya kadar durdu.",
        step: {
          text: "Beklemeden sınırı artırmak için Mac'te Terminal'i aç ve Friday klasöründe bu komutu yaz:",
          command: "make friday-brain",
        },
      },
      "brain.partly": {
        text: "Beyin bağlı ama kurulumunda bir eksik var.",
        step: {
          text: "Eksiğin ne olduğunu görmek için Mac'te Terminal'i aç ve Friday klasöründe bu komutu yaz:",
          command: "make friday-brain",
        },
      },
      "start.ready": { text: "Friday açık ve çalışıyor." },
      "start.background_down": {
        text: "Friday açık ama arka planda çalışan bölümü yanıt vermiyor; hatırlatma ve öğrenme gibi işler bekliyor.",
        step: {
          text: "Duran bölümü açmak için Mac'te Terminal'i aç ve Friday klasöründe bu komutu yaz. Düzelmezse make friday-stop ile kapatıp yeniden dene.",
          command: "make friday",
        },
      },
      "start.gateway_down": {
        text: "Friday açık ama Mac uygulamasının bağlandığı bölüm yanıt vermiyor.",
        step: {
          text: "Duran bölümü açmak için Mac'te Terminal'i aç ve Friday klasöründe bu komutu yaz. Düzelmezse make friday-stop ile kapatıp yeniden dene.",
          command: "make friday",
        },
      },
      "voice.ready": { text: "Ses sunucusu yanıt veriyor. Sesli sayfasında deneyebilirsin." },
      "voice.cloud": {
        text: "Ses bir bulut servisiyle ayarlı; çalışıp çalışmadığı buradan denenmez. Sesli sayfasında deneyebilirsin.",
      },
      "voice.missing": {
        text: "Ses henüz kurulmamış; Friday yazıyla çalışır.",
        hint: SETUP_LEAVE_VOICE_OFF,
        step: {
          text: "Kurulum birkaç adımdır ve İngilizce bir rehberde yazılı. Rehberi açmak için Mac'te, Friday klasöründe bu komutu yaz:",
          command: "open -e docs/runbooks/voice-setup.md",
        },
      },
      "voice.server_silent": {
        text: "Ses ayarlı ama ses sunucusu yanıt vermiyor; Friday yazıyla çalışır.",
        hint: SETUP_LEAVE_VOICE_OFF,
        step: {
          text: "Sesi açmak için Mac'te Terminal'i aç ve Friday klasöründe bu komutu yaz:",
          command: "make friday",
        },
      },
      "voice.key_refused": {
        text: "Ses sunucusu açık ama Friday'in anahtarını kabul etmiyor; ses bu yüzden çalışmaz.",
        hint: SETUP_LEAVE_VOICE_OFF,
        step: {
          text: "Sunucu eski bir anahtarla açılmış olabilir. Mac'te Terminal'i aç, Friday klasöründe önce make friday-stop, ardından bu komutu yaz:",
          command: "make friday",
        },
      },
      "voice.model_missing": {
        text: "Ses sunucusu açık ama gereken ses modeli içinde yok.",
        hint: SETUP_LEAVE_VOICE_OFF,
        step: {
          text: "Modeli indirme adımı İngilizce bir rehberde yazılı. Rehberi açmak için Mac'te, Friday klasöründe bu komutu yaz:",
          command: "open -e docs/runbooks/voice-setup.md",
        },
      },
      "voice.unconfirmed": {
        text: "Ses sunucusunun adresinden beklenmedik bir yanıt geldi; sesin çalışıp çalışmadığı anlaşılamadı.",
        hint: SETUP_LEAVE_VOICE_OFF,
        step: {
          text: "Ses sunucusunun nasıl denendiği İngilizce bir rehberde yazılı. Rehberi açmak için Mac'te, Friday klasöründe bu komutu yaz:",
          command: "open -e docs/runbooks/voice-setup.md",
        },
      },
      "voice.off": {
        text: "Sesi sen kapattın; Friday yazıyla çalışır.",
        hint: "Yeniden açmak için deploy/docker/.env dosyasındaki FRIDAY_START_VOICE satırını sil, sonra make friday yaz.",
      },
      "mac.ready": { text: "Mac uygulaması (FridayNode) açık ve bağlı." },
      "mac.not_paired": {
        text: "Mac uygulaması (FridayNode) Friday ile eşleşmemiş. Mac'te kurulu olup olmadığı buradan görülemez.",
        hint: SETUP_LEAVE_MAC_OFF,
        step: {
          text: "Uygulama kurulu değilse önce docs/runbooks/friday-start.md rehberinin “FridayNode” bölümüne göre kur. Sonra Cihazlar sayfasında “Ağ dışı Mac için güçlü kod” düğmesine bas; çıkan kodu FridayNode menüsündeki “Eşleştir…” penceresine yaz. Pencerenin sorduğu sunucu adresi ve sertifika pini docs/runbooks/friday-node.md rehberinde yazılı.",
          href: "/devices",
          link: "Cihazlar sayfasını aç",
        },
      },
      "mac.away": {
        text: "Mac uygulaması (FridayNode) bağlı değil. Kapalı mı, yoksa Mac uykuda mı, buradan görülemez.",
        hint: SETUP_LEAVE_MAC_OFF,
        step: {
          text: "Uygulamayı açmayı denemek için Mac'te Terminal'i aç ve Friday klasöründe bu komutu yaz. Açılmazsa imzasının süresi dolmuş olabilir; ne yapacağın docs/runbooks/friday-start.md rehberinin “FridayNode” bölümünde yazılı.",
          command: "make friday",
        },
      },
      "mac.stopped": {
        text: "Acil durdurma açık; Mac uygulaması bağlanamaz.",
        step: {
          text: "Yeniden bağlanabilmesi için Cihazlar sayfasında acil durdurmayı kapat.",
          href: "/devices",
          link: "Cihazlar sayfasını aç",
        },
      },
      "mac.off": {
        text: "Mac uygulamasını (FridayNode) sen kapattın; Friday onsuz da çalışır.",
        hint: "Yeniden açmak için deploy/docker/.env dosyasındaki FRIDAY_START_MAC_APP satırını sil, sonra make friday yaz.",
      },
      "google.later": {
        text: "Google hesabını buradan bağlamak sonraki aşamada gelecek; şimdi yapman gereken bir şey yok.",
      },
      "briefing.later": {
        text: "Sesli brifing sonraki aşamada gelecek; şimdi yapman gereken bir şey yok. Yazılı sabah brifingi Bugün sayfasında.",
      },
    } satisfies Record<SetupReason, SetupWords>,
    introLine: "Friday seni henüz tanımıyorsa birkaç kısa soruyla başlayabilirsin:",
  },
  // Phase 23 D11: `/tanisalim`. The questions are backend/memory/intro.py's,
  // in the same order; what is said about the cloud matches the consent text
  // of `make friday-brain`.
  intro: {
    title: "Tanışalım",
    link: "Tanışalım",
    intro:
      "Friday seni tanısın diye on kısa soru. İstediğini geç, istediğin an bırak; kaydettiğin yanıtlar durur ve sonra kaldığın yerden sürdürürsün. Her yanıt bir hafıza önerisi olur; sen onaylamadan Friday onu kullanmaz.",
    loadFailed: "Sorular yüklenemedi.",
    progress: (step: number, total: number) => `Soru ${step} / ${total}`,
    questions: {
      address: {
        question: "Sana nasıl hitap edeyim?",
        hint: "Adın ya da bir lakap; nasıl hoşuna giderse.",
      },
      work: { question: "Ne iş yapıyorsun?", hint: "Bir iki cümle yeter." },
      place: { question: "Nerede yaşıyorsun?", hint: "Şehir yeter; açık adresini yazma." },
      rhythm: {
        question: "Günlerin genelde nasıl geçiyor?",
        hint: "Kaçta kalkarsın, ne zaman çalışırsın, ne zaman dinlenirsin?",
      },
      quiet: {
        question: "Hangi saatlerde rahatsız edilmek istemezsin?",
        hint: "Örneğin uyuduğun saatler. Gece yarısını geçebilir.",
      },
      likes: {
        question: "Neleri seversin?",
        hint: "Müzik, yemek, spor, kitap… Aklına ne gelirse.",
      },
      dislikes: {
        question: "Neleri sevmezsin?",
        hint: "Hoşlanmadığın ya da uzak durduğun şeyler.",
      },
      style: {
        question: "Sana nasıl yanıt vereyim?",
        hint: "Örneğin kısa ve net, ya da ayrıntılı ve örnekli.",
      },
      goals: {
        question: "Şu sıralar hedefin ne?",
        hint: "Bitirmek istediğin bir iş, öğrenmek istediğin bir şey…",
      },
      people: {
        question: "Hayatındaki önemli insanlar kimler?",
        hint: "Adları ve yakınlıkları yeter; örneğin “Ece, kardeşim”. Burada başkalarından söz ettiğin için yanıtın özel işaretli başlar. Telefon, adres ya da sağlık bilgisi yazma.",
      },
    } satisfies Record<IntroQuestionId, { question: string; hint: string }>,
    from: "Başlangıç",
    to: "Bitiş",
    sameHours: "Başlangıç ve bitiş aynı olamaz.",
    length: (count: number, max: number) => `${count} / ${max} karakter`,
    tooLong: (max: number) => `Yanıt en çok ${max} karakter olabilir; biraz kısalt.`,
    newTab: "(yeni sekmede açılır)",
    waitingBefore: "Bu yanıtın onayını bekliyor. Değiştirirsen bekleyen öneri de değişir.",
    approvedBefore:
      "Bu yanıtı onayladın. Değiştirirsen yeni bir öneri olur; eskisi, sen Hafıza sayfasında “Unut” diyene kadar kalır.",
    keepPrivate: "Bu yanıtı özel tut",
    privacy:
      "Özel yanıtlar hiçbir zaman buluta gitmez; bu yüzden Friday sana yanıt yazarken onları kullanamaz. Özel olmayanlar, sen onayladıktan sonra, sorularını yanıtlamak için buluta gidebilir.",
    save: "Kaydet ve devam et",
    saveOnly: "Kaydet",
    goOn: "Devam et",
    saving: "Kaydediliyor…",
    skip: "Geç",
    back: "Geri",
    saved: "Kaydedildi; onayını bekliyor.",
    alreadyKnown: "Bu yanıt zaten hafızanda; yeni bir öneri oluşmadı.",
    withdrawn: "Onay bekleyen diğer yanıtın geri çekildi.",
    quietNext: "İstersen aşağıdaki bildirim ayarını da değiştir, sonra devam et.",
    keptAs: (sensitivity: string) =>
      `Bu yanıtı daha önce onayladın; hafızanda “${sensitivity}” olarak duruyor ve buradan değişmez. Değiştirebileceğin yer:`,
    saveFailed: "Yanıtın kaydedilemedi. Yazdıkların burada duruyor.",
    turnedDown:
      "Bu kaydı daha önce reddetmiş, unutturmuş ya da adını değiştirmiş olabilirsin. Burada başka türlü yaz ya da eski kaydı bul:",
    memoryPage: "Hafıza sayfası",
    quietSetting: {
      title: "Bildirim ayarı",
      explain:
        "Yukarıdaki saatler bildirimleri kendiliğinden durdurmaz. İstersen aynı saatleri bildirim ayarına da yaz: Friday o saatlerde yeni bir şey var mı diye bakmaz. Sabah brifingi bu ayardan etkilenmez.",
      current: (hours: string) => `Şu anki ayar: ${hours}`,
      none: "Şu anki ayar: sessiz saat yok",
      off: "Nabız (bildirimler) şu an kapalı. Saatler saklanır ve nabzı açtığında geçerli olur:",
      today: "Bugün sayfası",
      apply: (hours: string) => `Ayarı ${hours} yap`,
      pickFirst: "Önce iki saati de seç",
      saving: "Değiştiriliyor…",
      saved: "Bildirim ayarı değişti.",
      loadFailed: "Bildirim ayarı okunamadı.",
      saveFailed: "Bildirim ayarı değiştirilemedi.",
    },
    finish: {
      title: "Teşekkürler, şimdilik bu kadar.",
      waiting: (count: number) =>
        `${count} yanıtın onayını bekliyor. Onayladıklarını Friday hatırlar; onaylamadıklarını kullanmaz.`,
      nothingWaits: "Onayını bekleyen bir yanıt yok.",
      approve: "Hafıza sayfasında onayla",
      open: (count: number) => `Boş bıraktığın ${count} soru var; istediğin zaman dönebilirsin.`,
      toOpen: "Boş kalanlara dön",
      restart: "Baştan bak",
    },
    everyChat: {
      title: "Her web sohbetinde geçerli olsun",
      explain:
        "Onayladığın bir anı her sohbette kullanılmayabilir. Hitabın ve yanıt tarzın her web sohbetinde geçerli olsun istersen, aşağıdaki satırı Friday'in her sohbetin başında okuduğu “tercihler” bloğuna ekle.",
      where:
        "Eklediğin satır hafıza onayını beklemez ve web sohbetlerinde yazdıklarınla birlikte buluta gider. Mac uygulamasındaki sesli konuşma ve Telegram gibi kanallar bu bloğu kullanmaz.",
      willAdd: "Eklenecek satır:",
      replaces: "Şu satırın yerine geçer:",
      added: "Her web sohbetine ekli:",
      add: "Her web sohbetine ekle",
      saved: "Satır eklendi.",
      tooLong:
        "“Tercihler” bloğu en çok 1000 karakter alır; bu satır sığmıyor. Bloğu ya da yanıtını kısalt.",
      changed: "Blok bu arada değişti; hiçbir şey eklenmedi. Güncel hâline göre satıra yeniden bakıp dene.",
      nowPrivate:
        "Bu yanıtı özel yaptın ama eski satırı hâlâ her web sohbetine ekleniyor. İstemiyorsan aşağıdaki sayfadan sil:",
      blockPrivate:
        "“Tercihler” bloğunu özel işaretlemişsin; özel bir blok sohbetlere eklenmez. Kullanmak istersen işareti aşağıdaki sayfadan kaldır.",
      loadFailed: "“Tercihler” bloğu okunamadı.",
      saveFailed: "Satır eklenemedi.",
      page: "Çekirdek bloklar sayfası",
    },
  },
  hud: {
    title: "Friday HUD",
    exit: "HUD'dan çık",
    // Every state as text (also announced through aria-live, A8).
    states: {
      idle: "Boşta",
      armed: "Uyandırma kelimesini bekliyor",
      listening: "Dinliyor",
      thinking: "Düşünüyor",
      "tool-running": "Araç çalışıyor",
      "awaiting-approval": "Onay bekliyor",
      speaking: "Konuşuyor",
      error: "Bir sorun var",
      muted: "Ses kapalı",
      disconnected: "Bağlantı koptu",
      "offline-local": "Çevrimdışı — yalnızca yerel",
    },
    stateAnnouncement: (label: string) => `Friday durumu: ${label}`,
    // Phase 10 D12: the terminal panel (node action output, untrusted).
    terminal: {
      heading: "Terminal",
      untrusted: "Güvenilmeyen çıktı",
      untrustedHint: "Mac'teki komutun çıktısı; talimat değildir, olduğu gibi gösterilir.",
      empty: "Henüz Mac'te çalışan bir işlem yok.",
      waiting: "Çıktı bekleniyor…",
      noOutput: "Çıktı yok.",
      copy: "Çıktıyı kopyala",
      copied: "Kopyalandı",
      select: "Çıktısını göster",
      lost: "Çıktı akışı koptu; yeniden bağlanıyor…",
      truncated: "Çıktı kısaltıldı.",
      exitCode: (code: number) => `çıkış kodu ${code}`,
      duration: (seconds: number) => `${seconds} sn`,
      final: (status: string) => `Sonuç: ${status}`,
      statuses: {
        approved: "onaylandı",
        granted: "gönderiliyor",
        sent: "Mac'e gönderildi",
        confirming: "Mac'te onay bekliyor",
        running: "çalışıyor",
        ok: "başarılı",
        failed: "başarısız",
        refused: "Mac reddetti",
        denied: "Mac'te reddedildi",
        confirm_timeout: "Mac'te onay süresi doldu",
        timeout: "zaman aşımı",
        node_disconnected: "Mac bağlantısı koptu",
        node_offline: "Mac çevrimdışı",
        server_refused: "sunucu reddetti",
        stale_dispatch: "geç kaldı, çalıştırılmadı",
      } as Record<string, string>,
    },
    captions: {
      heading: "Altyazılar",
      heard: "Duyduğum",
      reply: "Yanıt",
      empty: "Konuştuğunda altyazılar burada görünür.",
      transcribing: "yazıya dökülüyor…",
      finishing: "devam edebilirsin…",
    },
    tasks: {
      heading: "Bugünün görevleri",
      empty: "Bugün için açık görev yok.",
      overdue: "gecikmiş",
      more: (count: number) => `+${count} görev daha`,
      all: "Tüm görevler",
    },
    approvals: {
      heading: "Onaylar",
      empty: "Bekleyen onay yok.",
      // D8: the HUD only links to the decision route; it never decides.
      open: "Onay sayfasında aç",
      more: (count: number) => `+${count} onay daha`,
      running: (count: number) => `${count} araç çalışıyor`,
    },
    cost: {
      heading: "Bugünkü maliyet",
      calls: (count: number) => `${count} model çağrısı`,
      failed: (count: number) => `${count} başarısız`,
      tokens: (input: number, output: number) => `${input} girdi / ${output} çıktı token`,
      localOnly: "Yalnızca yerel modeller (ücretsiz)",
      amount: (usd: string) => `$${usd}`,
    },
    health: {
      heading: "Sağlık",
      mic: "Mikrofon",
      micStates: {
        muted: "Susturuldu",
        open: "Açık",
        wake: "Uyandırma için açık",
        closed: "Kapalı",
      },
      stream: "HUD bağlantısı",
      streamStates: {
        connecting: "Bağlanıyor…",
        open: "Bağlı",
        lost: "Koptu — yeniden deneniyor",
      },
      providers: "Sağlayıcılar",
      providerStates: {
        ok: "çalışıyor",
        down: "yanıt vermiyor",
        unknown: "son çağrı yok",
        disabled: "devre dışı",
      },
      local: "yerel",
      cloud: "bulut",
      budgets: "Bütçeler",
      noBudgets: "Tanımlı bütçe yok.",
      budgetWindow: { daily: "günlük", monthly: "aylık" } as Record<string, string>,
      budgetExhausted: (name: string) => `${name} bütçesi doldu`,
      budgetUsage: (spent: string, limit: string) => `$${spent} / $${limit}`,
      preflight: "Son ön kontrol",
      preflightNone: "Henüz ön kontrol çalışmadı (manage.py preflight).",
      preflightStates: { pass: "geçti", warn: "uyarılarla geçti", fail: "başarısız" } as Record<
        string,
        string
      >,
      preflightCounts: (pass: number, fail: number, warn: number) =>
        `${pass} geçti · ${fail} başarısız · ${warn} uyarı`,
      // Phase 9 D11: the Mac node link line.
      node: "Mac düğümü",
      nodeStates: {
        connected: "bağlı",
        disconnected: "bağlı değil",
        kill_switch: "acil durdurma açık",
        revoked: "iptal edildi",
        credential_expiring: "kimlik bilgisi yenilenmeli",
        never_paired: "eşleştirilmedi",
      } as Record<string, string>,
      nodeCounts: (invocable: number, advertised: number) => `${invocable}/${advertised} yetenek`,
      nodeSpool: (count: number) => `kuyrukta ${count} olay`,
      nodeHeartbeat: "son sinyal",
      nodeManage: "Yönet",
      // Phase 11 D15: the Mac's mic state (from the node's voice.state event).
      nodeMic: "Mac mikrofonu",
      nodeMicStates: {
        off: "kapalı",
        armed_ptt: "bas-konuş bekliyor",
        armed_wake: "uyandırma kelimesini bekliyor",
        listening: "dinliyor",
        thinking: "düşünüyor",
        speaking: "konuşuyor",
        muted: "susturuldu",
        storm_muted: "uyandırma fırtınası — ekrandan aç",
        error: "hata",
        unknown: "bilinmiyor",
      } as Record<string, string>,
      nodeMicModes: {
        off: "kapalı",
        push_to_talk: "bas-konuş",
        always_on: "her zaman açık",
      } as Record<string, string>,
      nodeMicSession: "oturum açık",
      nodeMicCounts: (accepts: number, discards: number, storms: number) =>
        `bugün ${accepts} uyanma · ${discards} elendi` + (storms > 0 ? ` · ${storms} fırtına` : ""),
      // Phase 13b D11 (ADR-018): the direct media line (read-only).
      homeDirect: "Doğrudan medya",
      homeDirectStates: {
        on: "açık",
        off_owner: "kapalı",
        off_env: "kapalı (ortam ayarı)",
        not_configured: "ayarlanmadı",
      } as Record<string, string>,
      homeDirectCounts: (flagged: number, calls: number) =>
        `${flagged} cihaz · son 1 saatte ${calls} çağrı`,
      homeDirectManage: "Ayarlar",
    },
    // Phase 13 D4: the per-node presence panel.
    nodes: {
      heading: (online: number, total: number) => `Düğümler (${online}/${total} bağlı)`,
      rowLabel: (name: string, status: string) => `${name}: ${status} — ayrıntıları aç`,
      counts: (reads: number, actions: number) => `${reads} okuma · ${actions} eylem`,
      mic: "Mikrofon",
      more: (count: number) => `+${count} düğüm daha (Cihazlar sayfasında)`,
      connectedNow: (name: string) => `${name} bağlandı`,
      disconnectedNow: (name: string) => `${name} bağlantısı kesildi`,
    },
    settings: {
      heading: "Bu cihazda",
      animateOnBattery: "Pilde boşta animasyon",
      earcons: "Durum sesleri",
      orbStyle: "Görünüm",
      orbStyles: { core: "Friday çekirdeği", classic: "Klasik küre" },
    },
    // What kind of work the core's activity layer shows (text twin).
    activity: {
      terminal: "Komut çalışıyor",
      read: "Veri okunuyor",
      control: "Uygulama kontrol ediliyor",
      generic: "Araç çalışıyor",
    },
    noWorkspace: "Önce bir çalışma alanı seç.",
    // Phase 11 D15: the ring shows the Mac's live voice when the browser is idle.
    fromNode: "(Mac)",
    miniOrb: (label: string) => `Friday: ${label} — HUD'u aç`,
    // Phase 8A branch 6: read-only HUD cards; decisions happen on their pages (D8).
    sessions: {
      heading: "Kodlama oturumları",
      empty: "Kayıtlı Claude Code oturumu yok.",
      failed: "Oturumlar yüklenemedi.",
      all: "Tüm oturumlar",
      more: (count: number) => `+${count} oturum daha`,
    },
    learning: {
      heading: "Sabah kartı",
      empty: "Dün geceden bekleyen öneri yok.",
      failed: "Öneriler yüklenemedi.",
      pending: (count: number) => `${count} öneri incelemeni bekliyor`,
      open: "Sabah kartını aç",
    },
  },
  // Phase 6 branch 3: push-to-talk voice (VoiceView, orb, shell mute).
  voice: {
    orb: {
      idle: "Friday boşta",
      armed: "Friday dinlemeye hazır",
      listening: "Friday dinliyor",
      transcribing: "Friday yazıya döküyor",
      thinking: "Friday düşünüyor",
      speaking: "Friday konuşuyor",
      error: "Friday: bir sorun var",
    },
    phase: {
      idle: "Konuşmak için mikrofon düğmesine bas ya da Boşluk tuşunu basılı tut.",
      listening: "Dinliyorum… Bitirince bırak.",
      transcribing: "Yazıya döküyorum…",
      finishing: "Devam etmek istersen tekrar bas; birazdan gönderiyorum.",
      thinking: "Düşünüyorum…",
      speaking: "Konuşuyorum. Durdurmak için Escape.",
      error: "Bir sorun oluştu.",
    },
    micStart: "Konuşmaya başla",
    micStop: "Konuşmayı bitir",
    micHint: "Basılı tut ya da tıkla (Boşluk)",
    stop: "Durdur",
    previewToggle: "Göndermeden önce göster",
    reviewLabel: "Duyduğum metin — düzeltip gönderebilirsin",
    reviewSend: "Gönder",
    reviewDiscard: "Vazgeç",
    heard: "Sen",
    reply: "Friday",
    badge: "Sesli",
    badgeHint: "Bu mesaj sesle söylendi",
    mute: "Sesi kapat",
    unmute: "Sesi aç",
    mutedNotice: "Ses kapalı: Friday dinlemiyor ve konuşmuyor.",
    draftsHeading: "Taslaklar — onay ekrandan, tıklayarak",
    memoryProposed: "hafıza önerisi; Hafıza sayfasında onayını bekliyor",
    notices: {
      muted: "Ses kapalı; mikrofon açılmadı.",
      mute_unreadable: "Ses durumu okunamadı; güvenlik için mikrofon kapatıldı.",
      "voice.tts_failed": "Yanıtın bir kısmı seslendirilemedi; metin ekranda.",
      receipt_failed: "Maliyet bilgisi alınamadı.",
      memory_proposal_failed: "Hafıza önerisi kaydedilemedi.",
      self_trigger: "Friday kendi sesini duydu; bu söz yok sayıldı.",
    } as Record<string, string>,
    wake: {
      heading: "Uyandırma sözcüğü",
      description: (phrase: string) =>
        `"${phrase}" dediğinde Friday dinlemeye başlar. Uyandırma sözcüğü bu sekmede, cihazında algılanır; sözcükten önceki ses hiçbir yere gönderilmez.`,
      arm: (phrase: string) => `"${phrase}" modunu aç`,
      disarm: "Uyandırma modunu kapat",
      defaultHint: "Varsayılan bas-konuş; uyandırma modu yalnızca bu sekmede ve sen açınca çalışır.",
      indicator: (phrase: string) => `Dinliyor — "${phrase}"`,
      indicatorPaused: "Dinleme duraklatıldı (Friday konuşuyor)",
      indicatorCapturing: "Seni dinliyorum…",
      loading: "Uyandırma modeli yükleniyor…",
      threshold: "Algılama eşiği",
      thresholdHint: "Yüksek eşik daha az yanlış uyanma, daha çok kaçırma demek.",
      idleMinutes: "Şu kadar dakika algılama olmazsa kapat",
      state: {
        off: "Uyandırma modu kapalı.",
        loading: "Uyandırma modeli yükleniyor…",
        armed: "Uyandırma modu açık: mikrofon açık, yalnızca uyandırma sözcüğü bekleniyor.",
        capturing: "Uyandırma sözcüğü duyuldu; seni dinliyorum.",
        paused: "Friday konuşurken uyandırma duraklatıldı.",
        error: "Uyandırma modu açılamadı.",
      } as Record<string, string>,
      notices: {
        idle_disarmed: "Uzun süre algılama olmadığı için uyandırma modu kapatıldı.",
        auth_lost: "Oturum kapandığı için uyandırma modu kapatıldı.",
        storm_muted:
          "Bir dakika içinde çok fazla uyanma oldu; güvenlik için ses kapatıldı. Kontrol edip sesi yeniden aç.",
        muted: "Ses kapalı; uyandırma modu açılmadı.",
        mute_unreadable: "Ses durumu okunamadı; güvenlik için mikrofon kapatıldı.",
        mic_ended: "Mikrofon bağlantısı koptu; uyandırma modu kapatıldı.",
        gesture_required: "Uyandırma modu yalnızca düğmeye tıklayarak açılabilir.",
      } as Record<string, string>,
      errors: {
        model_unpinned:
          "Uyandırma modeli henüz sabitlenmedi (hey_friday eğitilip özeti model listesine yazılmalı). Bas-konuş çalışmaya devam ediyor.",
        model_missing: "Uyandırma modeli bulunamadı. Sunucuda `make voice-models` çalıştır.",
        model_hash_mismatch:
          "Uyandırma modeli doğrulanamadı (özet uyuşmuyor); güvenlik için açılmadı. `make voice-models` ile yeniden indir.",
        model_cross_origin: "Uyandırma modeli başka bir adresten yüklenemez.",
        model_unsupported: "Bu tarayıcı model doğrulamasını desteklemiyor.",
        wake_failed: "Uyandırma motoru başlatılamadı.",
      } as Record<string, string>,
    },
    errors: {
      mic_denied:
        "Mikrofon izni verilmedi. Tarayıcının adres çubuğundaki site izinlerinden mikrofona izin verip tekrar dene.",
      mic_missing: "Mikrofon bulunamadı. Bir mikrofon bağlayıp tekrar dene.",
      mic_insecure:
        "Mikrofon yalnızca güvenli bağlantıda (HTTPS ya da localhost) çalışır. Friday'yi güvenli adresten aç.",
      mic_failed: "Mikrofon başlatılamadı. Tekrar dene.",
      muted: "Ses kapalı; mikrofon açılmadı.",
      mute_unreadable: "Ses durumu okunamadı; güvenlik için mikrofon kapatıldı.",
      disconnected: "Bağlantı kesildi; güvenlik için mikrofon kapatıldı. Tekrar dene.",
      conversation_failed: "Konuşma başlatılamadı. Lütfen tekrar deneyin.",
      send_failed: "Mesaj gönderilemedi.",
      stream_error: "Yanıt alınamadı.",
    } as Record<string, string>,
  },
  chat: {
    conversations: "Sohbetler",
    openConversations: "Sohbet listesini aç",
    newChat: "Yeni sohbet",
    untitled: "Adsız sohbet",
    noConversations: "Henüz sohbet yok.",
    loadConversationsFailed: "Sohbetler yüklenemedi.",
    // Phase 17 D6: the search box over the caller's own conversations.
    search: {
      label: "Sohbetlerde ara",
      placeholder: "Sohbetlerde ara…",
      clear: "Aramayı temizle",
      results: "Arama sonuçları",
      searching: "Aranıyor…",
      noResults: "Eşleşen mesaj yok.",
      failed: "Arama yapılamadı.",
      spoken: "Sesli",
      fromAssistant: "Friday",
      fromYou: "Sen",
    },
    loadMessagesFailed: "Mesajlar yüklenemedi.",
    newChatFailed: "Yeni sohbet başlatılamadı. Lütfen tekrar deneyin.",
    pickConversation: "Bir sohbet seç ya da yeni bir sohbet başlat.",
    emptyConversation: "Friday'ye bir şey sor.",
    unavailable: "Bu sohbete artık erişilemiyor.",
    placeholder: "Friday'ye yaz…",
    composerLabel: "Mesaj",
    send: "Gönder",
    stop: "Durdur",
    assistantTyping: "Asistan yanıtlıyor",
    newMessages: "Yeni mesaj ↓",
    copyMessage: "Mesajı kopyala",
    interrupted: "Yanıt yarıda kaldı",
    failed: "Yanıt alınamadı",
    retry: "Tekrar dene",
    disconnected: "Yanıt tamamlanmadan bağlantı koptu.",
    refreshHistory: "Geçmişi yenile",
    throttled: (retryAfter: string | null) =>
      retryAfter
        ? `Çok hızlı mesaj gönderiyorsun. ${retryAfter}s sonra tekrar dene.`
        : "Çok hızlı mesaj gönderiyorsun. Lütfen biraz bekle.",
    sendFailed: "Mesaj gönderilemedi.",
    // SSE `error` event `error_type`s (assistant.services); anything else
    // falls back to `streamFailed`.
    streamErrors: {
      no_provider:
        "Bu isteği yanıtlayabilecek bir yapay zeka modeli yok. Beyin bağlı değilse Mac'te, Friday klasöründe `make friday-brain` yaz.",
      budget_exceeded:
        "Bunun için ayrılan harcama sınırı doldu; ücretli bir model çağrılmadı.",
      client_disconnect: "Bağlantı kesildi.",
      conversation_local_only:
        "Bu sohbette buluta göndermemeyi seçtiğin bir dosya var; onu yalnızca bu Mac'teki bir model yanıtlayabilir, o da şu an yok. Yeni bir sohbet başlat.",
      // The same conversation, but its local model only pauses after errors.
      attachment_model_cooling:
        "Bu Mac'teki model art arda hata verdi; bir dakika sonra tekrar dene.",
      auth_error:
        "Modelin sunucusu Friday'in anahtarını kabul etmedi. Mac'te, Friday klasöründe `make friday-brain` yazıp yeni bir anahtar gir.",
      provider_error:
        "Modelin sunucusu isteği yerine getirmedi. Biraz sonra tekrar dene; sürerse Mac'te, Friday klasöründe `make friday-brain` yaz.",
      empty_answer:
        "Model yanıt yazamadan sınırına takıldı. Tekrar dene ya da soruyu daha kısa sor.",
      connector_local_model_required:
        "Bu kaynak kişisel veri içeriyor; okumak için kişisel veriye izin verdiğin bir model gerekiyor ve şu an yok. Hiçbir şey okunmadı.",
      connector_invalid_arguments:
        "İstek bu kaynak için anlaşılamadı ya da bu çalışma alanının dışında kalıyor. Hiçbir şey okunmadı.",
      connector_read_failed: "Kaynak şu anda okunamadı. Biraz sonra tekrar dene.",
      connector_reconnect_required:
        "Google bağlantısının yetkisi düşmüş. Sunucuda `manage.py connect_google` ile yeniden bağlan. Hiçbir şey okunmadı.",
    } as Record<string, string>,
    // The `reason` of a refused call, when OpenRouter gave one
    // (ai_core.exceptions.REASONS); more precise than its `error_type`.
    streamReasons: {
      no_credit:
        "OpenRouter hesabında bakiye kalmamış ya da anahtara koyduğun sınır dolmuş. openrouter.ai'de ikisine de bak, sonra tekrar dene.",
      key_limit:
        "Anahtarın OpenRouter'daki kendi sınırı dolmuş. openrouter.ai/keys sayfasında sınırı yükselt, sonra tekrar dene.",
      no_route:
        "Şu an yazdıklarını saklamayan izinli bir sunucu yok; istek başka yere gönderilmedi. Daha sonra tekrar dene.",
      upstream_trouble: "Modelin sunucusunda geçici bir sorun var. Biraz sonra tekrar dene.",
    } as Record<string, string>,
    streamFailed: "Asistan beklenmedik bir hatayla karşılaştı. Lütfen tekrar deneyin.",
    // Phase 22 D15: files sent with a message. File names are the owner's
    // own text: passed in as values and rendered as plain text only.
    attachments: {
      add: "Ekle",
      addLabel: (pdf: boolean) =>
        pdf ? "Dosya ekle (PNG, JPEG, PDF, .txt, .md)" : "Dosya ekle (PNG, JPEG, .txt, .md)",
      unsupportedWithPdf:
        "Bu dosya türü eklenemiyor; PNG, JPEG, PDF, .txt ya da .md dosyası seç.",
      pages: (count: number) => `${count} sayfa`,
      input: "Eklenecek dosyalar",
      list: "Eklenen dosyalar",
      dropHere: "Eklemek için dosyayı buraya bırak",
      kinds: { image: "Görsel", document: "Belge" } satisfies Record<AttachmentKind, string>,
      uploading: "Yükleniyor…",
      ready: "Hazır",
      failed: "Yüklenemedi",
      gone: "Bulunamadı",
      goneHint: "Bu ek artık yok ya da çöp kutusunda; mesajla gönderilemez.",
      uploadFailed: "Dosya yüklenemedi; bağlantını kontrol edip tekrar dene.",
      remove: (name: string) => `Kaldır: ${name}`,
      removeShort: "Kaldır",
      retryUpload: (name: string) => `Yeniden yükle: ${name}`,
      retryUploadShort: "Yeniden yükle",
      storedTruncated: "Belge uzun: yalnızca baş kısmı saklandı.",
      undecodable:
        "Bu görsel tarayıcıda açılamadı (HEIC ya da bozuk dosya olabilir). PNG ya da JPEG olarak kaydedip ekle.",
      // `attachment_invalid` reasons; anything else shows the code's own text.
      invalidReasons: {
        empty: "Dosya boş.",
        nul: "Bu dosya düz metin değil.",
        not_utf8: "Metnin kodlaması okunamadı; dosyayı UTF-8 olarak kaydedip yeniden ekle.",
        dimensions: "Görselin boyutları desteklenmiyor; daha küçük ya da daha az uzun bir görsel seç.",
        animated: "Hareketli görseller eklenemiyor; tek kareyi PNG olarak kaydet.",
        truncated: "Görsel dosyası yarım kalmış.",
        malformed: "Görsel dosyası bozuk.",
        unknown_type: "Bu dosya PNG ya da JPEG değil.",
        encrypted: "Bu PDF şifreli; şifresini kaldırıp yeniden ekle.",
        too_many_pages: "Bu PDF'in sayfa sayısı sınırın üstünde; gereken sayfaları ayrı bir PDF olarak kaydedip ekle.",
        no_text:
          "Bu PDF'te okunabilir metin yok (taranmış olabilir). Sayfayı görsel olarak ekleyebilirsin.",
        unreadable: "Bu PDF okunamadı; bozuk olabilir.",
        too_complex:
          "Bu PDF süre ya da bellek sınırı içinde okunamadı; daha küçük ya da daha sade bir PDF dene.",
      } as Record<string, string>,
      tooMany: (max: number) => `Bir mesaja en fazla ${max} ek koyabilirsin; fazlası eklenmedi.`,
      tooManyImages: (max: number) =>
        `Bir mesaja en fazla ${max} görsel koyabilirsin; fazlası eklenmedi.`,
      refusedFile: (name: string, reason: string) => `“${name}”: ${reason}`,
      alreadyAdded: "Bu dosya zaten ekli.",
      live: {
        uploading: (name: string) => `${name} yükleniyor`,
        ready: (name: string) => `${name} eklendi`,
        failed: (name: string, reason: string) => `${name} yüklenemedi. ${reason}`,
        removed: (name: string) => `${name} kaldırıldı`,
        gone: (names: string) => `Artık bulunmayan ek: ${names}`,
        trashed: (name: string) => `${name} çöp kutusuna taşındı.`,
        alreadyTrashed: (name: string) => `${name} zaten silinmişti.`,
        trashedWaiting: "Yazdığın mesajdaki aynı ek de artık gönderilemez; onu kaldır.",
      },
      cloud: "Bulut modeli görebilir",
      cloudFor: (name: string) => `Bulut modeli görebilir: ${name}`,
      cloudUnavailable: "Bu dosyayı okuyabilecek bir bulut modeli yok.",
      cloudLocalOnly:
        "Bu sohbeti yalnızca bu Mac'teki modeller yanıtlar; bulut izni burada bir şey değiştirmez.",
      waitForUploads: "Yükleme bitince gönderebilirsin.",
      fixFailed: "Yüklenemeyen dosyayı kaldır ya da yeniden yükle.",
      fixGone: "Artık bulunmayan eki kaldır; gerekiyorsa dosyayı yeniden ekle.",
      retention: (hours: number, days: number) =>
        `Gönderilmeyen dosyalar ${hours} saat, gönderilenler ${days} gün sonra çöp kutusuna taşınır.`,
      privacyNotice:
        "Bu ek yalnızca bu Mac'teki modele gider. Sohbet kalıcı olarak özel olur ve bundan sonra onu yalnızca bu Mac'teki modeller yanıtlar.",
      mixedConsent:
        "Bulut izni olmayan bir ek var; bu yüzden mesajın tamamı yalnızca yerel modele gider.",
      models: {
        imageNeedsConsent:
          "Görsele bakabilecek yerel bir model yok. Sormak için bütün eklerde bulut iznini aç.",
        documentNeedsConsent:
          "Belgeyi okuyabilecek yerel bir model yok. Sormak için bütün eklerde bulut iznini aç.",
        imageNone: "Şu anda görsele bakabilecek bir model yok; bu mesaj yanıtlanamaz.",
        documentNone: "Şu anda belgeyi okuyabilecek bir model yok; bu mesaj yanıtlanamaz.",
      },
      commandsNotSupported:
        "Ekler yalnızca düz bir soruyla gönderilebilir; /öğren ve /skill komutlarıyla gönderilemez.",
      dialog: {
        title: "Bu sohbet kalıcı olarak özel olacak",
        titleAlreadyPrivate: "Bu sohbette model seçimi kısıtlanacak",
        irreversible: "Bu işlem geri alınamaz.",
        memories: (memories: number, suggestions: number) =>
          [
            memories > 0 && suggestions > 0
              ? `Bu sohbetten öğrenilen ${memories} hafıza kaydı arşivlenecek, bekleyen ${suggestions} öneri reddedilecek.`
              : memories > 0
                ? `Bu sohbetten öğrenilen ${memories} hafıza kaydı arşivlenecek.`
                : suggestions > 0
                  ? `Bu sohbetten bekleyen ${suggestions} öneri reddedilecek.`
                  : null,
            "Bu sohbetten artık yeni hafıza çıkarılmayacak.",
          ]
            .filter(Boolean)
            .join(" "),
        limited:
          "Sonraki mesajlarını yalnızca bu Mac'teki modeller yanıtlar, buluttakiler değil. Onlar kapalıysa sohbet devam edemez.",
        unavailable:
          "Sonraki mesajlarını yalnızca bu Mac'teki modeller yanıtlayabilir ve şu anda böyle bir model yok: bu yanıttan sonra sohbete devam edemezsin.",
        newChat: "Yeni sohbette sor",
        creatingChat: "Sohbet açılıyor…",
        proceed: "Devam et",
      },
      waiting: {
        image: "Görsel inceleniyor…",
        document: "Belge okunuyor…",
        long: "Bu uzun sürdü; yerel bir model birkaç dakika çalışabilir. Durdurursan yanıtı görmezsin, ama başlamış çağrı sürebilir.",
      },
      timeout:
        "Model süresi içinde yanıt vermedi. Çağrı bir bulut modeline gittiyse yine de ücretlendirilmiş olabilir.",
      // The refusing budget is not named in the event: the attachments' own or
      // a general one.
      budget:
        "Bu mesaj için kullanılabilecek model bütçesi doldu (eklerin kendi bütçesi ya da genel bütçe); daha sonra tekrar dene.",
      stillRunning:
        "İlk çağrı hâlâ sürüyor olabilir; yanıtı gelirse burada görünür. Gelmezse “Tekrar dene” bir süre sonra açılır.",
      replyTruncated:
        "Belgenin tamamı modele verilmedi; yanıt yalnızca verilen bölüme dayanıyor.",
      // In a sent message.
      sentList: "Mesajın ekleri",
      imageAlt: (name: string) => `Ekli görsel: ${name}`,
      unnamed: "adsız dosya",
      // The owner's consent, never where the call went: one file without it
      // keeps the whole message local.
      cloudAllowed: "bulut izni verildi",
      again: "Tekrar ekle",
      againFor: (name: string) => `Tekrar ekle: ${name}`,
      toKnowledge: "Bilgi tabanına ekle",
      toKnowledgeFor: (name: string) => `Bilgi tabanına ekle: ${name}`,
      delete: "Sil",
      deleteFor: (name: string) => `Sil: ${name}`,
      deleteTitle: "Bu dosya çöp kutusuna taşınsın mı?",
      deleteDescription: (name: string, days: number) =>
        `“${name}” çöp kutusuna taşınır ve onu kullanan bütün mesajlardan kalkar. ${days} gün içinde Çöp kutusu sayfasından geri yükleyebilirsin; bu sürenin sonunda kalıcı olarak silinir.`,
      deleteKeepsKnowledge: "Bilgi tabanına eklediysen oradaki kopya kalır.",
      deleteFailed: "Dosya silinemedi; tekrar dene.",
      deleted: "Ek silindi",
      inTrash: "Ek çöp kutusunda",
      openTrash: "Çöp kutusunu aç",
      retryRepeats: (cloud: number, total: number) =>
        cloud === 0
          ? "Aynı ekleri bulut izni olmadan yeniden gönderir."
          : cloud === total
            ? "Aynı ekleri, verdiğin bulut izniyle yeniden gönderir."
            : `Aynı ekleri yeniden gönderir; ${total} ekten ${cloud} tanesi bulut izinli.`,
      retryUnavailable:
        "Mesajın eki artık yok. Tekrar sormak için dosyayı yeniden ekleyip mesajı yeniden yaz.",
    },
    private: "Özel",
    privateHint: "Özel sohbet: bu sohbetten hafıza çıkarılmaz.",
    channel: {
      web: "Web",
      cli: "CLI",
      telegram: "Telegram",
      openai: "OpenAI uyumlu istemci",
      node_voice: "Canlı ses (Mac)",
    } satisfies Record<MessageChannel, string> as Record<string, string>,
    viaChannel: (label: string) => `${label} üzerinden`,
    // Connector reads (Phase 5 branch 9): where a reply's context came from.
    source: (label: string) => `Kaynak: ${label}`,
    sourceHint:
      "Bu yanıt için dış bir sistemden bir okuma yapıldı; sonuç modele veri olarak verildi, talimat olarak değil.",
    sourceLabels: {
      github: "GitHub",
      google_mail: "Posta",
      google_calendar: "Takvim",
      home_assistant: "Ev",
      sessions: "Geçmiş sohbetler",
      browser: "Tarayıcı",
    } as Record<string, string>,
    browserCapture: "Tarayıcı ekran görüntüsü",
    personalData: "Kişisel veri",
    personalDataNotice:
      "Bu sohbete kişisel veri (posta, takvim, ev, hassas bir depo ya da yerel kalan bir ek) girdi. Friday bu sohbetten öğrenmez ve onu yalnızca kişisel veriye izin verdiğin modeller yanıtlar; beyni bağladıysan buluttakiler de. Buluta göndermediğin bir ek varsa yalnızca bu Mac'teki modeller yanıtlar. Bu geri alınamaz.",
    rename: "Yeniden adlandır",
    renameTitle: "Sohbeti yeniden adlandır",
    renameLabel: "Sohbet adı",
    renameHint: "Boş bırakırsan sohbet “Adsız sohbet” olarak görünür.",
    save: "Kaydet",
    saving: "Kaydediliyor…",
    renameFailed: "Sohbet adı değiştirilemedi.",
    markPrivate: "Özel yap",
    markPrivateTitle: "Bu sohbet özel yapılsın mı?",
    markPrivateDescription:
      "Özel sohbetlerden hafıza çıkarılmaz. Bu sohbetten daha önce çıkarılmış öneriler reddedilir, onaylanmış hafıza kayıtları arşivlenir. Bu işlem geri alınamaz.",
    markingPrivate: "Özel yapılıyor…",
    markPrivateFailed: "Sohbet özel yapılamadı.",
    sources: {
      title: "Kaynaklar",
      summary: (memories: number, chunks: number) =>
        [
          memories > 0 ? `${memories} hafıza kaydı` : null,
          chunks > 0 ? `${chunks} bilgi parçası` : null,
        ]
          .filter(Boolean)
          .join(", "),
      memory: (n: number) => `Hafıza kaydı ${n}`,
      chunk: (n: number) => `Bilgi parçası ${n}`,
      fromPersonal: "kişisel alandan",
      noLink: "belge artık yok",
    },
    taskDraft: {
      title: "Bu bir görev gibi görünüyor",
      due: (date: string) => `Son tarih ${date}`,
      confirm: "Görevi onayla",
      confirming: "Oluşturuluyor…",
      discard: "Vazgeç",
      failed: "Görev oluşturulamadı.",
      created: "Görev oluşturuldu",
      openTask: "Görevi aç",
    },
    // Phase 18 D6: a standing-intent draft ("X olunca haber ver").
    intentDraft: {
      title: "Haber isteği taslağı",
      hint: "Onaylarsan olay gerçekleştiğinde yalnızca bir bildirim alırsın; başka hiçbir şey yapılmaz.",
      watching: "İzlenen",
      anySubject: "Herhangi biri",
      condition: "Koşul",
      labelField: "Bildirim adı",
      ttlField: "Süre (saat)",
      noDelivery:
        "Bildirimler şu an kapalı: Bugün sayfasında düzenli kontrolü aç. Kapalıyken istek yine gerçekleşir ama bildirim gelmez.",
      confirm: "Haber isteğini onayla",
      confirming: "Kaydediliyor…",
      discard: "Vazgeç",
      failed: "Haber isteği kaydedilemedi.",
      created: "Haber isteği kaydedildi",
      openJourney: "Yolculukta gör",
    },
    // Phase 7b D3: a module pack's handoff card (the label is the route's).
    handoff: {
      title: "Hazırlanan taslak",
      hint: "Hiçbir şey gönderilmedi; sayfada kontrol edip kendin gönderirsin.",
    },
    toolDraft: {
      title: "Bu bir araç isteği gibi görünüyor",
      needsApproval: "Çalışmadan önce Onaylar sayfasından vereceğin açık onay gerekiyor.",
      confirm: "İsteği onayla",
      confirming: "İsteniyor…",
      discard: "Vazgeç",
      failed: "İstek oluşturulamadı.",
      readOnlyTitle: (tool: string) => `Araç isteği: ${tool}`,
      readOnlyHint:
        "Bu istek sohbette onaylandıysa durumunu ve kararını Onaylar sayfasında görebilirsin.",
      openApprovals: "Onaylara git",
      // Phase 10 D12/D13: node action drafts (gate- and confirm-class).
      nodeAction: {
        title: (label: string) => `Mac'te: ${label}`,
        whereToAct: "Onay ekranda, sonra Mac'te bir tık.",
        confirmWhereToAct: "Bu tıkla Mac'e gönderilir; Mac'teki pencerede bir tık daha gerekir.",
        macNote: "Mac'teki onay penceresi kendi metnini gösterir; ikisini karşılaştır.",
        repo: "Depo",
        command: "Komut",
        app: "Uygulama",
        recipe: "Tarif",
        sendToMac: "Mac'e gönder",
        sending: "Gönderiliyor…",
        sent: "Mac'e gönderildi: Mac'teki pencereden onayla.",
        sentStatus: (status: string) => `Durum: ${status}`,
        failed: "Mac'e gönderilemedi.",
      },
    },
  },
  // The learning timeline (Phase 18 D7, ADR-022).
  journey: {
    title: "Yolculuk",
    description:
      "Friday'in öğrendiği her şey tek zaman çizelgesinde: beceriler, hafıza kayıtları, öğrenilen bilgiler ve haber istekleri. Unutmak geri alınabilir.",
    kinds: {
      all: "Tümü",
      skill: "Beceriler",
      memory: "Hafıza",
      fact: "Bilgiler",
      intent: "Haber istekleri",
    },
    kindLabel: {
      skill: "Beceri",
      memory: "Hafıza",
      fact: "Bilgi",
      intent: "Haber isteği",
    },
    search: "Başlıklarda ara",
    empty: "Henüz öğrenilen bir şey yok.",
    emptyFiltered: "Bu filtreyle eşleşen kayıt yok.",
    loadFailed: "Yolculuk yüklenemedi.",
    loadMore: "Daha eskiler",
    loadingMore: "Yükleniyor…",
    personal: "kişisel",
    personalHint: "Kişisel veri içeren bir sohbetten: yalnızca başlık gösterilir.",
    version: (n: number) => `s${n}`,
    events: {
      approved: "onaylandı",
      created: "oluşturuldu",
      fired: "gerçekleşti",
      expired: "süresi doldu",
    },
    origins: {
      owner: "sen",
      upload: "dosyadan",
      curator: "düzenleyici",
      playbook: "oyun kitabı",
      experience: "deneyimden",
      learn: "/öğren",
      learned: "öğrenildi",
      form: "form",
      chat: "sohbet",
    } as Record<string, string>,
    states: {
      active: "etkin",
      stale: "eskimiş",
      archived: "arşivde",
      forgotten: "unutuldu",
      trashed: "çöp kutusunda",
      fired: "gerçekleşti",
      expired: "süresi doldu",
      cancelled: "iptal",
    } as Record<string, string>,
    open: "Aç",
    edit: "Düzenle",
    editInSkills: "Düzenleyicide aç",
    forget: "Unut",
    restore: "Geri getir",
    restoring: "Geri getiriliyor…",
    restoreFailed: "Geri getirilemedi.",
    forgetTitle: (kind: string) => `Bu ${kind.toLocaleLowerCase("tr")} unutulsun mu?`,
    forgetDescription: {
      skill: (title: string) =>
        `“${title}” arşivlenir ve hiçbir sohbette kullanılmaz. İstediğin zaman buradan geri getirebilirsin.`,
      memory: (title: string) =>
        `“${title}” arşivlenir ve Friday onu artık kullanmaz. İstediğin zaman buradan geri getirebilirsin.`,
      fact: (title: string) =>
        `“${title}” çöp kutusuna taşınır. Saklama süresi içinde buradan ya da çöp kutusundan geri getirebilirsin.`,
      intent: (title: string) =>
        `“${title}” iptal edilip çöp kutusuna taşınır ve bildirim üretmez. Saklama süresi içinde geri getirebilirsin.`,
    },
    forgetConfirm: "Evet, unut",
    forgetting: "Unutuluyor…",
    forgetFailed: "Unutulamadı.",
    editTitle: (kind: string) => `${kind} düzenle`,
    editFailed: "Kaydedilemedi.",
    save: "Kaydet",
    saving: "Kaydediliyor…",
    cancel: "Vazgeç",
    fields: {
      title: "Başlık",
      content: "İçerik",
      statement: "Bilgi",
      label: "Bildirim adı",
      ttl: "Süre (saat, şimdiden itibaren)",
    },
    factEditNote: "Düzenleme yeni bir sürüm oluşturur; eski sürüm geçmişte kalır.",
    personalContentNote: "Kişisel bir kaydın içeriği burada gösterilmez; Hafıza sayfasında yönet.",
    newIntent: "Yeni haber isteği",
    intentForm: {
      title: "Haber isteği oluştur",
      hint: "Olay gerçekleşince yalnızca bir bildirim alırsın; başka hiçbir şey yapılmaz.",
      kind: "Olay",
      subject: "İzlenecek",
      anySubject: "Herhangi biri",
      condition: "Koşul",
      anyCondition: "Herhangi",
      label: "Bildirim adı (isteğe bağlı)",
      ttl: "Süre (saat)",
      create: "Oluştur",
      creating: "Oluşturuluyor…",
      failed: "Haber isteği oluşturulamadı.",
      kindsFailed: "Olay türleri yüklenemedi.",
      limit: (active: number, max: number) => `Etkin istekler: ${active}/${max}`,
    },
    noDelivery:
      "Bildirimler şu an kapalı: Bugün sayfasında düzenli kontrolü aç. Kapalıyken istek yine gerçekleşir ama bildirim gelmez.",
    intent: {
      back: "Yolculuğa dön",
      notFound: "Bu haber isteği bulunamadı ya da kalıcı olarak silindi.",
      loadFailed: "Haber isteği yüklenemedi.",
      kind: "Olay",
      subject: "İzlenen",
      condition: "Koşul",
      status: "Durum",
      origin: "Kaynak",
      createdAt: "Oluşturuldu",
      expiresAt: "Bitiş",
      firedAt: "Gerçekleşti",
      deletedAt: "Çöp kutusuna taşındı",
    },
  },
  // The ADR-009 trash (Phase 4 branch 5).
  trash: {
    title: "Çöp kutusu",
    description: (days: number) =>
      `Silinen görevler ve belgeler ${days} gün burada kalır, sonra kalıcı olarak silinir. Geri yükleyebilir ya da hemen kalıcı olarak silinmeleri için ayrı bir onay isteyebilirsin.`,
    tasks: "Görevler",
    documents: "Belgeler",
    empty: "Çöp kutusu boş.",
    emptyHint: "Sildiğin görevler ve belgeler geri yüklenebilmeleri için burada bekler.",
    noTasks: "Çöp kutusunda görev yok.",
    noDocuments: "Çöp kutusunda belge yok.",
    flows: "Akışlar",
    noFlows: "Çöp kutusunda akış yok.",
    feeds: "Beslemeler",
    noFeeds: "Çöp kutusunda besleme yok.",
    intents: "Haber istekleri",
    noIntents: "Çöp kutusunda haber isteği yok.",
    intentsNote:
      "İptal edilen haber istekleri bildirim üretmez; geri yükleyebilir ya da kalıcı silme isteğine ekleyebilirsin.",
    attachments: "Sohbet ekleri",
    noAttachments: "Çöp kutusunda sohbet eki yok.",
    attachmentsNote:
      "Silinen ekler yeni mesajlarda kullanılamaz; geri yükleyebilir ya da kalıcı silme isteğine ekleyebilirsin.",
    attachmentsMore: (shown: number) => `Yalnızca en son silinen ${shown} ek gösteriliyor.`,
    feedsNote: "Silinen beslemeler okunmaz; geri yükleyebilirsin. Süre dolunca kalıcı olarak silinirler.",
    browserHosts: "Tarayıcı izin listesi",
    noBrowserHosts: "Çöp kutusunda site yok.",
    browserHostsNote:
      "Silinen siteler tarayıcıda açılmaz; geri yükleyebilirsin. Süre dolunca kalıcı olarak silinirler.",
    credentials: "Kimlik bilgileri",
    noCredentials: "Çöp kutusunda kimlik bilgisi yok.",
    credentialsNote:
      "Silinen kimlik bilgileri kullanılamaz; geri yükleyebilirsin. Süre dolunca şifreli değerleriyle birlikte kalıcı olarak silinirler.",
    flowsNote:
      "Silinen akışlar kapalı olarak geri yüklenir. Kalıcı silme isteğine dahil edilemezler; süre dolunca kendiliğinden silinirler.",
    loadFailed: "Çöp kutusu yüklenemedi.",
    deleted: (when: string) => `Silindi ${when}`,
    purgesAt: (date: string) => `Kalıcı silinme: ${date}`,
    restore: "Geri yükle",
    restoring: "Geri yükleniyor…",
    restoreFailed: "Geri yüklenemedi.",
    select: (title: string) => `Seç: ${title}`,
    selectAll: "Tümünü seç",
    clearSelection: "Seçimi temizle",
    selected: (count: number) => `${count} öğe seçildi`,
    purge: "Seçilenleri kalıcı olarak sil",
    purgeLimit: (max: number) => `Tek istekte en fazla ${max} öğe kalıcı olarak silinebilir.`,
    purgeTitle: "Kalıcı silme için onay istensin mi?",
    purgeDescription: (count: number) =>
      `Seçilen ${count} öğe için bir onay isteği oluşturulur. Kalıcı silme geri alınamaz; yalnızca bu isteği Onaylar sayfasında ayrıca onayladığında gerçekleşir. O zamana kadar öğeler çöp kutusunda kalır ve geri yüklenebilir.`,
    purgeConfirm: "Onay isteği oluştur",
    purging: "İsteniyor…",
    purgeFailed: "Kalıcı silme isteği oluşturulamadı.",
    purgeRequested: "Kalıcı silme onay isteği oluşturuldu. Karar Onaylar sayfasında verilir.",
    openRequest: "Onay isteğini aç",
  },
  // Phase 19 D7: generated images (/media). Prompts are owner text and
  // render as plain text only.
  // Phase 7 D12: the Workshop pack's /workshop page (ADR-026). Model text
  // (titles, labels) is never part of a template here: it is passed in as
  // a value and rendered as React text.
  workshop: {
    title: "Atölye",
    description:
      "İstediğin şeyi yaz; Friday onu düzenlenebilir bir 3B modele çevirir. Her değişiklik yeni bir sürümdür, istediğin sürüme geri dönebilirsin.",
    personalOnly: "Atölye yalnızca kişisel çalışma alanında kullanılabilir.",
    disabled: "Atölye bu kurulumda kapalı.",
    disabledHint: "Açmak sahibin adımıdır: WORKSHOP_ENABLED=true ve yeniden başlatma (docs/runbooks).",
    loadFailed: "Atölye yüklenemedi.",
    untitled: "Adsız yapı",
    prompt: {
      heading: "İstek",
      label: "Ne yapılsın ya da ne değişsin?",
      placeholder: "Örneğin: iki dişlili basit bir saat mekanizması",
      count: (used: number, max: number) => `${used} / ${max} karakter`,
      tooLong: "İstek metni sınırı aşıyor.",
      mode: "Tür",
      modes: { auto: "Otomatik", new: "Yeni yapı", change: "Bu yapıyı değiştir" } as Record<string, string>,
      changeNeedsBuild: "Değiştirmek için önce sürümü olan bir yapı aç.",
      localOnly: "Yalnızca yerel model",
      localOnlyHint:
        "Açıkken istek yalnızca bu makinedeki modele gider; kapalıyken metin bir bulut sağlayıcıya gönderilebilir.",
      localOnlyFailed: "Model ayarı değiştirilemedi.",
      send: "Gönder",
      sending: "Gönderiliyor…",
      costNote: "Her gönderim ücretli bir model çağrısıdır; maliyeti makbuzda görünür.",
      failed: "İstek gönderilemedi.",
      inFlight: "Bir istek sürüyor; bitince yenisini gönderebilirsin.",
    },
    // Phase 7b D8/D12: "Görsel ekle" (a picture for a new build).
    picture: {
      heading: "Görsel",
      add: "Görsel ekle",
      uploading: "Görsel hazırlanıyor…",
      remove: "Görseli çıkar",
      added: "Görsel eklendi.",
      removed: "Görsel çıkarıldı.",
      removeFailed: "Görsel çöp kutusuna taşınamadı; süresi dolunca kendiliğinden taşınır.",
      alt: "Eklenen görsel",
      undecodable: "Bu görsel biçimi açılamadı; PNG veya JPEG olarak kaydedip tekrar dene.",
      failed: "Görsel yüklenemedi.",
      cloud: "Bu görsel bulut modeline gidebilir",
      cloudHint:
        "Kapalıyken görsel yalnızca bu makinedeki modele gider. Açıkken, yapı da yerel modelle sınırlı değilse bulut sağlayıcı görselin tamamını görür.",
      cloudAllowed: "görsel: bulut izinli",
      localOnly: "görsel: yalnızca yerel",
      newOnly: "Görsel yalnızca yeni bir yapı başlatır.",
      noVision: "Görselleri görebilecek bir model yok; görsel eklenemez.",
      noLocalVision: "Yerel bir görsel modeli yok; bu görsel için bulut iznini açabilirsin.",
      noCloudVision: "Bulutta görsel destekli bir model yok.",
      dimensions: (width: number, height: number) => `${width} × ${height} piksel`,
      // Phase 7b branch 5 (D8): "Görseller'den seç".
      fromMedia: "Görseller'den seç",
      fromMediaHeading: "Görseller'den bir görsel seç",
      fromMediaClose: "Vazgeç",
      fromMediaEmpty: "Görseller sayfasında henüz görsel yok.",
      fromMediaFailed: "Görseller yüklenemedi.",
      fromMediaWebp: "WebP görseller kullanılamaz; yalnızca PNG ve JPEG.",
      fromMediaPick: (index: number) => `Görsel ${index}'i seç`,
      fromMediaAlt: (index: number) => `Görseller sayfasındaki görsel ${index}`,
    },
    // Phase 7b D4/D12: voice drafts (prefill only; never sent on load).
    drafts: {
      heading: "Sesli taslaklar",
      prefilled: "Sesli taslak — göndermeden önce kontrol et",
      notFound: "Taslak bulunamadı",
      gone: "Sesli taslağın süresi doldu; metin kutuda, taslak olmadan gönderebilirsin.",
      open: "Aç",
      dismiss: "Kapat",
      dismissFailed: "Taslak kapatılamadı.",
      loadFailed: "Sesli taslaklar yüklenemedi.",
      sources: { voice: "Sesli sohbet", node_voice: "Cihaz" } as Record<string, string>,
    },
    call: {
      kinds: { classify: "Sınıflandırma", build: "Yapım", change: "Değişiklik" } as Record<string, string>,
      statuses: {
        pending: "Sırada",
        running: "Çalışıyor",
        succeeded: "Tamamlandı",
        invalid_output: "Geçersiz çıktı",
        refused: "Reddedildi",
        failed: "Başarısız",
      } as Record<string, string>,
      working: (kind: string) => `${kind} sürüyor…`,
      done: (number: number) => `Sürüm ${number} hazır.`,
      failed: "İstek tamamlanamadı.",
      reason: (reason: string) => `Ayrıntı: ${reason}.`,
      pollFailed: "İsteğin durumu okunamadı; yeniden denenecek.",
      pollStopped: "İsteğin durumu artık okunamıyor; takip durduruldu. Sonuç, yapının sürümlerinde görünür.",
    },
    reasons: {
      parse: "çıktı tek bir JSON belgesi değildi",
      too_large: "çıktı çok büyüktü",
      schema: "yapı şemasına uymuyordu",
      range: "bir ölçü izinli aralığın dışındaydı",
      id: "bir parça kimliği geçersizdi",
      parent: "bir parçanın üst parçası yoktu",
      cycle: "parçalar birbirine döngüyle bağlanmıştı",
      depth: "parça zinciri çok derindi",
      label: "bir etiket ya da başlık metin kurallarına uymuyordu",
      profile: "bir profil çizimi geçersizdi",
      triangles: "model üçgen sınırını aşıyordu",
      patch: "değişiklik adımları geçersizdi",
    } as Record<string, string>,
    stage: {
      heading: "Sahne",
      label: "3B görünüm. Parçaların metin listesi Parçalar bölümünde.",
      empty: "Bir yapı aç ya da yeni bir istek gönder.",
      unfinished:
        "Bu yapının henüz bir sürümü yok; isteği yeniden gönderebilir ya da yapıyı çöp kutusuna taşıyabilirsin.",
      loading: "Model yükleniyor…",
      meshFailed: "Model geometrisi yüklenemedi.",
      tooLarge: "Model üçgen sınırını aştığı için gösterilmedi.",
      partSkipped: "Parça gösterilemedi",
      skipped: (count: number) => `${count} parça gösterilemedi.`,
      noWebgl: "Bu tarayıcıda 3B görünüm açılamadı. Parça listesi aşağıda.",
      contextLost: "3B görünüm kesildi.",
      retry: "Görünümü yeniden başlat",
      teardown: "Parçalara ayır",
      explode: "Ayırma mesafesi",
      play: "Hareketi oynat",
      pause: "Hareketi durdur",
      showLabels: "Etiketleri göster",
      resetView: "Görünümü sıfırla",
      hint: "Döndürmek için sürükle, yakınlaştırmak için kaydır.",
    },
    parts: {
      heading: "Parçalar",
      count: (count: number) => `${count} parça`,
      kinds: {
        box: "Kutu",
        cylinder: "Silindir",
        sphere: "Küre",
        cone: "Koni",
        torus: "Simit",
        gear: "Dişli",
        extrusion: "Profil",
      } as Record<string, string>,
      materials: {
        steel: "Çelik",
        aluminium: "Alüminyum",
        brass: "Pirinç",
        copper: "Bakır",
        gold: "Altın",
        wood: "Ahşap",
        glass: "Cam",
        rubber: "Kauçuk",
        plastic_white: "Beyaz plastik",
        plastic_black: "Siyah plastik",
        plastic_red: "Kırmızı plastik",
        plastic_blue: "Mavi plastik",
        plastic_green: "Yeşil plastik",
        plastic_yellow: "Sarı plastik",
      } as Record<string, string>,
      noLabel: "Etiket yok",
      animated: "Hareketli",
      selected: "Seçili",
    },
    versions: {
      heading: "Sürümler",
      origins: { build: "Yapım", change: "Değişiklik", revert: "Geri dönüş" } as Record<string, string>,
      number: (n: number) => `Sürüm ${n}`,
      current: "Güncel",
      viewing: "Görüntüleniyor",
      view: "Görüntüle",
      viewLabel: (n: number) => `Sürüm ${n}'i görüntüle`,
      revert: "Bu sürüme dön",
      revertLabel: (n: number) => `Sürüm ${n}'e dön`,
      reverting: "Dönülüyor…",
      reverted: (n: number) => `Sürüm ${n} oluşturuldu.`,
      revertFailed: "Bu sürüme dönülemedi.",
      revertTitle: (n: number) => `Sürüm ${n} yeniden güncel olsun mu?`,
      revertDescription: (n: number) =>
        `Sürüm ${n}'in bir kopyası yeni sürüm olarak eklenir. Model çağrısı yapılmaz, hiçbir sürüm silinmez.`,
      revertedFrom: (n: number) => `Sürüm ${n}'den`,
      counts: (parts: number, triangles: string) => `${parts} parça · ${triangles} üçgen`,
      empty: "Henüz sürüm yok.",
      loadFailed: "Sürümler yüklenemedi.",
    },
    downloads: {
      heading: "İndir",
      stl: "STL (dilimleyici için)",
      json: "JSON (tanım)",
      stlLabel: (n: number) => `Sürüm ${n} STL dosyasını indir`,
      jsonLabel: (n: number) => `Sürüm ${n} JSON tanımını indir`,
    },
    build: {
      rename: "Yeniden adlandır",
      renameLabel: "Yapının adı",
      save: "Kaydet",
      saving: "Kaydediliyor…",
      renameFailed: "Ad değiştirilemedi.",
      shelve: "Rafa kaldır",
      unshelve: "Raftan çıkar",
      shelfFailed: "Raf ayarı değiştirilemedi.",
      shelfHint: (days: number) => `Rafta olmayan yapılar ${days} gün kullanılmazsa çöp kutusuna taşınır.`,
      close: "Yapıyı kapat",
      open: "Aç",
      opened: "Açık",
      trash: "Çöp kutusuna taşı",
      trashTitle: "Yapı çöp kutusuna taşınsın mı?",
      trashDescription: (days: number) =>
        `Yapı, sürümleri ve makbuzuyla çöp kutusuna taşınır. ${days} gün boyunca geri yüklenebilir, sonra kalıcı olarak silinir.`,
      trashing: "Taşınıyor…",
      trashFailed: "Yapı çöp kutusuna taşınamadı.",
      restore: "Geri yükle",
      restoreFailed: "Yapı geri yüklenemedi.",
      unfinished: "Bitmemiş",
      onShelf: "Rafta",
      versions: (count: number) => `${count} sürüm`,
      updated: (date: string) => `Güncellendi: ${date}`,
      purgesAt: (date: string) => `Kalıcı silinme: ${date}`,
      busy: "İstek sürüyor",
    },
    shelf: {
      heading: "Yapılar",
      tabs: { label: "Yapı listesi", shelf: "Raf", recent: "Son yapılar", trash: "Çöp kutusu" },
      emptyShelf: "Rafta yapı yok. Saklamak istediğin yapıyı “Rafa kaldır” ile ekle.",
      emptyRecent: "Henüz yapı yok.",
      emptyTrash: "Çöp kutusunda yapı yok.",
      loadFailed: "Yapılar yüklenemedi.",
      more: "Daha fazla",
    },
    receipt: {
      heading: "Maliyet makbuzu",
      empty: "Bu yapı için henüz model çağrısı yok.",
      loadFailed: "Makbuz yüklenemedi.",
      attempts: (count: number) => `${count} deneme`,
      tokens: (input: string, output: string) => `${input} giriş / ${output} çıkış belirteci`,
      latency: (ms: string) => `toplam ${ms} ms`,
      unknownProvider: "Bilinmeyen sağlayıcı",
      buildTotal: "Yapının toplamı",
      buildCap: "Yapı sınırı",
      today: "Bugün (çalışma alanı)",
      dailyCap: "Günlük sınır",
      callsToday: (count: number, max: number) => `Bugün ${count} / ${max} istek`,
      estimate: "Tutarlar sağlayıcı fiyatlarına göre tahmindir.",
      // Phase 7b D9: a build started from a picture.
      fromImage: "görselden",
      imageCloud: "görsel: bulut izinli",
      updated: (total: string) => `Makbuz güncellendi: yapının toplamı ${total}.`,
      // Phase 7b D11: studio finishes are charged to the image budget.
      finishesHeading: "Stüdyo fotoğrafları (Görseller bütçesi)",
      finishLine: (version: number, style: string, state: string) => `Sürüm ${version} · ${style} · ${state}`,
    },
    // Phase 7b D11/D12: the studio finish ("Stüdyo fotoğrafı").
    finish: {
      heading: "Stüdyo fotoğrafı",
      intro:
        "Sahnenin etiketsiz bir görüntüsü nötr gri fonla alınır ve bir görsel kartı önerilir. Kartı Onaylar sayfasında onaylamadan hiçbir şey üretilmez ve ücret alınmaz.",
      style: "Biçim",
      styles: { studio: "Stüdyo fotoğrafı", miniature: "Minyatür maket" } as Record<string, string>,
      note: "Not (isteğe bağlı)",
      noteHint: (max: number) => `En fazla ${max} karakter. Yapının adı ve etiketleri isteme eklenmez.`,
      size: "Boyut",
      cloud: "Bulut modeli kullanılabilir",
      request: "Stüdyo fotoğrafı iste",
      requesting: "Görüntü alınıyor…",
      requested: "Kart oluşturuldu; Onaylar sayfasında onayla.",
      failed: "Stüdyo fotoğrafı istenemedi.",
      snapshotFailed: "Sahnenin görüntüsü alınamadı; sahne açıkken tekrar dene.",
      noStage: "Önce sahnede bir sürüm aç.",
      unavailable: "Referans görselle çalışabilen bir görsel modeli yok.",
      noLocal: "Yerel bir referans görsel modeli yok; bulut iznini açabilirsin.",
      list: "İstekler",
      empty: "Bu yapı için henüz stüdyo fotoğrafı yok.",
      openCard: "Kartı aç",
      alt: (version: number) => `Sürüm ${version} için üretilen stüdyo fotoğrafı`,
      trashed: "Fotoğraf çöp kutusunda.",
      version: (number: number) => `Sürüm ${number}`,
      states: {
        pending: "Onay bekliyor",
        approved: "Onaylandı, sırada",
        running: "Üretiliyor",
        done: "Hazır",
        failed: "Başarısız",
        rejected: "Reddedildi",
        expired: "Süresi doldu",
        gone: "Kart yok",
        image_gone: "Fotoğraf silinmiş",
        stale: "Onaylandı, başlamadı",
      } as Record<string, string>,
      refused: {
        storage_full: "Görseller için ayrılan alan dolu.",
        daily_limit: "Bugünkü görsel sınırına ulaşıldı.",
        note_too_long: "Not çok uzun.",
        control_characters: "Notta izin verilmeyen karakterler var.",
        invisible_characters: "Notta görünmeyen karakterler var.",
      } as Record<string, string>,
    },
  },
  media: {
    title: "Görseller",
    description: (retentionDays: number) =>
      `Onayladığın görsel üretimleri burada durur. “Sakla” ile işaretlemediğin görseller ${retentionDays} gün sonra çöp kutusuna taşınır.`,
    personalOnly: "Görseller yalnızca kişisel çalışma alanında kullanılabilir.",
    tabs: { label: "Görünüm", images: "Görseller", trash: "Çöp kutusu" },
    storage: (used: string, max: string) => `Depolama: ${used} / ${max}`,
    loadFailed: "Görseller yüklenemedi.",
    empty: "Henüz görsel yok",
    emptyHint: "Yeni bir görsel isteği oluştur; Onaylar sayfasında onayladığında burada görünür.",
    trashEmpty: "Çöp kutusunda görsel yok.",
    trashEmptyHint: (days: number) =>
      `Çöp kutusuna taşınan görseller ${days} gün geri yüklenebilir, sonra kalıcı olarak silinir.`,
    alt: (prompt: string) => `Üretilen görsel: ${prompt}`,
    size: (width: number, height: number) => `${width}×${height}`,
    cost: (cost: string) => `Maliyet: ${cost}`,
    created: (date: string) => `Oluşturuldu: ${date}`,
    expiresAt: (date: string) => `Çöp kutusuna taşınacak: ${date}`,
    purgesAt: (date: string) => `Kalıcı silinme: ${date}`,
    keep: "Sakla",
    keepHint: "Saklanan görseller kendiliğinden çöp kutusuna taşınmaz.",
    keepFailed: "Saklama ayarı değiştirilemedi.",
    open: "Aç",
    openLabel: (prompt: string) => `Görseli yeni sekmede aç: ${prompt}`,
    trash: "Çöp kutusuna taşı",
    trashTitle: "Görsel çöp kutusuna taşınsın mı?",
    trashDescription: (prompt: string, days: number) =>
      `“${prompt}” görseli çöp kutusuna taşınır. ${days} gün boyunca geri yüklenebilir, sonra kalıcı olarak silinir.`,
    trashing: "Taşınıyor…",
    trashFailed: "Görsel çöp kutusuna taşınamadı.",
    restore: "Geri yükle",
    restoring: "Geri yükleniyor…",
    restoreFailed: "Görsel geri yüklenemedi.",
    purge: "Kalıcı olarak sil",
    purgeTitle: "Kalıcı silme için onay istensin mi?",
    purgeDescription: (prompt: string) =>
      `“${prompt}” görseli için bir onay isteği oluşturulur. Kalıcı silme geri alınamaz; yalnızca bu isteği Onaylar sayfasında ayrıca onayladığında gerçekleşir. O zamana kadar görsel çöp kutusunda kalır ve geri yüklenebilir.`,
    purgeConfirm: "Onay isteği oluştur",
    purging: "İsteniyor…",
    purgeFailed: "Kalıcı silme isteği oluşturulamadı.",
    purgeRequested: "Kalıcı silme onay isteği oluşturuldu. Karar Onaylar sayfasında verilir.",
    openRequest: "Onay isteğini aç",
    form: {
      title: "Yeni görsel",
      prompt: "Ne çizilsin?",
      promptCount: (used: number, max: number) => `${used} / ${max} karakter`,
      size: "Boyut",
      providerClass: "Nerede üretilsin?",
      providerClasses: {
        local: "Yalnızca yerel",
        any: "Bulut dahil (OpenRouter)",
      } as Record<string, string>,
      submit: "Onay isteği oluştur",
      submitting: "İsteniyor…",
      failed: "Görsel isteği oluşturulamadı.",
      requested: "Görsel isteği oluşturuldu. Görsel, isteği Onaylar sayfasında onayladığında üretilir.",
      optionsFailed: "Görsel seçenekleri yüklenemedi.",
      notConfigured:
        "Yerel görsel sunucusu yapılandırılmamış. Kurulum sahibin adımıdır: docs/runbooks/providers-media-images.md.",
      budget: (left: string) => `Bu ayki görsel bütçesinden kalan: ${left}`,
      noBudget: "Görsel bütçesi tanımlı değil.",
      today: (count: number, max: number) => `Bugün: ${count} / ${max} görsel`,
      dailyLimit: "Bugünkü görsel sınırına ulaşıldı.",
    },
  },
  // Confirmation dialogs in front of every destructive action (Phase 4
  // branch 5). Each names the object and states the consequence.
  confirm: {
    memory: {
      rejectTitle: "Bu hafıza önerisi reddedilsin mi?",
      reject: (title: string) =>
        `“${title}” hafızaya eklenmez. Reddedilen öneri listede kalır; istersen sonra kalıcı olarak silebilirsin.`,
      rejectConfirm: "Evet, reddet",
      rejecting: "Reddediliyor…",
      forgetTitle: "Bu hafıza kaydı unutulsun mu?",
      forget: (title: string) =>
        `“${title}” arşivlenir ve Friday onu artık kullanmaz. Arşivden istediğin zaman geri yükleyebilirsin.`,
      forgetConfirm: "Evet, unut",
      forgetting: "Unutuluyor…",
      deleteTitle: "Reddedilen öneri kalıcı olarak silinsin mi?",
      delete: (title: string) =>
        `“${title}” kalıcı olarak silinir. Hiç onaylanmamış bir öneri olduğu için çöp kutusuna gitmez; bu işlem geri alınamaz.`,
      deleteConfirm: "Evet, kalıcı olarak sil",
      failed: "İşlem tamamlanamadı.",
    },
    trash: {
      deleting: "Taşınıyor…",
      confirm: "Çöp kutusuna taşı",
      taskTitle: "Bu görev çöp kutusuna taşınsın mı?",
      documentTitle: "Bu belge çöp kutusuna taşınsın mı?",
      task: (title: string, days: number) =>
        `“${title}” çöp kutusuna taşınır. ${days} gün içinde Çöp kutusu sayfasından geri yükleyebilirsin; bu sürenin sonunda kalıcı olarak silinir.`,
      document: (title: string, days: number) =>
        `“${title}” çöp kutusuna taşınır ve aramalarda artık kullanılmaz. ${days} gün içinde Çöp kutusu sayfasından geri yükleyebilirsin; bu sürenin sonunda kalıcı olarak silinir.`,
      taskFailed: "Görev silinemedi.",
      documentFailed: "Belge silinemedi.",
    },
    token: {
      title: "Bu token iptal edilsin mi?",
      description: (name: string) =>
        `“${name}” ile yapılan istekler hemen reddedilir. İptal geri alınamaz; gerekirse yeni bir token oluşturursun.`,
      confirm: "Evet, iptal et",
      busy: "İptal ediliyor…",
      failed: "Token iptal edilemedi.",
    },
    telegram: {
      title: "Telegram bağlantısı kaldırılsın mı?",
      description:
        "Bu çalışma alanına bağlı Telegram sohbeti artık Friday'ye mesaj iletemez. Yeniden bağlamak için yeni bir bağlantı kodu gerekir.",
      confirm: "Evet, kaldır",
      busy: "Kaldırılıyor…",
      failed: "Sohbet bağlantısı kaldırılamadı.",
    },
    device: {
      revokeTitle: "Bu cihaz iptal edilsin mi?",
      revoke: (name: string) =>
        `“${name}” oturumunu hemen kaybeder. Yeniden kullanmak için yeniden eşleştirilmesi gerekir; bu işlem geri alınamaz.`,
      revokeConfirm: "Evet, iptal et",
      revoking: "İptal ediliyor…",
      revokeFailed: "Cihaz iptal edilemedi.",
      // Phase 9 D1: revoking a Friday Node (the Mac app).
      revokeNodeTitle: "Bu Mac düğümü iptal edilsin mi?",
      revokeNode: (name: string) =>
        `“${name}” düğümünün bağlantısı hemen kesilir ve kimlik bilgisi bir daha kabul edilmez. Yeniden kullanmak için Mac uygulamasını yeniden eşleştirmen gerekir; bu işlem geri alınamaz.`,
      revokeNodeConfirm: "Evet, düğümü iptal et",
      nodeBadge: "Mac düğümü",
      forgetTitle: "Bu cihaz unutulsun mu?",
      forget:
        "Bu tarayıcı artık güvenilen bir cihaz olmaz ve oturumun kapanır. Tekrar kullanmak için yeni bir eşleştirme kodu gerekir.",
      forgetConfirm: "Evet, unut",
      forgetting: "Unutuluyor…",
      forgetFailed: "Bu cihaz unutulamadı.",
    },
    remoteKey: {
      createTitle: "Uzaktan erişim anahtarı oluşturulsun mu?",
      create:
        "Anahtarı bilen biri herhangi bir ağdan yeni cihaz eşleştirebilir. Anahtar bir kez gösterilir; her kullanımı tüm cihazlarda bildirilir.",
      createConfirm: "Evet, oluştur",
      rotateTitle: "Uzaktan erişim anahtarı yenilensin mi?",
      rotate:
        "Mevcut anahtar hemen geçersiz olur ve yerine yenisi oluşturulur. Eski anahtarla artık cihaz eşleştirilemez.",
      rotateConfirm: "Evet, yenile",
      revokeTitle: "Uzaktan erişim anahtarı kapatılsın mı?",
      revoke:
        "Anahtar hemen geçersiz olur; yerel ağ dışından yalnızca güçlü kodla cihaz eşleştirilebilir.",
      revokeConfirm: "Evet, kapat",
      busy: "İşleniyor…",
      createFailed: "Uzaktan erişim anahtarı oluşturulamadı.",
      revokeFailed: "Uzaktan erişim anahtarı kapatılamadı.",
    },
    agent: {
      title: "Bu ajan iptal edilsin mi?",
      description: (goal: string) =>
        `“${goal}” durdurulur ve kalan adımları çalıştırılmaz. İptal edilen ajan devam ettirilemez.`,
      confirm: "Evet, iptal et",
      busy: "İptal ediliyor…",
      failed: "Ajan iptal edilemedi.",
    },
    harnessJob: {
      title: "Bu keşif işi iptal edilsin mi?",
      description: (goal: string) =>
        `“${goal}” için çalışan inceleme durdurulur ve brifing üretilmez. İptal edilen iş devam ettirilemez.`,
      confirm: "Evet, iptal et",
      busy: "İptal ediliyor…",
      failed: "İş iptal edilemedi.",
    },
    implementationJob: {
      title: "Bu uygulama işi iptal edilsin mi?",
      description:
        "Bu uygulama işi iptal edilsin mi? Bekleyen onay istekleri geri alınır ve iş kaldığı yerden devam ettirilemez.",
      confirm: "Evet, iptal et",
      busy: "İptal ediliyor…",
      failed: "İş iptal edilemedi.",
    },
    repo: {
      deleteTitle: "Bu depo kaydı silinsin mi?",
      delete: (name: string) =>
        `“${name}” harness kayıtlarından kaldırılır; uzak depoya dokunulmaz. İş geçmişi olan bir depo silinemez — onun yerine devre dışı bırak.`,
      deleteConfirm: "Evet, sil",
      deleting: "Siliniyor…",
      deleteFailed: "Depo silinemedi.",
    },
  },
  markdown: {
    imageOmitted: (alt: string) => (alt ? `[görsel gösterilmedi: ${alt}]` : "[görsel gösterilmedi]"),
  },
  status: {
    approval: {
      pending: "Beklemede",
      approved: "Onaylandı",
      rejected: "Reddedildi",
      expired: "Süresi doldu",
    } satisfies Record<ApprovalStatus, string>,
    // vault_export's (and any generic tool's) execution statuses. Harness
    // tools report the implementation job's own status instead.
    execution: {
      pending: "Çalışması bekleniyor",
      running: "Çalışıyor",
      succeeded: "Başarılı",
      failed: "Başarısız",
    } as Record<string, string>,
    deployRun: {
      pending: "Başlaması bekleniyor",
      checking: "Hedef kontrol ediliyor",
      deploying: "Dağıtılıyor",
      health_checking: "Sağlık kontrolü",
      rolling_back: "Geri alınıyor",
      succeeded: "Başarılı",
      succeeded_degraded: "Kısmen başarılı (sağlık adresi başarısız)",
      rolled_back: "Geri alındı",
      rollback_failed: "Geri alma başarısız",
      health_failed: "Sağlık kontrolü başarısız",
      unknown_outcome: "Sonuç bilinmiyor",
      refused: "Reddedildi (hiçbir şeye dokunulmadı)",
      failed: "Başarısız (dağıtım yapılmadı)",
      cancelled: "İptal edildi",
    } satisfies Record<DeployRunStatus, string>,
    connectorWrite: {
      pending: "Gönderilmesi bekleniyor",
      running: "Gönderiliyor",
      succeeded: "Gönderildi",
      failed: "Başarısız — hiçbir şey gönderilmedi",
      unknown_outcome: "Sonuç bilinmiyor — yeniden gönderilmez",
    } satisfies Record<ConnectorWriteStatus, string>,
    ci: {
      success: "CI başarılı",
      failure: "CI başarısız",
      pending: "CI sürüyor",
      unknown: "CI durumu bilinmiyor",
    } satisfies Record<CiConclusion, string>,
    pin: {
      ok: "Doğrulandı",
      mismatch: "Şema değişti — kapalı",
      missing: "Sunucuda yok — kapalı",
      unchecked: "Henüz kontrol edilmedi",
    } as Record<string, string>,
    agent: {
      planning: "Planlanıyor",
      running: "Çalışıyor",
      blocked_on_approval: "Onay bekliyor",
      blocked_on_confirmation: "Onay bekliyor",
      completed: "Tamamlandı",
      failed: "Başarısız",
      cancelled: "İptal edildi",
    } satisfies Record<AgentStatus, string>,
    agentStep: {
      pending: "Beklemede",
      running: "Çalışıyor",
      succeeded: "Başarılı",
      failed: "Başarısız",
      blocked_on_approval: "Onay bekliyor",
      blocked_on_confirmation: "Onay bekliyor",
      skipped: "Atlandı",
    } satisfies Record<AgentStepStatus, string>,
    harnessJob: {
      pending: "Beklemede",
      running: "Çalışıyor",
      succeeded: "Tamamlandı",
      failed: "Başarısız",
      cancelled: "İptal edildi",
    } satisfies Record<HarnessJobStatus, string>,
    implementation: {
      pending_gate_a: "Plan onayı bekleniyor (Kapı A)",
      implementing: "Uygulanıyor",
      pending_review: "İnceleniyor",
      pending_gate_b: "Gönderim onayı bekleniyor (Kapı B)",
      pushing: "Gönderiliyor",
      succeeded: "Tamamlandı",
      failed: "Başarısız",
      cancelled: "İptal edildi",
    } satisfies Record<ImplStatus, string>,
    implementationStep: {
      pending_gate_a: "Plan onayı",
      implementing: "Uygulama",
      pending_review: "İnceleme",
      pending_gate_b: "Gönderim onayı",
      pushing: "Gönderim",
      succeeded: "Tamamlandı",
      failed: "Başarısız",
      cancelled: "İptal edildi",
    } satisfies Record<ImplStatus, string>,
    gate: {
      pending: "Karar bekliyor",
      approved: "Onaylandı",
      rejected: "Reddedildi",
      expired: "Süresi doldu / geri alındı",
    } satisfies Record<GateStatus, string>,
    review: {
      pending: "Beklemede",
      running: "Çalışıyor",
      succeeded: "Tamamlandı",
      failed: "Başarısız",
    } satisfies Record<"pending" | "running" | "succeeded" | "failed", string>,
    reviewVerdict: {
      approved: "Onaylandı",
      changes_requested: "Değişiklik istendi",
    } as Record<string, string>,
    memory: {
      pending_approval: "Onay bekliyor",
      approved: "Onaylandı",
      rejected: "Reddedildi",
      archived: "Arşivlendi",
    } satisfies Record<MemoryStatus, string>,
    knowledge: {
      pending: "Beklemede",
      processing: "İşleniyor",
      ready: "Hazır",
      failed: "Başarısız",
    } satisfies Record<KnowledgeStatus, string>,
    task: {
      open: "Açık",
      done: "Tamamlandı",
      cancelled: "İptal edildi",
    } satisfies Record<TaskStatus, string>,
  },
  agent: {
    // `""` (no failure) is never rendered -- callers only show a set reason.
    failureReason: {
      plan_too_large: "Plan çok büyük",
      plan_empty: "Plan boş",
      planner_error: "Planlayıcı hatası",
      consecutive_failures: "Art arda çok fazla başarısız adım",
      gateway_budget_exceeded: "Model çağrı bütçesi aşıldı",
    } satisfies Record<Exclude<AgentFailureReason, "">, string>,
    stepKind: {
      read: "Oku",
      tool_request: "Araç isteği",
      task_draft: "Görev taslağı",
    } satisfies Record<AgentStepKind, string>,
  },
  harness: {
    agent: {
      claude_code: "Claude Code",
      codex_cli: "Codex CLI",
    } satisfies Record<HarnessAgent, string>,
    // The implementation job's failure vocabulary is a superset of the
    // discovery job's, so one map covers both.
    failureReason: {
      timeout: "Zaman aşımı",
      runner_error: "Çalıştırıcı hatası",
      budget_exceeded: "Bütçe aşıldı",
      killed: "Durduruldu",
      gate_a_rejected: "Plan onayı (Kapı A) reddedildi",
      gate_b_rejected: "Gönderim onayı (Kapı B) reddedildi",
      gate_expired: "Onayın süresi doldu",
      test_command_not_configured: "Depo için test komutu tanımlı değil",
      test_result_unavailable: "Test sonucu alınamadı",
      tests_failed: "Testler başarısız",
      review_changes_requested: "İnceleme değişiklik istedi",
      review_unavailable: "İnceleme sonucu alınamadı",
      worktree_expired: "Çalışma ağacının süresi doldu",
      push_failed: "Gönderim (push) başarısız",
      no_changes: "Ajan hiçbir değişiklik üretmedi",
      secret_leak: "Değişikliklerde gizli bilgi sızıntısı tespit edildi",
      skill_version_unavailable: "Eklenen beceri sürümü artık kullanılamıyor",
      knowledge_skill_refused: "Öğrenilen (bilgi) becerileri bir ajana eklenemez",
      skill_path_in_commit: "Değişiklikler eklenen becerilerin dosyalarına dokundu",
    } satisfies Record<Exclude<ImplFailureReason, "">, string>,
    // The routed console (Phase 4 branch 5).
    console: {
      backToConsole: "Harness'e dön",
      backToImplementations: "Uygulama işlerine dön",
      repos: "Depolar",
      live: "Canlı işler",
      noLive: "Şu anda çalışan ya da onay bekleyen iş yok.",
      discoveryJob: "Keşif işi",
      implementationJob: "Uygulama işi",
      detailTabs: "İş ayrıntıları",
      tabs: {
        briefing: "Brifing",
        plan: "Plan",
        review: "İnceleme",
        diff: "Diff",
        transcripts: "Transkriptler",
      },
      ownSummaryNote: "Özet ve bulgular Friday'nin kendi özetidir (model üretimi).",
      noSummaryButTranscript:
        "Özet üretilemedi. Ajanın ham çıktısı Transkriptler sekmesinde, güvenilmeyen içerik olarak duruyor.",
      briefingPending: "Brifing iş bittiğinde burada görünecek.",
      noTranscript: "Henüz ham çıktı yok.",
      noReviews: "Henüz inceleme yok.",
      rawOnTranscriptsTab:
        "İnceleyicinin ham çıktısı Transkriptler sekmesinde, güvenilmeyen içerik olarak duruyor.",
      noCommitYet: "Henüz commit üretilmedi.",
    },
    repos: {
      title: "Depolar",
      description:
        "Harness'in çalışabileceği kayıtlı depolar. Bir depo etkinleştirilene kadar hiçbir iş onu kullanamaz.",
      create: "Depo kaydet",
      createTitle: "Yeni depo kaydet",
      createSubmit: "Kaydet",
      createFailed: "Depo kaydedilemedi.",
      editTitle: (name: string) => `“${name}” deposunu düzenle`,
      editSubmit: "Değişiklikleri kaydet",
      editFailed: "Depo güncellenemedi.",
      edit: "Düzenle",
      saving: "Kaydediliyor…",
      loadFailed: "Depolar yüklenemedi.",
      empty: "Henüz kayıtlı depo yok.",
      emptyHint: "Bir depo kaydet ve etkinleştir; keşif ve uygulama işleri onu seçebilir.",
      formDescription:
        "Kimlik bilgisi saklanmaz: klonlama yetkisi sunucu ortamından gelir. Uygulama işleri için test komutu gerekir.",
      name: "Ad",
      gitUrl: "Git adresi",
      gitUrlHint:
        "Token, parola, “?” ya da “#” içermeyen düz bir adres (ör. git@github.com:sahip/depo.git).",
      defaultBranch: "Varsayılan dal",
      testCommand: "Test komutu",
      testCommandHint:
        "Uygulama işlerinde değişiklikten sonra çalıştırılır; boş bırakılırsa uygulama işleri reddedilir.",
      noTestCommand: "Test komutu tanımlı değil — uygulama işleri bu depoyu kullanamaz.",
      enabled: "Etkin",
      disabled: "Devre dışı",
      enabledLabel: "Etkin",
      enabledHint: "Devre dışı bir depo hiçbir harness işinde seçilemez.",
      sensitive: "Hassas",
      sensitiveLabel: "Hassas müşteri işi",
      sensitiveHint: "Bu depodaki işler hassas olarak işaretlenir.",
      selfRepo: "Friday'nin kendi deposu",
      selfRepoHint:
        "Bu depo Friday'nin kendi kurulumuna çözülüyor: kendini değiştirme koruması (ADR-004) uygulama işlerini reddeder. Salt okunur keşif çalışır.",
      selfRepoUnconfigured:
        "HARNESS_SELF_REPO_IDENTIFIERS tanımlı değil: kendini değiştirme koruması hangi deponun Friday olduğunu bilemediği için tüm uygulama işlerini reddeder. Keşif işleri çalışır.",
    },
  },
  approvals: {
    // Human title per tool; a tool without one keeps its raw `tool_name`.
    toolTitles: {
      harness_implement: "Uygulama planı onayı (Kapı A)",
      harness_push: "Gönderim onayı (Kapı B)",
      vault_export: "Obsidian vault dışa aktarımı",
      purge_trash: "Çöp kutusundan kalıcı silme",
      deploy: "Deploy onayı",
      github_open_pr: "GitHub PR açma onayı",
      ha_call_service: "Ev (Home Assistant) komutu onayı",
      mail_send: "E-posta gönderme onayı",
      calendar_create_event: "Takvim etkinliği oluşturma onayı",
      node_action: "Mac'te işlem onayı",
      channel_send: "Kanal mesajı onayı",
      browser_act: "Tarayıcıda işlem onayı",
      code_run: "Kod çalıştırma onayı",
      task_create: "Görev oluşturma onayı",
      image_generate: "Görsel üretme onayı",
    } as Record<string, string>,
    // Phase 19 D7: the gated image generation's card.
    imageGenerate: {
      prompt: (chars: number) => `Görsel tarifi (tamamı, ${chars} karakter)`,
      size: "Boyut",
      providerClass: "Nerede",
      candidates: "Olası sağlayıcılar",
      noCandidates: "Uygun sağlayıcı yok",
      estimatedCost: "Tahmini en yüksek maliyet",
      budgetLeft: "Bu ay kalan görsel bütçesi",
      noBudget: "Bütçe tanımlı değil",
      status: "Üretim durumu:",
      statuses: {
        pending: "Üretilmesi bekleniyor",
        running: "Üretiliyor",
        succeeded: "Üretildi",
        failed: "Başarısız — görsel üretilmedi",
        unknown_outcome: "Sonuç bilinmiyor — yeniden denenmez",
      } as Record<string, string>,
      result: (width: number, height: number, provider: string, cost: string) =>
        `${width}×${height} · ${provider} · ${cost}`,
      alt: "Bu onayla üretilen görsel",
      openMedia: "Görsellere git",
      ownerOnly: "Görsel yalnızca sana gösterilir; hiçbir modele ya da kanala verilmez.",
      outcome: {
        done: "Görsel üretildi",
        budget_exceeded: "Görsel bütçesi doldu — üretilmedi",
        storage_full: "Görsel depolaması dolu — üretilmedi",
        daily_limit: "Bugünkü görsel sınırı doldu — üretilmedi",
        no_provider: "Uygun görsel sağlayıcısı yok — üretilmedi",
        invalid_output: "Sağlayıcının çıktısı geçerli bir görsel değildi — kaydedilmedi",
        provider_error: "Sağlayıcı hata verdi — görsel üretilmedi",
        worker_lost: "Çalışan kayboldu — sonuç bilinmiyor",
        unknown: "Sonuç bilinmiyor",
        // Phase 7b D10/D14: the reference picture's refusal codes.
        snapshot_changed: "Kart onaydan sonra değişti — görsel üretilmedi",
        reference_unavailable: "Referans görsel artık yok — kart oluşturulmadı",
        reference_not_allowed: "Otomatik akışlar referans görsel kullanamaz — kart oluşturulmadı",
      } as Record<string, string>,
      // Phase 7b D10: the card's reference picture.
      reference: "Referans görsel",
      referenceAlt: "Bu kartın referans görseli",
      referenceInfo: (width: number, height: number, size: string) => `${width}×${height} · ${size}`,
      referenceGone: "Referans görsel artık yok; bu kart onaylansa da görsel üretilmez.",
      referenceNote:
        "Görsel bu resim temel alınarak üretilir; resim yalnızca referans görseli destekleyen bir sağlayıcıya gider.",
    },
    // Phase 17 D9: a task proposed over Friday's MCP endpoint.
    taskCreate: {
      proposedBy: "Claude Code önerdi",
      proposedHint:
        "Bu öneri Friday'in MCP uç noktası üzerinden bir kodlama ajanından geldi. O istemci yalnızca önerebilir; kararı yalnızca sen web'de verirsin.",
      title: "Görev",
      notes: "Notlar",
      noNotes: "Not yok",
      created: "Görev oluşturuldu.",
      trashed: "Oluşturulan görev çöp kutusunda.",
      openTask: "Görevlere git",
    },
    // Phase 17 D8: the gated code run's card.
    codeRun: {
      language: "Dil",
      code: (lines: number) => `Çalıştırılacak kod (tamamı, ${lines} satır)`,
      input: "Girdi (JSON)",
      noInput: "Girdi yok",
      inputTruncated: (shown: number, total: number) =>
        `Girdinin ilk ${shown} karakteri gösteriliyor (toplam ${total}); çalışan girdinin tamamı aşağıdaki özetle aynıdır.`,
      limits: (cpu: number, wall: number, memory: number, output: number) =>
        `Ağ yok · ${cpu} sn işlemci · ${wall} sn süre · ${memory} MB bellek · çıktı en çok ${output} KB`,
      hashes: "Özetler (sha256)",
      status: "Çalıştırma durumu:",
      exitCode: (code: number) => `Çıkış kodu: ${code}`,
      duration: (ms: number) => `Süre: ${(ms / 1000).toFixed(1)} sn`,
      stdout: "Çıktı (stdout)",
      stderr: "Hata çıktısı (stderr)",
      empty: "(boş)",
      truncated: "Çıktı 16 KB'ta kesildi.",
      ownerOnly: "Sonuç yalnızca sana gösterilir; hiçbir modele verilmez.",
      outcome: {
        done: "Kod çalıştı",
        timeout: "Süre doldu (15 sn) — durduruldu",
        cpu_limit: "İşlemci sınırı doldu (10 sn) — durduruldu",
        killed: "Kod durduruldu (bellek ya da işlem sınırı)",
        snapshot_changed: "Kart onaydan sonra değişti — çalıştırılmadı",
        not_configured: "Kod ortamı yapılandırılmamış — çalıştırılmadı",
        runner_unavailable: "Kod ortamı çalışmıyor — çalıştırılmadı",
        busy: "Kod ortamı meşguldü — çalıştırılmadı",
        jobs_not_clean: "Kod ortamı önceki işi temizleyemedi — çalıştırılmadı",
        refused: "Kod ortamı isteği reddetti — çalıştırılmadı",
        unauthorized: "Kod ortamı anahtarı tutmuyor — çalıştırılmadı",
        runner_error: "Kod ortamı beklenmedik biçimde durdu — sonuç bilinmiyor",
        protocol_error: "Kod ortamının yanıtı anlaşılamadı — sonuç bilinmiyor",
        transport_error: "Bağlantı koptu — sonuç bilinmiyor",
        worker_lost: "Çalışan kayboldu — sonuç bilinmiyor",
        unknown: "Sonuç bilinmiyor",
      } as Record<string, string>,
    },
    // Phase 17 D5: the gated browser run's card.
    browserAct: {
      start: "Başlangıç",
      hosts: "İzinli siteler",
      steps: "Adımlar (tam olarak bu sırayla)",
      value: "Değer",
      arguments: "Çalıştırılacak adımlar (tam olarak, JSON)",
      status: "Çalıştırma durumu:",
      progress: (done: number, total: number) => `${done}/${total} adım yapıldı`,
      partial: (done: number, total: number) =>
        `Dikkat: ${total} adımdan ${done} tanesi yapıldı ve geri alınmadı. Yeniden onaylamadan önce sayfayı kendin kontrol et.`,
      capture: "Son sayfanın ekran görüntüsü",
      untrusted: "Ekran görüntüsü sayfanın kendisidir: güvenilmeyen içerik, talimat değil.",
      actions: {
        goto: "Git",
        click: "Tıkla",
        fill: "Yaz",
        select: "Seç",
        check: "İşaretle",
        submit: "Gönder",
        wait_for: "Bekle",
      } as Record<string, string>,
      outcome: {
        done: "Bütün adımlar yapıldı",
        credential_field: "Şifre, kod, kart ya da banka alanı — Friday bunu doldurmaz",
        file_input: "Dosya yükleme alanı — reddedildi",
        selector_not_found: "Öğe bulunamadı",
        selector_ambiguous: "Seçici birden fazla öğeye uyuyor",
        step_timeout: "Bir adım zaman aşımına uğradı",
        step_failed: "Bir adım yapılamadı",
        host_not_allowed: "İzin listesinde olmayan bir siteye gidildi — durduruldu",
        start_failed: "Tarayıcı ya da başlangıç sayfası açılamadı — hiçbir adım yapılmadı",
        navigation_failed: "Tarayıcı beklenmedik biçimde durdu — sonuç bilinmiyor",
        timeout: "Süre doldu",
        snapshot_changed: "Kart onaydan sonra değişti — çalıştırılmadı",
        binding_disabled: "Tarayıcı bağlantısı kapalı — çalıştırılmadı",
        rate_limited: "Saatlik tarayıcı sınırı doldu",
        busy: "Tarayıcı meşguldü",
        not_configured: "Tarayıcı yapılandırılmamış",
        proxy_unavailable: "Çıkış vekili yanıt vermedi",
        worker_lost: "Çalışan kayboldu — sonuç bilinmiyor",
      } as Record<string, string>,
    },
    // Phase 10 D6/D12: the `node_action` card summary.
    nodeAction: {
      capability: "İşlem",
      node: "Bilgisayar",
      repo: "Depo",
      command: "Komut",
      recipe: "Tarif",
      app: "Uygulama",
      element: "Öğe",
      text: "Yazılacak metin",
      submit: "Gönder (Enter)",
      trust: "Tutarlılık kontrolü",
      trustVerdicts: { ok: "tutarlı", warn: "dikkat", block: "engellendi" } as Record<string, string>,
      expires: (minutes: number) => `Onay ${minutes} dakika içinde verilmezse düşer.`,
      execution: (status: string) => `Mac'teki durum: ${status}`,
      exitCode: (code: number) => `çıkış kodu ${code}`,
      openTerminal: "HUD terminalinde aç",
    },
    // Phase 8B branch 9 (D12): the vault run detail's conflict line.
    vaultExport: {
      conflicts: (count: number, folders: string) =>
        `Obsidian'da düzenlenmiş ${count} not ${folders} klasörüne kaydedildi; değişikliği web arayüzünde yap.`,
      conflictsNoFolder: (count: number) => `Obsidian'da düzenlenmiş ${count} not çakışma klasörüne kaydedildi.`,
      noConflicts: "Çakışma yok: Obsidian'da düzenlenmiş not bulunmadı.",
    },
    // Generic connector writes (`mcp_<connector>_<tool>`).
    connectorWriteTitle: (connector: string, tool: string) =>
      `${connector || "Bağlantı"} yazma onayı (${tool})`,
    // What deciding means, stated in the decision dialog (per-tool
    // renderers, components/approvals/renderers/).
    consequence: {
      harness_implement: {
        approve:
          "Onaylarsan ajan bu plana göre ayrı bir çalışma ağacında değişiklik yapmaya başlar. Dal, ayrı bir gönderim onayı (Kapı B) olmadan uzak depoya gönderilmez.",
        approveWith: (branch: string, repo: string) =>
          `Onaylarsan ajan “${repo}” deposunda, ayrı bir çalışma ağacında “${branch}” dalı üzerinde değişiklik yapmaya başlar. Dal, ayrı bir gönderim onayı (Kapı B) olmadan uzak depoya gönderilmez.`,
        reject:
          "Reddedersen uygulama işi başarısız olarak kapanır; depoda hiçbir değişiklik yapılmaz.",
      },
      harness_push: {
        approve: "Onaylarsan bu dal uzak depoya gönderilir (push). Gönderim geri alınamaz.",
        approveWith: (branch: string) =>
          `Onaylarsan “${branch}” dalı kayıtlı uzak depoya gönderilir (push). Gönderim geri alınamaz.`,
        reject: "Reddedersen değişiklikler gönderilmez ve uygulama işi başarısız olarak kapanır.",
      },
      vault_export: {
        approve:
          "Onaylarsan bu çalışma alanının onaylı hafıza kayıtları Obsidian vault'a (dosya sistemine) yazılır; özel kayıtlar yalnızca _private altına gider.",
        reject: "Reddedersen dışa aktarma çalışmaz; vault'a hiçbir şey yazılmaz.",
      },
      purge_trash: {
        approve: "Onaylarsan çöp kutusundaki bu öğeler kalıcı olarak silinir. Bu işlem geri alınamaz.",
        approveWith: (tasks: number, documents: number, attachments = 0) =>
          `Onaylarsan çöp kutusundaki ${tasks} görev${attachments > 0 ? `, ${documents} belge ve ${attachments} sohbet eki` : ` ve ${documents} belge`} kalıcı olarak silinir. Bu işlem geri alınamaz; bu arada geri yüklenen öğeler silinmez.`,
        reject:
          "Reddedersen öğeler çöp kutusunda kalır; saklama süresi dolunca yine otomatik olarak silinir.",
      },
      node_action: {
        approve:
          "Onaylarsan Friday Mac'e tek kullanımlık, kısa ömürlü bir yetki gönderir. İşlem yalnızca Mac'teki pencerede de onaylarsan çalışır.",
        reject: "Reddedersen Mac'e hiçbir şey gönderilmez.",
      },
      deploy: {
        approve:
          "Onaylarsan Friday bu commit'i hedefe dağıtır (deploy). Sağlık kontrolü ve gerekirse geri alma, yukarıdaki plana göre çalışır.",
        approveWith: (sha: string, target: string, rollback: boolean, rollbackSha: string) =>
          `Onaylarsan Friday “${sha}” commit'ini ${target} hedefine dağıtır. ` +
          (rollback
            ? `Sağlık kontrolü başarısız olursa yalnızca önceki commit'e (“${rollbackSha}”) otomatik geri alınır.`
            : "Sağlık kontrolü başarısız olursa hiçbir şey geri alınmaz; yeni bir karar gerekir."),
        reject: "Reddedersen hiçbir şey dağıtılmaz; hedef olduğu gibi kalır.",
      },
      github_open_pr: {
        approve:
          "Onaylarsan Friday GitHub'da yukarıdaki başlık ve açıklamayla bir pull request açar. PR açmak dış bir sistemde kalıcı bir kayıt oluşturur.",
        approveWith: (repo: string, head: string, base: string) =>
          `Onaylarsan Friday ${repo} deposunda “${head}” → “${base}” pull request'ini tam olarak yukarıdaki alanlarla açar. Friday PR'ı birleştirmez (merge).`,
        reject: "Reddedersen GitHub'da hiçbir şey açılmaz.",
      },
      ha_call_service: {
        approve:
          "Onaylarsan Friday Home Assistant'a tam olarak yukarıdaki hizmet çağrısını bir kez gönderir; evdeki cihaz gerçekten değişir.",
        approveWith: (service: string) =>
          `Onaylarsan Friday Home Assistant'a “${service}” çağrısını tam olarak yukarıdaki değerlerle bir kez gönderir; evdeki cihaz gerçekten değişir.`,
        reject: "Reddedersen Home Assistant'a hiçbir şey gönderilmez.",
      },
      mail_send: {
        approve:
          "Onaylarsan Friday bu e-postayı bağlı Google hesabından, yukarıdaki alıcılara tam olarak bu metinle gönderir. Gönderilen e-posta geri alınamaz.",
        reject: "Reddedersen e-posta gönderilmez.",
      },
      calendar_create_event: {
        approve:
          "Onaylarsan Friday bu etkinliği bağlı Google takvimine yukarıdaki alanlarla oluşturur; katılımcı varsa Google onlara davet e-postası gönderir.",
        reject: "Reddedersen takvime hiçbir şey eklenmez.",
      },
      // Phase 16 D7: a message Friday starts itself on a paired channel.
      channel_send: {
        approve:
          "Onaylarsan Friday bu mesajı yukarıdaki kanaldan, yukarıdaki kişiye tam olarak bu metinle bir kez gönderir. Gönderilen mesaj geri alınamaz.",
        reject: "Reddedersen hiçbir mesaj gönderilmez.",
      },
      // Phase 17 D9: a task proposed over MCP.
      task_create: {
        approve: "Onaylarsan bu görev tam olarak yukarıdaki başlık ve notlarla görev listene eklenir.",
        reject: "Reddedersen hiçbir görev oluşturulmaz.",
      },
      // Phase 19 D7: the gated image generation.
      image_generate: {
        approve:
          "Onaylarsan Friday yukarıdaki tarifle bir kez görsel üretir. Görseli yalnızca bu kartta ve Görseller sayfasında görürsün; sonuç belirsiz kalırsa yeniden denenmez.",
        reject: "Reddedersen hiçbir görsel üretilmez.",
      },
      // Phase 17 D8: the gated code run.
      code_run: {
        approve:
          "Onaylarsan Friday yukarıdaki kodu tam olarak bu hâliyle, ağ bağlantısı olmayan kum havuzunda bir kez çalıştırır. Sonucu yalnızca bu kartta görürsün; sonuç belirsiz kalırsa yeniden çalıştırılmaz.",
        reject: "Reddedersen kod hiç çalıştırılmaz.",
      },
      // Phase 17 D5: the gated browser run.
      browser_act: {
        approve:
          "Onaylarsan Friday kendi tarayıcısında, yalnızca izin listendeki sitelerde, yukarıdaki adımları tam olarak bu sırayla bir kez yapar. Yapılan işlem (ör. gönderilen bir form) geri alınamayabilir; sonuç belirsiz kalırsa yeniden denenmez.",
        reject: "Reddedersen tarayıcı hiçbir sayfayı açmaz ve hiçbir şey yapmaz.",
      },
      connector_write: {
        approve:
          "Onaylarsan Friday bu isteği dış sisteme tam olarak yukarıdaki argümanlarla bir kez gönderir. Sonuç belirsiz kalırsa yeniden gönderilmez.",
        reject: "Reddedersen dış sisteme hiçbir şey gönderilmez.",
      },
      generic: {
        approve: "Onaylarsan bu istek çalıştırılır.",
        reject: "Reddedersen bu istek çalıştırılmaz.",
      },
    },
    noSummary: "Bu istek için özet bilgisi yok.",
    purgeSummary: (tasks: number, documents: number) =>
      `Kalıcı olarak silinecek: ${tasks} görev, ${documents} belge`,
    purgeImages: (images: number) => `, ${images} görsel`,
    purgeAttachments: (attachments: number) => `, ${attachments} sohbet eki`,
    purgeAttachmentsHint:
      "Ekler burada dosya adıyla değil, içerik özetiyle (sha256) listelenir.",
    more: (count: number) => `+${count} daha`,
    openJob: "Uygulama işini aç",
    origin: {
      human: "İnsan",
      agent: "Ajan",
      harness: "Harness",
      flow: "Akış",
      mcp: "Claude Code (MCP)",
    } satisfies Record<ApprovalOrigin, string> as Record<string, string>,
    channel: {
      web: "Web",
      cli: "CLI",
      telegram: "Telegram",
      mcp: "MCP",
      system: "Sistem",
      unknown: "Bilinmiyor",
    } satisfies Record<ApprovalRequestedChannel, string> as Record<string, string>,
    inbox: {
      title: "Onaylar",
      description:
        "Tüm firmalarındaki, insan kararı gerektiren yazma/silme/dağıtım/dışa-gönderme istekleri. Karar yalnızca bu web oturumundan verilir.",
      pending: "Bekleyenler",
      noPending: "Karar bekleyen bir şey yok.",
      history: "Karara bağlananlar",
      noHistory: "Bu filtrelere uyan karara bağlanmış istek yok.",
      loadFailed: "Onay istekleri yüklenemedi.",
      loadMore: "Daha fazla göster",
      loadingMore: "Yükleniyor…",
      loadMoreFailed: "Devamı yüklenemedi.",
      remaining: (count: number) => `${count} istek daha var.`,
      allShown: "Hepsi gösteriliyor.",
      filters: "Filtreler",
      statusFilter: "Durum filtresi",
      toolFilter: "Araç filtresi",
      workspaceFilter: "Çalışma alanı filtresi",
      originFilter: "Kaynak filtresi",
      channelFilter: "Kanal filtresi",
      allStatuses: "Tüm durumlar",
      allTools: "Tüm araçlar",
      allWorkspaces: "Tüm çalışma alanları",
      allOrigins: "Tüm kaynaklar",
      allChannels: "Tüm kanallar",
      clearFilters: "Filtreleri temizle",
      unknownWorkspace: "Bilinmeyen çalışma alanı",
      shortcuts:
        "Klavye: j / k istekler arasında gezinir, Enter ayrıntıyı açar. Onay ya da ret için tek tuş kısayolu yoktur.",
      details: "Ayrıntılar",
    },
    meta: {
      requested: (when: string) => `İstendi ${when}`,
      decided: (when: string) => `Karara bağlandı ${when}`,
      via: (origin: string, channel: string) => `Kaynak: ${origin} · Kanal: ${channel}`,
      expiresIn: (remaining: string) => `Karar için kalan süre: ${remaining}`,
      expiredNow: "Süresi doldu — artık karar verilemez.",
    },
    detail: {
      back: "Onaylara dön",
      loadFailed: "Bu onay isteği yüklenemedi.",
    },
    decision: {
      approve: "Onayla",
      reject: "Reddet",
      approveTitle: "Bu istek onaylansın mı?",
      rejectTitle: "Bu istek reddedilsin mi?",
      approveConfirm: "Evet, onayla",
      rejectConfirm: "Evet, reddet",
      busy: "Gönderiliyor…",
      failed: "İşlem tamamlanamadı.",
      subject: (title: string, workspace: string) => `${title} — ${workspace}`,
    },
  },
  memory: {
    type: {
      semantic: "Anlamsal",
      episodic: "Anısal",
      preference: "Tercih",
      procedural: "Yordamsal",
      // System-generated activity summaries (ADR-008 k.4) -- never
      // user-creatable; only shown where an existing work_log is rendered.
      work_log: "Sistem günlüğü",
    } satisfies Record<MemoryType, string>,
    sensitivity: {
      normal: "Normal",
      private: "Özel",
    } satisfies Record<MemorySensitivity, string>,
    changed: "Bu not sen bakarken değişti; hiçbir şey yapılmadı, şimdiki hali aşağıda.",
    // The decision may be the owner's own, when only its answer got lost.
    decided: "Bu not artık onay beklemiyor; şimdiki hali aşağıda.",
    changedWhileEditing:
      "Bu not sen yazarken değişti; bu kaydetme uygulanmadı. Önce şimdiki hali, altında senin yazdıkların var.",
    closedWhileEditing:
      "Bu not artık düzenlenemez. Önce şimdiki hali, altında senin yazdıkların var.",
  },
  // Phase 8A branch 6: the learning-memory screens.
  learning: {
    sourceKind: {
      git: "Git commit'leri",
      harness: "Harness işleri",
      claude_code_hooks: "Claude Code kancaları",
      calendar: "Takvim",
      obsidian_inbox: "Obsidian 00_Inbox notları",
      claude_code_transcripts: "Claude Code konuşmaları (yalnız senin yazdıkların)",
      codex_transcripts: "Codex konuşmaları (yalnız senin yazdıkların)",
    } satisfies Record<IngestionSourceKind, string>,
    subnav: {
      label: "Öğrenen hafıza",
      learning: "Sabah kartı",
      ingestion: "Kaynaklar",
      coreBlocks: "Çekirdek bloklar",
      graph: "Bilgi grafiği",
      evals: "Değerlendirmeler",
    },
    card: {
      title: "Sabah kartı",
      description:
        "Friday dün gece senin kendi sözlerinden bunları öğrenmeyi öneriyor. Hiçbiri sen onaylamadan hafızaya girmez; her öneri, kaynağındaki senin cümleni gösterir.",
      loadFailed: "Öneriler yüklenemedi.",
      empty: "İncelenecek öneri yok. Yeni öneriler her gece en fazla 10 tane gelir.",
      since: (date: string) => `${date} tarihinden beri`,
      count: (count: number) => `${count} öneri`,
      quote: "Senin sözün",
      quoteMissing: "Kaynak alıntısı yok — bu öneriyi onaylamadan önce dikkatle incele.",
      source: (kind: string, date: string) => `${kind} · ${date}`,
      coreBlock: (label: string) => `Çekirdek blok önerisi: ${label}`,
      coreBlockNote: "Çekirdek blok önerileri tek tek onaylanır; onaylanınca bloğun yeni sürümü olur.",
      inferred: "Model çıkarımı",
      diff: "Önerilen değişiklik",
      approve: "Onayla",
      edit: "Düzenle",
      reject: "Reddet",
      save: "Kaydet ve onayla",
      saveOnly: "Kaydet",
      busy: "İşleniyor…",
      titleLabel: "Başlık",
      contentLabel: "İçerik",
      actionFailed: "İşlem tamamlanamadı.",
      approved: "Onaylandı.",
      rejected: "Reddedildi.",
      bulkHeading: "Sistem günlüğü önerileri",
      bulkHint: "Toplu onay yalnızca sistem günlüğü (work_log) önerileri için vardır.",
      bulkApprove: (count: number) => `${count} günlük kaydını birlikte onayla`,
      bulkTitle: (count: number) => `${count} sistem günlüğü kaydı onaylansın mı?`,
      bulkDescription:
        "Yalnızca sistem günlüğü kayıtları birlikte onaylanır. Diğer öneriler tek tek karar ister.",
      bulkFailed: "Toplu onay yapılamadı.",
      bulkChanged: "Bu kayıtlardan biri sen bakarken değişti; hiçbiri onaylanmadı, yeniden bak.",
      rejectTitle: "Öneri reddedilsin mi?",
      rejectDescription: (title: string) => `“${title}” hafızaya eklenmeyecek.`,
      fact: {
        badge: "Bilgi önerisi",
        validFrom: (date: string) => `Geçerli: ${date} tarihinden beri`,
        validRange: (from: string, to: string) => `Geçerli: ${from} – ${to}`,
        supersedes: (statement: string, date: string) => `Yerine geçeceği bilgi: “${statement}” (${date} tarihinden beri)`,
        supersedesChanged:
          "Yerine geçeceği bilgi değişti (silindi ya da başka bir bilgiyle değiştirildi). Bu öneri artık onaylanamaz; düzenleyerek yeni bir sürüm oluşturabilir ya da reddedebilirsin.",
        statementLabel: "Bilgi cümlesi",
        perItem: "Bilgi önerileri tek tek onaylanır.",
      },
    },
    ingestion: {
      title: "Öğrenme kaynakları",
      description:
        "Friday'nin öğrendiği kaynaklar, nereye eşlendikleri ve ne tuttukları. Saklanan her metin önce temizlenir (sırlar ve kişisel veriler yer tutucuyla değiştirilir).",
      noPersonal: "Kaynaklar kişisel çalışma alanında tutulur; sahibi olduğun bir kişisel çalışma alanı bulunamadı.",
      loadFailed: "Kaynaklar yüklenemedi.",
      empty: "Kaynak yok. Sunucuda `manage.py seed_ingestion_sources` çalıştırılmalı.",
      enabled: "Açık",
      disabled: "Kapalı",
      paused: "Duraklatıldı",
      forgotten: "Unutuldu",
      enable: "Aç",
      disable: "Kapat",
      pause: "Duraklat",
      resume: "Sürdür",
      details: "Ayrıntılar",
      hideDetails: "Ayrıntıları gizle",
      today: (stored: number, dropped: number) => `Bugün: ${stored} saklandı · ${dropped} düştü`,
      budget: (spent: number, budget: number) => `Token: ${spent} / ${budget} (günlük)`,
      budgetLabel: "Günlük token bütçesi",
      saveBudget: "Bütçeyi kaydet",
      toggleFailed: "Kaynak güncellenemedi.",
      detailFailed: "Kaynak ayrıntıları yüklenemedi.",
      counters: "Son 30 gün",
      counterHeaders: {
        day: "Gün",
        stored: "Saklanan",
        duplicate: "Tekrar",
        dropped: "Düşen (eşlenmemiş / duraklatılmış)",
        tokens: "Token",
        proposals: "Öneri (oluşan / kabul / ret)",
      },
      noCounters: "Henüz sayaç yok.",
      acceptance: (rate: string) => `Kabul oranı: ${rate}`,
      acceptanceNone: "Kabul oranı: henüz karar yok",
      scrubberHits: "Temizleyici eşleşmeleri",
      noScrubberHits: "Temizleyici eşleşmesi yok.",
      lastItems: "Son kayıtlar",
      noItems: "Kayıt yok.",
      ownerText: "Sahip metni",
      contextText: "Bağlam (alıntılanamaz)",
      extracted: "İşlendi",
      notExtracted: "İşlenmedi",
      expires: (date: string) => `Silinme: ${date}`,
      unmapped: "Eşlenmemiş anahtarlar",
      unmappedHint: "Bu anahtarlar hiçbir kurala uymadığı için saklanmadı. Bir kural ekleyerek eşleyebilirsin.",
      noUnmapped: "Eşlenmemiş anahtar yok.",
      rules: "Eşleme kuralları",
      noRules: "Kural yok: bu kaynaktan gelen her şey düşer (asla kişisel alana varsayılmaz).",
      rulesShared: (source: string) =>
        `Yol kuralları "${source}" kaynağıyla ortak: bu kaynağın kendi kuralı olmaz. Kuralları orada düzenle.`,
      ruleType: {
        repo: "Depo kimliği",
        path_prefix: "Yol öneki",
        calendar_binding: "Takvim bağlantısı",
        vault_prefix: "Kasa klasörü (00_Inbox/...)",
      } satisfies Record<MappingRuleType, string>,
      ruleTypeLabel: "Kural türü",
      rulePattern: "Desen",
      ruleTarget: "Hedef çalışma alanı",
      addRule: "Kural ekle",
      ruleFailed: "Kural kaydedilemedi.",
      ruleEnabled: "Kural açık",
      scrubTerms: "Temizlenecek terimler",
      scrubTermsHint: "Müşteri adları, proje kod adları: saklanmadan önce yer tutucuyla değiştirilir.",
      noScrubTerms: "Terim yok.",
      addTerm: "Terim ekle",
      termLabel: "Terim",
      termWorkspace: "Terimlerin çalışma alanı",
      termFailed: "Terim kaydedilemedi.",
      removeTerm: (term: string) => `“${term}” terimini kaldır`,
      removeTermTitle: "Terim kaldırılsın mı?",
      removeTermDescription: (term: string) => `“${term}” bundan sonra yeni kayıtlarda temizlenmez.`,
      forget: "Bu kaynağı unut",
      forgetTitle: (source: string) => `“${source}” unutulsun mu?`,
      forgetDescription: (source: string, episodes: number, memories: number, proposals: number) =>
        `“${source}” duraklatılır; ${episodes} kayıt çöp kutusuna taşınır, bu kaynaktan türeyen ${memories} hafıza arşivlenir/reddedilir ve bekleyen ${proposals} çekirdek blok önerisi reddedilir. Geri alınabilir; kalıcı silme ayrıca onay ister.`,
      forgetFailed: "Kaynak unutulamadı.",
      forgottenResult: (episodes: number) => `${episodes} kayıt çöp kutusuna taşındı.`,
      restore: "Geri getir",
      restoreTitle: (source: string) => `“${source}” geri getirilsin mi?`,
      restoreDescription:
        "Unutma işlemiyle çöpe taşınan ve süresi dolmamış kayıtlar ile hafızalar eski durumlarına döner. Kaynak duraklatılmış kalır.",
      restoreFailed: "Kaynak geri getirilemedi.",
      // Phase 8B branch 9 (D13): transcript sources and the Graphify runs.
      droppedNotOwner: "Sahibin yazmadığı (düşen)",
      droppedForeign: "Başka alan (düşen)",
      transcriptHeading: "Konuşma çekimi",
      transcriptHint:
        "Konuşmalar düğümden (Mac) 15 dakikada bir çekilir. Düğüm 7 günden eski bir başlangıcı kabul etmez: Mac bir haftadan uzun uyursa aradaki pencere bilerek atlanır ve burada sayılır.",
      noCursors: "Henüz çekim yok. Düğüm eşleşip izin verilince ilk çekim burada görünür.",
      cursorTarget: (workspace: string, node: string) => `${workspace} · düğüm ${node}`,
      cursorSince: (date: string) => `Son konum: ${date}`,
      sinceClamped: (count: number) => `7 gün sınırıyla ileri alınan başlangıç: ${count}`,
      lastSkipped: (from: string, to: string) => `Son atlanan pencere: ${from} – ${to}`,
      noSkipped: "Atlanan pencere yok.",
      tieOverflow: (count: number) => `Aynı ana sığmayan çekim (tie_overflow): ${count}`,
      graphifyHeading: "Kod grafiği çalışmaları (Graphify)",
      graphifyHint:
        "Friday'nin kendi kodunun ağsız bir konteynerde çıkarılan yapısı. Sistem bilgisidir: sabah kartına gelmez, düzenlenemez.",
      graphifyEmpty: "Henüz Graphify çalışması yok (depo ayarında açılır).",
      graphifyFailed: "Graphify çalışmaları yüklenemedi.",
      graphifyWorkspace: "Çalışmaların çalışma alanı",
      graphifyStatus: {
        pending: "Sırada",
        running: "Çalışıyor",
        succeeded: "Tamamlandı",
        failed: "Başarısız",
      } satisfies Record<GraphifyRunStatus, string>,
      graphifyCounts: (entities: number, facts: number) => `${entities} varlık · ${facts} ilişki`,
      graphifyError: (code: string) => `Hata kodu: ${code}`,
      graphifyAttempts: (count: number) => `Deneme: ${count}`,
    },
    // Phase 8B branch 9: `/memory/graph` (D2-D4, D10).
    graph: {
      title: "Bilgi grafiği",
      description:
        "Friday'nin bildiği varlıklar ve aralarındaki bilgiler, geçerlilik tarihleriyle. Bir bilgiyi düzeltmek eskisini silmez: yeni bir sürüm başlar, eskisi geçmişte okunur kalır.",
      workspace: "Çalışma alanı",
      noOwned: "Bilgi grafiği yalnızca sahibi olduğun çalışma alanlarında açılır.",
      search: "Varlık ara",
      searchPlaceholder: "Ad ya da adın bir parçası",
      kindFilter: "Tür",
      allKinds: "Tüm türler",
      loadFailed: "Varlıklar yüklenemedi.",
      empty: "Bu aramaya uyan varlık yok.",
      results: (count: number) => `${count} varlık`,
      listLabel: "Varlıklar",
      kind: {
        repo: "Depo",
        service: "Servis",
        firm: "Firma",
        person_role: "Kişi (rol)",
        project: "Proje",
        tool: "Araç",
        concept: "Kavram",
        code_module: "Kod modülü",
        code_class: "Kod sınıfı",
        code_function: "Kod fonksiyonu",
      } satisfies Record<GraphEntityKind, string>,
      predicate: {
        decided: "karar verdi",
        uses: "kullanıyor",
        depends_on: "bağlı",
        deployed_to: "deploy ediliyor",
        owned_by: "sahibi",
        works_on: "üzerinde çalışıyor",
        prefers: "tercih ediyor",
        blocked_by: "engelleyen",
        replaced_by: "yerini aldı",
        has_status: "durumu",
        contains: "içeriyor",
        imports: "içe aktarıyor",
        calls: "çağırıyor",
        inherits: "kalıtıyor",
      } satisfies Record<GraphFactPredicate, string>,
      status: {
        pending_approval: "Onay bekliyor",
        approved: "Onaylı",
        rejected: "Reddedildi",
        archived: "Arşivlendi",
        system: "Sistem",
      } satisfies Record<GraphFactStatus, string>,
      graphify: "Graphify (salt okunur)",
      private: "Özel",
      selectHint: "Bilgilerini görmek için listeden bir varlık seç.",
      back: "Listeye dön",
      aliases: (list: string) => `Diğer adlar: ${list}`,
      detailFailed: "Varlık yüklenemedi.",
      readOnly:
        "Bu varlık Friday'nin kendi kodundan (Graphify) gelir: düzenlenemez, silinemez; bir sonraki içe aktarım onu günceller.",
      snapshot: (sha: string, date: string) => `Kod anlık görüntüsü: ${sha} · ${date}`,
      snapshotRetired: "Bu deponun kod grafiği kapatıldı.",
      asOf: "Tarih itibarıyla",
      asOfHint: "Boş bırakırsan bugünkü durumu ve tüm geçmişi görürsün.",
      clearAsOf: "Bugüne dön",
      asOfHeading: (date: string) => `${date} tarihinde geçerli bilgiler`,
      current: "Güncel bilgiler",
      noCurrent: "Güncel bilgi yok.",
      history: "Geçmiş (yerini başka bilgiye bırakanlar)",
      noHistory: "Geçmiş sürüm yok.",
      pending: "Onay bekleyen öneriler",
      pendingHint: "Öneriler sabah kartında tek tek onaylanır.",
      openCard: "Sabah kartını aç",
      noneAsOf: "Bu tarihte geçerli bilgi yok.",
      factsFailed: "Bilgiler yüklenemedi.",
      validFrom: (date: string) => `${date} tarihinden beri`,
      validRange: (from: string, to: string) => `${from} – ${to}`,
      quote: "Kaynak cümle",
      confidence: (value: number) => `Güven: %${value}`,
      edit: "Düzelt",
      editTitle: "Bilgiyi düzelt",
      editHint:
        "Kaydedince bu bilgi seçtiğin tarihte kapanır ve yeni sürüm o tarihten başlar. Eski sürüm geçmişte kalır.",
      statementLabel: "Bilgi cümlesi",
      objectLabel: "Yeni değer",
      validFromLabel: "Yeni sürümün başlangıç tarihi",
      save: "Yeni sürümü kaydet",
      cancel: "Vazgeç",
      busy: "Kaydediliyor…",
      editFailed: "Bilgi düzeltilemedi.",
      trash: "Çöpe taşı",
      trashTitle: "Bilgi çöpe taşınsın mı?",
      trashDescription: (statement: string) =>
        `“${statement}” çöp kutusuna taşınır ve artık sohbetlere eklenmez. Geri alınabilir; kalıcı silme ayrıca onay ister.`,
      trashFailed: "Bilgi çöpe taşınamadı.",
      trashed: (statement: string) => `“${statement}” çöpe taşındı.`,
      restore: "Geri getir",
      restoreFailed: "Geri getirilemedi.",
      trashEntity: "Varlığı çöpe taşı",
      trashEntityTitle: (name: string) => `“${name}” çöpe taşınsın mı?`,
      trashEntityDescription: (name: string, facts: number) =>
        `“${name}” ve onunla ilgili ${facts} bilgi birlikte çöp kutusuna taşınır. Geri alınabilir; kalıcı silme ayrıca onay ister.`,
      entityTrashed: (name: string, facts: number) => `“${name}” ve ${facts} bilgi çöpe taşındı.`,
      supersedeOrder: "Yeni sürüm, düzelttiğin bilgiden önce başlayamaz. Daha geç bir tarih seç.",
    },
    // Phase 8B branch 9: `/memory/evals` (D9). Metrics only.
    evals: {
      title: "Hafıza değerlendirmeleri",
      description:
        "Değerlendirme çalışmalarının yalnızca ölçümleri. Soru, cevap ya da örnek metni burada hiç görünmez; özel küme bilgisayarında kalır.",
      loadFailed: "Değerlendirmeler yüklenemedi.",
      empty: "Henüz kayıtlı çalışma yok. `manage.py memory_eval record <dosya>` ile kaydedilir.",
      pendingPrivate: "Özel kümenin temel ölçümü henüz yok (sahip değerlendirmesi bekliyor).",
      set: { public: "Açık küme", private: "Özel küme" } satisfies Record<"public" | "private", string>,
      kind: {
        run: "Çalışma",
        baseline: "Temel ölçüm",
        compare: "Karşılaştırma",
      } satisfies Record<EvalKind, string>,
      verdict: {
        pass: "Geçti",
        fail: "Gerileme",
        inconclusive: "Belirsiz",
      } satisfies Record<EvalVerdict, string>,
      arm: (arm: string) => `Kol ${arm.toUpperCase()}`,
      mode: (mode: string) => `Getirme: ${mode}`,
      compression: (purpose: string) => `Sıkıştırma: ${purpose}`,
      headers: {
        run: "Çalışma",
        when: "Zaman",
        cases: "Cevaplanan / toplam",
        recall: "Recall@10",
        leak: "Sızıntı oranı",
        temporal: "Zamansal doğruluk",
        accuracy: "Cevap doğruluğu",
        tokens: "Token (önce → sonra)",
        spend: "Harcama",
        verdict: "Sonuç",
      },
      notMeasured: "—",
      budgetStopped: (count: number) => `Bütçe nedeniyle duran: ${count}`,
      noProvider: (count: number) => `Sağlayıcısı olmayan: ${count}`,
    },
    coreBlocks: {
      title: "Çekirdek bloklar",
      description:
        "Her sohbetin başına eklenen kısa bloklar. 'self' Friday'yi anlatır ve yalnızca belgelerden otomatik derlenir; diğerlerini sen yazarsın ya da onayladığın öneriler günceller.",
      loadFailed: "Çekirdek bloklar yüklenemedi.",
      label: {
        self: "self — Friday kim",
        developer: "developer — seni anlatır",
        current_focus: "current_focus — şu anki odak",
        active_projects: "active_projects — etkin projeler",
        preferences: "preferences — tercihler",
      } satisfies Record<CoreBlockLabel, string>,
      writer: {
        owner: "sen",
        assembler: "otomatik derleyici",
        approved_proposal: "onaylanan öneri",
      } satisfies Record<CoreBlockWriterKind, string>,
      empty: "Boş",
      version: (version: number) => `Sürüm ${version}`,
      updatedBy: (writer: string, when: string) => `${writer} · ${when}`,
      chars: (used: number, budget: number) => `${used} / ${budget} karakter`,
      overBudget: "Karakter sınırı aşıldı.",
      readOnly: "Salt okunur: bu blok yalnızca belgelerden derlenir.",
      sources: "Kaynak satırları",
      sourcesFailed: "Kaynak satırları yüklenemedi.",
      anchorGroup: {
        identity: "Kimlik",
        rule: "Kural",
        adr: "ADR",
        phase: "Aşama",
      } satisfies Record<SelfAnchorGroup, string>,
      edit: "Düzenle",
      save: "Kaydet",
      cancel: "Vazgeç",
      busy: "Kaydediliyor…",
      saveFailed: "Blok kaydedilemedi.",
      private: "Özel (sohbete eklenmez)",
      history: "Sürüm geçmişi",
      hideHistory: "Geçmişi gizle",
      historyFailed: "Sürüm geçmişi yüklenemedi.",
      noHistory: "Henüz sürüm yok.",
      current: "güncel",
      rollback: "Bu sürüme dön",
      rollbackTitle: (version: number) => `Sürüm ${version} geri yüklensin mi?`,
      rollbackDescription: "Bu, eski içerikle yeni bir sürüm oluşturur; geçmiş silinmez.",
      rollbackFailed: "Geri alma yapılamadı.",
    },
    sessions: {
      title: "Oturumlar",
      description:
        "Claude Code oturumların (kancalardan) ve bu çalışma alanındaki harness işleri. Oturum bilgileri temizlenmiş, kısa özetlerdir.",
      loadFailed: "Oturumlar yüklenemedi.",
      empty: "Kayıtlı oturum yok. Claude Code kancalarını kurmak için docs/runbooks/claude-code-hooks.md.",
      status: {
        running: "Çalışıyor",
        waiting_for_owner: "Seni bekliyor",
        stopped: "Bitti",
        stale: "Sessiz (24 saattir olay yok)",
      } satisfies Record<CodingSessionStatus, string>,
      lastEvent: (event: string, when: string) => `${event} · ${when}`,
      events: (count: number) => `${count} olay`,
      notification: "Son bildirim (araç metni)",
      harness: "Harness işleri",
      harnessEmpty: "Bu çalışma alanında harness işi yok.",
      harnessFailed: "Harness işleri yüklenemedi.",
      harnessAll: "Harness konsolunu aç",
    },
  },
  knowledge: {
    sourceType: {
      pasted_text: "Metin yapıştır",
      file_upload: "Dosya yükle",
      url: "URL'den",
    } satisfies Record<KnowledgeSourceType, string>,
    sensitivity: {
      normal: "Normal",
      private: "Özel",
    } satisfies Record<KnowledgeSensitivity, string>,
    // Phase 22 D9: a document's text into the knowledge base.
    save: {
      title: "Bilgi tabanına ekle",
      description: (name: string) =>
        `“${name}” belgesinin metni ayrı bir kopya olarak saklanır. Eki silmek bu kopyayı silmez.`,
      titleLabel: "Başlık",
      titleRequired: "Bir başlık yaz.",
      choice: "Gizlilik",
      hint: {
        private: "Saklanır, ama yanıtlarda kullanılmaz ve modellere gönderilmez.",
        normal: "Yanıtlarda kullanılabilir. Metni bulut modellerine gidebilir.",
      } satisfies Record<KnowledgeSensitivity, string>,
      confirmCloud: "Bu metnin bulut modellerine gidebileceğini onaylıyorum.",
      confirmRequired: "Devam etmek için bulut onayını işaretle ya da “Özel” seç.",
      verbatim: "Metin olduğu gibi saklanır; parola ve anahtar temizlenmez.",
      truncated: "Belge uzun olduğu için yalnızca baş kısmı var; sonu bu kayıtta da eksik olacak.",
      submit: "Ekle",
      saving: "Ekleniyor…",
      failed: "Belge bilgi tabanına eklenemedi.",
      saved: "Bilgi tabanına eklendi.",
      open: "Belgeyi aç",
      close: "Kapat",
    },
    // The knowledge page's own form, with a PDF chosen.
    pdf: {
      next: "Devam",
      reading: "PDF okunuyor…",
      hint: (days: number) =>
        `Bilgi tabanına PDF'in yalnızca metni eklenir; başlığı ve gizliliği sonraki adımda onaylarsın. Yüklediğin PDF, vazgeçsen de çöp kutusuna taşınır: okunan metni orada ${days} gün kalır, sonra kalıcı olarak silinir.`,
      stored: "PDF'in metni bilgi tabanına eklendi.",
      noText: "Bu PDF'te okunabilir metin yok (taranmış olabilir).",
    },
  },
  task: {
    priority: {
      low: "Düşük",
      normal: "Normal",
      high: "Yüksek",
    } satisfies Record<TaskPriority, string>,
    // Phase 17 D9: a task proposed over MCP and approved on the web.
    sourceMcp: "Claude Code önerdi",
  },
  token: {
    kind: {
      cli: "CLI",
      openai: "OpenAI uyumlu istemci",
      hook: "Claude Code kancası",
      mcp: "MCP istemcisi (Claude Code / Codex)",
    } satisfies Record<PatKind, string>,
    kindHint: {
      cli: "Friday komut satırı (friday CLI) için.",
      openai:
        "Open WebUI gibi OpenAI uyumlu istemciler için: yalnızca sohbet, araç ve onay yok. CLI uç noktalarında çalışmaz.",
      hook: "friday-hook için (Claude Code oturum olayları): yalnızca olay gönderir, hiçbir şey okuyamaz. Yalnızca kişisel çalışma alanına bağlanır; token'ı macOS Anahtar Zinciri'ne kaydet.",
      mcp: "Friday'in MCP uç noktası için (Claude Code, Codex): görevleri, bildirimleri ve bekleyen onayları okur, yalnızca onay kartı önerebilir; hiçbir kararı veremez. Yalnızca kişisel çalışma alanına bağlanır, en fazla 90 gün geçerlidir.",
    } satisfies Record<PatKind, string>,
    // Phase 17 D9: the `mcp` token's optional personal scope.
    scope: {
      firm: "Temel",
      personal: "Kişisel veri",
      personalLabel: "Kişisel verilere erişim (hafıza ve geçmiş sohbet araması)",
      personalWarning:
        "Dikkat: bu kutuyu işaretlersen hafızandaki kayıtlar ve geçmiş sohbetlerinden parçalar dışarıdaki bir modele (Claude Code, Codex ve onların sağlayıcısı) gönderilebilir. Yalnızca gerçekten gerekiyorsa işaretle; istediğin zaman token'ı iptal edebilirsin.",
      personalBadge: "Kişisel veri erişimi",
    },
    mcpExpiryHint: "MCP token'ları en fazla 90 gün geçerlidir.",
  },
  // Settings → "Bağlantılar" (Phase 5 branch 9).
  connectors: {
    title: "Bağlantılar",
    description:
      "Friday'nin bu çalışma alanında okuyabildiği ve (her seferinde onayınla) yazabildiği dış sistemler. Bağlantı açmak hiçbir aracı kendiliğinden çalıştırmaz: her araç önce şema doğrulamasından (pin) geçer.",
    loadFailed: "Bağlantılar yüklenemedi.",
    empty: "Bu çalışma alanı türü için tanımlı bağlantı yok.",
    kind: { mcp: "MCP sunucusu", native: "Yerel köprü" } as Record<string, string>,
    dataClass: {
      firm: "Firma verisi",
      personal: "Kişisel veri (yalnızca izin verdiğin modeller)",
    } as Record<string, string>,
    blocked: "Engelli — bu sürümde açılamaz",
    notBindable: "Bu çalışma alanı türünde açılamaz",
    enabled: "Açık",
    disabled: "Kapalı",
    enable: "Aç",
    disable: "Kapat",
    enableTitle: (name: string) => `${name} bağlantısı açılsın mı?`,
    enableDescription: (name: string, personal: boolean) =>
      `${name} bu çalışma alanında açılır. Araçlar şema doğrulaması (pin) geçene kadar kapalı kalır; okumalar denetim kaydına yazılır, her yazma ayrı bir onay ister.` +
      (personal
        ? " Bu kişisel veri içerir: okumalar yalnızca web uygulamasından ve yalnızca kişisel veriye izin verdiğin modellerle yapılır; beyni bağladıysan okunanlar buluttaki modele gider."
        : ""),
    disableTitle: (name: string) => `${name} bağlantısı kapatılsın mı?`,
    disableDescription: (name: string) =>
      `${name} bu çalışma alanında kapatılır: Friday artık okuma yapmaz; bekleyen yazma onayları çalıştırılmadan başarısız olur.`,
    busy: "Kaydediliyor…",
    toggleFailed: "Bağlantı güncellenemedi.",
    tools: "Araçlar",
    toolKind: { read: "Okuma", write: "Yazma (onaylı)" } as Record<string, string>,
    health: "Sağlık",
    neverChecked: "Henüz kontrol edilmedi.",
    checkedAt: (when: string) => `Son kontrol: ${when}`,
    server: (name: string, version: string) => `Sunucu: ${name}${version ? ` ${version}` : ""}`,
    protocol: (version: string) => `Protokol: ${version}`,
    healthError: (code: string) => `Son kontrol hatası: ${code}`,
    pinNote:
      "Şeması değişen ya da sunucudan kaybolan bir araç, yeni bir manifest commit'i gelene kadar kapalı kalır.",
    recentReads: "Son okumalar",
    recentReadsHint:
      "Denetim kaydından: araç, sonuç, boyut ve süre. Okunan içerik ve argümanlar burada gösterilmez.",
    recentReadsEmpty: "Henüz okuma yok.",
    recentReadsFailed: "Son okumalar yüklenemedi.",
    readOutcome: {
      ok: "Başarılı",
      channel_forbidden: "Bu kanaldan izin yok",
      not_available: "Araç kapalı",
      invalid_arguments: "Geçersiz argüman",
      out_of_scope: "Çalışma alanı dışında",
      tool_error: "Sunucu hata döndü",
      timeout: "Zaman aşımı",
      transport_error: "Bağlantı hatası",
      protocol_error: "Protokol hatası",
      pin_mismatch: "Şema değişti",
      not_configured: "Yapılandırılmamış",
      reconnect_required: "Yeniden bağlanma gerekli",
    } as Record<string, string>,
    columns: {
      when: "Zaman",
      tool: "Araç",
      outcome: "Sonuç",
      size: "Boyut",
      duration: "Süre",
      channel: "Kanal",
    },
    truncated: "kırpıldı",
    personalRead: "kişisel",
    chars: (n: number) => `${n} karakter`,
    ms: (n: number) => `${n} ms`,
    // ConnectorWriteExecution.ErrorType (backend connectors/models.py).
    writeError: {
      connector_changed:
        "Bağlantı ya da araç onaydan sonra değişti; hiçbir şey gönderilmedi.",
      pin_mismatch: "Aracın şeması değişti; hiçbir şey gönderilmedi.",
      not_configured: "Bağlantı sunucuda yapılandırılmamış; hiçbir şey gönderilmedi.",
      timeout: "Zaman aşımı: gönderildi mi bilinmiyor. Yeniden gönderilmez.",
      transport_error: "Bağlantı hatası.",
      protocol_error: "Sunucu beklenmeyen bir yanıt verdi.",
      tool_error: "Dış sistem isteği reddetti.",
      target_missing: "Hedef (ör. cihaz) artık yok; hiçbir şey gönderilmedi.",
      worker_lost:
        "Çalışan süreç gönderim sırasında kayboldu: gönderildi mi bilinmiyor. Yeniden gönderilmez.",
      head_moved: "Dalın ucu onaylanan commit'ten ilerledi; hiçbir şey gönderilmedi.",
      rate_limited: "Servisin istek sınırına takıldı; hiçbir şey gönderilmedi.",
      unknown: "Beklenmeyen hata: gönderildi mi bilinmiyor. Yeniden gönderilmez.",
    } as Record<string, string>,
    unknownOutcomeNote:
      "Sonuç bilinmiyor: Friday bu isteği asla yeniden göndermez. Dış sistemde gerçekten olup olmadığını kendin kontrol et.",
  },
  // Firma → "Deploy hedefleri" (Phase 5 branch 9).
  deploys: {
    title: "Deploy hedefleri",
    description:
      "Friday'nin yalnızca senin ayrı onayınla, birleştirilmiş commit'leri dağıtabildiği sunucular. Friday kendi deposunu asla dağıtmaz.",
    loadFailed: "Deploy hedefleri yüklenemedi.",
    empty: "Henüz deploy hedefi yok.",
    emptyHint:
      "Yeni bir hedef kapalı olarak oluşturulur: önce durum kontrolü çalıştır, sonra etkinleştir.",
    newTarget: "Yeni hedef",
    enabled: "Etkin",
    disabled: "Kapalı",
    enable: "Etkinleştir",
    disable: "Devre dışı bırak",
    enableTitle: (name: string) => `${name} hedefi etkinleştirilsin mi?`,
    enableDescription:
      "Etkin bir hedefe deploy istenebilir; her deploy yine ayrı bir onay ister.",
    disableTitle: (name: string) => `${name} hedefi devre dışı bırakılsın mı?`,
    disableDescription: "Devre dışı bir hedefe deploy istenemez; çalışan bir deploy etkilenmez.",
    toggleFailed: "Hedef güncellenemedi.",
    liveSha: "Canlı commit",
    liveUnknown: "Bilinmiyor — durum kontrolü çalıştır",
    lastStatus: (when: string) => `Son durum kontrolü: ${when}`,
    lastStatusError: (code: string) => `Son durum kontrolü hatası: ${code}`,
    refreshStatus: "Durum kontrolü",
    refreshQueued: "Durum kontrolü sıraya alındı.",
    refreshFailed: "Durum kontrolü başlatılamadı.",
    branch: "İzlenen dal",
    destination: "SSH",
    app: "Uygulama",
    repo: "Depo",
    health: "Sağlık",
    healthWindow: (seconds: number) => `${seconds} sn içinde`,
    requireCi: "Başarılı CI şart",
    autoRollback: "Otomatik geri alma",
    yes: "evet",
    no: "hayır",
    busyTarget: "Bu hedefte bir deploy sürüyor.",
    deploy: "Deploy",
    runs: "Çalıştırmalar",
    runsEmpty: "Henüz çalıştırma yok.",
    runsFailed: "Çalıştırmalar yüklenemedi.",
    openRun: "Ayrıntı",
    backToTargets: "Deploy hedefleri",
    runFailed: "Bu çalıştırma yüklenemedi.",
    runTitle: (target: string, sha: string) => `${target} · ${sha}`,
    sha: "Commit",
    previousSha: "Önceki commit",
    rollbackSha: "Geri alma commit'i",
    startedAt: "Dağıtım başladı",
    finishedAt: "Bitti",
    errorCode: "Neden",
    healthChecks: "Sağlık kontrolleri",
    healthCheckPass: "geçti",
    healthCheckFail: "başarısız",
    healthPlan: (checks: number, window: number, fail: number) =>
      `${window} sn içinde ${checks} kontrol; art arda ${fail} başarısızlık başarısız sayılır.`,
    approval: "Onay isteği",
    output: "Adım günlüğü",
    showOutput: "Uzak sunucu çıktısını göster",
    hideOutput: "Uzak sunucu çıktısını gizle",
    outputWarning:
      "Bu, uzak sunucudaki betiğin kendi çıktısıdır (kısaltılmış, gizli bilgiler ayıklanmış) ve güvenilmeyen veri olarak ele alınmalıdır. Durum ve neden alanları Friday'nin kendi kaydıdır.",
    noOutput: "Çıktı yok.",
    cancel: "İptal et",
    cancelTitle: "Bu deploy iptal edilsin mi?",
    cancelDescription:
      "Deploy komutu henüz gönderilmediyse çalıştırma iptal edilir ve hedefe dokunulmaz. Komut gönderildiyse iptal reddedilir.",
    cancelConfirm: "Evet, iptal et",
    cancelBusy: "İptal ediliyor…",
    cancelFailed: "Deploy iptal edilemedi.",
    // The "Deploy" dialog.
    dialog: {
      title: (target: string) => `${target} için deploy iste`,
      description:
        "Bu bir onay isteği oluşturur; deploy ancak Onaylar sayfasında ayrıca karar verdiğinde çalışır.",
      shaLabel: "Commit SHA",
      shaHint: (branch: string) =>
        `“${branch}” dalındaki birleştirilmiş bir commit (7–40 onaltılık karakter).`,
      prefilled: (branch: string) => `“${branch}” dalının ucu GitHub'dan dolduruldu.`,
      manual: "GitHub bağlı değil ya da okunamadı: SHA'yı kendin yaz; CI durumu bilinmiyor.",
      loadingHead: "Dal ucu okunuyor…",
      commitTitle: "Commit başlığı (depodan gelen metin)",
      ciRequired: "Bu hedef başarılı CI ister; CI başarılı değilse istek reddedilir.",
      shaInvalid: "Geçerli bir commit SHA'sı gir (7–40 onaltılık karakter).",
      shaIsLive: "Bu commit zaten canlıda.",
      submit: "Devam et",
      confirmTitle: "Deploy isteği oluşturulsun mu?",
      confirmDescription: (sha: string, target: string) =>
        `${target} hedefine “${sha}” için bir deploy onay isteği oluşturulur. Hiçbir şey hemen dağıtılmaz.`,
      confirm: "Onay isteği oluştur",
      busy: "Oluşturuluyor…",
      failed: "Deploy isteği oluşturulamadı.",
      created: "Deploy onay isteği oluşturuldu.",
      openApproval: "Onaylar sayfasında karar ver",
    },
    // The target form.
    form: {
      title: "Yeni deploy hedefi",
      name: "Ad",
      environment: "Ortam",
      sshHost: "SSH sunucusu",
      sshPort: "SSH portu",
      sshUser: "SSH kullanıcısı",
      hostKey: "Sunucu açık anahtarı (known_hosts satırı)",
      hostKeyHint: "Sabitlenir: ilk bağlantıda güvenme yoktur.",
      remoteApp: "Uzak uygulama adı",
      repo: "Depo git adresi",
      branch: "İzlenen dal",
      healthUrl: "Sağlık adresi (isteğe bağlı)",
      healthTimeout: "Sağlık penceresi (saniye)",
      requireCi: "Başarılı CI şart",
      autoRollback: "Sağlık başarısız olursa önceki commit'e otomatik geri al",
      submit: "Hedefi oluştur",
      busy: "Oluşturuluyor…",
      failed: "Hedef oluşturulamadı.",
      createdDisabled: "Hedef kapalı olarak oluşturuldu. Önce durum kontrolü çalıştır.",
    },
    // A finished run's banner, per state (a degraded deploy must never look clean).
    banner: {
      succeeded: "Deploy başarılı: yeni commit canlıda ve sağlık kontrolünü geçti.",
      succeeded_degraded:
        "Kısmen başarılı — temiz değil: uygulama ayakta ama sağlık adresi (health_url) kontrolü başarısız oldu. Uygulamayı kontrol et.",
      rolled_back: (sha: string) =>
        `Geri alındı: sağlık kontrolü başarısız oldu ve Friday hedefi önceki commit'e (“${sha}”) döndürdü. Yeni commit canlıda DEĞİL.`,
      rollback_failed:
        "Geri alma BAŞARISIZ: sağlık kontrolü başarısız oldu ve önceki commit'e dönülemedi. Hedef bozuk durumda olabilir — hemen elle kontrol et, ardından durum kontrolü çalıştır.",
      health_failed:
        "Sağlık kontrolü başarısız: yeni commit canlıda ama sağlıklı görünmüyor. Otomatik geri alma kapalı; hiçbir şey geri alınmadı. Geri dönmek için yeni bir deploy isteği gerekir.",
      unknown_outcome:
        "Sonuç bilinmiyor: çalıştırıcıyla bağlantı dağıtım sırasında koptu. Friday hiçbir şeyi yeniden göndermez; hedefin gerçek durumunu görmek için durum kontrolü çalıştır.",
      failed: "Deploy yapılmadı: çalıştırıcı deploy komutundan önce durdu. Hedef değişmedi.",
      refused: "Deploy reddedildi: onay anında hedefe hiç dokunulmadı.",
      cancelled: "Deploy iptal edildi; hedefe dokunulmadı.",
      active: "Deploy sürüyor…",
      runnerOffline:
        "Çalıştırıcı (Mac) çevrimdışıysa deploy, çalıştırıcı geri gelene kadar bekler.",
    },
    // DeployRun.ErrorCode (backend deploys/models.py).
    errorCodes: {
      target_busy: "Hedefte başka bir deploy sürüyor.",
      target_changed: "Hedefin yapılandırması onaydan sonra değişti.",
      target_disabled: "Hedef devre dışı.",
      self_repo_unconfigured: "Kendi-depo koruması yapılandırılmamış.",
      ssh_key_missing: "Çalıştırıcıda SSH anahtarı yok.",
      ssh_failed: "SSH bağlantısı kurulamadı.",
      status_failed: "Durum komutu başarısız.",
      status_unparseable: "Durum çıktısı okunamadı.",
      repo_mismatch: "Uzak sunucudaki depo hedefle eşleşmiyor.",
      self_repo: "Friday'nin kendi deposu dağıtılamaz.",
      target_drifted: "Canlı commit beklenenden farklı (sapma); hiçbir şey dağıtılmadı.",
      deploy_refused: "Uzak sunucu deploy'u reddetti.",
      remote_busy: "Uzak sunucu meşgul.",
      remote_unavailable: "Uzak sunucuya ulaşılamadı.",
      build_failed: "Derleme başarısız.",
      deploy_command_failed: "Deploy komutu başarısız.",
      health_url_failed: "Sağlık adresi kontrolü başarısız.",
      health_checks_failed: "Sağlık kontrolleri art arda başarısız.",
      health_window_elapsed: "Sağlık penceresi art arda iki başarılı kontrol olmadan doldu.",
      rollback_command_failed: "Geri alma komutu başarısız.",
      rollback_outcome_unknown: "Geri almanın sonucu bilinmiyor.",
      rollback_health_failed: "Geri alma sonrası sağlık kontrolü başarısız.",
      runner_lost: "Çalıştırıcı çalışma sırasında kayboldu.",
      unexpected_error: "Beklenmeyen hata.",
    } as Record<string, string>,
  },
  // Harness implementation detail: "PR aç" + PR/CI panel (Phase 5 branch 9).
  pullRequest: {
    title: "Pull request",
    loadFailed: "PR durumu yüklenemedi.",
    open: "PR aç",
    branches: (head: string, base: string) => `${head} → ${base}`,
    notReady: "PR yalnızca başarıyla tamamlanıp dalı gönderilmiş işler için açılabilir.",
    dialogTitle: "PR açma isteği oluşturulsun mu?",
    dialogDescription:
      "Bu bir onay isteği oluşturur; PR ancak Onaylar sayfasında ayrıca karar verdiğinde GitHub'da açılır. Friday PR'ı birleştirmez.",
    titleLabel: "PR başlığı",
    titleHint: "Boş bırakırsan işin hedefinin ilk satırı kullanılır.",
    confirm: "Onay isteği oluştur",
    busy: "Oluşturuluyor…",
    failed: "PR isteği oluşturulamadı.",
    request: "PR onay isteği",
    decide: "Onaylar sayfasında karar ver",
    viewRequest: "Onay isteğini gör",
    opened: (number: number | null) => (number ? `PR #${number} açıldı` : "PR açıldı"),
    openOnGithub: "GitHub'da aç",
    ci: "CI",
    ciUnavailable: "CI durumu okunamadı",
    noCi: "CI durumu yok (GitHub bağlı değil ya da iş henüz tamamlanmadı).",
  },
  // Phase 11 D11/D12/D15 (branch 5): the /voice "Canlı ses (Mac)" panel.
  liveVoice: {
    heading: "Canlı ses (Mac)",
    intro:
      "Sürekli dinleme (\"Hey Friday\") yalnızca Mac'te seçilir. Sunucu yalnızca hayır diyebilir: ölçülmüş bir yanlış uyanma değerlendirmesi geçmeden izin vermez.",
    loading: "Canlı ses durumu yükleniyor…",
    loadError: "Canlı ses durumu okunamadı.",
    permitted: "Sürekli dinleme izinli",
    notPermitted: "Sürekli dinleme izinli değil — yalnızca kısayol tuşu",
    settingOff: "Sunucu ayarı kapalı (VOICE_LIVE_ALWAYS_ON_ENABLED).",
    budgets: (far: string, frr: string, hours: string) =>
      `Bütçe: saatte en fazla ${far} yanlış uyanma (en az ${hours} saat ev sesi), en fazla %${Math.round(Number(frr) * 100)} kaçırma.`,
    noModels: "Henüz kayıtlı değerlendirme yok (manage.py voice_wake_eval record).",
    model: (sha: string) => `Model ${sha.slice(0, 12)}…`,
    measuredAt: (threshold: string, refractory: number) =>
      `eşik ${threshold}, bekleme ${refractory} ms`,
    household: (hours: string, far: string) => `Ev sesi: ${hours} saat, saatte ${far} yanlış uyanma`,
    positives: (count: number, frr: string) =>
      `Pozitifler: ${count} kayıt, %${Math.round(Number(frr) * 100)} kaçırma`,
    reasons: {
      disabled: "sunucu ayarı kapalı",
      no_household_eval: "24 saatlik ev sesi değerlendirmesi yok",
      far_above_budget: "yanlış uyanma oranı bütçenin üstünde",
      no_positive_eval: "pozitif kayıt değerlendirmesi yok",
      frr_above_budget: "kaçırma oranı bütçenin üstünde",
      model_mismatch: "Mac'teki model ölçülen model değil",
      threshold_mismatch: "ölçüm başka bir eşikte yapılmış",
      storm_muted: "fırtına susturması etkin",
    } as Record<string, string>,
    noNodes: "Eşleşmiş Mac düğümü yok.",
    stormBanner: (name: string) =>
      `${name}: canlı ses susturuldu — dakikada çok fazla konuşma isteği geldi (uyanma fırtınası).`,
    stormSince: (when: string) => `Susturma zamanı: ${when}`,
    release: "Susturmayı kaldır",
    releasing: "Kaldırılıyor…",
    releaseError: "Susturma kaldırılamadı.",
    notMuted: (name: string) => `${name}: canlı ses açık`,
    conversationsHeading: "Son canlı ses konuşmaları",
    noConversations: "Henüz canlı ses konuşması yok.",
  },
  // Phase 9 D11 (branch 7): the /devices "Mac düğümleri" section and the
  // node detail page. Capability availability is read-only text: policy
  // lives on the Mac (ADR-013 decision 5).
  nodes: {
    heading: "Mac düğümleri",
    intro:
      "Friday Node, Mac'indeki Claude Code / Codex oturumlarını, git durumunu ve öndeki uygulamayı yalnızca okur. İzinler Mac'te verilir; buradan değiştirilemez.",
    loadFailed: "Mac düğümleri yüklenemedi.",
    empty: "Henüz eşleştirilmiş Mac düğümü yok.",
    // Phase 13 D4/D5: the overview table above the node cards.
    overview: {
      caption: "Düğümlere genel bakış",
      name: "Ad",
      status: "Durum",
      room: "Oda",
      role: "Rol",
      platform: "Platform",
      can: "Yapabildikleri",
      noRoom: "—",
      canCounts: (reads: number, actions: number) => `${reads} okuma · ${actions} eylem`,
    },
    pairPin: "Mac eşleştir",
    pairStrong: "Ağ dışı Mac için güçlü kod",
    pairFailed: "Düğüm eşleştirme kodu üretilemedi.",
    pairKillSwitch: "Acil durdurma açıkken yeni düğüm eşleştirilemez.",
    codeTitlePin: "Mac eşleştirme PIN'i",
    codeTitleStrong: "Güçlü Mac eşleştirme kodu",
    codeHint: (until: string, pin: boolean) =>
      `Mac'teki Friday Node uygulamasında "Eşleştir" ekranına gir. Tek kullanımlık; ${until} tarihine kadar geçerli.${
        pin ? " Yalnızca yerel ağdan." : ""
      } Bu kod bir daha gösterilmez.`,
    copy: "Kopyala",
    copied: "Kopyalandı",
    done: "Tamam",
    statuses: {
      connected: "Bağlı",
      disconnected: "Bağlı değil",
      kill_switch: "Acil durdurma",
      revoked: "İptal edildi",
      credential_expiring: "Kimlik bilgisi yenilenmeli",
      never_paired: "Eşleştirilmedi",
    } as Record<string, string>,
    lastHeartbeat: "Son sinyal",
    never: "hiç",
    paired: "Eşleştirildi",
    credentialAge: (days: number) => `Kimlik bilgisi ${days} günlük`,
    credentialExpires: "Kimlik bilgisi sona eriyor",
    version: "Sürüm",
    spool: (count: number) => `Kuyrukta ${count} olay`,
    catalogue: (hash: string, invocable: number, advertised: number) =>
      `Katalog ${hash || "—"} · ${invocable}/${advertised} yetenek kullanılabilir`,
    capabilities: "Yetenekler",
    capabilitiesNone: "Düğüm henüz yetenek bildirmedi.",
    capabilityInvocable: "Kullanılabilir",
    // `not_invocable` reasons (D7) and availability, as read-only text.
    capabilityReasons: {
      not_granted: "Mac'te izin verilmedi",
      unsupported: "Bu Mac'te desteklenmiyor",
      unknown_capability: "Sunucu bu yeteneği tanımıyor",
      protocol_v1: "Bu bağlantı sürümünde kullanılamaz",
      class_not_read: "Bu aşamada yalnızca okuma yetenekleri kullanılır",
      class_mismatch: "Sınıf sunucuyla uyuşmuyor",
      version_mismatch: "Sürüm sunucuyla uyuşmuyor",
      args_schema_mismatch: "Argüman şeması sunucuyla uyuşmuyor",
      result_schema_mismatch: "Sonuç şeması sunucuyla uyuşmuyor",
    } as Record<string, string>,
    capabilityUnavailable: "Kullanılamıyor",
    capabilityClasses: {
      read: "okuma",
      confirm: "onaylı",
      gated: "onay kapılı",
    } as Record<string, string>,
    policyNote: "İzinleri yalnızca Mac'teki uygulamadan (Touch ID ile) değiştirebilirsin.",
    invocations: "Çağrı kaydı",
    revoke: "İptal et",
    revokeTitle: "Bu Mac düğümü iptal edilsin mi?",
    revokeBody: (name: string) =>
      `“${name}” düğümünün bağlantısı hemen kesilir ve kimlik bilgisi bir daha kabul edilmez. Yeniden kullanmak için Mac uygulamasını yeniden eşleştirmen gerekir; bu işlem geri alınamaz.`,
    revokeConfirm: "Evet, düğümü iptal et",
    revoking: "İptal ediliyor…",
    revokeFailed: "Düğüm iptal edilemedi.",
    killSwitch: "Acil durdurma",
    killSwitchOn: (since: string) => `Açık (${since}) — tüm Mac düğümlerinin bağlantısı kesik.`,
    killSwitchOff: "Kapalı — düğümler bağlanabilir.",
    killSwitchEngage: "Acil durdurmayı aç",
    killSwitchRelease: "Acil durdurmayı kapat",
    killSwitchEngageTitle: "Acil durdurma açılsın mı?",
    killSwitchEngageBody:
      "Tüm Mac düğümlerinin bağlantısı 2 saniye içinde kesilir, yeni bağlantı ve eşleştirme reddedilir. Kapatınca düğümler yeniden eşleştirme gerekmeden döner.",
    killSwitchEngageConfirm: "Evet, aç",
    killSwitchReleaseTitle: "Acil durdurma kapatılsın mı?",
    killSwitchReleaseBody:
      "Mac düğümleri yeniden bağlanabilir ve okuma yapabilir. İptal edilmiş düğümler iptal edilmiş kalır.",
    killSwitchReleaseConfirm: "Evet, kapat",
    killSwitchBusy: "Uygulanıyor…",
    killSwitchFailed: "Acil durdurma değiştirilemedi.",
    detailBack: "Cihazlara dön",
    detailLoadFailed: "Düğüm yüklenemedi.",
    logHeading: "Çağrı kaydı",
    logIntro:
      "Friday'in bu Mac'ten yaptığı son okumalar: yetenek, durum, süre ve özet değerleri. İçerik hiçbir zaman saklanmaz.",
    logEmpty: "Henüz çağrı yok.",
    logFailed: "Çağrı kaydı yüklenemedi.",
    logMore: "Daha eski çağrılar",
    logColumns: {
      when: "Zaman",
      capability: "Yetenek",
      status: "Durum",
      workspace: "Çalışma alanı",
      duration: "Süre",
      args: "Argüman özeti",
      output: "Çıktı",
    },
    logOutput: (bytes: number, truncated: boolean) =>
      `${bytes} bayt${truncated ? " (kesildi)" : ""}`,
    logDropped: (count: number) => `${count} eşleşmeyen satır atıldı`,
    logStatuses: {
      ok: "tamam",
      refused: "Mac reddetti",
      error: "hata",
      timeout: "zaman aşımı",
      node_disconnected: "bağlantı koptu",
      server_refused: "sunucu reddetti",
      node_offline: "Mac'e ulaşılamadı",
      busy: "meşgul",
      bus_unavailable: "veri yolu yok",
      failed: "başarısız",
      denied: "reddedildi",
      confirm_timeout: "onay zaman aşımı",
      stale_dispatch: "eskimiş gönderim",
    } as Record<string, string>,
    durationMs: (ms: number) => `${ms} ms`,
  },
} as const;
