# Friday → Jarvis planı: uyanan, konuşan, iş bitiren asistan

Durum: **Kabul edildi** (2026-12-23: "Evet, başla"; §F karar 1 ve 2 önerildiği
gibi alındı, 3–6 sırası gelince sorulacak. İş tanımı:
`docs/prompts/phase-23-awakening/brief.md`). Sahibin isteği (2026-12-23: "Gerçekten Tony Stark'ın
yapay zeka asistanı Jarvis veya Friday gibi olsun … planı bana getir, sonra
kodlama aşamasına geçeriz"). Sonraki aşamalar da kendi brief'leriyle başlar.
Girdiler: 2026-12-23 canlı envanteri, bu Mac'te yapılan ölçümler (§B),
benzer projeler (§C), CLAUDE.md, ADR-001..028, `docs/VISION_FRIDAY_2.md`,
`2026-12-friday-v2-plan.md`. Bu plan onların yerine geçmez; Phase 23–28'i ekler.

## Yönetici özeti

- **Asıl sorun eksik özellik değil.** Friday'in 22 aşamalık kodu var ama canlıda
  sıfır sohbet, sıfır hafıza var; çalışan bir yapay zeka modeli yok, sesi kapalı,
  Mac uygulaması bağlı değil, hiçbir hesap bağlı değil. Üstüne özellik eklemek
  bunu değiştirmez. Bu yüzden ilk aşama **Uyanış**.
- **Jarvis'i Jarvis yapan beş şey** Friday'de ya yok ya yarım: (1) kişiliği olan
  akıcı konuşma, (2) bir cümleyle verilen işi birkaç adımda bitirmek, (3) sorulmadan
  ama doğru anda konuşmak, (4) ekranda ne olduğunu görmek, (5) küçük işleri kart
  açmadan yapmak.
- **Yeni fırsat:** macOS 27'nin içinde ücretsiz, Mac'te çalışan bir model var.
  Denedim: Türkçe konuşuyor, ekran görüntüsü okuyor, araç çağırıyor, ısındıktan
  sonra yaklaşık 0,6 saniyede yanıt veriyor. Ama sıradan cümleleri bazen
  reddediyor ve niyeti yanlış anlıyor. **Yardımcı olur, ana beyin olamaz.**
  *(Not, 2026-12-24: ölçüldü, hiçbir iş için yeterli değil; kodu birleştirilmedi. Küçük işleri de aynı kurallarla bulut satırı yapar. ADR-023.)*
- **Öneri:** ana beyin bulutta (aylık üst sınırla), ekran görüntüleri ve küçük
  işler Mac'te.
  *(Not, 2026-12-24: küçük işler de şimdilik bulutta; Mac'teki model ölçümü geçemedi. Ekran görüntüleri için karar Phase 27'de.)*
- **Sıra:** 23 Uyanış → 24 Konuşma → 25 İş bitirme → 26 Kendiliğinden konuşma →
  27 Görme → 28 Eller. Her aşamanın sonunda günlük hayatta kullanılan bir şey olur.
- **Sahipten altı karar** gerekiyor (§F). Kodlamaya başlamak için ilk ikisi yeter.

## A. Jarvis neyi yapar, Friday bugün neyi yapar

| Jarvis yeteneği | Friday'de bugün | Boşluk | Aşama |
|---|---|---|---|
| Hep hazır | `make up-mac-server` sunucuyu ve web'i açıyor; ses sunucusu ve Mac uygulaması ayrı. Durum HUD'da ve `make preflight`'ta | Hepsini açan tek komut ve "sıradaki adım şu" diyen kurulum ekranı yok | 23 |
| Zeki | Bulut satırları kapalı, anahtar yok; yerel modeller silindi | Çalışan model yok | 23 |
| Sahibini tanır | Hafıza, öğrenme ve onay sistemi yazılmış; içi boş | Tanışma adımı yok | 23 |
| Karakteri var | `friday_system` üç cümlelik İngilizce bir tanım | Kişilik, hitap, mizah yok | 24 |
| Sesli sohbet | Uyandırma, araya girme, cümle cümle okuma kodu var; hiç canlı kullanılmadı | Çalışan ses, anında "bakıyorum" tepkisi, ekranda küçük pencere | 24 |
| "Şunu hallet" | Bir mesaj = bir niyet = en çok bir araç. Alt ajan yalnızca web okur | Adımları zincirleyen döngü yok | 25 |
| Arka planda çalışıp haber verir | Alt ajan özeti ve akışlar var | Genel iş takibi ve sesli "bitti" yok | 25 |
| Sorulmadan uyarır | Sabah brifingi ve bildirimler var; brifing sayfa açılınca okunuyor | Kendisi konuşamıyor, önem sırası ve rahatsız etme bütçesi yok | 26 |
| Ekranı görür | Yalnızca öndeki uygulama ve pencere listesi | Ekran içeriği yok | 27 |
| Mac'i kullanır | Uygulama aç, müzik, ses düzeyi, buton/yazı; hepsi onaylı | Küçük işler için bile kart gerekiyor | 24, 28 |
| Evi yönetir | Home Assistant kodu hazır, bağlı değil | Sahibin cihazı ve kurulumu gerekir | 28 |

## B. Bu Mac'te ölçülenler (2026-12-23, M3, 8 GB RAM, macOS 27.3)

Uydurma cümlelerle, tek seferlik küçük bir deneme. Kalite ölçümü değildir.

| Ne | Sonuç |
|---|---|
| Yerleşik model (`FoundationModels`) | Kullanılabilir, Türkçe listede, bağlam 8.192 token |
| Hız | İlk yanıt 3,5 sn (soğuk), sonrakiler 0,5–1,3 sn |
| Türkçe sohbet ve özet | Anlaşılır; bir özette "site" yerine "bina" dedi |
| Niyet sınıflama, 7 cümle | 2 doğru, 1 savunulabilir, 2 yanlış ("şarkıyı kıs" ve "dolar kuru" sohbet sanıldı), **2 yersiz güvenlik reddi** ("yarın annemi aramayı hatırlat", "kahveyi şekersiz içerim") |
| Araç çağırma | Takvim aracını doğru çağırdı; ama öğleden sonra sorulunca sabahki randevuyu da saydı |
| Ekran görüntüsü okuma, 2 görüntü | Biri tam doğru (sayfa adı ve sayı), biri yüzeysel; 2–3,5 sn |
| Konuşma tanıma | Yeni `SpeechTranscriber` Türkçe **bilmiyor**; `DictationTranscriber` `tr_TR` destekliyor, denenmedi |
| Türkçe sistem sesi | Yalnızca düşük kaliteli "Yelda" yüklü |
| Mac uygulamasının imza profili | **3 Aralık 2026'da dolmuş**; uygulama açılmayabilir |

İki sonuç: 8 GB bellek hem Docker'ı hem iyi bir yerel modeli taşımaz, bu yüzden ana
beyin yerel olamaz. İmza süresi çözülmeden de "hep hazır" sözü tutulamaz.

## C. Benzer projelerden alınacaklar

Hiçbiri bağımlılık olarak alınmıyor; fikirler Friday'in kurallarıyla yeniden yazılır.

| Kaynak | Alınacak fikir | Alınmayacak |
|---|---|---|
| [OpenClaw heartbeat](https://docs.openclaw.ai/gateway/heartbeat.md) | "Söyleyecek bir şey yoksa sus" sözleşmesi, etkin saatler | Modelin kendi görev dosyasını yazması |
| [OpenJarvis](https://github.com/open-jarvis/OpenJarvis) (Stanford, Apache 2.0) | Sesli günlük brifing, tek kurulum komutu, durum doktoru | Kendi çalışma zamanı |
| [nanoMuse](https://arxiv.org/html/2610.08699v1) (GPL-3.0; yalnızca makalesi) | Sahibin ayarladığı "rahatsız etme eşiği"; hassas adımın her seferinde onay istemesi | Kod; ekrana dokunan ajan (başarı oranı yayımlanmamış) |
| [awesome-proactive-agents](https://github.com/tao-hpu/awesome-proactive-agents) | Listenin aktardığı bulgu: önce haber verip anı kullanıcıya bırakmak (McFarlane 2002); kabul olasılığı eşiği (PRISM) | — |
| [speech-to-speech](https://github.com/huggingface/speech-to-speech) (Apache 2.0) | Parçalı akış, araya girme, yankı giderme | Mac varsayılanı 16 GB bellek istiyor |
| [mac-cua](https://github.com/hyprcat/mac-cua) (Apache 2.0) | İmleci ve odağı çalmadan arka planda uygulama kullanma | Genel "her şeyi tıkla" yetkisi |
| [screenpipe](https://github.com/screenpipe/screenpipe) (ticari lisans) | Olay olunca okuma, önce erişilebilirlik ağacı sonra OCR | Sürekli ekran kaydı; 0,5–3 GB bellek |
| PersonalJarvis (yeni adı Dodaios) | — | Artık kodlama ajanlarının üst katmanı; kişisel asistan değil |

## D. Aşamalar

Her dal bugünkü düzenle ilerler: ayrı dal, testler, bağımsız Sonnet
incelemesi, APPROVE olmadan birleşme yok. Büyüklükler dal sayısıdır.

### Phase 23 — Uyanış (6 dal)

**Sonuç:** Tek komutla açılan, yazınca gerçekten yanıt veren, sahibini tanıyan Friday.

| Dal | İçerik |
|---|---|
| `feat/p23-brain-setup` | Terminalde anahtarı gizli soran, `.env`'e yazan kurulum. İki model için iki fiyatlı sağlayıcı satırı ve **tüm amaçları kapsayan yeni bir aylık bütçe** ekler: bugünkü bütçeler sohbeti ve yönlendirmeyi kapsamıyor, fiyatsız satır da hiç durdurulmuyor. Yeni bir amaç bütçe dışında kalırsa test kırılır. İstekler yalnızca veriyi saklamayan sağlayıcılara gitsin diye gereken OpenRouter ayarı bağdaştırıcıya eklenir (bugün yok). Sınır dolunca durur ve söyler. Deneme çağrısı sahibin onayıyla yapılır |
| `feat/p23-start` | `make friday`: bugün çalışan düzeni (Docker ve web arayüzü) açar, ses sunucusu ve Mac uygulamasını ekler (`make up-mac-server` üzerine kurmak PIN eşleştirmesini kapatacaktı; brief D8), sağlığını bekler, sayfayı açar. `make friday-stop`. **Oturum açılışında otomatik başlatma yok** |
| `spike/p23-node-signing` → `feat/p23-node-signing` | Mac uygulamasını süresi dolan profilden kurtarmak: anahtarlık erişim grubu olmadan imzalanabiliyor mu? Anahtarın saklanma yeri değişirse ADR-013'e ek gerekir. Olmazsa ücretli Apple hesabı seçeneği sahibe sunulur |
| `feat/p23-setup-page` | `/kurulum`: beyin, ses, Mac, Google, brifing için canlı durum ve sıradaki tek adım. Mevcut preflight ve `core.probes` denetimlerini kullanır, yenisini yazmaz |
| `feat/p23-intro` | "Tanışalım": yaklaşık on soru (hitap, iş, düzen, sevdikleri, rahatsız edilmeyecek saatler). Yanıtlar normal hafıza önerisi olur, sahip onaylar |
| `feat/p23-apple-local` | macOS modelini Friday'e bağlayan küçük yerel yardımcı; `ai_core` için yeni sağlayıcı satırı, her çağrıda ModelUsage. Yalnızca 127.0.0.1 ve belirteçli. Modelin reddi hata sayılır ve **kişisel veri içermeyen** çağrılar bulut satırına düşer; kişisel olanlar düşmez (ADR-023). **Not, 2026-12-24: ölçüldü, park edildi, birleştirilmedi;** yerine aynı kurallarla bulut satırı kullanılır |

**Kabul:** Kapalı bir Mac'te tek komuttan sonra Friday Türkçe yanıt verir; hafızada en
az beş onaylı bilgi vardır; harcama ekranda görünür.

### Phase 24 — Konuşan Friday (6 dal)

**Sonuç:** Kısayola basıp konuşursun; karakteri olan bir ses hemen karşılık verir.

| Dal | İçerik |
|---|---|
| `feat/p24-persona` | `friday_system` yeni sürümü: sakin, zeki, hafif esprili, kısa konuşan; hitap ve mizah düzeyi ayarlanır. Bilmediğini söyler, yapmadığı işi yaptım demez |
| `feat/p24-voice-stack` | Türkçe tanıma karşılaştırması (macOS dikte, faster-whisper) ve ses karşılaştırması (Piper, sistem sesi). Mevcut `voice_eval` ile ölçülür, kazanan seçilir. Ses kaydı buluta gitmez |
| `feat/p24-instant-ack` | İş uzarsa hazır kısa cümleler ("Bakıyorum."); sonuç gelince devam eder |
| `feat/p24-hud-panel` | Mac'te küçük, odağı çalmayan pencere: dinliyor / düşünüyor / konuşuyor ve son cümle. Web HUD'daki durumları Mac'e taşır; tarayıcı gerekmez |
| `feat/p24-timers` | Zamanlayıcı ve kendine hatırlatma. Bugün böyle bir yetenek yok |
| `feat/p24-safe-actions` | **ADR-029, sahip kararı 4.** Kapalı bir güvenli liste sesle kartsız çalışır: uygulama aç, ses düzeyi, müzik, zamanlayıcı, kendine hatırlatma. Komutu model değil, sabit kalıplar tanır (ADR-018'deki gibi). Hız sınırı, kapatma düğmesi ve denetim kaydı var. Göndermek, silmek, komut çalıştırmak listeye giremez. ADR-013, 014 ve 015'e ek, CLAUDE.md 4. kuralına yeni metin, Mac uygulamasında protokol değişikliği ve yeniden derleme ister; `p23-node-signing` bitmeden başlayamaz |

**Kabul:** Konuşma bitiminden ilk sese ortanca ≤ 1,5 sn (mevcut hedef); on
konuşmanın dokuzunda ekrana dokunmak gerekmez. "Hey Friday" uyandırması mevcut
değerlendirme şartına bağlı kalır; önce kısayol tuşu.

### Phase 25 — İş bitiren Friday (5 dal)

**Sonuç:** "Yarınki toplantıya hazırla beni" deyince takvime, postaya ve notlara bakıp özet çıkarır.

| Dal | İçerik |
|---|---|
| `feat/p25-turn-loop` | **ADR-030.** Bir mesajda birden çok okuma aracı; adım, süre, token ve para sınırı. Yazma aracı hiçbir zaman döngü içinde çalışmaz. Kişisel veri taşıyan **sohbette** döngü hiçbir web aracı çalıştırmaz, aramalar dahil (ADR-021) |
| `feat/p25-plan-card` | Yazma gerektiren işler tek kartta sıralı adımlar olarak gelir; sahip hepsini görür, adım çıkarabilir, onaylar. Bugün her onay tek bir eylem içindir; bu yüzden ADR-030, ADR-004 ve ADR-013'e ek yapar |
| `feat/p25-jobs` | "Bunu araştır, bitince haber ver": mevcut `agent_delegate` ve takip mesajları genişletilir: ilerleme, iptal, sonucun sese dönmesi |
| `feat/p25-model-ladder` | Mevcut `ModelTier` düzeni kullanılır; eklenen: tur zorlaşınca güçlü modele geçiş ve maliyetin görünmesi |
| `feat/p25-evals` | 30 Türkçe görevlik sınama seti; sahte modelle CI'da, gerçek modelle yalnızca sahibin başlattığı çalıştırmada |

**Kabul:** Sınama setindeki görevlerin en az %80'i doğru biter; onaysız yazma sıfır.

### Phase 26 — Kendiliğinden konuşan Friday (5 dal)

**Sonuç:** "Yirmi dakika sonra dişçin var; öncesinde Ayşe'den gelen postaya bakmak isteyebilirsin" gibi sözleri doğru anda söyler.

| Dal | İçerik |
|---|---|
| `feat/p26-live-sources` | Takvim, posta başlığı ve hava durumu için sahibin tek seferde onayladığı hazır akış şablonları. ADR-019 bunu bugün de destekliyor, yeni yetki gerekmez |
| `feat/p26-attention` | **ADR-031, sahip kararı 6** (ADR-016 ve ADR-013'e ek). Dikkat motoru: her aday için önem, aciliyet, tazelik puanı. Günlük söz bütçesi (başlangıç 3), mevcut sessiz saatler, "toplantıda" ve "tam ekran" durumunda bekleme |
| `feat/p26-negotiate` | Önce küçük ışık veya kısa ses; "söyle" denince konuşur. Yalnızca acil olan doğrudan konuşur |
| `feat/p26-briefings` | Saat yerine sahibin Mac başına ilk geçişinde sesli brifing; toplantı öncesi hazırlık; akşam özeti |
| `feat/p26-learn-timing` | "Şimdi değil", "bunu bir daha söyleme", "iyi ki söyledin" yanıtlarından eşik ayarı. Öğrendiği kurallar okunur ve silinir |

**Kabul:** İki haftalık kullanımda kendiliğinden söylenenlerin en az %70'i "işe yaradı"
sayılır; günlük bütçe hiç aşılmaz.

### Phase 27 — Gören Friday (3 dal)

**Sonuç:** Kısayola basıp "şu hatayı açıkla" dersin; ekranı okur.

| Dal | İçerik |
|---|---|
| `feat/p27-screen-read` | **ADR-032, ADR-014 ve ADR-012'ye ek.** Sohbete ekran görüntüsü yüklemek bugün var; yeni olan tek tuşla okumak. Yalnızca sahibin tuşuyla, yalnızca öndeki pencere, bir kez. Önce uygulamanın kendi metni, yetmezse görüntü |
| `feat/p27-on-device-vision` | Görüntü Mac'teki modelle metne çevrilir; **görüntü Mac'ten çıkmaz ve saklanmaz**. Buluta gidecek metin önce gösterilir, gizli bilgiler maskelenir. **Not, 2026-12-24: Mac'teki model park edildi, görüntüde ölçülmedi.** Phase 27 önce bunu ölçer. Geçmezse bulut satırına yalnızca Mac'te uygulamadan ya da görüntüden çıkarılan metin, aynı kurallarla gider; görüntü yine gitmez |
| `feat/p27-context-turn` | Okunan metin o tura eklenir; güvenilmeyen veri sayılır, içindeki yönergeler uygulanmaz, hafızaya yazılmaz |

Parola yöneticisi, banka ve gizli pencere listesi baştan yasaktır. Sürekli ekran kaydı
yoktur. **Kabul:** On gerçek ekrandan sekizinde doğru açıklama.

### Phase 28 — Friday'in elleri (4 dal)

| Dal | İçerik |
|---|---|
| `feat/p28-mac-apps` | macOS Anımsatıcılar, Takvim ve Notlar; dosya arama (yalnızca izinli klasörler) |
| `feat/p28-background-ui` | İzinli uygulamalarda odağı çalmadan çok adımlı kullanım; her adım kartta görünür (ADR-014'e ek) |
| `feat/p28-routines` | "Çalışma modu", "iyi geceler": sahibin onayladığı, yalnızca ADR-029 listesinden sıralı eylemler |
| `feat/p28-home` | Yalnızca sahibin Home Assistant kurulumu varsa: ışık ve sahne. ADR-018'e ek ve yeni sahip kararı ister |

**Kabul:** Üç rutin bir hafta boyunca hatasız çalışır; onaylanmayan hiçbir eylem gerçekleşmez.

## E. Jarvis testi

Her aşamadan sonra aynı on istek denenir. Bugünkü sonuç: **0/10** (çalışan model yok).

| # | İstek | Aşama |
|---|---|---|
| 1 | "Friday, orada mısın?" (sesli, karakterli yanıt) | 24 |
| 2 | "Benim hakkımda ne biliyorsun?" | 23 |
| 3 | "Spotify'ı aç, sesi biraz kıs." | 24 |
| 4 | "Bugün neyim var, hangisi önemli?" | 25 |
| 5 | "Yarınki toplantıya hazırla beni." | 25 |
| 6 | "Şunu araştır, bitince haber ver." | 25 |
| 7 | Sabah Mac başına geçince kendiliğinden günaydın ve üç önemli şey | 26 |
| 8 | "Ekrandaki hatayı açıkla." | 27 |
| 9 | "Ayşe'ye geç kalacağımı yaz." (taslak, sonra tek onay) | 25 |
| 10 | "Çalışma moduna geç." | 28 |

## F. Sahibin kararları

1. **Beyin: bulut modeli ve aylık sınır.** Öneri: OpenRouter, günlük işler için Claude
   Haiku 5.5, zor işler için Claude Sonnet 5.6, **aylık en çok 10 $**. Tahmin: günde 50
   mesaj, mesaj başına toplam 8 bin giriş ve 500 çıkış token'ı ile yalnızca Haiku yaklaşık
   1,6 $, %15 Sonnet ile yaklaşık 6 $, yalnızca Sonnet yaklaşık 32 $. Çok adımlı işler ve
   hafıza çıkarımı ayrıca ekler. Sınır dolarsa Friday ay sonuna kadar susar ya da sahip
   sınırı yükseltir. (2026-12-23 liste fiyatı, 1M token: Haiku 0,10/0,50 $, Sonnet 2/10 $.)
2. **Kişisel verinin buluta gitmesi.** Karar 1 ile sohbet metni ve onaylı normal hafıza
   zaten buluta gider. Bu karar **ek olarak** takvim, posta ve ekran metnini, ve bunları
   okumuş sohbetlerin tamamını açar (iki model satırı için de). Bugün yasak. İzin
   verilmezse bunları içeren yanıtlar üretilemez; Phase 25, 26 ve 27'nin çoğu çalışmaz.
   Öneri: izin ver, ama ancak veriyi saklamayan sağlayıcı ayarı `p23-brain-setup` içinde
   eklenip doğrulandıktan sonra. Her durumda Mac'te kalanlar: "private" işaretli hafıza
   (hiçbir modele gitmez), ekran görüntüsünün kendisi, ses kaydı.
3. **Bağlanacak ilk hesap.** Öneri: Google (takvim ve posta, önce yalnızca okuma).
4. **Sesle kartsız güvenli liste (ADR-029).** CLAUDE.md 4. kuralında ikinci istisna olur.
   Bilinen risk: odadaki başka biri veya televizyon da bu eylemleri tetikleyebilir; bu
   yüzden listede yalnızca zararsız olanlar var. Öneri: evet.
5. **Mac uygulamasının imzası.** Ücretsiz yol denenir; olmazsa Apple Developer üyeliği
   (yılda 99 $) ya da uygulamayı düzenli yeniden derlemek.
6. **Kendiliğinden konuşma (ADR-031).** Friday'in sorulmadan sesli konuşması ve "Mac
   başında mı, toplantıda mı" bilgisini kullanması. Phase 26'dan önce.

## G. Riskler

| Risk | Önlem |
|---|---|
| Yine kod yazılır, kullanılmaz | Phase 23 kabulü canlı kullanım ister; bitmeden 24 başlamaz |
| Posta veya web sayfasındaki gizli yönergeler | Okunan her şey veri sayılır; döngüde yazma yok; kişisel veri ile web aynı sohbette yok |
| Sürekli konuşan, bıktıran asistan | Günlük bütçe, sessiz saatler, "önce haber ver", tek tuşla susturma |
| 8 GB bellek | Ana beyin bulutta; ses ve yerel yardımcı gerektiğinde yüklenir; bellek izlenir. **Not, 2026-12-24: yerel yardımcı park edildi, yüklenmiyor;** yanıt verirken yaklaşık 1,8 GB istiyordu |
| macOS modeli değişir veya reddeder | Hiçbir yetenek yalnızca ona bağlı değil. İstisna: ekran görüntüsü; o zaman özellik çalışmaz, görüntü buluta gönderilmez |
| Bulut faturası | Kapı çağrıdan önce sınırı denetler; dolunca durur |

## H. Bilinçli olarak dışarıda

- Sürekli ekran veya ses kaydı; kamera ile yüz tanıma.
- Dışarıya açık erişim (yalnızca 127.0.0.1). Telefon gelecekte ayrı karar.
- Onaysız mesaj gönderme, satın alma, silme, komut çalıştırma.
- Gerçek zamanlı bulut sesi (dakikası yaklaşık 0,02 $, konuşma geçmişiyle artar):
  Phase 24 hedefi tutmazsa ayrı ADR ile ele alınır.
- Filmdeki zırh, hologram, sınırsız yetki.

## I. Başlangıç

Onaydan sonra ilk iş Phase 23 brief'i, ardından `feat/p23-brain-setup` ve
`feat/p23-start`. Sahipten o gün istenecek tek şey bir OpenRouter anahtarı; onu da kendisi
terminale girer, sohbete yazmaz.
