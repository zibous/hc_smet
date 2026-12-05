import time
import sys
from pathlib import Path
import requests
import yaml

# Projektwurzel ermitteln
ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT))

from app.core.app_config import settings

class MovingAverage:
    def __init__(self, size=5):
        self.size = size
        self.values = []

    def add(self, value):
        self.values.append(value)
        if len(self.values) > self.size:
            self.values.pop(0)

    def avg(self):
        if not self.values:
            return 0
        return sum(self.values) / len(self.values)


class S0Sensor:
    def __init__(self, name, impulse):

        self.name = name
        self.impulse = impulse
        self.faktor = 100 / impulse

        self.interface = ""
        self.pin = 0

        self.model = None
        self.room = None
        self.devices = []

        # Messwerte
        self.total_kwh = 0.0
        self.prev_kwh = 0.0
        self.verbrauch_kwh = 0.0
        self.watt = 0
        self.last_ts = time.time()
        self.initialized = False

        # Zusatzwerte
        self.kosten = 0.0
        self.co2 = 0
        self.kwh_pro_stunde = 0.0
        self.prognose_tag = 0.0
        self.prognose_jahr = 0.0
        self.sekunden_pro_impuls = 0.0
        self.energieklasse = "A"

        # Status
        self.online = False
        self.last_online_ts = 0
        self.update_ts = 0

        self.watt_ma = MovingAverage(size=5)
        self.has_ever_pulsed = False

    # --------------------------------------------------------------

    def update(self, raw_val: float):
        now = time.time()
        new_kwh = round(raw_val * self.faktor, 6)

        # Erstes Update (nur wenn KEINE JSON-Daten geladen wurden)
        if not self.initialized:
            self.total_kwh = new_kwh
            self.prev_kwh = new_kwh
            self.last_ts = now
            self.initialized = True
            return

        dt = max(now - self.last_ts, 1)

        # --- FÄNGT DAS LOGISCHE HOCHSCHIESSEN DER WERTE ZU 100% AB ---
        if new_kwh < self.total_kwh:
            self.total_kwh = new_kwh
            self.prev_kwh = new_kwh
            self.verbrauch_kwh = 0.0
            self.last_ts = now
            return

        diff = round(new_kwh - self.total_kwh, 6)

        # --- SPIKE-SCHUTZ ---
        max_erlaubte_kwh_pro_sekunde = 2.0
        if dt > 0 and (diff / dt) > max_erlaubte_kwh_pro_sekunde:
            self.prev_kwh = self.total_kwh
            self.total_kwh = new_kwh
            self.verbrauch_kwh = 0.0
            self.last_ts = now
            return

        self.prev_kwh = self.total_kwh
        self.total_kwh = new_kwh

        self.verbrauch_kwh = diff if diff > 0 else 0.0

        if self.verbrauch_kwh > 0:
            self.update_ts = now

        # NEU: Wenn total_kwh > 0 → Sensor hat Impulse
        if self.total_kwh > 0:
            self.has_ever_pulsed = True

        self.calcdata(dt)
        self.last_ts = now

    # --------------------------------------------------------------
    def calcdata(self, dt: float):

        preis = list(settings.STROMPREISE.values())[-1]

        if not hasattr(self, 'gesamte_laufzeit_sekunden'):
            self.gesamte_laufzeit_sekunden = 0.0
            if not hasattr(self, 'gesamter_historischer_verbrauch'):
                self.gesamter_historischer_verbrauch = 0.0

        self.gesamte_laufzeit_sekunden += dt
        self.gesamter_historischer_verbrauch += self.verbrauch_kwh

        stundenfaktor = 3600 / dt
        self.kwh_pro_stunde = self.verbrauch_kwh * stundenfaktor

        self.watt = int(self.kwh_pro_stunde * 1000)
        self.watt_ma.add(self.watt)
        self.watt = int(self.watt_ma.avg())

        self.kosten = round(self.gesamter_historischer_verbrauch * preis, 6)
        self.co2 = round(self.gesamter_historischer_verbrauch * settings.CO2_WERT, 6)

        if self.gesamte_laufzeit_sekunden > 0:
            stunden_seit_start = self.gesamte_laufzeit_sekunden / 3600.0
            echter_historischer_schnitt_pro_stunde = self.gesamter_historischer_verbrauch / stunden_seit_start
        else:
            echter_historischer_schnitt_pro_stunde = 0.0

        self.prognose_tag = round(echter_historischer_schnitt_pro_stunde * 24 * preis, 2)
        self.prognose_jahr = round(echter_historischer_schnitt_pro_stunde * 8760 * preis, 2)

        if self.watt > 0:
            kw = self.watt / 1000
            self.sekunden_pro_impuls = round(3600 / (kw * self.impulse), 2)
        else:
            self.sekunden_pro_impuls = 0

        jahr_kwh = echter_historischer_schnitt_pro_stunde * 8760

        if jahr_kwh < settings.LIMIT_CLASS_A:
            self.energieklasse = "A"
        elif jahr_kwh < settings.LIMIT_CLASS_B:
            self.energieklasse = "B"
        elif jahr_kwh < settings.LIMIT_CLASS_C:
            self.energieklasse = "C"
        elif jahr_kwh < settings.LIMIT_CLASS_D:
            self.energieklasse = "D"
        elif jahr_kwh < settings.LIMIT_CLASS_E:
            self.energieklasse = "E"
        elif jahr_kwh < settings.LIMIT_CLASS_F:
            self.energieklasse = "F"
        else:
            self.energieklasse = "G"

    # --------------------------------------------------------------

    def to_dict(self):
        return {
            "total_kwh": self.total_kwh,
            "verbrauch_kwh": self.verbrauch_kwh,
            "watt": self.watt,
            "kwh_pro_stunde": self.kwh_pro_stunde,
            "kosten": self.kosten,
            "co2": self.co2,
            "prognose_tag": self.prognose_tag,
            "prognose_jahr": self.prognose_jahr,
            "sekunden_pro_impuls": self.sekunden_pro_impuls,
            "energieklasse": self.energieklasse,
            "gesamte_laufzeit_sekunden": getattr(self, 'gesamte_laufzeit_sekunden', 0.0),
            "gesamter_historischer_verbrauch": getattr(self, 'gesamter_historischer_verbrauch', 0.0),
            "last_online_ts": self.last_online_ts,
            "online": self.online,
            "ts": self.last_ts,
            "has_ever_pulsed": getattr(self, "has_ever_pulsed", False),
        }

    # --------------------------------------------------------------

    def load_dict(self, data: dict):
        self.total_kwh = data.get("total_kwh", self.total_kwh)
        self.prev_kwh = self.total_kwh

        self.verbrauch_kwh = data.get("verbrauch_kwh", 0.0)
        self.watt = data.get("watt", 0)
        self.kwh_pro_stunde = data.get("kwh_pro_stunde", 0.0)

        self.kosten = data.get("kosten", 0.0)
        self.co2 = data.get("co2", 0.0)
        self.prognose_tag = data.get("prognose_tag", 0.0)
        self.prognose_jahr = data.get("prognose_jahr", 0.0)
        self.sekunden_pro_impuls = data.get("sekunden_pro_impuls", 0.0)
        self.energieklasse = data.get("energieklasse", "A")

        self.gesamte_laufzeit_sekunden = data.get("gesamte_laufzeit_sekunden", 0.0)
        self.gesamter_historischer_verbrauch = data.get("gesamter_historischer_verbrauch", 0.0)

        self.last_ts = data.get("ts", time.time())
        self.last_online_ts = data.get("last_online_ts", 0)
        self.online = data.get("online", False)
        self.has_ever_pulsed = data.get("has_ever_pulsed", False)

        self.initialized = True
