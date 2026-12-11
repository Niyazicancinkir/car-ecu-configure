"""Sanal ECU Simülatörü.

Araç bağlı olmadığında uygulamanın tüm akışını (okuma, bit değiştirme, yazma,
donanım eksikliğinden kaynaklı DTC üretme ve silme) gerçekçi biçimde test etmeyi
sağlar. ELM327Transport ile aynı `request(tx_id, payload) -> bytes` arabirimini
sunar; UDSClient hangi taşıyıcıyla konuştuğunu bilmez.
"""

from __future__ import annotations

import random
import time
from typing import Callable, Optional

from core.uds_protocol import MODULE_ADDR, STATUS_BYTES, encode_dtc


class VirtualECU:
    """Ford Fiesta Mk6 BCM/GEM + IPC + PCM davranışını taklit eden sanal ECU."""

    is_simulator = True

    def __init__(self, catalog: dict, logger: Optional[Callable[[str], None]] = None):
        self._log = logger or (lambda msg: None)
        self.catalog = catalog

        # Donanım envanteri — kenar çubuğundaki anahtarlarla canlı değiştirilebilir
        self.hardware = {"rain_sensor": False, "park_assist": False}

        # DID (0x22) bellek haritası — bu kasada kullanılmıyor ama arabirim dursun
        self.memory: dict[int, dict[int, bytearray]] = {}

        # 0x21 Yerel Kimlik bellek haritası: modül adresi -> {lid: bayt dizisi}
        # Değerler gerçek Fiesta Mk6 GEM'den okundu (snapshots/01_baslangic.json).
        self.memory_lid: dict[int, dict[int, bytearray]] = {
            MODULE_ADDR["BCM"]: {
                0x01: bytearray([0xCA, 0x0C, 0x06, 0xC1, 0x01]),
                0x02: bytearray([0xE8, 0xE7, 0xCB, 0x80, 0x6C]),
                0x03: bytearray([0x98, 0x00, 0x00, 0x00, 0x00]),
            },
        }

        self._unlocked: set[int] = set()        # SecurityAccess açılan modüller
        self._seeds: dict[int, bytes] = {}      # modül başına üretilen seed
        self._cleared_static: set[str] = set()  # kalıcı silinen statik DTC'ler

    # ------------------------------------------------------------- yardımcı --
    def _module_name(self, tx_id: int) -> str:
        for name, addr in MODULE_ADDR.items():
            if addr == tx_id:
                return name
        return f"{tx_id:03X}"

    def _active_dtcs(self, tx_id: int) -> list[tuple[str, str]]:
        """Modülün o anki DTC listesini hesaplar: (kod, durum) çiftleri.

        Donanımı eksik olup biti açık olan her özellik, ilgili modülde sürekli
        olarak DTC üretir — silinse bile bir sonraki taramada geri gelir.
        """
        result: list[tuple[str, str]] = []
        for feat in self.catalog["features"]:
            hw_key = feat.get("hw_key")
            dtc = feat.get("dtc_on_missing_hw")
            if not hw_key or not dtc:
                continue
            addr = MODULE_ADDR[feat["module"]]
            if addr != tx_id:
                continue
            mem = self.memory.get(addr, {}).get(int(feat["did"], 16))
            if mem is None:
                continue
            mask = int(feat["bit_mask"], 16)
            # Bit açık + donanım yok => modül sensörü arar, bulamaz ve DTC kaydeder
            if (mem[feat["byte_index"]] & mask) and not self.hardware.get(hw_key):
                result.append((dtc, "Aktif"))

        # PCM'de geçmişten kalma statik bir kod (silinince kalıcı olarak gider)
        if tx_id == MODULE_ADDR["PCM"] and "P0500" not in self._cleared_static:
            result.append(("P0500", "Geçmiş"))
        return result

    # ----------------------------------------------------- taşıyıcı arabirimi --
    def request(self, tx_id: int, payload: bytes) -> bytes:
        """UDS isteğini işleyip yanıt baytlarını döndürür."""
        time.sleep(0.12)  # gerçekçi CAN gecikmesi (video çekiminde akış görünür olsun)
        svc = payload[0]

        # ---- 0x22 ReadDataByIdentifier ----
        if svc == 0x22:
            did = (payload[1] << 8) | payload[2]
            data = self.memory.get(tx_id, {}).get(did)
            if data is None:
                return bytes([0x7F, 0x22, 0x31])  # requestOutOfRange
            return bytes([0x62, payload[1], payload[2]]) + bytes(data)

        # ---- 0x21 ReadDataByLocalIdentifier ----
        if svc == 0x21:
            lid = payload[1]
            data = self.memory_lid.get(tx_id, {}).get(lid)
            if data is None:
                return bytes([0x7F, 0x21, 0x31])  # requestOutOfRange
            return bytes([0x61, lid]) + bytes(data)

        # ---- 0x3B WriteDataByLocalIdentifier ----
        if svc == 0x3B:
            if tx_id not in self._unlocked:
                return bytes([0x7F, 0x3B, 0x33])  # securityAccessDenied
            lid = payload[1]
            store = self.memory_lid.setdefault(tx_id, {})
            if lid not in store:
                return bytes([0x7F, 0x3B, 0x31])
            store[lid] = bytearray(payload[2:])
            self._log(f"   [SIM] {self._module_name(tx_id)} blok 21{lid:02X} belleğe yazıldı")
            return bytes([0x7B, lid])

        # ---- 0x27 SecurityAccess ----
        if svc == 0x27:
            sub = payload[1]
            if sub == 0x01:  # seed iste
                seed = bytes([random.randint(0, 255), random.randint(0, 255)])
                self._seeds[tx_id] = seed
                return bytes([0x67, 0x01]) + seed
            if sub == 0x02:  # key doğrula — beklenen: her seed baytı XOR 0xA5
                expected = bytes(b ^ 0xA5 for b in self._seeds.get(tx_id, b""))
                if payload[2:] == expected and expected:
                    self._unlocked.add(tx_id)
                    return bytes([0x67, 0x02])
                return bytes([0x7F, 0x27, 0x35])  # invalidKey
            return bytes([0x7F, 0x27, 0x12])

        # ---- 0x2E WriteDataByIdentifier ----
        if svc == 0x2E:
            if tx_id not in self._unlocked:
                return bytes([0x7F, 0x2E, 0x33])  # securityAccessDenied
            did = (payload[1] << 8) | payload[2]
            store = self.memory.setdefault(tx_id, {})
            if did not in store:
                return bytes([0x7F, 0x2E, 0x31])
            store[did] = bytearray(payload[3:])
            self._log(
                f"   [SIM] {self._module_name(tx_id)} DID {did:04X} belleğe yazıldı"
            )
            return bytes([0x6E, payload[1], payload[2]])

        # ---- 0x19 ReadDTCInformation (reportDTCByStatusMask) ----
        if svc == 0x19 and payload[1] == 0x02:
            resp = bytearray([0x59, 0x02, 0xFF])
            for code, status in self._active_dtcs(tx_id):
                resp += encode_dtc(code) + bytes([STATUS_BYTES[status]])
            return bytes(resp)

        # ---- 0x14 ClearDiagnosticInformation ----
        if svc == 0x14:
            # Statik (geçmiş) kodlar kalıcı silinir; donanım çakışması kodları ise
            # özellik açık kaldığı sürece modül tarafından yeniden üretilir.
            if tx_id == MODULE_ADDR["PCM"]:
                self._cleared_static.add("P0500")
            self._log(f"   [SIM] {self._module_name(tx_id)} arıza hafızası temizlendi")
            return bytes([0x54])

        # ---- 0x3E TesterPresent ----
        if svc == 0x3E:
            return bytes([0x7E, 0x00])

        return bytes([0x7F, svc, 0x11])  # serviceNotSupported

    # ----------------------------------------------------------------- bilgi --
    def connect(self) -> None:
        self._log("[SIM] Sanal ECU başlatıldı — Ford Fiesta Mk6 profili yüklendi")

    def close(self) -> None:
        self._log("[SIM] Sanal ECU kapatıldı")

    def read_voltage(self) -> str:
        # Küçük dalgalanmayla gerçekçi akü voltajı üret
        return f"{12.4 + random.uniform(0.0, 0.4):.1f}V"

    def protocol_name(self) -> str:
        return "ISO 15765-4 (CAN 11bit / 500 kbps) — Simülasyon"
