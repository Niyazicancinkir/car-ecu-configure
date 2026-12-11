# Ford Fiesta Mk6 GEM Gizli Özellik ve Teşhis Aracı

2002–2008 Ford Fiesta Mk6'nın konfor beynine (GEM/BCM, `0x726`) bir ELM327 kablosuyla bağlanan Python + Streamlit uygulaması. Sanayideki ustanın "bu arabada gizli özellik yok" dediği beynin ayar haritasını çıkarmak için yazıldı.

## Ne yapıyor

- **Bağlanır:** GEM, OBD soketinin 3 ve 11. pinlerindeki MS-CAN hattında 125 kbps ile konuşuyor. Telefondaki standart OBD uygulamalarının çoğu yalnızca 500 kbps'lik HS-CAN hattına (pin 6 ve 14) baktığı için bu beyni göremiyor.
- **Okur:** GEM'in ayar bloklarını eski Ford KWP2000 protokolüyle okur (`21 01`–`21 03`, `21 F0`–`21 F9`).
- **Gösterir:** Haritası çıkarılmış ayarların açık/kapalı durumunu kartlarla gösterir; haritası olmayanlar "harita bekleniyor" olarak kilitli durur.
- **Arıza kodlarını okur ve siler:** `18 00 FF 00` ile okur, `14 FF 00` ile siler. Kod silmek tamir değildir; gerçek bir arıza varsa kod geri gelir.
- **Simülatör:** Araç olmadan da denenebilir.

## Gerçek araca neden yazmıyor?

GEM, yazmadan önce bir güvenlik el sıkışması istiyor: `27 01` ile bir tohum (seed) veriyor, doğru anahtar (`27 02`) gelmeden yazdırmıyor. Anahtarı hesaplayan formül Ford'a özel ve bu beyin için doğrulanmış bir formül bulunamadı. Tahminle denemek modülü kilitleyebileceği için uygulama **gerçek araçta yazma yapmaz**. Ayarlar [FORScan](https://forscan.org) ile yazılır (yazma için Extended lisans gerekir; 2 aylık deneme ücretsiz). Uygulamanın yazma akışı yalnızca simülatörde çalışır.

## Haritası çıkarılan ayarlar

Hepsi FORScan'de tek tek değiştirilip `gem_snapshot` ile doğrulandı. Bayt ve bit sıfırdan sayılır; `1` = açık.

| Ayar | Blok | Bayt | Bit |
|---|---|---|---|
| Alarm sistemi | `21 01` | 1 | 7 |
| Devirli otomatik kilit (araç hareket edince kilitlenir) | `21 02` | 2 | 7 |
| Acil fren lambası (sert frende dörtlüler yanar) | `21 02` | 2 | 5 |
| Üç kez yanıp sönen sinyal | `21 02` | 2 | 3 |
| Otomatik far | `21 02` | 3 | 5 |
| Eve geliş farı | `21 02` | 3 | 7 |

FORScan bu GEM'de toplam 50 ayar gösteriyor; kalan 44'ü katalogda (`data/features_catalog.json`) haritası bekleyen ayarlar olarak duruyor.

## Gerekenler

- Windows ve Python 3.11
- **HS/MS anahtarlı** bir ELM327 adaptör (GEM'e bağlanmak için anahtar **MS** konumunda olmalı)
- Araçta kontak açık, motor kapalı

## Kurulum ve çalıştırma

```
cd car-configure
pip install -r requirements.txt
streamlit run app.py
```

Sol menüden bir mod seçin:

- **🧪 Simülasyon / Demo Modu:** Araç gerekmez; sanal bir GEM gerçek araçtan alınmış değerlerle yanıt verir.
- **🚗 Gerçek Araç (USB ELM327):** Adaptörün COM portunu seçip bağlanın.

Bağlantıda uygulama mevcut ayarların yedeğini `backups/` klasörüne alır. Üstteki sekmelerden **Gizli Özellikler** ve **Arıza Kodları (DTC)** arasında geçilir; komut akışının tamamı en alttaki **İşlem Günlüğü** panelinde görünür.

## Araçlar

```
python tools/gem_snapshot.py snap snapshots/once.json
python tools/gem_snapshot.py diff snapshots/once.json snapshots/sonra.json
python tools/seed_goster.py COM3
```

- `tools/gem_snapshot.py`: GEM bloklarının anlık görüntüsünü alır ve iki görüntüyü bit düzeyinde karşılaştırır. Hiçbir şey yazmaz.
- `tools/seed_goster.py`: Yalnızca güvenlik tohumunu ister (`10 85` → `27 01`) ve normal oturuma döner. Anahtar göndermez, yazma yapmaz.

COM portunu aynı anda tek program kullanabilir; bu araçları çalıştırmadan önce uygulamada ve FORScan'de bağlantıyı kesin.

## Yeni bir ayarın adresini bulmak

1. FORScan'de **Disconnect**.
2. `python tools/gem_snapshot.py snap snapshots/once.json`
3. FORScan'e bağlanın, **tek bir ayarı** değiştirip yazın, kontağı kapatıp açın, tekrar Disconnect.
4. `python tools/gem_snapshot.py snap snapshots/sonra.json`
5. `python tools/gem_snapshot.py diff snapshots/once.json snapshots/sonra.json`
6. Değişen (blok, bayt, bit) o ayarın adresidir. `config_map/gem_726_map.json` dosyasına ekleyin ve `data/features_catalog.json` içinde ayarı `mapped: true` yapın; ayar kilitli listeden açılabilir kartlara geçer.

Bulduğunuz yeni adresleri pull request olarak gönderebilirsiniz.

## Proje yapısı

```
car-configure/
├── app.py                  Streamlit arayüzü
├── core/
│   ├── connection.py       ELM327 köprüsü, protokol tespiti (MS-CAN 125 kbps)
│   ├── uds_protocol.py     KWP2000 / UDS istekleri, arıza kodları
│   ├── config_manager.py   Katalog, yedekleme
│   └── simulator.py        Sanal GEM
├── config_map/             Doğrulanmış ayar adresleri
├── data/                   50 ayarlık katalog
├── tools/                  gem_snapshot, seed_goster
└── assets/icons/           Lucide ikonları
```

## Uyarı

Ayar haritası yalnızca Fiesta Mk6 (6S6T) GEM'i için doğrulandı. Başka araçlarda ve kasalarda adresler, hat hızı ve protokol farklıdır. FORScan'de her yazmadan önce yedek alın; yanlış bir yazma camları, silecekleri ve merkezi kilidi etkileyebilir. Kendi aracınızda yaptığınız her işlem sizin sorumluluğunuzdadır.

## Lisans

[MIT](LICENSE). İkonlar [Lucide](https://lucide.dev) projesinden, ISC lisansıyla (`car-configure/assets/icons/LICENSE.txt`).
