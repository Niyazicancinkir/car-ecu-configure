"""USB seri port tarama ve ELM327 adaptör yönetimi (elm327_uds_bridge).

Gerçek araç modunda kullanılır:
- `serial.tools.list_ports` ile aktif COM portlarını listeler
- ELM327'yi AT komutlarıyla başlatır (ATZ, ATE0, ATSP6 vb.)
- Ham UDS baytlarını ISO-TP (tek/çok çerçeve) olarak gönderir ve yanıtları birleştirir
"""

from __future__ import annotations

import time
from typing import Callable, Optional

try:
    import serial  # pyserial
    from serial.tools import list_ports

    SERIAL_AVAILABLE = True
except ImportError:  # pyserial kurulu değilse simülasyon modu yine de çalışır
    SERIAL_AVAILABLE = False


def scan_ports() -> list[dict]:
    """Bilgisayardaki aktif COM/USB portlarını listeler."""
    if not SERIAL_AVAILABLE:
        return []
    return [
        {"device": p.device, "description": p.description}
        for p in list_ports.comports()
    ]


class ConnectionError_(Exception):
    """ELM327 bağlantı hatası."""


class ELM327Transport:
    """USB ELM327 adaptörü üzerinden ham UDS/AT köprüsü."""

    def __init__(
        self,
        port: str,
        baudrate: int = 38400,
        timeout: float = 3.0,
        logger: Optional[Callable[[str], None]] = None,
    ):
        if not SERIAL_AVAILABLE:
            raise ConnectionError_("pyserial kurulu değil! `pip install pyserial` çalıştırın.")
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self._log = logger or (lambda msg: None)
        self._ser: Optional["serial.Serial"] = None
        self._current_header: Optional[int] = None
        self.is_simulator = False

    # ------------------------------------------------------------------ AT --
    def _write(self, cmd: str) -> None:
        assert self._ser is not None
        self._ser.reset_input_buffer()
        self._ser.write((cmd + "\r").encode("ascii"))

    def _read_until_prompt(self) -> str:
        """ELM327 '>' istemi gelene kadar okur."""
        assert self._ser is not None
        buf = b""
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            chunk = self._ser.read(self._ser.in_waiting or 1)
            if chunk:
                buf += chunk
                if b">" in buf:
                    break
            else:
                time.sleep(0.01)
        return buf.decode("ascii", errors="ignore").replace(">", "").strip()

    def at(self, cmd: str) -> str:
        """Tek bir AT komutu gönderir ve ham yanıtı döndürür."""
        self._write(cmd)
        resp = self._read_until_prompt()
        self._log(f"AT  {cmd} → {resp.replace(chr(13), ' | ')}")
        return resp

    # ------------------------------------------------------------- bağlantı --
    def connect(self) -> None:
        """Seri portu açar ve ELM327 başlatma dizisini çalıştırır."""
        try:
            self._ser = serial.Serial(self.port, self.baudrate, timeout=0.3)
        except Exception as exc:
            raise ConnectionError_(f"{self.port} portu açılamadı: {exc}") from exc

        time.sleep(0.5)
        init_sequence = [
            ("ATZ", 1.0),   # Adaptörü sıfırla
            ("ATE0", 0.1),  # Komut yankısını kapat
            ("ATL0", 0.1),  # Satır sonu karakterini kapat
            ("ATS0", 0.1),  # Boşlukları kapat (hızlı ayrıştırma)
            ("ATH1", 0.1),  # CAN başlıklarını göster (modül ayrımı için şart)
            ("ATSP6", 0.1), # Protokol: ISO 15765-4 CAN 11bit / 500 kbps (HS-CAN)
            ("ATST32", 0.1),# Yanıt zaman aşımı ~200 ms
        ]
        for cmd, wait in init_sequence:
            resp = self.at(cmd)
            time.sleep(wait)
            if "?" in resp:
                raise ConnectionError_(f"ELM327 '{cmd}' komutunu tanımadı: {resp}")
        self._current_header = None

    def close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            finally:
                self._ser = None

    # ---------------------------------------------------------------- bilgi --
    def read_voltage(self) -> str:
        """ATRV ile akü voltajını okur (örn. '12.4V')."""
        return self.at("ATRV") or "?"

    def protocol_name(self) -> str:
        """ATDP ile aktif protokol adını okur."""
        return self.at("ATDP") or "Bilinmiyor"

    # ------------------------------------------------------------------ UDS --
    def request(self, tx_id: int, payload: bytes) -> bytes:
        """Ham UDS baytlarını hedef modüle gönderir, ISO-TP yanıtını birleştirir.

        Ford HS-CAN adreslemesi: yanıt ID = istek ID + 0x08 (726 -> 72E, 7E0 -> 7E8)
        """
        if self._ser is None:
            raise ConnectionError_("Seri port bağlı değil")

        rx_id = tx_id + 0x08
        # Hedef modül değiştiyse başlık ve alıcı filtresini güncelle
        if self._current_header != tx_id:
            self.at(f"ATSH{tx_id:03X}")   # gönderim başlığı
            self.at(f"ATCRA{rx_id:03X}")  # yalnızca ilgili modülün yanıtını dinle
            self._current_header = tx_id

        hex_str = "".join(f"{b:02X}" for b in payload)
        self._write(hex_str)
        raw = self._read_until_prompt()

        if "NO DATA" in raw or not raw:
            return b""
        if "CAN ERROR" in raw or "BUS" in raw.upper() and "ERROR" in raw.upper():
            raise ConnectionError_(f"CAN hattı hatası: {raw}")

        return self._parse_isotp(raw, rx_id)

    @staticmethod
    def _parse_isotp(raw: str, rx_id: int) -> bytes:
        """ELM327 çıktısındaki ISO-TP çerçevelerini tek UDS mesajına birleştirir.

        Çerçeve tipleri (ilk veri baytının üst 4 biti):
          0x0 = Tek Çerçeve (SF)  — alt 4 bit: uzunluk
          0x1 = İlk Çerçeve (FF)  — 12 bitlik toplam uzunluk
          0x2 = Devam Çerçevesi (CF) — alt 4 bit: sıra numarası
        """
        rx_hex = f"{rx_id:03X}"
        frames: list[bytes] = []
        for line in raw.replace("\r", "\n").split("\n"):
            line = line.strip().replace(" ", "")
            if not line or not all(c in "0123456789ABCDEFabcdef" for c in line):
                continue
            if line.upper().startswith(rx_hex):
                data_hex = line[len(rx_hex):]
                if len(data_hex) >= 2:
                    frames.append(bytes.fromhex(data_hex))

        if not frames:
            return b""

        first = frames[0]
        frame_type = first[0] >> 4
        if frame_type == 0x0:  # Tek çerçeve: uzunluk alt 4 bitte
            length = first[0] & 0x0F
            return first[1 : 1 + length]
        if frame_type == 0x1:  # Çok çerçeveli mesaj: uzunluk 12 bit
            length = ((first[0] & 0x0F) << 8) | first[1]
            data = bytearray(first[2:])
            for frame in frames[1:]:
                if frame[0] >> 4 == 0x2:  # devam çerçevesi
                    data.extend(frame[1:])
            return bytes(data[:length])
        return first  # bilinmeyen format — ham döndür
