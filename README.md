# Ford Fiesta Mk6 GEM Gizli Özellik ve Teşhis Aracı

2002–2008 Ford Fiesta Mk6'nın konfor beynine (GEM/BCM, `0x726`) ELM327 ile bağlanan Python + Streamlit uygulaması. Beyin MS-CAN hattında (125 kbps) eski Ford KWP2000 protokolüyle konuşuyor.

Ne yapıyor:

- GEM ayar bloklarını okur (`21 01`–`21 03`, `21 F0`–`21 F9`).
- Haritası çıkarılmış 6 ayarın açık/kapalı durumunu gösterir: üçlü sinyal, devirli otomatik kilit, acil fren lambası, otomatik far, eve geliş farı, alarm.
- Arıza kodlarını okur ve siler (`18 00 FF 00` / `14 FF 00`).
- Simülatör moduyla araç olmadan denenebilir.

**Gerçek araca yazmaz.** GEM, yazmadan önce Ford'a özel bir seed/key anahtarı istiyor ve o anahtar bu uygulamada yok. Ayarları [FORScan](https://forscan.org) (Extended lisans) ile yazın; bu uygulama okuma, harita ve teşhis içindir.

## Gerekenler

- Windows ve Python 3.11
- HS/MS anahtarlı bir ELM327 adaptör (MS-CAN için anahtar **MS** konumunda)
- Araçta kontak açık, motor kapalı

## Kurulum

```
cd car-configure
pip install -r requirements.txt
streamlit run app.py
```

## Araçlar

- `tools/gem_snapshot.py`: GEM bloklarının anlık görüntüsünü alır ve iki görüntüyü bit düzeyinde karşılaştırır. Hiçbir şey yazmaz.
- `tools/seed_goster.py`: Yalnızca güvenlik tohumunu ister (`10 85` → `27 01`). Anahtar göndermez, yazma yapmaz.

## Yeni bir ayarın adresini bulmak

1. FORScan'de **Disconnect** (COM portunu aynı anda tek program kullanabilir).
2. `python tools/gem_snapshot.py snap snapshots/once.json`
3. FORScan'e bağlanın, **tek bir ayarı** değiştirip yazın, kontağı kapatıp açın, tekrar Disconnect.
4. `python tools/gem_snapshot.py snap snapshots/sonra.json`
5. `python tools/gem_snapshot.py diff snapshots/once.json snapshots/sonra.json`
6. Değişen (blok, bayt, bit) o ayarın adresidir; `config_map/gem_726_map.json` ve `data/features_catalog.json` dosyalarına ekleyin.

## Uyarı

Ayar haritası yalnızca Fiesta Mk6 (6S6T) GEM'i için doğrulandı; başka araçlarda adresler, hat hızı ve protokol farklıdır. Her değişiklikten önce FORScan'de yedek alın. Kendi aracınızdaki her işlem sizin sorumluluğunuzdadır.

İkonlar: [Lucide](https://lucide.dev) (ISC lisansı, `car-configure/assets/icons/LICENSE.txt`).
