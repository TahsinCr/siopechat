[![CI][ci-shield]][ci-url]
[![PyPI][pypi-shield]][pypi-url]
[![Python 3.10+][python-shield]][python-url]
[![GPL-3.0-only][license-shield]][license]

[English][readme-en] | **Türkçe** | [Русский][readme-ru]

# SiopeChat

[Depo][repository] · [Değişiklikler][changelog] · [Son sürüm][releases] · [GPL-3.0 Lisansı][license]

**ChatGPT, Gemini, Claude ve Grok’un web sohbetleri tek terminalde.**

Sohbetlerinizi ve projelerinizi bir arada tutun. Yanıtları karşılaştırmak için sohbetleri yan yana açın.

> SiopeChat, web sohbetleri için bağımsız bir istemcidir. Tarayıcıdaki oturumunuzu kullanır, API anahtarı gerektirmez. Resmî geliştirici API’lerine bağlanmaz ve Codex, Claude Code ya da Google Antigravity CLI gibi kodlama ajanlarını çalıştırmaz. Hesabınızın model erişimi ve kullanım sınırları geçerlidir.

[Kurulum][install] · [Güncelleme][updates] · [Hesap bağlama][account] · [Sağlayıcıları karşılaştır][providers] · [Performans][performance] · [Bağımlılıklar][dependencies]

## Kurulum

Python 3.10 veya üzeri (gömülü Python içeren Windows `.msi` kurulumu hariç) ve Unicode destekleyen bir terminal gerekir.

**Önerilen (Linux / macOS / Windows — PyPI)**

```sh
uv tool install siopechat
# veya pipx ile:
pipx install siopechat
# veya pip ile:
python -m pip install -U siopechat
```

Ardından çalıştırın:

```sh
siopechat
```

**macOS (Homebrew)**

```sh
brew install TahsinCr/tap/siopechat
```

**Windows (`winget` veya `.msi` — Python gerektirmez)**

```powershell
winget install TahsinCr.SiopeChat
```

Ya da [Son sürüm][releases] sayfasından `siopechat-<sürüm>-win-x64.msi` dosyasını indirip kurun ve Windows Terminal üzerinden `siopechat` yazarak çalıştırın.

**Kaynak koddan**

```sh
git clone https://github.com/TahsinCr/siopechat.git
cd siopechat
uv sync
uv run siopechat
```

Uygulama içinden güncelleme kontrolü için `/update` (otomatik yükseltme destekleyen `uv tool`, `pipx` ve Linux/macOS `pip` kurulumlarında `/update apply`) komutunu kullanabilirsiniz.

## Hesap bağlama

1. Varsayılan tarayıcınızda en son kullandığınız profilden sağlayıcı hesabınıza giriş yapın.
2. SiopeChat’te `/auth` ile varsayılan tarayıcı oturumunu otomatik içe aktarın, `/auth login <sağlayıcı>` ile geçici tarayıcı penceresinden giriş yapın ya da `/account-add <ad> <sağlayıcı> <çerez_yolu>` ile JSON çerez yükleyin.
3. Oturumun tazeliğini doğrulamak veya otomatik yenilemek için `/account-verify <hesap>` çalıştırın.

## Özellikler

- **Bölünmüş panel çalışma alanı.** Yatay ve dikey olarak en fazla 9 paneli yan yana açın, sağ kenar çubuğundan (`Ctrl+B`) ayrıntıları inceleyin ve düzeni yeniden başlatmada koruyun.
- **Hesaplar ve modeller.** Her panel için ayrı hesap (`F3`), model (`Ctrl+N`) ve destekleyen modellerde düşünme eforu (`Ctrl+E`) seçin.
- **Akış, dallandırma ve işlemler.** Yanıtlar akarken kesintisiz izleyin, turları seçin (`Ctrl+S`), mesaj düzenleyin, yeniden üretin veya aktif akışı bozmadan yan panelde dallandırın (`/branch-split`).
- **Projeler ve not defterleri.** ChatGPT ve Claude projeleri, Gemini not defterleri ve Grok çalışma alanlarında talimatları yönetin, dosya ekleyin/çıkarın ve sohbet taşıyın.
- **Arama, geçmiş ve indirmeler.** Sohbetlerde, mesajlarda, kaynaklarda ve artifact'larda arayın (`Ctrl+F`), konuşmaları Markdown/JSON olarak dışa aktarın ve üretilen dosya/görselleri indirin.

## Sağlayıcı özellikleri

| SiopeChat’te | ChatGPT | Gemini | Claude | Grok |
| --- | --- | --- | --- | --- |
| Canlı yanıt, sohbet geçmişi ve model seçimi | Var | Var | Var | Var |
| Düşünme eforu seçimi | Desteklenen modellerde | Desteklenen modellerde | Desteklenen modellerde | — |
| Mesaj düzenleme ve yanıtı yeniden üretme | Var | Var | Var | Var |
| Sohbeti dallandırma | Var | Var | — | — |
| Geçici veya gizli sohbet | Var | Var | Proje dışında | Çalışma alanı dışında |
| Projeler | Projeler | Gemini defterleri | Projeler | Çalışma alanları |
| Proje talimatları, metin ve dosya kaynakları | Var | Var | Var | Var |
| Mevcut sohbeti projeye taşıma | Var | — | Var | Var |
| Sohbete dosya ekleme | Var | Var | Var | Var |

Tablo, sağlayıcıların SiopeChat üzerinden sunduğu işlevleri gösterir. Model erişimi, düzenlenebilen mesajlar ve dosya türleri sağlayıcıya, hesaba ve sohbete göre değişebilir. Çizgi, SiopeChat’te ilgili seçeneğin sunulmadığını belirtir.

## Performans

Kayıtlı bir sohbeti açtığınızda [SiopeChat Backend][siopechat-backend] yerel SQLite WAL arşivindeki (`siopechat.sqlite3`) geçmişi anında yükler; arka planda yalnızca değişen sohbet ve kataloglar için artımlı eşitleme (diff-sync) çalıştırır. Bellek kullanımını sınırlı bir LRU önbelleğiyle kontrol altında tutar ve panel değiştirildiğinde veya kapatıldığında eski sohbeti bellekten düşürür.

Textual arayüzünde yalnızca ekranda görünen turlar anında çizilir, diğer turlar arka planda hazırlanır; sohbet değişiminde veya `/chat-close` sonrasında render önbellekleri hemen temizlenir. Sağlayıcıdan büyük bloklar halinde gelen yanıtlar ise gerçek `tok/s` hız ölçümünü bozmadan ~45 ms adımlarla akıcı şekilde ekrana verilir.

## Güncelleme

SiopeChat açılışta arka planda PyPI üzerinden yeni sürüm kontrolü yapar ve güncelleme varsa sizi bilgilendirir. Uygulama içinde `/update` çalıştırarak mevcut sürümünüzü, son sürümü, algılanan kurulum yöntemini (`SIOPECHAT_INSTALL_METHOD` veya otomatik tespit) ve yükseltme komutunu görebilirsiniz:

- **`uv tool` / `pipx` / `pip` (Linux ve macOS):** Uygulama içinden `/update apply` çalıştırın (veya `uv tool upgrade siopechat` / `pipx upgrade siopechat` / `python -m pip install -U siopechat`).
- **macOS (Homebrew):** `brew upgrade siopechat`
- **Windows (`winget` / `.msi`):** `winget upgrade TahsinCr.SiopeChat` ya da [Son sürüm][releases] sayfasından yeni `.msi` dosyasını kurun.

## Sık kullanılan kısayollar

| Kısayol | İşlem |
| --- | --- |
| **Enter / Shift+Enter** | Gönderir / Yeni satır ekler |
| **Ctrl+N / Ctrl+E** | Model veya düşünme eforu seçer |
| **Ctrl+O / Ctrl+T / Ctrl+X t / Ctrl+W** | Sohbet açar, yeni/geçici açar veya kapatır |
| **Ctrl+P** | Bir proje içinde yeni sohbet başlatır |
| **Ctrl+X h / Ctrl+X v / Ctrl+X w** | Yatay/dikey böler veya paneli kapatır |
| **Ctrl+X 1..9 / Alt+Ok** | Numaraya veya yöne göre panele odaklanır |
| **Ctrl+B** | Sağ detay kenar çubuğunu açar/kapar |
| **Ctrl+S / Ctrl+F** | Yanıt seçer / Sohbet, mesaj ve kaynak arar |
| **F1 / F2 / F3** | `/help`, `/shortcut` veya `/account-list` açar |

Terminaliniz **Shift+Enter** tuşlarını **Enter** olarak iletiyorsa yeni satır için **Ctrl+J** kullanın. macOS’ta terminal **Command** tuşunu uygulamaya iletiyorsa **Ctrl** yerine kullanabilirsiniz.

Dili `/lang` (`en`, `tr`, `ru`) ile, kısayolları `/shortcut-edit` ile değiştirebilirsiniz.

## Yerel veriler

SiopeChat geçmişi ve meta verileri işletim sisteminizin standart config/data/cache dizinlerindeki `siopechat.sqlite3` dosyasında saklar; indirmeleri `<OS İndirilenler>/SiopeChat` klasörüne yazar. Tüm yollar `SIOPECHAT_HOME` (taşınabilir kök) veya `SIOPECHAT_CONFIG_DIR`, `SIOPECHAT_DATA_DIR`, `SIOPECHAT_CACHE_DIR`, `SIOPECHAT_DOWNLOADS_DIR`, `SIOPECHAT_ARTIFACTS_DIR` ve `SIOPECHAT_SESSIONS_DIR` değişkenleriyle özelleştirilebilir. Depo başlatıcıları (`siopechat.sh` / `siopechat.ps1`) varsayılan olarak `SIOPECHAT_PORTABLE=1` kullanır. Desteklenen geçici sohbetler yerel arşive kaydedilmez.

## Bağımlılıklar

- [SiopeChat Backend][siopechat-backend] · Asenkron uygulama servisleri, SQLite WAL arşivi, OS dizinleri ve güncelleme kontrolü
- [Textual][textual] · Bölünmüş panel terminal arayüzü, klavye kısayolları, fare seçimi ve Markdown gösterimi
- [FlowCoord][flowcoord] · Arka plan görev kapsamları ve yaşam döngüsü eşgüdümü
- [orjson][orjson] · Ayarlar, dil dosyaları ve dışa aktarım için hızlı JSON serileştirme

[ci-shield]: https://img.shields.io/github/actions/workflow/status/TahsinCr/siopechat/ci.yml?branch=main&style=for-the-badge&label=CI
[ci-url]: https://github.com/TahsinCr/siopechat/actions/workflows/ci.yml?query=branch%3Amain
[pypi-shield]: https://img.shields.io/pypi/v/siopechat?style=for-the-badge&logo=pypi&logoColor=white
[pypi-url]: https://pypi.org/project/siopechat/
[python-shield]: https://img.shields.io/badge/Python-3.10%2B-3776AB.svg?style=for-the-badge&logo=python&logoColor=white
[python-url]: https://www.python.org/downloads/
[license-shield]: https://img.shields.io/badge/license-GPL--3.0--only-blue.svg?style=for-the-badge
[readme-en]: README.md
[readme-ru]: README-RU.md
[repository]: https://github.com/TahsinCr/siopechat
[changelog]: CHANGELOG.md
[releases]: https://github.com/TahsinCr/siopechat/releases/latest
[license]: LICENSE
[siopechat-backend]: https://github.com/TahsinCr/siopechat-backend
[textual]: https://github.com/Textualize/textual
[flowcoord]: https://github.com/TahsinCr/python-flowcoord
[orjson]: https://github.com/ijl/orjson
[install]: #kurulum
[account]: #hesap-bağlama
[providers]: #sağlayıcı-özellikleri
[performance]: #performans
[updates]: #güncelleme
[dependencies]: #bağımlılıklar
