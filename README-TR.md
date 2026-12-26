[![CI][ci-shield]][ci-url]
[![PyPI][pypi-shield]][pypi-url]
[![Python 3.10+][python-shield]][python-url]
[![GPL-3.0-only][license-shield]][license]
[![Sponsor][sponsor-shield]][sponsor-url]

[English][readme-en] | **Türkçe** | [Русский][readme-ru]

# SiopeChat

[Depo][repository] · [Değişiklikler][changelog] · [Son sürüm][releases] · [SiopeChat Backend][siopechat-backend] · [SiopeChat MCP][siopechat-mcp] · [GPL-3.0 Lisansı][license]

**ChatGPT, Gemini, Claude ve Grok’un web sohbetlerini tek bir klavye odaklı terminal çalışma alanında birleştirin.**

Tarayıcı sekmeleri arasında kaybolmadan tüm yapay zekâ hesaplarınızı, projelerinizi ve sohbet geçmişinizi tek ekranda yönetin. Aynı soruyu yan yana farklı modellere sorun, yerel SQLite arşivi sayesinde geçmişinize anında dönün ve tüm akışı elinizi klavyeden kaldırmadan kontrol edin.

![SiopeChat karşılama ekranı](assets/welcome.gif)

> **Kapsam notu:** SiopeChat, web sohbetleri için bağımsız bir istemcidir. Mevcut tarayıcı oturumunuzu kullanır; **API anahtarı veya ek abonelik gerektirmez**. Resmî geliştirici API’lerine bağlanmaz ve Codex, Claude Code ya da Google Antigravity CLI gibi kodlama ajanlarının yerini almaz. Kullanılabilen modeller, özellikler ve kullanım sınırları ilgili web AI aboneliğinize ve hesap düzeyinize göre değişiklik gösterir.
>
> **Sağlayıcı ve kota notu:** ChatGPT ve Claude birleşik (work-mode) kotasından tüketir ve hesap kullanım sınırlarını paylaşır; Gemini’nin ayrı bir web kotası vardır.

> **Gemini notu:** Google, Gemini'nin yeni web akışında bot kontrollerini sıkılaştırdı. SiopeChat arka planda gizli tarayıcı çalıştırmadığı ve bu kontrolleri aşmaya çalışmadığı için altta oturmuş eski doğrudan web yöntemini kullanır. Geçici Gemini sohbetleri genelde hızlıdır; kayıtlı sohbetler ve devam mesajları zaman zaman tarayıcıdan daha yavaş dönebilir veya oturum yenileme (ör. `code=1097` sonrası) gerektirebilir.

[Öne Çıkan Özellikler][features] · [SiopeChat Ailesi][ecosystem] · [Kurulum][install] · [Güncelleme][updates] · [Hızlı Başlangıç][account] · [Sağlayıcı Matrisi][providers] · [Kısayollar][shortcuts] · [Teknik Mimari][performance] · [Bağımlılıklar][dependencies]

---

## Öne Çıkan Özellikler

### Çoklu Hesap Bağlama (`/auth`, `/auth login`), Model Seçici ve Sağlayıcı Araçları

**Farklı sağlayıcılardan** (ChatGPT, Gemini, Claude, Grok) veya **aynı sağlayıcıdan dilediğiniz kadar web hesabını** (örneğin kişisel + iş ChatGPT hesapları) API anahtarı veya ek abonelik olmadan bağlayın ve modeller arasında anında geçiş yapın.

![SiopeChat tarayıcı oturumu doğrulama ve model seçici](assets/auth-and-model.gif)

- **Tarayıcıdan otomatik oturum çekme (`/auth`):** Firefox ve şifresiz/kilitsiz Chromium tabanlı tarayıcılardaki (Chrome, Edge, Brave, Chromium, Vivaldi, Arc) açık oturumları otomatik algılayıp içeri aktarır. Belirli bir sağlayıcı, tarayıcı veya profil hedeflemek için `/auth [sağlayıcı] [tarayıcı] [profil]` kullanabilirsiniz.
- **Geçici tarayıcıyla giriş (`/auth login <sağlayıcı> [tarayıcı]`):** Windows’ta güncel Chromium tarayıcıları (Chrome, Edge, Brave vb.) çerezleri **`v20` / App-Bound Encryption** ile şifrelediği için doğrudan çevrimdışı çerez okuma engellenir; ayrıca **Safari** gibi desteklenmeyen veya çalışırken kilitli kalan tarayıcı profillerinden otomatik çekim yapılamaz. `/auth login chatgpt` *(`chrome`, `edge`, `brave`, `chromium`, `vivaldi`, `arc` desteklenir)* temiz bir geçici tarayıcı penceresi açarak tek seferde güvenli giriş yapmanızı sağlar — aynı sağlayıcıya ikinci bir hesap eklemek için de en pratik yöntemdir.
- **Manuel yedek ve sınırsız hesap yönetimi:** Desteklenmeyen başka bir tarayıcı (ör. Safari) veya özel kurulum kullanıyorsanız çerezleri JSON olarak dışa aktarıp `/account-add <ad> <sağlayıcı> <çerez_yolu>` ile özel etiket altında ekleyebilirsiniz. Her hesap kendi etiketiyle (`chatgpt:personal`, `chatgpt:work`, `claude:pro` vb.) ayrılır; `F3` (`/account-list`) ile panel bazında hesap değiştirin, `/account-verify` ile oturumu doğrulayıp yenileyin, `/account-update` ile yeniden adlandırın, `/account-disable` / `/account-enable` ile duraklatıp açın veya `/account-status` ile durumunu izleyin.
- **Model seçici, düşünme eforu ve yerleşik araçlar:** `Ctrl+N` (`/model`) ile bağlı hesaplarınızdaki modeller arasında geçin, desteklenen modellerde `Ctrl+E` (`/effort`) ile düşünme eforunu ayarlayın. `/tool` (`none`, `web`, `research`, `image`) ile web araması, görsel üretimi veya Deep Research seçin; uzun süren araştırmaları `/research` (`start`, `pause`, `cancel`, `wait`) ile kontrol edin.

> *Not (geçici ChatGPT istisnası):* Work-mode (`-wm`) modelleri şu an yalnızca normal sohbetlerde ve global bellekli projelerde kullanılabilir. Geçici sohbetlerde veya bellek paylaşımsız projelerde SiopeChat otomatik olarak en güncel uyumlu `(chatmode)` modele (varsa `instant`) geçer ve kısa bir bildirim gösterir.

---

### Canlı Akış, Dosya Ekleme, Detay Kenar Çubuğu ve Artifact Önizleme

Sohbete yerel dosyalar ekleyin, yanıtları gerçek zamanlı token hızı (`tok/s`) ve düşünme bloklarıyla takip edin, sağ detay kenar çubuğundan kaynakları inceleyin ve üretilen kod artifact’larını terminalden ayrılmadan açın.

![SiopeChat dosya ekleme, canlı akış, kenar çubuğu ve artifact önizleme](assets/streaming-and-artifact.gif)

- **Dosya ekleme ve arka planda süren kontrollü akış:** `/attach` ile sohbete yerel dosya ekleyin; yanıt akarken gerçek zamanlı `tok/s` ölçümü ve sparkline grafiğini izleyin, akışı durdurmak için `Esc×2` basın. Başka bir panele geçseniz bile akış arka planda devam eder ve yanıt sürerken bir sonraki mesajınızı sıraya alabilirsiniz.
- **Sağ detay kenar çubuğu (`Ctrl+B`) ve terminal içi artifact önizleme:** Sohbet bilgilerini, projeleri, alıntılanan kaynakları, ekli dosyaları ve üretilen artifact’ları ana sohbeti bölmeden sağ kenar çubuğunda inceleyin. Üretilen kod ve belgeleri `/artifact-open` ile doğrudan terminalde önizleyin, dosya/görselleri `/artifact-download` (`/download-list`) ile indirin.
- **Bağımsız daraltma ve tur işlemleri (`Ctrl+S`):** Uzun kullanıcı istemlerini `Ctrl+R` (`/collapse-prompts`) ile, düşünme bloklarını `Ctrl+X r` (`/thinking`) ile ayrı ayrı açıp kapatın. Herhangi bir turu `Ctrl+S` ile seçip `/copy` (`response`, `prompt`, `think`) ile kopyalayın, `/edit` ile düzenleyin, `/retry` ile yeniden üretin ya da `/branch` / `/branch-split` ile mevcut akışı bozmadan yan panelde dallandırın.
- **Anlaşılır yerelleştirilmiş bildirimler:** Hız sınırı (rate limit), uzun istem veya duraklatılmış hesap gibi sağlayıcı hataları aktif dilinizde net bildirimlere dönüştürülür.

---

### Canlı Sesli Dikte, Kısayollar ve Ses Dosyası Çözümü

Mikrofonunuzla doğrudan terminal içinde konuşarak yazın veya yerel ses dosyalarını imlecin bulunduğu konuma ekleyin:

![SiopeChat canlı sesli dikte, ses tonuna duyarlı dalga göstergesi ve /voice komutları](assets/voice-dictation.gif)

- **Kısayollar (`Ctrl+H`, `Enter`, `Esc`):** `Ctrl+H` ile ses tonuna duyarlı canlı dalga göstergesi eşliğinde dikteyi başlatıp bitirin. `Enter` kaydı sonlandırıp önceki yazılan metne dokunmadan metni doğrudan **imlecin bulunduğu yere** ekler; `Esc` işlemi hemen iptal eder.
- **`/voice` (parametresiz ve tek seferlik parametreli):** Parametresiz `/voice`, kayıtlı varsayılanlarınızı kullanır (`auto` modunda odaklanılan paneldeki sohbetin hesabını otomatik izler). `/voice [sağlayıcı|hesap] -lang:[dil]` sözdizimiyle (ör. `/voice gemini -lang:tr` veya `/voice -lang:en`) yalnızca o kayıt için sağlayıcı/hesap ve dil geçersiz kılınabilir.
- **Varsayılanları görme ve değiştirme (`/voice-provider`, `/voice-lang`):** İki komut da varsayılan olarak `auto` gelir. Parametresiz çağrıldıklarında aktif varsayılanı bildirim olarak gösterir; `/voice-provider <auto|hesap>` *(belirli bir hesabı sabitler veya aktif sohbeti izleyen `auto` moduna döner)* ve `/voice-lang <auto|dil>` ile kalıcı varsayılanları güncelleyebilirsiniz.
- **Ses dosyası çözümü (`/voice-file`):** `/voice-file <yol> [sağlayıcı|hesap] -lang:[dil]` komutuyla yerel ses dosyalarını (`wav`, `mp3`, `ogg`, `webm` vb.) yazıya döküp imleç konumuna aktarın.

---

### Projeler, `@` Bağlam Etiketleri, Hazır Prompt’lar ve Sohbet Yaşam Döngüsü

Uzun soluklu çalışmalarınızı projeler, yeniden kullanılabilir bağlam referansları, arşiv araması ve esnek sohbet araçlarıyla düzenli tutun:

![SiopeChat projeler, @ bağlam etiketleri, hazır prompt şablonları, arşiv araması ve geçici sohbet](assets/projects-and-tags.gif)

- **Birleşik proje yönetimi:** ChatGPT ve Claude projeleri, Gemini not defterleri ve Grok çalışma alanlarında talimatları güncelleyin (`/project-instructions`), kaynak dosya ekleyin/çıkarın (`/project-attach`, `/project-detach`), yeni proje sohbeti başlatın (`Ctrl+P`) veya mevcut sohbeti taşıyın (`/chat-move`).
- **Zincirlenebilir `@` bağlam etiketleri ve hazır prompt şablonları:** Mesaj yazarken `@chat`, `@project`, `@attach`, `@artifact` ve `@sources` etiketleriyle önceki sohbetlere, projelere, dosyalara veya kaynaklara atomik ve otomatik tamamlamalı referans verin. Sık kullandığınız **hazır prompt’ları**, sistem yönergelerini veya metin şablonlarını `/tag-add <etiket> <metin>` ile kaydedip (`/tag-list`, `/tag-remove`) istediğiniz sohbette `@<etiket>` ile tek hamlede çağırın.
- **Arşiv araması, dışa aktarım ve esnek sohbet yönetimi:** `Ctrl+F` (`/search`) ile sohbetlerde, mesajlarda, kaynaklarda ve artifact’larda arama yapın; konuşmaları Markdown veya JSON olarak dışa aktarın (`/chat-download`), `/chat-temp` (`Ctrl+X t`) ile yerel arşive yazılmayan geçici sohbetler başlatın ve `/chat-rename`, `/chat-delete`, `/chat-copy`, `/chat-older` ile sohbetlerinizi terminalden ayrılmadan yönetin.

---

### Bölünmüş Panel Çalışma Alanı ve Akıllı Sohbet Filtreleri

Karmaşık bir problemi incelerken tek bir modele bağlı kalmayın. Ekranı yatay ve dikey olarak **10 panele kadar** (`#0`–`#9`) bölün; ChatGPT, Claude ve Gemini yanıtlarını yan yana takip edin ve akıllı filtrelerle istediğiniz sohbete anında geçin.

![SiopeChat 3 panelli bölünmüş çalışma alanı ve sohbet filtreleri](assets/split-panes-and-filters.gif)

- **Anında bölme, gezinme ve takas:** `Ctrl+X h` (yatay) veya `Ctrl+X v` (dikey) ile yeni panel açın; `Ctrl+X 0..9` ya da `Alt+Ok` ile paneller arasında gezinin, `Ctrl+X s` (`/panel-move`) ile aktif paneli tek tuşla başka bir panelle takas edin ve `Ctrl+X w` ile kapatın.
- **Panel başına bağımsız bağlam:** Her panel kendi hesabını, modelini, düşünme eforunu ve aktif sohbetini ayrı tutar — aynı sağlayıcının iki farklı hesabını bile yan yana kullanabilirsiniz; düzeniniz uygulama yeniden başlatıldığında otomatik korunur.
- **Akıllı sohbet filtreleme ve anlık eşitleme:** `/chat-open` (`Ctrl+O`) içinde `-np` (projesiz sohbetler), `-p:<proje>`, `-wp:<sağlayıcı>` ve `-a:<hesap>` bayraklarını istediğiniz sırada kullanın; `-wp:<sağlayıcı>` ve `-a:<hesap>` filtreleri proje sohbetlerinde (`/project-chat-open`, `Ctrl+X o`) de çalışır. İhtiyaç duyduğunuzda `/sync [hesap]` veya `/chat-sync` ile yalnızca ilgili hesabı ya da sohbeti güncelleyin.

---

### Arka Plan Zamanlayıcıları ve Otomatik İstemler

Ortak `siopechat-daemon` üzerinden yinelenen özetler, günlük raporlar veya tek seferlik hatırlatmalar oluşturun; terminal penceresi açık olmasa bile zamanlayıcılarınız arka planda düzenli çalışsın:

![SiopeChat arka plan zamanlayıcıları, canlı sohbet seçici ve /schedule özet kartı](assets/schedules.gif)

- **Yerel saat dostu sözdizimi (`/schedule-add`):** UTC cron hesabı yapmadan tek seferlik veya yinelenen görevler kurun. `daily 09:00`, `weekdays 08:30`, `weekly 10:00`, `hourly 15`, göreli süreler (`30m`, `2h`, `1d`), `once 2026-12-30 09:00` veya standart 5 alanlı cron ifadeleri doğrudan desteklenir (ör. `/schedule-add "Morning Brief" daily 09:00 "Summarize overnight alerts" -tc`).
- **Esnek sohbet hedefleri, hesap seçimi ve canlı tamamlayıcılar:** Zamanlanmış çıktıları çoklu hesap destekli `-c:` sohbet seçicisiyle mevcut bir sohbete gönderin, `-nc` ile her çalışmada yeni bir kalıcı sohbet açın veya `-tc` ile yerel arşive yazılmayan geçici sohbet kullanın. `-a:`, `-m:`, `-e:` ve `-n:on|off` bayraklarıyla hesap, model, düşünme eforu ve bildirim tercihlerini görev bazında belirleyin.
- **Özet kartı, duraklatma, düzenleme ve kaçırılan görev politikası (`/schedule`, `/schedule-edit`, `/schedule-enable`, `/schedule-disable`, `/schedule-delete`, `/schedule-missed`):** `/schedule` (`/schedule-list`) ile tüm zamanlayıcıları canlı Markdown kartında görüntüleyin, `/schedule-edit` ile güncelleyin, silmeden duraklatıp yeniden etkinleştirmek için `/schedule-disable` ve `/schedule-enable` kullanın, `/schedule-delete` ile silin ve sistem kapalıyken kaçırılan görevlerin atlanacağını mı yoksa tek seferlik çalıştırılacağını mı `/schedule-missed <skip|run_once>` (veya görev bazında `-ms:`) ile seçin.
- **İsteğe bağlı açılışta otomatik başlatma (`/backend-autostart`):** `/backend-autostart on` ile `siopechat-daemon` sürecinin oturum açıldığında otomatik başlamasını sağlayın; zamanlayıcılarınız Linux, macOS ve Windows’ta kesintisiz çalışsın.

---

### 9 Yerleşik Tema, 24 Dil Desteği ve Özelleştirilebilir Kısayollar

SiopeChat’i kendi terminal estetiğinize ve alışkanlıklarınıza göre saniyeler içinde uyarlayın:

![SiopeChat tema ve anlık dil geçişi](assets/themes-and-languages.gif)

- **9 yerleşik tema (`/theme`):** Varsayılan `amethyst` ile birlikte `amethyst-clear` (şeffaf terminal arka planı), `amethyst-obsidian`, `amber`, `cyber`, `neon`, `original`, `serika` ve `sunset`. Kendi hex JSON tema paketlerinizi `<config_dir>/themes` klasörüne ekleyerek arayüzü genişletebilirsiniz.
- **24 dil desteği (`/lang`):** **Türkçe** (`tr`), **Azərbaycanca** (`az`), **Türkmençe** (`tk`), **English** (`en`), **Русский** (`ru`), **简体中文** (`zh`), **繁體中文** (`zh-tw`), **Español** (`es`), **Deutsch** (`de`), **Français** (`fr`), **Português** (`pt`), **日本語** (`ja`), **한국어** (`ko`), **Italiano** (`it`), **Polski** (`pl`), **Українська** (`uk`), **Bahasa Indonesia** (`id`), **Nederlands** (`nl`), **Tiếng Việt** (`vi`), **Svenska** (`sv`), **Čeština** (`cs`), **Română** (`ro`), **Magyar** (`hu`) ve **Suomi** (`fi`). İlk açılışta işletim sisteminizin dilini otomatik algılar; `<config_dir>/lang` altına kendi JSON dil paketinizi de ekleyebilirsiniz.
- **Esnek klavye kısayolları (`/shortcut-edit`):** Sistem kilitli kısayollar dışındaki tüm eylemleri dilediğiniz tuş kombinasyonuna atayın, `/shortcut-reset` ile varsayılanlara dönün.

---

## SiopeChat Ailesi

SiopeChat tek bir terminal uygulamasından fazlasıdır; aynı yerel veritabanını, hesap oturumlarını ve proje yapısını paylaşan modüler bir ekosistem üzerine kuruludur:

![SiopeChat MCP ile SiopeChat ve Claude Code arasında canlı eşitleme](assets/mcp-side-by-side-sync.gif)

| Bileşen | Rolü | Durum / Ne Zaman Kullanılır? |
| --- | --- | --- |
| **SiopeChat Desktop** | Yerel masaüstü uygulaması | *Gelecekte* — ortak backend ile çalışan grafik arayüz |
| **SiopeChat Mobile** | Mobil uygulama (iOS / Android) | *Gelecekte* — isteğe bağlı sunucu eşitlemeli mobil istemci |
| **[SiopeChat][repository]** *(bu depo)* | Bölünmüş panelli Textual terminal çalışma alanı | Günlük çoklu model sohbeti, karşılaştırma, proje yönetimi ve araştırma için |
| **[SiopeChat MCP][siopechat-mcp]** | Standart, token-verimli Model Context Protocol (MCP) sunucusu | Antigravity, Claude Code, Cursor veya Codex gibi kodlama ajanlarına yerel SiopeChat hesaplarınızı, sohbet geçmişinizi, projelerinizi ve Deep Research akışlarınızı bağlamak için |
| **SiopeChat Bridge** | Dış mesajlaşma entegrasyonları (Telegram, Discord, `ntfy`) | *Gelecekte* — uzaktan sohbet ve zamanlanmış bildirim köprüsü |
| **SiopeChat Server** | Çok cihazlı sunucu sarmalayıcı (Docker / HTTP + WebSocket) | *Gelecekte* — güvenli uzak erişim ve cihazlar arası eşitleme |
| **[SiopeChat Backend][siopechat-backend]** | Ortak backend motoru ve SDK’lar | Kendi arayüzünü, otomasyonunu veya botunu SiopeChat altyapısıyla geliştirmek için |

Üç bileşen de ortak `siopechat.sqlite3` yerel deposunu ve oturum yapılandırmasını kullanır; terminalde bağladığınız bir hesaba MCP sunucusu üzerinden de anında erişebilirsiniz.

---

## Kurulum

Unicode destekleyen herhangi bir modern terminal yeterlidir. Gömülü Python içeren Windows `.msi` paketi dışındaki kurulumlarda **Python 3.10+** gerekir.

### PyPI (`uv`, `pipx` veya `pip`) — Linux / macOS / Windows

```sh
# uv ile (önerilen):
uv tool install siopechat

# veya pipx ile:
pipx install siopechat

# veya doğrudan pip ile:
python -m pip install -U siopechat
```

### Homebrew (macOS ve Linux)

```sh
brew install TahsinCr/tap/siopechat
```

### Windows (`winget` veya `.msi` — Python gerektirmez)

```powershell
winget install TahsinCr.SiopeChat
```

İsterseniz [Son sürüm][releases] sayfasından `siopechat-<sürüm>-win-x64.msi` kurulum paketini indirip kurabilir ve Windows Terminal üzerinden `siopechat` yazarak doğrudan başlatabilirsiniz.

<details>
<summary><strong>Kaynak koddan kurulum veya Arch Linux (PKGBUILD)</strong></summary>

**Kaynak koddan (`uv` ile):**

```sh
git clone https://github.com/TahsinCr/siopechat.git
cd siopechat
uv sync
uv run siopechat
```

Depo kökündeki `siopechat.sh` / `siopechat.ps1` başlatıcıları varsayılan olarak taşınabilir modda (`SIOPECHAT_PORTABLE=1`, `.siopechat/` dizini) çalışır. Arch Linux kullanıcıları depo kökündeki [`PKGBUILD`](PKGBUILD) dosyasını kullanabilir.

</details>

Kurulum tamamlandığında başlatın:

```sh
siopechat
```

---

## Güncelleme

SiopeChat her açılışta arka planda PyPI üzerinden yeni sürüm kontrolü yapar. Yeni bir sürüm yayımlandığında:

- Karşılama ekranındaki sürüm numarasının yanında **`!new vX.Y.Z`** göstergesi belirir.
- Aktif dilinizde bildirim gösterilir.

İstediğiniz zaman `/update` çalıştırarak yeni sürümü denetleyip otomatik yükseltme başlatabilir (`uv tool`, `pipx`, POSIX `pip`) veya harici paket yöneticisi yükseltme komutunuzu görebilirsiniz *(sürüm notları için `/news`)*:

- **`uv tool` / `pipx` / `pip` (Linux ve macOS):** Uygulama içinden `/update` çalıştırın *(veya `uv tool upgrade siopechat` / `pipx upgrade siopechat` / `python -m pip install -U siopechat`)*.
- **Homebrew (macOS ve Linux):** `brew upgrade siopechat`
- **Windows (`winget` / `.msi`):** `winget upgrade TahsinCr.SiopeChat` ya da [Son sürüm][releases] sayfasından güncel `.msi` paketini kurun.

---

## Hızlı Başlangıç: Hesap Bağlama

Farklı sağlayıcılardan veya aynı sağlayıcıdan birden fazla hesabı dilediğiniz kadar ekleyebilirsiniz:

1. **Tarayıcınızda giriş yapın:** Varsayılan tarayıcınızda (veya farklı tarayıcı profillerinizde) ChatGPT, Gemini, Claude ya da Grok hesaplarınıza giriş yapın.
2. **Oturumları SiopeChat’e aktarın:** Uygulama içinde şu yöntemlerden birini kullanın:
   - `/auth` — Varsayılan tarayıcınızdaki oturumları otomatik algılar ve içe aktarır. Belirli bir sağlayıcı, tarayıcı veya profil için `/auth [sağlayıcı] [tarayıcı] [profil]` kullanabilirsiniz *(örneğin ikinci bir ChatGPT hesabını başka bir Chrome profilinden eklemek için)*.
   - `/auth login <sağlayıcı>` — Geçici tarayıcı penceresi açarak (özellikle Windows’ta `v20` / App-Bound şifrelemeli çerezlerde veya ek hesap eklerken) temiz giriş yapar.
   - `/account-add <ad> <sağlayıcı> <çerez_yolu>` — Dışa aktarılmış JSON çerez dosyasından özel adla manuel hesap ekler.
3. **Oturumu doğrulayın ve yönetin:** Herhangi bir zamanda `/account-verify <hesap>` ile oturum tazeliğini kontrol edip otomatik yenileyebilir, `/account-update <hesap> <yeni_ad>` ile hesap etiketini değiştirebilirsiniz.

Bağlantı kurulduğu anda model kataloğu ve sohbet listesi arka planda otomatik eşitlenir; uygulamayı yeniden başlatmanız gerekmez.

---

## Sağlayıcı Özellikleri

| SiopeChat’te | ChatGPT | Gemini | Claude | Grok |
| --- | --- | --- | --- | --- |
| Canlı yanıt, sohbet geçmişi ve model seçimi | Var | Var | Var | Var |
| Düşünme eforu seçimi | Desteklenen modellerde | Desteklenen modellerde | Desteklenen modellerde | — |
| Mesaj düzenleme ve yanıtı yeniden üretme | Var | Var | Var | Var |
| Sohbeti dallandırma (`/branch`, `/branch-split`) | Var | Var | — | — |
| Geçici veya gizli sohbet (`/chat-temp`) | Var | Var | Proje dışında | Çalışma alanı dışında |
| Projeler | Projeler | Gemini defterleri | Projeler | Çalışma alanları |
| Proje talimatları, metin ve dosya kaynakları | Var | Var | Var | Var |
| Mevcut sohbeti projeye taşıma (`/chat-move`) | Var | — | Var | Var |
| Sohbete dosya ekleme (`/attach`) | Var | Var | Var | Var |

> Tablo, sağlayıcıların SiopeChat üzerinden sunduğu yetenekleri özetler. Model erişimi, düzenlenebilir mesajlar ve desteklenen dosya türleri sağlayıcıya, hesap planına ve sohbete göre değişebilir. `—` ilgili seçeneğin SiopeChat’te sunulmadığını gösterir.

---

## Sık Kullanılan Kısayollar

| Kısayol | İşlem |
| --- | --- |
| **Enter** / **Shift+Enter** | Mesajı gönderir / Yeni satır ekler *(alternatif: **Ctrl+J**)* |
| **Ctrl+N** / **Ctrl+E** | Model veya düşünme eforu seçer |
| **Ctrl+O** / **Ctrl+T** / **Ctrl+X t** / **Ctrl+W** | Sohbet açar, yeni/geçici sohbet başlatır veya kapatır |
| **Ctrl+P** / **Ctrl+X o** | Projede yeni sohbet açar / Proje sohbeti açar |
| **Ctrl+X h** / **Ctrl+X v** / **Ctrl+X w** | Paneli yatay/dikey böler veya aktif paneli kapatır |
| **Ctrl+X 0..9** / **Alt+Ok** / **Ctrl+X s** | Numaraya veya yöne göre panele geçer / Panelleri takas eder |
| **Ctrl+B** | Sağ detay kenar çubuğunu açar/kapar |
| **Ctrl+R** / **Ctrl+X r** | Kullanıcı istemlerini / Düşünme bloklarını daraltıp açar |
| **Ctrl+S** / **Ctrl+F** | Tur seçer (`/copy`, `/edit`, `/retry`, `/branch`) / Arşivde arar |
| **Ctrl+H** | Sesli dikteyi başlatır/bitirir (`/voice` · `Enter` imlece yazar, `Esc` iptal eder) |
| **F1** / **F2** / **F3** | `/help`, `/shortcut` veya `/account-list` açar |

macOS’ta terminaliniz **Command** tuşunu uygulamaya iletiyorsa **Ctrl** yerine **Command** kullanabilirsiniz. Tüm kısayolları görmek için `F2` (`/shortcut`), özelleştirmek için `/shortcut-edit` kullanın.

---

## Teknik Mimari ve Performans

### Yerel Öncelikli (Local-First) Veri Akışı ve Bellek Yönetimi

Kayıtlı bir sohbeti açtığınızda [SiopeChat Backend][siopechat-backend], geçmişi yerel SQLite `WAL` arşivinden (`siopechat.sqlite3`) anında ekrana getirir ve arka planda yalnızca değişen sohbet ile kataloglar için artımlı eşitleme (**diff-sync**) çalıştırır.

- **Sınırlı bellek izi:** Aktif sohbetler sınırlı bir LRU önbelleğinde tutulur; panel değiştirildiğinde veya `/chat-close` çalıştırıldığında eski sohbet verileri ve render önbellekleri bellekten anında düşürülür.
- **Tembel ve iş parçacığı dışı çizim:** Textual arayüzünde yalnızca ekranda görünen turlar anında çizilir, kalan turlar arka plan iş parçacıklarında hazırlanır.
- **Akıcı akış temposu:** Sağlayıcıdan büyük parçalar halinde gelen yanıtlar gerçek `tok/s` hız ölçümünü bozmadan ~45 ms adımlarla ekrana verilir; pano kopyalama işlemleri arayüz döngüsünü bloklamamak için arka planda yürütülür.

### Yerel Veriler ve Ortam Değişkenleri

SiopeChat geçmişi, ayarları ve meta verileri işletim sisteminizin standart `config`/`data`/`cache` dizinlerindeki `siopechat.sqlite3` dosyasında saklar; indirilen dosya ve artifact’ları `<OS İndirilenler>/SiopeChat` klasörüne yazar. Desteklenen geçici sohbetler yerel arşive kaydedilmez.

Tüm dizinler ortam değişkenleriyle özelleştirilebilir:

- `SIOPECHAT_HOME` — Tüm veriler için tek taşınabilir kök dizin
- `SIOPECHAT_PORTABLE=1` — Depo başlatıcılarıyla yerel `.siopechat/` kökünü kullanır
- `SIOPECHAT_CONFIG_DIR`, `SIOPECHAT_DATA_DIR`, `SIOPECHAT_CACHE_DIR` — Standart XDG/OS dizinlerini tek tek geçersiz kılar
- `SIOPECHAT_DOWNLOADS_DIR`, `SIOPECHAT_ARTIFACTS_DIR`, `SIOPECHAT_SESSIONS_DIR` — İndirme, artifact ve oturum klasörlerini ayrı yönlendirir

---

## Bağımlılıklar

SiopeChat katmanlı bir mimariyle geliştirilmiştir:

- **[SiopeChat Backend][siopechat-backend]** — Asenkron uygulama servisleri, SQLite `WAL` arşivi, işletim sistemi dizin yönetimi ve kurulum duyarlı güncelleme kontrolü
  - **[WebAI Provider][webai-provider]** — ChatGPT, Gemini, Claude ve Grok web oturumları için bağımsız Python istemcileri, tarayıcı çerez ve CDP oturum aktarımı
  - **Flow Ailesi** — [FlowCoord][flowcoord] *(eşzamanlılık, dayanıklılık, zamanlama ve kaynak sahipliği)*, [FlowEvent][flowevent] *(süreç içi olay dağıtımı)* ve [FlowPipeline][flowpipeline] *(senkron/asenkron veri ve akış boru hatları)*
- **[Textual][textual]** — Bölünmüş panel terminal arayüzü, genişletilmiş klavye protokolü, fare seçimi ve Markdown gösterimi
- **[FlowCoord][flowcoord]** — Terminal arayüzünde arka plan görev kapsamları ve yaşam döngüsü eşgüdümü
- **[sounddevice][sounddevice]** — Platformlar arası düşük gecikmeli mikrofon yakalama (yerel CLI kaydedici yedeği ile)
- **[orjson][orjson]** — Ayarlar, tema/dil paketleri ve dışa aktarım için yüksek hızlı JSON serileştirme

[ci-shield]: https://img.shields.io/github/actions/workflow/status/TahsinCr/siopechat/ci.yml?branch=main&style=for-the-badge&label=CI
[ci-url]: https://github.com/TahsinCr/siopechat/actions/workflows/ci.yml?query=branch%3Amain
[pypi-shield]: https://img.shields.io/pypi/v/siopechat?style=for-the-badge&logo=pypi&logoColor=white
[pypi-url]: https://pypi.org/project/siopechat/
[python-shield]: https://img.shields.io/badge/Python-3.10%2B-3776AB.svg?style=for-the-badge&logo=python&logoColor=white
[python-url]: https://www.python.org/downloads/
[license-shield]: https://img.shields.io/badge/license-GPL--3.0--only-blue.svg?style=for-the-badge
[sponsor-shield]: https://img.shields.io/badge/Sponsor-EA4AAA?style=for-the-badge&logo=githubsponsors&logoColor=white
[sponsor-url]: https://github.com/sponsors/TahsinCr
[readme-en]: README.md
[readme-ru]: README-RU.md
[repository]: https://github.com/TahsinCr/siopechat
[changelog]: CHANGELOG.md
[releases]: https://github.com/TahsinCr/siopechat/releases/latest
[license]: LICENSE
[siopechat-backend]: https://github.com/TahsinCr/siopechat-backend
[siopechat-mcp]: https://github.com/TahsinCr/siopechat-mcp
[webai-provider]: https://github.com/TahsinCr/webai-provider
[textual]: https://github.com/Textualize/textual
[flowcoord]: https://github.com/TahsinCr/python-flowcoord
[flowevent]: https://github.com/TahsinCr/python-flowevent
[flowpipeline]: https://github.com/TahsinCr/python-flowpipeline
[orjson]: https://github.com/ijl/orjson
[sounddevice]: https://python-sounddevice.readthedocs.io/
[features]: #öne-çıkan-özellikler
[ecosystem]: #siopechat-ailesi
[install]: #kurulum
[account]: #hızlı-başlangıç-hesap-bağlama
[providers]: #sağlayıcı-özellikleri
[shortcuts]: #sık-kullanılan-kısayollar
[updates]: #güncelleme
[performance]: #teknik-mimari-ve-performans
[dependencies]: #bağımlılıklar
