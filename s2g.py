#!/usr/bin/env python3
"""Strava (sprzęt = trenażer) -> plik FIT jako Garmin Edge 520 -> Garmin Connect.

Komendy:
  import         pobierz ze Stravy treningi z flagą 'Trainer' (lub VirtualRide, gdy flagi brak), wyślij do Garmin Connect i dopisz do arkusza
  push FILES     przepisz pliki .fit na Edge 520, wyślij do Garmin Connect i dopisz do arkusza
  patch IN OUT   przepisz istniejący plik .fit tak, jakby pochodził z Edge 520
  log FILES      tylko dopisz trening z pliku .fit do arkusza (bez wysyłki do Garmina)
  garmin-login   (lokalnie) zaloguj się do Garmina; z GARMIN_TOKENS_KEY zapisuje tokeny w gałęzi repo,
                 bez niego wypisuje GARMINTOKENS
  garmin-refresh odśwież tokeny Garmina i zapisz je w gałęzi repo (codziennie robi to GitHub Action)
  garmin-keygen  wygeneruj klucz GARMIN_TOKENS_KEY

Sekrety (zmienne środowiskowe):
  STRAVA_CLIENT_ID, STRAVA_CLIENT_SECRET, STRAVA_REFRESH_TOKEN
  GARMIN_TOKENS_KEY  (klucz Fernet; tokeny Garmina są wtedy brane z zaszyfrowanej gałęzi garmin-tokens)
  GARMINTOKENS   (JSON z `garmin-login`; zapasowo albo do pierwszego zapisu w gałęzi)
  GOOGLE_SERVICE_ACCOUNT_JSON   (JSON konta usługi; arkusz musi być mu udostępniony do edycji)
Opcjonalne:
  SHEET_ID, SHEET_TAB, SHEET_START_ROW, SHEET_TZ   (domyślnie: arkusz "Rower i bieżnia",
                 zakładka Rower, wiersz 106, Europe/Warsaw)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

# ---------------------------------------------------------------- Edge 520 --
GARMIN_MANUFACTURER = 1      # garmin
EDGE_520_PRODUCT = 2067      # FIT SDK: edge520
EDGE_520_SOFTWARE = 9.0      # wersja firmware (6.70 -> 670/100)
FAKE_SERIAL = 3912345678     # stały numer seryjny, żeby urządzenie było "to samo"



# ------------------------------------------------------------------ Strava --
class Strava:
    API = "https://www.strava.com/api/v3"

    def __init__(self) -> None:
        r = requests.post(
            "https://www.strava.com/oauth/token",
            data={
                "client_id": os.environ["STRAVA_CLIENT_ID"],
                "client_secret": os.environ["STRAVA_CLIENT_SECRET"],
                "refresh_token": os.environ["STRAVA_REFRESH_TOKEN"],
                "grant_type": "refresh_token",
            },
            timeout=30,
        )
        r.raise_for_status()
        tok = r.json()
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {tok['access_token']}"
        if tok.get("refresh_token") != os.environ["STRAVA_REFRESH_TOKEN"]:
            print(
                "UWAGA: Strava wydała nowy refresh token – zaktualizuj STRAVA_REFRESH_TOKEN "
                "w środowisku, stary może przestać działać.",
                file=sys.stderr,
            )

    def get(self, path: str, **params):
        r = self.s.get(f"{self.API}{path}", params=params, timeout=30)
        if r.status_code == 429:
            raise SystemExit("Strava: limit zapytań (429). Spróbuj za kilkanaście minut.")
        r.raise_for_status()
        return r.json()

    def recent(self, days: int) -> list[dict]:
        after = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())
        out, page = [], 1
        while True:
            chunk = self.get("/athlete/activities", after=after, per_page=100, page=page)
            out += chunk
            if len(chunk) < 100:
                return out
            page += 1

    def streams(self, activity_id: int) -> dict[str, list]:
        keys = "time,distance,heartrate,watts,cadence,velocity_smooth,altitude,temp"
        data = self.get(f"/activities/{activity_id}/streams", keys=keys, key_by_type="true")
        return {k: v["data"] for k, v in data.items()}


def is_trainer_activity(act: dict) -> bool:
    """Flaga 'Trainer' ze Stravy; gdy jej nie ma, rozstrzyga typ VirtualRide (np. MyWhoosh)."""
    if act.get("trainer") is not None:
        return bool(act["trainer"])
    return (act.get("sport_type") or act.get("type")) == "VirtualRide"


def came_from_garmin(act: dict) -> bool:
    """Trening już pochodzi z Garmina (pętla Garmin->Strava->Garmin) – pomijamy."""
    return str(act.get("external_id") or "").startswith("garmin_push")


# ---------------------------------------------------------------- FIT file --
def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def build_fit(act: dict, streams: dict[str, list], out: Path) -> None:
    """Zbuduj plik FIT (jazda na trenażerze) ze streamów Stravy, od razu jako Edge 520."""
    from fit_tool.fit_file_builder import FitFileBuilder
    from fit_tool.profile.messages.activity_message import ActivityMessage
    from fit_tool.profile.messages.device_info_message import DeviceInfoMessage
    from fit_tool.profile.messages.event_message import EventMessage
    from fit_tool.profile.messages.file_id_message import FileIdMessage
    from fit_tool.profile.messages.lap_message import LapMessage
    from fit_tool.profile.messages.record_message import RecordMessage
    from fit_tool.profile.messages.session_message import SessionMessage
    from fit_tool.profile.profile_type import (
        Activity, Event, EventType, FileType, Manufacturer, Sport, SubSport,
    )

    t = streams["time"]
    start = datetime.fromisoformat(act["start_date"].replace("Z", "+00:00"))
    end = start + timedelta(seconds=t[-1])

    b = FitFileBuilder(auto_define=True, min_string_size=50)

    fid = FileIdMessage()
    fid.type = FileType.ACTIVITY
    fid.manufacturer = Manufacturer.GARMIN.value
    fid.product = EDGE_520_PRODUCT
    fid.serial_number = FAKE_SERIAL
    fid.time_created = _ms(start)
    b.add(fid)

    dev = DeviceInfoMessage()
    dev.timestamp = _ms(start)
    dev.device_index = 0
    dev.manufacturer = Manufacturer.GARMIN.value
    dev.product = EDGE_520_PRODUCT
    dev.serial_number = FAKE_SERIAL
    dev.software_version = EDGE_520_SOFTWARE
    b.add(dev)

    ev = EventMessage()
    ev.timestamp = _ms(start)
    ev.event = Event.TIMER
    ev.event_type = EventType.START
    b.add(ev)

    def series(key):
        return streams.get(key)

    hr, pw, cad = series("heartrate"), series("watts"), series("cadence")
    dist, spd, alt, tmp = (series(k) for k in ("distance", "velocity_smooth", "altitude", "temp"))

    for i, sec in enumerate(t):
        r = RecordMessage()
        r.timestamp = _ms(start + timedelta(seconds=sec))
        if hr: r.heart_rate = int(hr[i])
        if pw: r.power = int(pw[i])
        if cad: r.cadence = int(cad[i])
        if dist: r.distance = float(dist[i])
        if spd: r.speed = float(spd[i])
        if alt: r.altitude = float(alt[i])
        if tmp: r.temperature = int(tmp[i])
        b.add(r)

    ev = EventMessage()
    ev.timestamp = _ms(end)
    ev.event = Event.TIMER
    ev.event_type = EventType.STOP_ALL
    b.add(ev)

    def avg_max(vals):
        vals = [v for v in (vals or []) if v is not None]
        return (round(sum(vals) / len(vals)), max(vals)) if vals else (None, None)

    elapsed = float(act.get("elapsed_time") or t[-1])
    moving = float(act.get("moving_time") or elapsed)
    total_dist = float(act.get("distance") or (dist[-1] if dist else 0))
    avg_hr, max_hr = avg_max(hr)
    avg_pw, max_pw = avg_max(pw)
    avg_cad, max_cad = avg_max(cad)

    def fill(m):
        m.timestamp = _ms(end)
        m.start_time = _ms(start)
        m.total_elapsed_time = elapsed
        m.total_timer_time = moving
        m.total_distance = total_dist
        m.sport = Sport.CYCLING
        m.sub_sport = SubSport.INDOOR_CYCLING
        if total_dist and moving:
            m.avg_speed = total_dist / moving
        if avg_hr is not None: m.avg_heart_rate, m.max_heart_rate = avg_hr, max_hr
        if avg_pw is not None: m.avg_power, m.max_power = avg_pw, max_pw
        if avg_cad is not None: m.avg_cadence, m.max_cadence = avg_cad, max_cad
        if act.get("calories"): m.total_calories = int(act["calories"])
        elif act.get("kilojoules"): m.total_calories = int(act["kilojoules"] * 0.239)

    lap = LapMessage(); fill(lap); lap.message_index = 0
    lap.event = Event.LAP; lap.event_type = EventType.STOP
    b.add(lap)

    ses = SessionMessage(); fill(ses); ses.message_index = 0
    ses.event = Event.SESSION; ses.event_type = EventType.STOP
    ses.first_lap_index = 0; ses.num_laps = 1
    b.add(ses)

    a = ActivityMessage()
    a.timestamp = _ms(end)
    a.total_timer_time = moving
    a.num_sessions = 1
    a.type = Activity.MANUAL
    a.event = Event.ACTIVITY
    a.event_type = EventType.STOP
    b.add(a)

    b.build().to_file(str(out))


def patch_fit(src: Path, dst: Path) -> None:
    """Przepisz istniejący plik FIT tak, żeby urządzeniem był Garmin Edge 520
    (to samo, co robi fitfiletools.com/changer, ale lokalnie)."""
    from fit_tool.fit_file import FitFile
    from fit_tool.profile.messages.device_info_message import DeviceInfoMessage
    from fit_tool.profile.messages.file_id_message import FileIdMessage

    ff = FitFile.from_file(str(src))
    for rec in ff.records:
        m = rec.message
        if isinstance(m, (FileIdMessage, DeviceInfoMessage)):
            m.manufacturer = GARMIN_MANUFACTURER
            m.product = EDGE_520_PRODUCT
            m.serial_number = FAKE_SERIAL
            if isinstance(m, DeviceInfoMessage):
                m.software_version = EDGE_520_SOFTWARE
            # wyczyść pola specyficzne dla poprzedniego producenta
            for fld in ("product_name", "garmin_product", "favero_product"):
                try:
                    m.remove_field(m.get_field_by_name(fld).field_id)
                except Exception:
                    pass
    ff.to_file(str(dst))


# ------------------------------------------------------------------ Garmin --
# Garmin przy każdym odświeżeniu wydaje nowy refresh token, a stary przestaje działać.
# Dlatego aktualne tokeny trzymamy zaszyfrowane (Fernet, klucz GARMIN_TOKENS_KEY)
# w osobnej gałęzi repo i zapisujemy je z powrotem po każdym użyciu.
TOKENS_BRANCH = os.environ.get("GARMIN_TOKENS_BRANCH", "garmin-tokens")
TOKENS_FILE = "garmintokens.enc"
REPO_DIR = Path(__file__).resolve().parent


def _git(*args: str, data: bytes | None = None) -> bytes:
    import subprocess

    env = {**os.environ}
    for k, v in (("GIT_AUTHOR_NAME", "s2g"), ("GIT_AUTHOR_EMAIL", "s2g@users.noreply.github.com")):
        env.setdefault(k, v)
        env.setdefault(k.replace("AUTHOR", "COMMITTER"), v)
    r = subprocess.run(["git", "-C", str(REPO_DIR), *args], input=data, capture_output=True, env=env)
    if r.returncode:
        raise RuntimeError(f"git {args[0]}: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout


def _fernet():
    key = os.environ.get("GARMIN_TOKENS_KEY")
    if not key:
        return None
    from cryptography.fernet import Fernet

    return Fernet(key.strip().encode())


class TokenStore:
    """Zaszyfrowane tokeny Garmina w gałęzi TOKENS_BRANCH (gdy jest GARMIN_TOKENS_KEY)."""

    def __init__(self):
        self.f = _fernet()
        self.parent: str | None = None   # commit gałęzi, z którego wczytano tokeny
        self.saved: str | None = None    # ostatnio wczytany/zapisany JSON

    def load(self) -> str | None:
        if not self.f:
            return None
        try:
            _git("fetch", "-q", "--depth", "1", "origin", f"+refs/heads/{TOKENS_BRANCH}:refs/s2g/tokens")
        except RuntimeError as e:
            print(f"(brak gałęzi {TOKENS_BRANCH} z tokenami – użyję GARMINTOKENS: {e})", file=sys.stderr)
            return None
        self.parent = _git("rev-parse", "refs/s2g/tokens").decode().strip()
        enc = _git("show", f"refs/s2g/tokens:{TOKENS_FILE}")
        self.saved = self.f.decrypt(enc.strip()).decode()
        return self.saved

    def save(self, tokens: str, msg: str = "Odśwież tokeny Garmina") -> bool:
        """Zapisz tokeny, jeśli się zmieniły. Zwraca True, gdy coś wypchnięto."""
        if not self.f or tokens == self.saved:
            return False
        blob = _git("hash-object", "-w", "--stdin", data=self.f.encrypt(tokens.encode()) + b"\n").decode().strip()
        tree = _git("mktree", data=f"100644 blob {blob}\t{TOKENS_FILE}\n".encode()).decode().strip()
        args = ["commit-tree", tree, "-m", msg] + (["-p", self.parent] if self.parent else [])
        commit = _git(*args).decode().strip()
        _git("push", "-q", "origin", f"{commit}:refs/heads/{TOKENS_BRANCH}")
        self.parent, self.saved = commit, tokens
        return True


_STORE: TokenStore | None = None


def _save_tokens_at_exit(g) -> None:
    try:
        if _STORE and _STORE.save(g.client.dumps()):
            print(f"Zapisano odświeżone tokeny Garmina w gałęzi {TOKENS_BRANCH}.", file=sys.stderr)
    except Exception as e:
        print(f"UWAGA: nie udało się zapisać odświeżonych tokenów Garmina ({e}). "
              "Następne użycie może wymagać ponownego `garmin-login`.", file=sys.stderr)


def garmin_client():
    import atexit
    from garminconnect import Garmin

    global _STORE
    _STORE = TokenStore()
    candidates = [t for t in (_STORE.load(), os.environ.get("GARMINTOKENS")) if t]
    if not candidates:
        raise SystemExit("Brak tokenów Garmina – uruchom lokalnie: python s2g.py garmin-login")
    err = None
    for tokens in dict.fromkeys(candidates):   # najpierw gałąź, potem GARMINTOKENS
        g = Garmin()
        try:
            g.login(tokenstore=tokens)
        except Exception as e:
            err = e
            continue
        atexit.register(_save_tokens_at_exit, g)
        return g
    raise SystemExit(f"Logowanie do Garmina tokenami nie powiodło się ({err}) – "
                     "uruchom lokalnie: python s2g.py garmin-login")


def garmin_has_activity(g, start: datetime) -> bool:
    d0, d1 = (start - timedelta(days=1)).date(), (start + timedelta(days=1)).date()
    for a in g.get_activities_by_date(d0.isoformat(), d1.isoformat()):
        try:
            s = datetime.strptime(a["startTimeGMT"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue
        if abs((s - start).total_seconds()) < 120:
            return True
    return False


def upload(g, path: Path, name: str | None) -> str:
    try:
        resp = g.upload_activity(str(path))
    except Exception as e:  # duplikat bywa zgłaszany jako 409
        if "409" in str(e) or "uplicate" in str(e):
            return "duplicate"
        raise
    res = (resp or {}).get("detailedImportResult", {})
    if res.get("failures"):
        msgs = json.dumps(res["failures"], ensure_ascii=False)
        return "duplicate" if "uplicate" in msgs else f"error: {msgs}"
    ids = [s.get("internalId") for s in res.get("successes", []) if s.get("internalId")]
    if ids and name:
        try:
            g.set_activity_name(ids[0], name)
        except Exception as e:
            print(f"  (nie udało się ustawić nazwy: {e})", file=sys.stderr)
    return f"ok (garmin id {ids[0]})" if ids else "ok"


# ------------------------------------------------------------ Google Sheet --
SHEET_ID = os.environ.get("SHEET_ID", "1etrZYgpKbs1dlaWF4DYpVfMHvcpHvHQ2_95HBeKFU7I")
SHEET_TAB = os.environ.get("SHEET_TAB", "Rower")
SHEET_START_ROW = int(os.environ.get("SHEET_START_ROW", "106"))
SHEET_TZ = os.environ.get("SHEET_TZ", "Europe/Warsaw")
SHEET_SECTION_END = "Bieżnia"   # nagłówek tabeli bieżni, jeśli stoi w tej zakładce – pod nim nie dopisujemy
# Kolumny: A Date, B Time, C Elevation, D Weighted Avg Power, E Avg Power, F Avg HR,
#          G, H formuły, I plan (zawsze puste), J komentarz.
SHEET_CHECK_COLS = (0, 1, 3, 4, 5, 8, 9)   # C, G, H są wstępnie wypełnione – nie liczą się


def normalized_power(power: list[int]) -> float | None:
    """Moc znormalizowana (30 s średnia krocząca, średnia 4. potęgi, pierwiastek 4. stopnia)."""
    if len(power) < 30:
        return None
    roll = [sum(power[i - 29:i + 1]) / 30 for i in range(29, len(power))]
    return (sum(x ** 4 for x in roll) / len(roll)) ** 0.25


def fit_entry(path: Path) -> dict:
    """Dane treningu z pliku .fit (bez mocy ważonej ze Stravy)."""
    from garmin_fit_sdk import Decoder, Stream

    msgs, _ = Decoder(Stream.from_file(str(path))).read()
    ses = (msgs.get("session_mesgs") or [{}])[0]
    recs = msgs.get("record_mesgs") or []
    start = ses.get("start_time") or fit_start_time(path)
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    secs = ses.get("total_timer_time") or ses.get("total_elapsed_time") or len(recs)
    power = [r.get("power") or 0 for r in recs] if any("power" in r for r in recs) else []
    hrs = [r["heart_rate"] for r in recs if r.get("heart_rate")]
    np_ = normalized_power(power)
    stem = re.sub(r"^MyWhoosh[_ ]", "", path.stem).replace("_", " ")
    return {
        "start": start,
        "minutes": round(secs / 60),
        "avg_power": round(sum(power) / len(power)) if power else None,
        "weighted": round(np_) if np_ else None,
        "weighted_src": "fit",
        "avg_hr": round(sum(hrs) / len(hrs)) if hrs else ses.get("avg_heart_rate"),
        "comment": stem,
    }


def strava_lookup(start: datetime) -> dict | None:
    """Znajdź w Stravie aktywność o tym starcie (±5 min); None, gdy brak lub brak dostępu."""
    if not all(os.environ.get(k) for k in ("STRAVA_CLIENT_ID", "STRAVA_CLIENT_SECRET", "STRAVA_REFRESH_TOKEN")):
        return None
    try:
        ts = int(start.timestamp())
        acts = Strava().get("/athlete/activities", after=ts - 3600, before=ts + 3600, per_page=30)
    except Exception as e:
        print(f"  (Strava niedostępna: {e})", file=sys.stderr)
        return None
    for x in acts:
        s = datetime.fromisoformat(x["start_date"].replace("Z", "+00:00"))
        if abs((s - start).total_seconds()) <= 300:
            return x
    return None


def clean_title(name: str) -> str:
    return re.sub(r"^MyWhoosh\s*-\s*", "", name or "").strip()


def entry_from_fit(path: Path) -> dict:
    """Wpis do arkusza z pliku .fit; moc ważona i tytuł ze Stravy, jeśli aktywność już tam jest."""
    e = fit_entry(path)
    act = strava_lookup(e["start"])
    if act:
        if act.get("weighted_average_watts"):
            e["weighted"], e["weighted_src"] = round(act["weighted_average_watts"]), "strava"
        if act.get("name"):
            e["comment"] = clean_title(act["name"])
    return e


def entry_from_strava(act: dict) -> dict:
    return {
        "start": datetime.fromisoformat(act["start_date"].replace("Z", "+00:00")),
        "minutes": round(float(act.get("moving_time") or act.get("elapsed_time") or 0) / 60),
        "avg_power": round(act["average_watts"]) if act.get("average_watts") else None,
        "weighted": round(act["weighted_average_watts"]) if act.get("weighted_average_watts") else None,
        "weighted_src": "strava",
        "avg_hr": round(act["average_heartrate"]) if act.get("average_heartrate") else None,
        "comment": clean_title(act.get("name", "")),
    }


def entry_date(e: dict) -> str:
    return e["start"].astimezone(ZoneInfo(SHEET_TZ)).strftime("%d.%m.%Y")


def plan_sheet_write(values: list[list], e: dict, start_row: int = SHEET_START_ROW) -> tuple[str, int]:
    """Zdecyduj, co zrobić z wpisem. `values` to cały arkusz (get_all_values), wiersz 1 = values[0].

    ("duplicate", r)  trening już jest w wierszu r (ta sama data, czas i średnia moc)
    ("fill", r)       pierwszy pusty wiersz od start_row (przed nagłówkiem tabeli z bieżnią, jeśli
                      jeszcze jest w tej zakładce; bez niego wolne są też wiersze pod danymi)
    ("full", r)       brak pustych wierszy przed nagłówkiem bieżni (r) – nic nie zapisujemy
    Wypełnionych wierszy nigdy się nie nadpisuje; wolne miejsce zapewnia użytkownik.
    """
    def cell(r: int, c: int) -> str:
        row = values[r - 1] if r - 1 < len(values) else []
        return str(row[c]).strip() if c < len(row) else ""

    marker = next((r for r in range(start_row, len(values) + 1) if cell(r, 0) == SHEET_SECTION_END), None)
    end = marker or len(values) + 1
    date = entry_date(e)
    for r in range(3, end):
        if cell(r, 0) == date and cell(r, 1) == str(e["minutes"]) and cell(r, 4) == str(e["avg_power"]):
            return "duplicate", r
    for r in range(start_row, end):
        if all(cell(r, c) == "" for c in SHEET_CHECK_COLS):
            return "fill", r
    if marker:
        return "full", end
    return "fill", max(end, start_row)   # brak znacznika: pierwszy wiersz pod danymi


def sheet_ws():
    import gspread

    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
    if not raw:
        raise SystemExit("Brak GOOGLE_SERVICE_ACCOUNT_JSON (konto usługi z dostępem do arkusza).")
    gc = gspread.service_account_from_dict(json.loads(raw))
    return gc.open_by_key(SHEET_ID).worksheet(SHEET_TAB)


def log_to_sheet(e: dict, dry_run: bool = False) -> str:
    def v(x):
        return "" if x is None else x

    line = (f"{entry_date(e)}  {e['minutes']} min  moc ważona {e['weighted']} W ({e['weighted_src']})  "
            f"śr. moc {e['avg_power']} W  śr. tętno {e['avg_hr']}  {e['comment']!r}")
    if dry_run:
        return f"[dry-run] arkusz: {line}"
    ws = sheet_ws()
    action, r = plan_sheet_write(ws.get_all_values(), e)
    if action == "duplicate":
        return f"= już jest w arkuszu (wiersz {r}): {line}"
    if action == "full":
        raise RuntimeError(f"brak wolnych wierszy w arkuszu przed wierszem {r} ('{SHEET_SECTION_END}'); "
                           f"zrób miejsce i uruchom: python s2g.py log PLIK.fit")
    date = "'" + entry_date(e)   # apostrof: data ma zostać tekstem, jak w reszcie arkusza
    # kolumny I nie ruszamy; C, G, H zapisujemy zawsze (wolne wiersze nie muszą ich mieć)
    ws.batch_update([
        {"range": f"A{r}:H{r}", "values": [[date, e["minutes"], "n/a", v(e["weighted"]), v(e["avg_power"]),
                                            v(e["avg_hr"]), f"=B{r}/C{r}*100", f"=E{r}/F{r}"]]},
        {"range": f"J{r}", "values": [[e["comment"]]]},
    ], value_input_option="USER_ENTERED")
    return f"+ arkusz, wiersz {r}: {line}"


def try_log(e: dict, a) -> int:
    """Zapis do arkusza po udanym uploadzie; błąd arkusza nie unieważnia uploadu."""
    if getattr(a, "no_sheet", False):
        return 0
    if not a.dry_run and not os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON"):
        print("  (pomijam arkusz: brak GOOGLE_SERVICE_ACCOUNT_JSON)", file=sys.stderr)
        return 0
    try:
        print(" ", log_to_sheet(e, a.dry_run))
        return 0
    except Exception as ex:
        print(f"  ! arkusz: {ex}", file=sys.stderr)
        return 1


# --------------------------------------------------------------------- CLI --
def cmd_import(a) -> int:
    strava = Strava()
    if a.activity:
        acts = [strava.get(f"/activities/{a.activity}")]
    else:
        acts = [x for x in strava.recent(a.days) if is_trainer_activity(x)]
    acts = [x for x in acts if not came_from_garmin(x)]
    acts.sort(key=lambda x: x["start_date"])
    if not acts:
        print(f"Brak treningów z trenażera w ostatnich {a.days} dniach.")
        return 0

    g = None if a.dry_run else garmin_client()
    exit_code = 0
    for act in acts:
        start = datetime.fromisoformat(act["start_date"].replace("Z", "+00:00"))
        label = f"{start:%Y-%m-%d %H:%M} UTC  {act['name']!r}  ({act['id']})"
        if a.dry_run:
            print(f"[dry-run] {label}")
            continue
        if garmin_has_activity(g, start):
            print(f"= już jest w Garmin Connect: {label}")
            continue
        detail = strava.get(f"/activities/{act['id']}")
        streams = strava.streams(act["id"])
        if "time" not in streams:
            print(f"! brak streamów (wpis ręczny?): {label}")
            exit_code = 1
            continue
        with tempfile.TemporaryDirectory() as td:
            fit = Path(td) / f"strava_{act['id']}.fit"
            build_fit({**act, **detail}, streams, fit)
            status = upload(g, fit, act["name"])
        print(f"{'+' if status.startswith('ok') else '!'} {status}: {label}")
        if status.startswith("error"):
            exit_code = 1
        elif status.startswith("ok"):
            exit_code |= try_log(entry_from_strava({**act, **detail}), a)
    return exit_code


def fit_start_time(path: Path) -> datetime | None:
    from garmin_fit_sdk import Decoder, Stream
    msgs, _ = Decoder(Stream.from_file(str(path))).read()
    for key in ("session_mesgs", "file_id_mesgs"):
        for m in msgs.get(key, []):
            t = m.get("start_time") or m.get("time_created")
            if t:
                return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    return None


def cmd_push(a) -> int:
    g = None if a.dry_run else garmin_client()
    code = 0
    for f in a.files:
        src = Path(f)
        start = fit_start_time(src)
        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / src.name
            patch_fit(src, dst)
            if a.dry_run:
                print(f"[dry-run] {src.name}: start {start}, przepisany na Edge 520")
                if not a.no_sheet:
                    try_log(entry_from_fit(src), a)
                continue
            if start and garmin_has_activity(g, start):
                print(f"= już jest w Garmin Connect: {src.name} ({start})")
                continue
            status = upload(g, dst, None)
        print(f"{'+' if status.startswith('ok') else '!'} {status}: {src.name} ({start})")
        if status.startswith("error"):
            code = 1
        elif status.startswith("ok") and not a.no_sheet:
            code |= try_log(entry_from_fit(src), a)
    return code


def cmd_log(a) -> int:
    code = 0
    for f in a.files:
        e = entry_from_fit(Path(f))
        try:
            print(log_to_sheet(e, a.dry_run))
        except Exception as ex:
            print(f"! arkusz: {ex}", file=sys.stderr)
            code = 1
    return code


def cmd_patch(a) -> int:
    patch_fit(Path(a.src), Path(a.dst))
    print(f"Zapisano {a.dst}")
    return 0


def cmd_garmin_login(_a) -> int:
    from garminconnect import Garmin
    import getpass

    g = Garmin(input("Email Garmin: "), getpass.getpass("Hasło: "),
               prompt_mfa=lambda: input("Kod MFA: "))
    g.login()
    store = TokenStore()
    if store.f:
        store.load()
        store.save(g.client.dumps(), "Nowe tokeny Garmina (garmin-login)")
        print(f"\nZapisano zaszyfrowane tokeny w gałęzi {TOKENS_BRANCH}.")
        return 0
    print("\nWklej poniższą linię jako zmienną środowiskową GARMINTOKENS:\n")
    print(g.client.dumps())
    return 0


def cmd_garmin_refresh(_a) -> int:
    import base64

    if not _fernet():
        raise SystemExit("Brak GARMIN_TOKENS_KEY – bez niego odświeżonych tokenów nie da się zapisać.")
    g = garmin_client()
    g.client._refresh_session()      # wymuś odświeżenie, żeby refresh token nie wygasł
    g.get_full_name()                # sprawdź, że nowy token działa
    _save_tokens_at_exit(g)
    payload = g.client.di_token.split(".")[1]
    exp = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("exp")
    if exp:
        print(f"Token Garmina odświeżony, ważny do {datetime.fromtimestamp(exp, timezone.utc):%Y-%m-%d %H:%M} UTC.")
    return 0


def cmd_garmin_keygen(_a) -> int:
    from cryptography.fernet import Fernet

    print(Fernet.generate_key().decode())
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("import")
    i.add_argument("--days", type=int, default=3, help="ile dni wstecz (domyślnie 3)")
    i.add_argument("--activity", type=int, help="konkretne ID aktywności Stravy")
    i.add_argument("--dry-run", action="store_true", help="tylko pokaż, co zostałoby wysłane")
    i.add_argument("--no-sheet", action="store_true", help="nie dopisuj do arkusza")
    i.set_defaults(fn=cmd_import)
    pu = sub.add_parser("push", help="przepisz pliki .fit na Edge 520 i wyślij do Garmin Connect")
    pu.add_argument("files", nargs="+")
    pu.add_argument("--dry-run", action="store_true")
    pu.add_argument("--no-sheet", action="store_true", help="nie dopisuj do arkusza")
    pu.set_defaults(fn=cmd_push)
    lg = sub.add_parser("log", help="dopisz trening z pliku .fit do arkusza (bez wysyłki do Garmina)")
    lg.add_argument("files", nargs="+")
    lg.add_argument("--dry-run", action="store_true")
    lg.set_defaults(fn=cmd_log)
    pt = sub.add_parser("patch")
    pt.add_argument("src"); pt.add_argument("dst")
    pt.set_defaults(fn=cmd_patch)
    sub.add_parser("garmin-login").set_defaults(fn=cmd_garmin_login)
    sub.add_parser("garmin-refresh", help="odśwież tokeny Garmina i zapisz je w gałęzi repo").set_defaults(fn=cmd_garmin_refresh)
    sub.add_parser("garmin-keygen", help="wygeneruj klucz GARMIN_TOKENS_KEY").set_defaults(fn=cmd_garmin_keygen)
    a = p.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
