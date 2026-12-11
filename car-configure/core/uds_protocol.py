"""UDS (ISO 14229) ve OBD-II Fallback servis katmanı.

Desteklenen servisler:
- 0x22 ReadDataByIdentifier   : DID (As-Built) konfigürasyon okuma
- 0x2E WriteDataByIdentifier  : DID konfigürasyon yazma
- 0x27 SecurityAccess         : Seed/Key güvenlik kilidi açma
- 0x19 ReadDTCInformation     : Arıza kodu (DTC) okuma (+ OBD Mode 03/07 fallback)
- 0x14 ClearDiagnosticInfo    : Arıza kodu silme (+ OBD Mode 04 fallback)
"""

from __future__ import annotations

from typing import Callable, Optional


# ---------------------------------------------------------------------------
# Modül adresleri (Ford CAN 11-bit ID'leri; yanıt adresi = istek + 0x08)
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
            "BCM/GEM, yağmur/far sensöründen veri bekliyor ancak sensör yanıt vermiyor. "
            "Yeni açılan bir gizli özellik araçta bulunmayan bir sensörü arıyor olabilir."
        ),
    },
    "U0231": {
        "desc": "Park Yardım Modülü (PAM) ile İletişim Kesildi",
        "cause": (
            "IPC, CAN hattında park asistanı modülünü bulamıyor. Yeni açılan bir gizli "
            "özellik araçta bulunmayan bir modülü arıyor olabilir."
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
# DTC kodlama / çözme yardımcıları
# ---------------------------------------------------------------------------
_LETTER_BITS = {"P": 0b00, "C": 0b01, "B": 0b10, "U": 0b11}
_BITS_LETTER = {v: k for k, v in _LETTER_BITS.items()}


def encode_dtc(code: str) -> bytes:
    """'B10AC' gibi bir DTC metnini 3 baytlık UDS formatına çevirir."""
    letter = code[0].upper()
    d1 = int(code[1])
    d2 = int(code[2], 16)
    rest = int(code[3:5], 16)
    b1 = (_LETTER_BITS[letter] << 6) | ((d1 & 0x03) << 4) | (d2 & 0x0F)
    return bytes([b1, rest, 0x00])


def decode_dtc(b1: int, b2: int, _b3: int = 0) -> str:
    """2 veya 3 baytlık DTC verisini 'B10AC' biçimindeki metne çevirir."""
    letter = _BITS_LETTER[(b1 >> 6) & 0x03]
    d1 = (b1 >> 4) & 0x03
    d2 = b1 & 0x0F
    return f"{letter}{d1}{d2:X}{b2:02X}"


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


def decode_kwp_status(status: int) -> str:
    """KWP2000 (ISO 14230) durum baytı: bit 6-5 = kayıt durumu."""
    state = (status >> 5) & 0x03
    return {0b11: "Aktif", 0b10: "Beklemede"}.get(state, "Geçmiş")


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
    """Taşıyıcı (transport) üzerinden UDS ve OBD-II servislerini çalıştıran istemci."""

    def __init__(self, transport, logger: Optional[Callable[[str], None]] = None):
        self.transport = transport
        self._logger = logger or (lambda msg: None)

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
            reason = getattr(self.transport, "last_error", "") or "NO DATA"
            if reason == "CAN ERROR":
                hint = ("Adaptör CAN hattını göremiyor: baud hızı ya da "
                        "HS/MS-CAN switch konumu yanlış olabilir.")
            else:
                hint = "Bu kasa/protokolde ilgili modül aktif olmayabilir."
            raise UDSError(f"{module} ({addr:03X}) modülünden yanıt alınamadı ({reason}). {hint}")
        self._log(f"RX [{addr + 8:03X}] ← {self._hex(resp)}")
        if resp[0] == 0x7F:
            nrc = resp[2] if len(resp) > 2 else 0x10
            raise UDSError(f"Negatif yanıt (NRC 0x{nrc:02X}): {NRC_TEXT.get(nrc, 'Bilinmeyen hata')}")
        return resp

    def probe_available_modules(self) -> list[str]:
        """Hangi modüllerin (BCM, IPC, PCM) canlı yanıt verdiğini kontrol eder."""
        # Negatif yanıt (7F ..) da modülün hatta olduğunu gösterir; ör. eski Ford
        # KWP2000 modülleri UDS '3E 00' isteğine '7F 3E 12' döner ama '3E 01' kabul eder.
        alive = []
        for mod, addr in MODULE_ADDR.items():
            for payload in (b"\x3E\x00", b"\x3E\x01", b"\x01\x00"):
                self._log(f"TX [{addr:03X}] → {self._hex(payload)}")
                resp = self.transport.request(addr, payload)
                if resp:
                    self._log(f"RX [{addr + 8:03X}] ← {self._hex(resp)}")
                    alive.append(mod)
                    break
        return alive

    # -- 0x22 ReadDataByIdentifier ------------------------------------------
    def read_did(self, module: str, did: int) -> bytes:
        """DID (örn. 0xDE01) içeriğini okur ve veri baytlarını döndürür."""
        payload = bytes([0x22, (did >> 8) & 0xFF, did & 0xFF])
        resp = self._request(module, payload)
        if resp[0] != 0x62 or len(resp) < 4:
            raise UDSError(f"Beklenmeyen 0x22 yanıtı: {self._hex(resp)}")
        return resp[3:]

    # -- 0x21 ReadDataByLocalIdentifier (eski Ford KWP2000) -------------------
    def read_local_id(self, module: str, lid: int) -> bytes:
        """0x21 ile yerel kimlik bloğunu okur (eski Ford GEM konfigürasyonu).

        Yanıt: 61 <lid> <veri...> → yalnızca veri baytları döndürülür.
        """
        resp = self._request(module, bytes([0x21, lid & 0xFF]))
        if resp[0] != 0x61 or len(resp) < 2:
            raise UDSError(f"Beklenmeyen 0x21 yanıtı: {self._hex(resp)}")
        return resp[2:]

    # -- 0x3B WriteDataByLocalIdentifier (eski Ford KWP2000) ------------------
    def write_local_id(self, module: str, lid: int, data: bytes) -> None:
        """0x3B ile yerel kimlik bloğunu yazar (önce security_access gerekir).

        NOT: Gerçek GEM, yazmadan önce 10 85 oturumu + Ford'a özel seed/key
        güvenlik erişimi ister. O anahtar bizde olmadığından gerçek araçta bu
        çağrı güvenlik aşamasında başarısız olur; yazma FORScan ile yapılır.
        """
        resp = self._request(module, bytes([0x3B, lid & 0xFF]) + bytes(data))
        if resp[0] != 0x7B:
            raise UDSError(f"0x3B yazma onayı alınamadı: {self._hex(resp)}")

    # -- 0x27 SecurityAccess --------------------------------------------------
    def security_access(self, module: str) -> None:
        """Seed/Key el sıkışmasıyla modülün yazma kilidini açar."""
        resp = self._request(module, bytes([0x27, 0x01]))
        if resp[0] != 0x67:
            raise UDSError(f"SecurityAccess seed hatası: {self._hex(resp)}")
        seed = resp[2:]
        self._log(f"   Seed alındı: {self._hex(seed)}")
        key = bytes(b ^ 0xA5 for b in seed)
        self._log(f"   Key hesaplandı: {self._hex(key)}")
        resp = self._request(module, bytes([0x27, 0x02]) + key)
        if resp[0] != 0x67 or resp[1] != 0x02:
            raise UDSError("SecurityAccess anahtarı kabul edilmedi")
        self._log("   🔓 Güvenlik erişimi açıldı")

    # -- 0x2E WriteDataByIdentifier -------------------------------------------
    def write_did(self, module: str, did: int, data: bytes) -> None:
        """DID içeriğini yazar (önce security_access çağrılmış olmalıdır)."""
        payload = bytes([0x2E, (did >> 8) & 0xFF, did & 0xFF]) + bytes(data)
        resp = self._request(module, payload)
        if resp[0] != 0x6E:
            raise UDSError(f"Yazma onayı alınamadı: {self._hex(resp)}")

    # -- 0x19 ReadDTCInformation (+ OBD Mode 03/07 Fallback) ------------------
    def read_dtcs(self, module: str) -> list[dict]:
        """Sırayla UDS (19 02 AF), KWP2000 (18 00 FF 00) ve OBD Mode 03 ile DTC okur."""
        try:
            payload = bytes([0x19, 0x02, 0xAF])
            resp = self._request(module, payload)
            if resp[0] == 0x59:
                dtcs = []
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
        except UDSError:
            pass

        # Eski Ford modülleri (KWP2000): 18 00 FF 00 → 58 <adet> [DTC_hi DTC_lo durum]...
        try:
            self._log(f"ℹ️ {module} için KWP2000 0x18 (ReadDTCByStatus) deneniyor...")
            resp = self._request(module, bytes([0x18, 0x00, 0xFF, 0x00]))
            if resp[0] == 0x58:
                dtcs = []
                records = resp[2:]
                for i in range(0, len(records) - 2, 3):
                    code = decode_dtc(records[i], records[i + 1])
                    info = dtc_info(code)
                    dtcs.append(
                        {
                            "code": code,
                            "module": module,
                            "status": decode_kwp_status(records[i + 2]),
                            "desc": info["desc"],
                            "cause": info["cause"],
                        }
                    )
                return dtcs
        except UDSError:
            pass

        # Son çare: standart OBD-II Mode 03 (Kayıtlı DTC)
        self._log(f"ℹ️ {module} için standart OBD-II Mode 03 deneniyor...")
        resp = self._request(module, bytes([0x03]))
        if resp[0] != 0x43:
            raise UDSError(f"Beklenmeyen OBD Mode 03 yanıtı: {self._hex(resp)}")
        dtcs = []
        records = resp[1:]
        for i in range(0, len(records) - 1, 2):
            if records[i] == 0x00 and records[i + 1] == 0x00:
                continue
            code = decode_dtc(records[i], records[i + 1])
            info = dtc_info(code)
            dtcs.append(
                {
                    "code": code,
                    "module": module,
                    "status": "Aktif",
                    "desc": info["desc"],
                    "cause": info["cause"],
                }
            )
        return dtcs

    # -- 0x14 ClearDiagnosticInformation (+ OBD Mode 04 Fallback) -------------
    def clear_dtcs(self, module: str) -> None:
        """Sırayla UDS (14 FF FF FF), KWP2000 (14 FF 00) ve OBD Mode 04 ile DTC siler."""
        try:
            resp = self._request(module, bytes([0x14, 0xFF, 0xFF, 0xFF]))
            if resp[0] == 0x54:
                return
        except UDSError:
            pass

        # Eski Ford modülleri (KWP2000): 14 FF 00 → 54 FF 00
        try:
            self._log(f"ℹ️ {module} için KWP2000 0x14 (14 FF 00) deneniyor...")
            resp = self._request(module, bytes([0x14, 0xFF, 0x00]))
            if resp[0] == 0x54:
                return
        except UDSError:
            pass

        # Son çare: standart OBD-II Mode 04
        self._log(f"ℹ️ {module} için standart OBD-II Mode 04 deneniyor...")
        resp = self._request(module, bytes([0x04]))
        if resp[0] != 0x44:
            raise UDSError(f"DTC silme onayı alınamadı: {self._hex(resp)}")