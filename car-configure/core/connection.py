"""USB seri port tarama ve ELM327 adaptör yönetimi (elm327_uds_bridge)."""

from __future__ import annotations

import time
from typing import Callable, Optional

try:
    import serial
    from serial.tools import list_ports

    SERIAL_AVAILABLE = True
except ImportError:
    SERIAL_AVAILABLE = False


def scan_ports() -> list[dict]:
    """Bilgisayardaki aktif COM/USB portlarını listeler."""
    if not SERIAL_AVAILABLE:
        return []
    return [
        {"device": p.device, "description": p.description}
        for p in list_ports.comports()
    ]


# ELM327 User1 CAN (protokol B) ayarı: ATPB <seçenek> <bölen>
#   seçenek 0x81 → 11-bit ID, sabit 8 bayt DLC, ISO 15765-4 (ISO-TP) formatı
#   bölen   0x04 → 500 kbps / 4 = 125 kbps (Ford MS-CAN). 0x01 = 500 kbps olurdu!
MSCAN_PB = "ATPB 81 04"


class ConnectionError_(Exception):
    """ELM327 bağlantı hatası."""


class ELM327Transport:
    """USB ELM327 adaptörü üzerinden ham UDS/OBD/AT köprüsü."""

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
        self.active_protocol: str = "Bilinmiyor"
        self.is_j1850: bool = False
        self.is_simulator = False
        self.last_error: str = ""

    def _write(self, cmd: str) -> None:
        assert self._ser is not None
        self._ser.reset_input_buffer()
        self._ser.write((cmd + "\r").encode("ascii"))

    def _read_until_prompt(self) -> str:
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
        self._write(cmd)
        resp = self._read_until_prompt()
        msg = f"AT  {cmd} → {resp.replace(chr(13), ' | ')}"
        print(msg)
        self._log(msg)
        return resp

    def connect(self) -> None:
        try:
            self._ser = serial.Serial(self.port, self.baudrate, timeout=0.3)
        except Exception as exc:
            raise ConnectionError_(f"{self.port} portu açılamadı: {exc}") from exc

        time.sleep(0.5)
        init_sequence = [
            ("ATZ", 1.0),
            ("ATE0", 0.1),
            ("ATL0", 0.1),
            ("ATS0", 0.1),
            ("ATH1", 0.1),
            ("ATST64", 0.1),
        ]
        for cmd, wait in init_sequence:
            resp = self.at(cmd)
            time.sleep(wait)
            if "?" in resp:
                raise ConnectionError_(f"ELM327 '{cmd}' komutunu tanımadı: {resp}")

        self._auto_detect_protocol()
        self._current_header = None

    def _auto_detect_protocol(self) -> None:
        """Fiesta Mk6 için MS-CAN 125 kbps, J1850 PWM ve HS-CAN 500 kbps taraması yapar."""
        self._log("🔍 Araç protokolü taranıyor...")

        # 1. ADIM: MS-CAN 125 kbps (Switch MS-CAN konumunda olmalı)
        self.at("ATPC")
        self.at(MSCAN_PB)
        self.at("ATSPB")
        for tx_id, cmd in [(0x720, "1001"), (0x720, "22F190"), (0x720, "3E00"), (0x726, "1001")]:
            self.at(f"ATSH{tx_id:03X}")
            self.at("ATAR")
            self._write(cmd)
            raw_mscan = self._read_until_prompt()
            self._log(f"PROBE [MS-CAN {tx_id:03X}] {cmd} → {raw_mscan}")
            if self._is_valid_vehicle_response(raw_mscan):
                self.active_protocol = "MS-CAN 125 kbps"
                self.is_j1850 = False
                self._log(f"✅ Bağlandı: {self.active_protocol}")
                return

        # 2. ADIM: Ford J1850 PWM (Switch HS-CAN konumundaysa)
        self.at("ATPC")
        self.at("ATSP1")
        self.at("ATAR")
        self._write("0100")
        raw_pwm = self._read_until_prompt()
        self._log(f"PROBE [J1850 PWM] 0100 → {raw_pwm}")
        if self._is_valid_vehicle_response(raw_pwm):
            self.active_protocol = "Ford J1850 PWM (41.6 kbps)"
            self.is_j1850 = True
            self._log(f"✅ Bağlandı: {self.active_protocol}")
            return

        # 3. ADIM: HS-CAN 500 kbps (Switch HS-CAN konumundaysa)
        self.at("ATPC")
        self.at("ATSP6")
        for tx_id, cmd in [(0x7E0, "0100"), (0x720, "1001")]:
            self.at(f"ATSH{tx_id:03X}")
            self.at("ATAR")
            self._write(cmd)
            raw_hscan = self._read_until_prompt()
            self._log(f"PROBE [HS-CAN {tx_id:03X}] {cmd} → {raw_hscan}")
            if self._is_valid_vehicle_response(raw_hscan):
                self.active_protocol = "HS-CAN 500 kbps"
                self.is_j1850 = False
                self._log(f"✅ Bağlandı: {self.active_protocol}")
                return

        # Yanıt alınamazsa güvenli varsayılan olarak MS-CAN'da kal
        self.at("ATPC")
        self.at(MSCAN_PB)
        self.at("ATSPB")
        self.is_j1850 = False
        self.active_protocol = "Yanıt Alınamadı (Switch konumunu kontrol edin)"
        self._log("⚠️ Araçtan yanıt alınamadı. Switch'i MS-CAN konumuna alıp kontağı II konumuna getirin.")

    @staticmethod
    def _is_valid_vehicle_response(raw: str) -> bool:
        if not raw:
            return False
        upper = raw.upper()
        error_tokens = ("NO DATA", "ERROR", "UNABLE", "STOPPED", "?", "SEARCHING")
        clean_lines = [
            line.strip().replace(" ", "")
            for line in upper.replace("\r", "\n").split("\n")
            if line.strip() and not any(tok in line for tok in error_tokens)
        ]
        return any(
            len(line) >= 4 and all(c in "0123456789ABCDEF" for c in line)
            for line in clean_lines
        )

    def close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            finally:
                self._ser = None

    def read_voltage(self) -> str:
        return self.at("ATRV") or "?"

    def protocol_name(self) -> str:
        return self.active_protocol

    def request(self, tx_id: int, payload: bytes) -> bytes:
        if self._ser is None:
            raise ConnectionError_("Seri port bağlı değil")

        rx_id = tx_id + 0x08

        if self.is_j1850:
            if self._current_header != tx_id:
                target_byte = {0x7E0: "10", 0x720: "60", 0x726: "40"}.get(tx_id, "10")
                self.at(f"ATSH 61 {target_byte} F1")
                self.at("ATAR")
                self._current_header = tx_id
        else:
            if self._current_header != tx_id:
                self.at(f"ATSH{tx_id:03X}")
                self.at(f"ATCRA{rx_id:03X}")
                self._current_header = tx_id

        hex_str = "".join(f"{b:02X}" for b in payload)
        self._write(hex_str)
        raw = self._read_until_prompt()
        self._log(f"RX [{rx_id:03X}] ← {raw.replace(chr(13), ' | ')}")

        self.last_error = ""
        if "NO DATA" in raw or not raw:
            self.last_error = "NO DATA"
            return b""
        if "CAN ERROR" in raw or ("BUS" in raw.upper() and "ERROR" in raw.upper()):
            self.last_error = "CAN ERROR"
            return b""

        resp = self._parse_isotp(raw, rx_id)

        # NRC 0x78 (responsePending): modül işlemi sürdürüyor, asıl yanıt sonra gelir.
        # Klon ELM327'ler 7F xx 78 sonrası beklemeyi bırakıyor; hattı dinleyerek alırız.
        deadline = time.time() + 5.0
        while len(resp) >= 3 and resp[0] == 0x7F and resp[2] == 0x78 and time.time() < deadline:
            self._log(f"   ⏳ {rx_id:03X} işlem sürüyor (NRC 0x78), yanıt bekleniyor...")
            resp = self._monitor_one(rx_id, deadline)
        return resp

    def _monitor_one(self, rx_id: int, deadline: float) -> bytes:
        """ATMA ile hattı dinleyip rx_id'den gelen ilk tek çerçeveyi döndürür.

        Not: ATMA akış kontrolü (flow control) göndermez; yalnızca tek çerçevelik
        yanıtlar (ör. 54 FF 00 / 7F xx yy) için uygundur.
        """
        assert self._ser is not None
        rx_hex = f"{rx_id:03X}"
        self._write("ATMA")
        buf, found = "", ""
        while time.time() < deadline and not found:
            chunk = self._ser.read(self._ser.in_waiting or 1).decode("ascii", errors="ignore")
            if not chunk:
                continue
            buf += chunk.replace("\r", "\n")
            *lines, buf = buf.split("\n")
            for line in lines:
                clean = line.strip().replace(" ", "").upper()
                if clean.startswith(rx_hex) and all(c in "0123456789ABCDEF" for c in clean):
                    found = clean
                    break
        self._ser.write(b"\r")  # herhangi bir karakter monitörü durdurur
        self._read_until_prompt()
        self._log(f"RX [{rx_hex}] ← {found or 'yanıt gelmedi'}")
        return self._parse_isotp(found, rx_id) if found else b""

    @staticmethod
    def _parse_isotp(raw: str, rx_id: int) -> bytes:
        rx_hex = f"{rx_id:03X}"
        frames: list[bytes] = []
        j1850_frames: list[bytes] = []

        for line in raw.replace("\r", "\n").split("\n"):
            line = line.strip().replace(" ", "").upper()
            if not line or not all(c in "0123456789ABCDEF" for c in line):
                continue
            if line.startswith(rx_hex):
                data_hex = line[len(rx_hex):]
                if len(data_hex) >= 2:
                    frames.append(bytes.fromhex(data_hex))
            elif len(line) >= 8:
                body_hex = line[6:-2] if len(line) > 8 else line[6:]
                if len(body_hex) >= 2:
                    j1850_frames.append(bytes.fromhex(body_hex))

        if not frames and j1850_frames:
            return j1850_frames[0]

        if not frames:
            return b""

        first = frames[0]
        frame_type = first[0] >> 4
        if frame_type == 0x0:
            length = first[0] & 0x0F
            return first[1 : 1 + length]
        if frame_type == 0x1:
            length = ((first[0] & 0x0F) << 8) | first[1]
            data = bytearray(first[2:])
            for frame in frames[1:]:
                if frame[0] >> 4 == 0x2:
                    data.extend(frame[1:])
            return bytes(data[:length])
        return first