"""UDS (ISO 14229) servis katmanı.

Desteklenen servisler:
- 0x22 ReadDataByIdentifier   : DID (As-Built) konfigürasyon okuma
- 0x2E WriteDataByIdentifier  : DID konfigürasyon yazma
- 0x27 SecurityAccess         : Seed/Key güvenlik kilidi açma
- 0x19 ReadDTCInformation     : Arıza kodu (DTC) okuma
- 0x14 ClearDiagnosticInfo    : Arıza kodu silme

Bu katman, altındaki taşıyıcıdan (gerçek ELM327 veya sanal ECU) bağımsızdır;
taşıyıcı nesnenin tek yapması gereken `request(tx_id, payload) -> bytes`
arabirimini sunmaktır.
"""

from __future__ import annotations

from typing import Callable, Optional


# ---------------------------------------------------------------------------
# Modül adresleri (Ford HS-CAN 11-bit ID'leri; yanıt adresi = istek + 0x08)
# ---------------------------------------------------------------------------
MODULE_ADDR = {
    "BCM": 0x726,  # Gövde Kontrol Modülü (GEM/BCM)
    "IPC": 0x720,  # Gösterge Paneli (Instrument Panel Cluster)
    "PCM": 0x7E0,  # Motor Kontrol Ünitesi (Powertrain)
}

MODULE_LABEL = {
    "BCM": "726 — BCM/GEM (Gövde Kontrol Modülü)",
    "IPC": "720 — IPC (Gösterge Paneli)",
    "PCM": "7E0 — PCM (Motor Kontrol Ünitesi)",
}

# UDS Negatif Yanıt Kodları (NRC) — Türkçe açıklamalar
NRC_TEXT = {
    0x10: "Genel ret (generalReject)",
    0x11: "Servis desteklenmiyor",
    0x12: "Alt fonksiyon desteklenmiyor",
    0x13: "Hatalı mesaj uzunluğu / format",
    0x22: "Koşullar uygun değil (kontak/hız durumu)",
    0x31: "İstek aralık dışı (geçersiz DID)",
    0x33: "Güvenlik erişimi reddedildi (önce SecurityAccess gerekli)",
    0x35: "Geçersiz anahtar (Seed/Key hatalı)",
    0x36: "Deneme sayısı aşıldı",
    0x78: "İşlem sürüyor, yanıt bekleniyor",
}

# ---------------------------------------------------------------------------
# DTC kütüphanesi — Türkçe açıklama ve olası sebepler
# ---------------------------------------------------------------------------
DTC_LIBRARY = {
    "B10AC": {
        "desc": "Yağmur Sensörü İletişim Hatası",
        "cause": (
            "BCM, yağmur/far sensöründen veri bekliyor ancak sensör yanıt vermiyor. "
            "Yeni açılan bir gizli özellik (Yağmur Sensörü Otomatik Far Desteği) araçta "
            "bulunmayan bir sensörü arıyor olabilir."
        ),
    },
    "U0231": {
        "desc": "Park Yardım Modülü (PAM) ile İletişim Kesildi",
        "cause": (
            "IPC, CAN hattında park asistanı modülünü bulamıyor. Yeni açılan bir gizli "
            "özellik (Park Sensörü Mesafe Göstergesi) araçta bulunmayan bir modülü "
            "arıyor olabilir."
        ),
    },
    "P0500": {
        "desc": "Araç Hız Sensörü (VSS) Devre Arızası",
        "cause": "Geçmişte kaydedilmiş hız sinyali kesintisi. Kablo/soket teması veya eski bir arıza kaydı olabilir.",
    },
    "U0155": {
        "desc": "Gösterge Paneli (IPC) ile İletişim Kaybı",
        "cause": "CAN hattında IPC modülünden yanıt alınamadı. Genellikle gevşek soket veya düşük akü voltajı kaynaklıdır.",
    },
}


class UDSError(Exception):
    """UDS haberleşme / negatif yanıt hatası."""


# ---------------------------------------------------------------------------
# DTC kodlama / çözme yardımcıları (ISO 14229-1 / SAE J2012 3-bayt format)
# ---------------------------------------------------------------------------
_LETTER_BITS = {"P": 0b00, "C": 0b01, "B": 0b10, "U": 0b11}
_BITS_LETTER = {v: k for k, v in _LETTER_BITS.items()}


def encode_dtc(code: str) -> bytes:
    """'B10AC' gibi bir DTC metnini 3 baytlık UDS formatına çevirir.

    1. bayt yapısı: [2 bit harf][2 bit ilk rakam][4 bit ikinci rakam]
    Örnek: B10AC -> harf B(0b10), '1'(0b01), '0'(0x0) => 0x90, ardından 0xAC
    """
    letter = code[0].upper()
    d1 = int(code[1])              # ilk rakam yalnızca 0-3 olabilir
    d2 = int(code[2], 16)          # ikinci karakter hex rakamdır
    rest = int(code[3:5], 16)      # son iki karakter tek bayt
    b1 = (_LETTER_BITS[letter] << 6) | ((d1 & 0x03) << 4) | (d2 & 0x0F)
    return bytes([b1, rest, 0x00])  # 3. bayt: arıza alt tipi (failure type) — 0x00


def decode_dtc(b1: int, b2: int, _b3: int = 0) -> str:
    """3 baytlık UDS DTC verisini 'B10AC' biçimindeki metne çevirir."""
    letter = _BITS_LETTER[(b1 >> 6) & 0x03]   # üst 2 bit -> P/C/B/U harfi
    d1 = (b1 >> 4) & 0x03                      # sonraki 2 bit -> ilk rakam
    d2 = b1 & 0x0F                             # alt 4 bit -> ikinci rakam (hex)
    return f"{letter}{d1}{d2:X}{b2:02X}"


# DTC durum baytı (statusOfDTC) bitleri:
#   bit0 testFailed, bit2 pendingDTC, bit3 confirmedDTC
STATUS_BYTES = {"Aktif": 0x09, "Beklemede": 0x04, "Geçmiş": 0x08}


def decode_status(status: int) -> str:
    """Durum baytını kullanıcı dostu Türkçe etikete çevirir."""
    if status & 0x01 and status & 0x08:
        return "Aktif"
    if status & 0x04:
        return "Beklemede"
    if status & 0x08:
        return "Geçmiş"
    return "Aktif" if status & 0x01 else "Geçmiş"


def dtc_info(code: str) -> dict:
    entry = DTC_LIBRARY.get(code, {})
    return {
        "desc": entry.get("desc", "Tanımsız arıza kodu"),
        "cause": entry.get("cause", "Detaylı bilgi için servis dokümantasyonuna bakın."),
    }


# ---------------------------------------------------------------------------
# UDS İstemcisi
# ---------------------------------------------------------------------------
class UDSClient:
    """Taşıyıcı (transport) üzerinden UDS servislerini çalıştıran istemci."""

    def __init__(self, transport, logger: Optional[Callable[[str], None]] = None):
        self.transport = transport
        self._logger = logger or (lambda msg: None)

    # -- yardımcılar --------------------------------------------------------
    def _log(self, msg: str) -> None:
        self._logger(msg)

    @staticmethod
    def _hex(data: bytes) -> str:
        return " ".join(f"{b:02X}" for b in data)

    def _request(self, module: str, payload: bytes) -> bytes:
        """İsteği gönderir, yanıtı loglar ve negatif yanıtları (0x7F) ayıklar."""
        addr = MODULE_ADDR[module]
        self._log(f"TX [{addr:03X}] → {self._hex(payload)}")
        resp = self.transport.request(addr, payload)
        if not resp:
            raise UDSError(f"{module} modülünden yanıt alınamadı (NO DATA)")
        self._log(f"RX [{addr + 8:03X}] ← {self._hex(resp)}")
        if resp[0] == 0x7F:  # Negatif yanıt: 7F <servis> <NRC>
            nrc = resp[2] if len(resp) > 2 else 0x10
            raise UDSError(f"Negatif yanıt (NRC 0x{nrc:02X}): {NRC_TEXT.get(nrc, 'Bilinmeyen hata')}")
        return resp

    # -- 0x22 ReadDataByIdentifier ------------------------------------------
    def read_did(self, module: str, did: int) -> bytes:
        """DID (örn. 0xDE01) içeriğini okur ve veri baytlarını döndürür."""
        # İstek: 22 <DID_hi> <DID_lo>  — Beklenen yanıt: 62 <DID_hi> <DID_lo> <data...>
        payload = bytes([0x22, (did >> 8) & 0xFF, did & 0xFF])
        resp = self._request(module, payload)
        if resp[0] != 0x62 or len(resp) < 4:
            raise UDSError(f"Beklenmeyen 0x22 yanıtı: {self._hex(resp)}")
        return resp[3:]

    # -- 0x27 SecurityAccess --------------------------------------------------
    def security_access(self, module: str) -> None:
        """Seed/Key el sıkışmasıyla modülün yazma kilidini açar.

        NOT: Gerçek araçlarda key algoritması üreticiye/modele özeldir.
        Burada demo amaçlı basit bir XOR algoritması kullanılır.
        """
        # Adım 1: 27 01 -> modül bize 'seed' (tohum) gönderir
        resp = self._request(module, bytes([0x27, 0x01]))
        if resp[0] != 0x67:
            raise UDSError(f"SecurityAccess seed hatası: {self._hex(resp)}")
        seed = resp[2:]
        self._log(f"   Seed alındı: {self._hex(seed)}")
        # Adım 2: Her seed baytını 0xA5 ile XOR'layarak 'key' üret (demo algoritması)
        key = bytes(b ^ 0xA5 for b in seed)
        self._log(f"   Key hesaplandı: {self._hex(key)}")
        resp = self._request(module, bytes([0x27, 0x02]) + key)
        if resp[0] != 0x67 or resp[1] != 0x02:
            raise UDSError("SecurityAccess anahtarı kabul edilmedi")
        self._log("   🔓 Güvenlik erişimi açıldı")

    # -- 0x2E WriteDataByIdentifier -------------------------------------------
    def write_did(self, module: str, did: int, data: bytes) -> None:
        """DID içeriğini yazar (önce security_access çağrılmış olmalıdır)."""
        # İstek: 2E <DID_hi> <DID_lo> <data...> — Beklenen yanıt: 6E <DID_hi> <DID_lo>
        payload = bytes([0x2E, (did >> 8) & 0xFF, did & 0xFF]) + bytes(data)
        resp = self._request(module, payload)
        if resp[0] != 0x6E:
            raise UDSError(f"Yazma onayı alınamadı: {self._hex(resp)}")

    # -- 0x19 ReadDTCInformation ----------------------------------------------
    def read_dtcs(self, module: str) -> list[dict]:
        """reportDTCByStatusMask (19 02 AF) ile modüldeki arıza kodlarını okur."""
        payload = bytes([0x19, 0x02, 0xAF])
        resp = self._request(module, payload)
        if resp[0] != 0x59:
            raise UDSError(f"Beklenmeyen 0x19 yanıtı: {self._hex(resp)}")
        dtcs = []
        # Yanıt: 59 02 <availabilityMask> ardından her DTC için 4 bayt (3 bayt kod + 1 bayt durum)
        records = resp[3:]
        for i in range(0, len(records) - 3, 4):
            code = decode_dtc(records[i], records[i + 1], records[i + 2])
            status = decode_status(records[i + 3])
            info = dtc_info(code)
            dtcs.append(
                {
                    "code": code,
                    "module": module,
                    "status": status,
                    "desc": info["desc"],
                    "cause": info["cause"],
                }
            )
        return dtcs

    # -- 0x14 ClearDiagnosticInformation ---------------------------------------
    def clear_dtcs(self, module: str) -> None:
        """14 FF FF FF — modüldeki tüm arıza kodu gruplarını siler."""
        resp = self._request(module, bytes([0x14, 0xFF, 0xFF, 0xFF]))
        if resp[0] != 0x54:
            raise UDSError(f"DTC silme onayı alınamadı: {self._hex(resp)}")
