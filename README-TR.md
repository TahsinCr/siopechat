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

[Kurulum][install] · [Hesap bağlama][account] · [Sağlayıcıları karşılaştır][providers] · [Performans][performance] · [Bağımlılıklar][dependencies]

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

**Windows Kurulum Paketi (`.msi`, Python gerektirmez)**

[Son sürüm][releases] sayfasından `siopechat-<sürüm>-win-x64.msi` dosyasını indirip kurun ve Windows Terminal üzerinden `siopechat` yazarak çalıştırın.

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
2. SiopeChat’te **Ayarlar → Hesaplar** bölümünden ilgili hesabı ekleyin veya seçin.
3. Oturumu içe aktarmak ve doğrulamak için **Profil ile doğrula** seçeneğini kullanın. Oturum sona ererse tarayıcıda yeniden giriş yapıp bu adımı tekrarlayın.

## Özellikler

- **Sekmeler ve bölünmüş görünüm.** Taslağınızı ve kaydırma konumunuzu kaybetmeden sohbetler arasında geçin. Dört sohbete kadar yan yana açabilir, bu düzeni çalışma alanı olarak kaydedebilirsiniz.
- **Hesaplar ve modeller.** Hesaplar arasında geçiş yapıp her birine sunulan modelleri seçin. Model destekliyorsa düşünme düzeyini ayarlayın.
- **Canlı yanıtlar.** Yanıtı geldikçe okuyun. Bir yanıt sürerken başka bir sekmeye geçebilirsiniz. Sağlayıcı destekliyorsa mesajı düzenleyin, yanıtı yeniden alın veya sohbeti dallandırın.
- **Projeler ve defterler.** ChatGPT ve Claude projeleriyle, Gemini defterleriyle veya Grok çalışma alanlarıyla çalışın. Sağlayıcının sunduğu talimat, kaynak ve sohbet taşıma seçeneklerini kullanın.
- **Geçmiş ve indirmeler.** Arşivdeki sohbetleri yeniden açın, konuşmaları düz metin veya JSON olarak dışa aktarın ve üretilen dosyaları indirme yöneticisinden takip edin.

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

Kayıtlı bir sohbeti açtığınızda önce arşivdeki geçmiş görünür. Yeni mesajlar varsa arka planda alınır. Yanıt akmaya başladığında terminal ilk metni hemen çizer. Sonraki parçaları gruplar hâlinde işleyerek arayüzün akıcı kalmasını sağlar.

Bu akışın temelinde [WebAI Provider 2.0][webai-provider-pypi] var. Motor, web oturumlarını yönetir. Kullanılabilir bağlantıları, güncel model listelerini ve sohbeti sürdürmek için gereken bilgileri yeniden kullanır. Siz mesajı yazarken SiopeChat, uygun sohbetlerde bir sonraki gönderimin hazırlığına başlayabilir. Böylece gönder tuşuna bastığınızda daha az hazırlık işi kalır. Modelin yanıt vermeye ne zaman başlayacağı sağlayıcıya ve ağ koşullarına bağlıdır.

## Sık kullanılan kısayollar

| Kısayol | İşlem |
| --- | --- |
| **Ctrl+P** | Komut paletini aç |
| **Ctrl+T / Ctrl+W** | Sekme aç veya kapat |
| **Alt+Sol / Alt+Sağ** | Sekmeler arasında geç |
| **Alt+J** | İndirmeleri aç |
| **F5 / F12** | Ayarları veya Hesapları aç |
| **F1** | Kısayol yardımını aç |

**Ayarlar → Genel → Dil** bölümünden İngilizce, Türkçe veya Rusça arayüzü seçebilirsiniz. Tuş atamalarını **Ayarlar → Kısayollar** bölümünden düzenleyebilirsiniz.

## Yerel veriler

SiopeChat, sohbet geçmişini ve kaynak bilgilerini yerel SQLite arşivinde tutar. Depo başlatıcıları varsayılan olarak taşınabilir modu kullanır ve verileri depo dizinine kaydeder. İşletim sisteminizin kullanıcı dizinlerini kullanmak için başlatmadan önce `SIOPECHAT_PORTABLE=0` ayarlayın. İndirme klasörünü ayarlardan seçebilirsiniz. Desteklenen geçici sohbetler yerel arşive kaydedilmez. Sağlayıcının saklama kuralları geçerlidir.

Eski bir sürümden geçiyorsanız arşivdeki `archive.sqlite3` dosyasını ve varsa `files/` dizinini yükseltmeden önce yedekleyin.

## Bağımlılıklar

- [SiopeChat Backend][siopechat-backend] · Asenkron uygulama servisleri, SQLite WAL arşivi, OS dizinleri ve güncelleme kontrolü ([WebAI Provider][webai-provider] altyapısıyla)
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
[webai-provider-pypi]: https://pypi.org/project/webai-provider/2.1.4/
[webai-provider]: https://github.com/TahsinCr/webai-provider
[textual]: https://github.com/Textualize/textual
[flowcoord]: https://github.com/TahsinCr/python-flowcoord
[orjson]: https://github.com/ijl/orjson
[install]: #kurulum
[account]: #hesap-bağlama
[providers]: #sağlayıcı-özellikleri
[performance]: #performans
[dependencies]: #bağımlılıklar
