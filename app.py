"""
Termin- und Abhängigkeitsplanung
================================

Streamlit-App mit einer interaktiven Mindmap in drei Ebenen:
Themen (Mitte) -> Produkte (Ring) -> Abhängigkeiten (äusserer Ring).

Gleichzeitiges Arbeiten: Alle Besucher teilen sich denselben Planstand im
Arbeitsspeicher des Servers. Jede Änderung ist sofort für alle sichtbar
(Aktualisierung alle 2 s). Ein Hintergrund-Thread schreibt den Stand
automatisch als JSON-Datei auf GitHub (Branch "daten").

Ohne GitHub-Secrets (z. B. lokal in PyCharm) wird in die Datei
planung.json neben dieser Datei gespeichert.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
import threading
import time
from collections import deque
from pathlib import Path

import requests
import streamlit as st

# ---------------------------------------------------------------------------
# Grundeinstellungen
# ---------------------------------------------------------------------------

st.set_page_config(page_title="Terminplanung", page_icon="🗓️", layout="wide")

DISZIPLINEN = {
    "Architektur": "#3A6EA5",
    "Innenarchitektur": "#C2569B",
    "Tragwerksplanung": "#E08A2E",
    "Gebäudetechnik": "#2A9D9F",
    "DC": "#7356A8",
}

PERSONEN_START = [
    {"name": "Michelle", "disziplin": "Architektur"},
    {"name": "Fayun", "disziplin": "Architektur"},
    {"name": "Fee", "disziplin": "Innenarchitektur"},
    {"name": "Tobi", "disziplin": "Innenarchitektur"},
    {"name": "Simon", "disziplin": "Gebäudetechnik"},
    {"name": "Mohsen", "disziplin": "Tragwerksplanung"},
    {"name": "Benny", "disziplin": "DC"},
]

# Ändert sich app.py (Update auf GitHub), wird der gemeinsame Planstand neu aufgebaut
CODE_STAND = hashlib.sha1(Path(__file__).read_bytes()).hexdigest()

# Streamlit Community Cloud legt den Code unter /mount/src/ ab
AUF_STREAMLIT_CLOUD = str(Path(__file__).resolve()).startswith("/mount/src/")

AKTUALISIERUNG_S = 2  # so oft holt jeder Browser den aktuellen Stand

ELTERN_TYP = {"thema": None, "produkt": "thema", "abh": "produkt"}
DATUM_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def startdaten() -> dict:
    """Kleiner Beispielplan, damit beim ersten Start etwas zu sehen ist."""
    k = []

    def neu(id_, typ, titel, parent=None, person="", datum=""):
        k.append({"id": id_, "typ": typ, "parent": parent, "titel": titel,
                  "person": person, "datum": datum, "erledigt": False})

    neu("t1", "thema", "Fassade")
    neu("p1", "produkt", "Fassadenschnitt 1:20", "t1", "Michelle", "2027-01-15")
    neu("a1", "abh", "Statik Konsolen", "p1", "Mohsen", "2027-01-08")
    neu("a2", "abh", "Storen-Typ festlegen", "p1", "Simon", "2027-01-10")
    neu("p2", "produkt", "Materialkonzept", "t1", "Fee", "2027-01-22")
    neu("t2", "thema", "Modell & Daten")
    neu("p3", "produkt", "IFC-Koordinationsmodell", "t2", "Benny", "2027-01-20")
    neu("a3", "abh", "Tragwerksmodell", "p3", "Mohsen", "2027-01-13")
    return {"personen": copy.deepcopy(PERSONEN_START), "knoten": k}


# ---------------------------------------------------------------------------
# Speicherorte
# ---------------------------------------------------------------------------

class LokalSpeicher:
    """Speichert in planung.json neben app.py (für Tests in PyCharm)."""

    min_intervall_s = 1

    def __init__(self, pfad: Path):
        self.pfad = pfad
        self.beschreibung = f"lokal: {pfad.name}"

    def laden(self):
        if self.pfad.exists():
            return json.loads(self.pfad.read_text(encoding="utf-8"))
        return None

    def speichern(self, daten: dict):
        tmp = self.pfad.with_suffix(".tmp")
        tmp.write_text(json.dumps(daten, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.pfad)


class GitHubSpeicher:
    """Liest und schreibt eine JSON-Datei über die GitHub-API."""

    # GitHub erlaubt rund 500 Commits pro Stunde über die API,
    # darum wird höchstens alle 15 s gespeichert.
    min_intervall_s = 15

    def __init__(self, token: str, repo: str, branch: str, datei: str):
        self.repo, self.branch, self.datei = repo, branch, datei
        self.sha = None
        self.http = requests.Session()
        self.http.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        self.api = f"https://api.github.com/repos/{repo}"
        self.beschreibung = f"GitHub: {repo} · Branch {branch} · {datei}"

    def _branch_sicherstellen(self):
        r = self.http.get(f"{self.api}/git/ref/heads/{self.branch}", timeout=20)
        if r.status_code == 200:
            return
        if r.status_code != 404:
            r.raise_for_status()
        # Branch fehlt: vom Standard-Branch abzweigen
        info = self.http.get(self.api, timeout=20)
        info.raise_for_status()
        standard = info.json()["default_branch"]
        ref = self.http.get(f"{self.api}/git/ref/heads/{standard}", timeout=20)
        ref.raise_for_status()
        neu = self.http.post(f"{self.api}/git/refs", timeout=20, json={
            "ref": f"refs/heads/{self.branch}",
            "sha": ref.json()["object"]["sha"],
        })
        neu.raise_for_status()

    def _hole(self):
        r = self.http.get(f"{self.api}/contents/{self.datei}",
                          params={"ref": self.branch}, timeout=20)
        if r.status_code == 404:
            self.sha = None
            return None
        r.raise_for_status()
        j = r.json()
        self.sha = j["sha"]
        return json.loads(base64.b64decode(j["content"]).decode("utf-8"))

    def laden(self):
        self._branch_sicherstellen()
        return self._hole()

    def speichern(self, daten: dict):
        inhalt = json.dumps(daten, ensure_ascii=False, indent=1).encode("utf-8")
        for versuch in range(2):
            body = {
                "message": "Planung automatisch gespeichert",
                "content": base64.b64encode(inhalt).decode("ascii"),
                "branch": self.branch,
            }
            if self.sha:
                body["sha"] = self.sha
            r = self.http.put(f"{self.api}/contents/{self.datei}", json=body, timeout=30)
            if r.status_code in (409, 422) and versuch == 0:
                # Datei wurde ausserhalb der App geändert: aktuellen sha holen, App-Stand gewinnt
                self._hole()
                continue
            r.raise_for_status()
            self.sha = r.json()["content"]["sha"]
            return


def speicher_waehlen():
    token = repo = None
    try:
        # erst prüfen, ob es überhaupt Secrets gibt (sonst zeigt Streamlit eine Fehlermeldung)
        if not st.secrets.load_if_toml_exists():
            raise FileNotFoundError
        token = st.secrets.get("GITHUB_TOKEN")
        repo = st.secrets.get("GITHUB_REPO")
        branch = st.secrets.get("GITHUB_BRANCH", "daten")
        datei = st.secrets.get("DATEI", "planung.json")
    except Exception:  # keine secrets.toml vorhanden
        token = repo = None
    if token and repo:
        return GitHubSpeicher(token, repo, branch, datei)
    return LokalSpeicher(Path(__file__).with_name("planung.json"))


# ---------------------------------------------------------------------------
# Gemeinsamer Planstand (einer pro Server, für alle Besucher)
# ---------------------------------------------------------------------------

class Planung:
    def __init__(self, speicher):
        self.speicher = speicher
        self.lock = threading.Lock()
        self.fehler = ""
        self.geladen = False
        self.version = 1
        self.gespeicherte_version = 1
        self.letzte_aenderung = time.time()
        self.letzte_speicherung = 0.0
        self.letzter_ladeversuch = 0.0
        self.erledigte_ops = deque(maxlen=400)
        self.erledigte_set: set[str] = set()
        self.daten = startdaten()
        self.code_stand = CODE_STAND
        self.aktiv = True
        self._laden()
        threading.Thread(target=self._speicher_schleife, daemon=True).start()

    def beenden(self):
        """Vor einem Code-Update: Offenes sofort speichern und den Thread stoppen."""
        self.aktiv = False
        with self.lock:
            offen = self.geladen and self.version != self.gespeicherte_version
            daten = copy.deepcopy(self.daten)
        if offen:
            try:
                self.speicher.speichern(daten)
            except Exception:  # noqa: BLE001
                pass

    def _laden(self):
        """Stand vom Speicherort holen. Schlägt das fehl, wird NICHTS gespeichert,
        damit der echte Plan nie mit dem Beispiel überschrieben wird."""
        self.letzter_ladeversuch = time.time()
        try:
            daten = self.speicher.laden()
        except Exception as e:  # noqa: BLE001
            with self.lock:
                self.geladen = False
                self.fehler = f"Laden fehlgeschlagen, Änderungen sind gesperrt: {e}"
            return
        with self.lock:
            if daten:
                self.daten = self._bereinigen(daten)
                self.gespeicherte_version = self.version + 1
            else:
                # Datei gibt es noch nicht (erster Start): Beispiel anlegen und speichern
                self.daten = startdaten()
                self.gespeicherte_version = self.version
            self.version += 1
            self.geladen = True
            self.fehler = ""

    # -- Hilfen ------------------------------------------------------------

    @staticmethod
    def _bereinigen(d: dict) -> dict:
        d.setdefault("personen", copy.deepcopy(PERSONEN_START))
        d.setdefault("knoten", [])
        for k in d["knoten"]:
            k.setdefault("person", "")
            k.setdefault("datum", "")
            k.setdefault("erledigt", False)
            k.setdefault("parent", None)
        return d

    def _knoten(self, id_):
        for k in self.daten["knoten"]:
            if k["id"] == id_:
                return k
        return None

    def _geaendert(self):
        self.version += 1
        self.letzte_aenderung = time.time()

    # -- Lesen -------------------------------------------------------------

    def schnappschuss(self) -> dict:
        with self.lock:
            d = copy.deepcopy(self.daten)
            ungespeichert = self.version != self.gespeicherte_version
            d["version"] = self.version
            d["applied"] = list(self.erledigte_ops)
        d["disziplinen"] = DISZIPLINEN
        if not self.geladen:
            d["status"] = "Keine Verbindung – Änderungen werden nicht übernommen"
        elif self.fehler:
            d["status"] = "Fehler beim Speichern – Details links"
        elif ungespeichert:
            d["status"] = "Speichert …"
        else:
            d["status"] = "Gespeichert ✓"
        return d

    # -- Änderungen aus der Grafik ----------------------------------------

    def ops_anwenden(self, ops):
        if not isinstance(ops, list):
            return
        with self.lock:
            if not self.geladen:
                return
            geaendert = False
            for op in ops:
                if not isinstance(op, dict):
                    continue
                opid = str(op.get("opid", ""))
                if not opid or opid in self.erledigte_set:
                    continue
                try:
                    self._op(op)
                    geaendert = True
                except (KeyError, ValueError, TypeError):
                    pass  # ungültige Änderung ignorieren
                if len(self.erledigte_ops) == self.erledigte_ops.maxlen:
                    self.erledigte_set.discard(self.erledigte_ops[0])
                self.erledigte_ops.append(opid)
                self.erledigte_set.add(opid)
            if geaendert:
                self._geaendert()

    def _op(self, op: dict):
        art = op.get("art")
        knoten = self.daten["knoten"]

        if art == "add":
            typ = op["typ"]
            if typ not in ELTERN_TYP or self._knoten(op["id"]):
                return
            parent = op.get("parent")
            if ELTERN_TYP[typ] is None:
                parent = None
            else:
                p = self._knoten(parent)
                if not p or p["typ"] != ELTERN_TYP[typ]:
                    return
            k = {"id": str(op["id"])[:40], "typ": typ, "parent": parent,
                 "titel": str(op.get("titel", ""))[:200], "person": "",
                 "datum": "", "erledigt": False}
            for feld in ("x", "y"):
                if isinstance(op.get(feld), (int, float)):
                    k[feld] = float(op[feld])
            knoten.append(k)

        elif art == "update":
            k = self._knoten(op["id"])
            if not k:
                return
            felder = op.get("felder", {})
            if "titel" in felder:
                k["titel"] = str(felder["titel"])[:200]
            if "person" in felder:
                k["person"] = str(felder["person"])[:60]
            if "datum" in felder:
                datum = str(felder["datum"])
                k["datum"] = datum if (datum == "" or DATUM_RE.match(datum)) else k["datum"]
            if "erledigt" in felder:
                k["erledigt"] = bool(felder["erledigt"])

        elif art == "move":
            k = self._knoten(op["id"])
            if k:
                k["x"], k["y"] = float(op["x"]), float(op["y"])

        elif art == "delete":
            weg = {op["id"]}
            veraendert = True
            while veraendert:  # alle Nachkommen mitlöschen
                veraendert = False
                for k in knoten:
                    if k["parent"] in weg and k["id"] not in weg:
                        weg.add(k["id"])
                        veraendert = True
            self.daten["knoten"] = [k for k in knoten if k["id"] not in weg]

        elif art == "relayout":
            for k in knoten:
                k.pop("x", None)
                k.pop("y", None)

    # -- Personen (Seitenleiste) ------------------------------------------

    def person_hinzufuegen(self, name: str, disziplin: str):
        name = name.strip()[:60]
        with self.lock:
            if not self.geladen:
                return False
            if not name or any(p["name"] == name for p in self.daten["personen"]):
                return False
            self.daten["personen"].append({"name": name, "disziplin": disziplin})
            self._geaendert()
            return True

    def person_entfernen(self, name: str):
        with self.lock:
            if not self.geladen:
                return
            self.daten["personen"] = [p for p in self.daten["personen"] if p["name"] != name]
            for k in self.daten["knoten"]:
                if k.get("person") == name:
                    k["person"] = ""
            self._geaendert()

    # -- Automatisches Speichern ------------------------------------------

    def _speicher_schleife(self):
        while self.aktiv:
            time.sleep(1)
            if not self.aktiv:
                break
            if not self.geladen:
                if time.time() - self.letzter_ladeversuch > 20:
                    self._laden()  # alle 20 s neu versuchen
                continue
            with self.lock:
                if self.version == self.gespeicherte_version:
                    continue
                jetzt = time.time()
                ruhig = jetzt - self.letzte_aenderung > 2  # kurz warten, bis Ruhe ist
                faellig = jetzt - self.letzte_speicherung > self.speicher.min_intervall_s
                if not (ruhig or jetzt - self.letzte_aenderung > 30) or not faellig:
                    continue
                daten = copy.deepcopy(self.daten)
                version = self.version
            try:
                self.speicher.speichern(daten)
                with self.lock:
                    self.gespeicherte_version = version
                    self.letzte_speicherung = time.time()
                    self.fehler = ""
            except Exception as e:  # noqa: BLE001
                with self.lock:
                    self.fehler = f"Speichern fehlgeschlagen: {e}"
                    self.letzte_speicherung = time.time()


@st.cache_resource
def _ablage() -> dict:
    """Bleibt über alle Besucher und Code-Updates bestehen."""
    return {"lock": threading.Lock(), "planung": None}


def hole_planung() -> Planung:
    """Ein Planstand für alle. Nach einem Code-Update wird er neu aufgebaut,
    vorher speichert der alte noch, was offen ist."""
    ablage = _ablage()
    with ablage["lock"]:
        alt = ablage["planung"]
        if alt is None or getattr(alt, "code_stand", None) != CODE_STAND:
            if alt is not None and hasattr(alt, "beenden"):
                alt.beenden()
            ablage["planung"] = Planung(speicher_waehlen())
        return ablage["planung"]


planung = hole_planung()

# ---------------------------------------------------------------------------
# Interaktive Grafik (HTML/CSS/JavaScript, direkt in Streamlit eingebettet)
# ---------------------------------------------------------------------------

PLAN_CSS = r"""
:host, .plan { font-family: "Source Sans Pro", system-ui, -apple-system, "Segoe UI", sans-serif; }
.plan { position: relative; height: 80vh; min-height: 560px; border: 1px solid #d9dde3;
        border-radius: 10px; overflow: hidden; background: #fbfbfc; color: #1d2430; }
svg.flaeche { width: 100%; height: 100%; display: block; cursor: grab; touch-action: none; user-select: none; }
svg.flaeche.zieht { cursor: grabbing; }
.knoten-g { cursor: pointer; }
.leiste { position: absolute; top: 10px; left: 10px; right: 10px; display: flex; gap: 8px;
          align-items: center; flex-wrap: wrap; pointer-events: none; }
.leiste > * { pointer-events: auto; }
.leiste button, .panel button { font: inherit; font-size: 13px; border: 1px solid #c7ccd3; background: #fff;
          border-radius: 6px; padding: 4px 10px; cursor: pointer; color: #1d2430; }
.leiste button:hover, .panel button:hover { background: #f0f2f5; }
.leiste button.haupt { background: #1d2430; color: #fff; border-color: #1d2430; }
.legende { display: flex; gap: 10px; flex-wrap: wrap; background: rgba(255,255,255,.9); padding: 4px 10px;
           border-radius: 6px; border: 1px solid #e3e6ea; font-size: 12px; }
.legende span { display: inline-flex; align-items: center; gap: 5px; }
.legende i { width: 11px; height: 11px; border-radius: 3px; display: inline-block; }
.status { margin-left: auto; font-size: 12px; color: #5b6470; background: rgba(255,255,255,.9);
          padding: 4px 8px; border-radius: 6px; }
.hinweis { position: absolute; left: 10px; bottom: 8px; font-size: 11.5px; color: #7a828c; pointer-events: none; }
.panel { position: absolute; top: 84px; right: 10px; width: 260px; background: #fff; border: 1px solid #d9dde3;
         border-radius: 10px; box-shadow: 0 6px 24px rgba(20,30,40,.12); padding: 12px; font-size: 13px; }
.panel[hidden] { display: none; }
.panel .kopf { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
.panel .typ { font-weight: 700; text-transform: uppercase; letter-spacing: .04em; font-size: 11px; color: #5b6470; }
.panel .zu { border: none; font-size: 18px; padding: 0 4px; line-height: 1; }
.panel label { display: block; margin-bottom: 8px; color: #5b6470; font-size: 12px; }
.panel textarea, .panel select, .panel input[type=date] { display: block; width: 100%; box-sizing: border-box;
         margin-top: 3px; font: inherit; font-size: 13px; padding: 5px 6px; border: 1px solid #c7ccd3;
         border-radius: 6px; color: #1d2430; background: #fff; }
.panel textarea { resize: vertical; min-height: 42px; }
.panel label.chk { display: flex; align-items: center; gap: 6px; color: #1d2430; font-size: 13px; }
.panel .knoepfe { display: flex; gap: 6px; margin-top: 4px; }
.panel .knoepfe .weg { margin-left: auto; color: #b3261e; border-color: #e5b5b1; }
"""

PLAN_JS = r"""
const SVGNS = "http://www.w3.org/2000/svg";
const RADIUS = { thema: 64, produkt: 46, abh: 36 };
const ROT = "#D62839", GRUEN = "#2A9D4B";
const TYPNAME = { thema: "Thema", produkt: "Produkt", abh: "Abhängigkeit" };

function el(tag, attrs, parent) {
  const e = document.createElementNS(SVGNS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}
function h(tag, attrs, parent, text) {
  const e = document.createElement(tag);
  for (const k in (attrs || {})) e.setAttribute(k, attrs[k]);
  if (text !== undefined) e.textContent = text;
  if (parent) parent.appendChild(e);
  return e;
}
function uid() { return "n" + Date.now().toString(36) + Math.random().toString(36).slice(2, 7); }
function hell(hex, anteil) {
  const n = parseInt(hex.slice(1), 16);
  const r = n >> 16, g = (n >> 8) & 255, b = n & 255;
  const m = (c) => Math.round(c + (255 - c) * anteil);
  return `rgb(${m(r)},${m(g)},${m(b)})`;
}
function datumKurz(iso) {
  if (!iso) return "";
  const [y, m, d] = iso.split("-");
  return `${d}.${m}.${y.slice(2)}`;
}
function norm(a) { const t = 2 * Math.PI; return ((a % t) + t) % t; }

// Schriftgrösse so wählen, dass das längste Wort in eine Zeile passt
function passendeSchrift(text, maxBreite, schrift) {
  const laengstes = Math.max(1, ...String(text || "").split(/\s+/).map((w) => w.length));
  return Math.max(8.5, Math.min(schrift, maxBreite / (laengstes * 0.56)));
}

function umbrechen(text, maxBreite, schrift, maxZeilen) {
  const zeichen = Math.max(4, Math.floor(maxBreite / (schrift * 0.55)));
  const woerter = String(text || "").split(/\s+/).filter(Boolean);
  const zeilen = [];
  let z = "";
  for (let w of woerter) {
    while (w.length > zeichen) { if (z) { zeilen.push(z); z = ""; } zeilen.push(w.slice(0, zeichen - 1) + "-"); w = w.slice(zeichen - 1); }
    if (!z) z = w; else if ((z + " " + w).length <= zeichen) z += " " + w; else { zeilen.push(z); z = w; }
  }
  if (z) zeilen.push(z);
  if (zeilen.length > maxZeilen) {
    zeilen.length = maxZeilen;
    zeilen[maxZeilen - 1] = zeilen[maxZeilen - 1].slice(0, zeichen - 1) + "…";
  }
  return zeilen;
}

// Winkel möglichst nah an den Wunschwinkeln verteilen, mit Mindestabstand
function verteile(wunsch, minAbstand) {
  const n = wunsch.length;
  const erg = new Array(n);
  if (!n) return erg;
  const reihe = wunsch.map((_, i) => i).sort((i, j) => norm(wunsch[i]) - norm(wunsch[j]));
  if (n * minAbstand >= 2 * Math.PI * 0.98) {
    const start = norm(wunsch[reihe[0]]);
    reihe.forEach((i, k) => { erg[i] = start + (k * 2 * Math.PI) / n; });
    return erg;
  }
  const a = reihe.map((i) => norm(wunsch[i]));
  for (let it = 0; it < 300 && n > 1; it++) {
    let bewegt = false;
    for (let k = 0; k < n; k++) {
      const k2 = (k + 1) % n;
      let luecke = a[k2] - a[k];
      if (k2 === 0) luecke += 2 * Math.PI;
      if (luecke < minAbstand - 1e-6) {
        const s = (minAbstand - luecke) / 2;
        a[k] -= s; a[k2] += s; bewegt = true;
      }
    }
    if (!bewegt) break;
  }
  reihe.forEach((i, k) => { erg[i] = a[k]; });
  return erg;
}

// Zwei Schichten pro Ring: Nachbarn liegen abwechselnd innen (0) und aussen (1)
const ABSTAND_P = 74, VERSATZ_P = 100;   // Produkte: Winkelabstand (px auf dem Ring), radialer Versatz
const ABSTAND_A = 66, VERSATZ_A = 92;   // Abhängigkeiten
function schichten(winkel) {
  const reihe = winkel.map((_, i) => i).sort((i, j) => norm(winkel[i]) - norm(winkel[j]));
  const s = new Array(winkel.length).fill(0);
  reihe.forEach((i, k) => { s[i] = k % 2; });
  if (reihe.length % 2 === 1 && reihe.length > 1) s[reihe[reihe.length - 1]] = 0.5; // ungerade: Naht entschärfen
  return s;
}

function anordnen(d) {
  const pos = new Map();
  const hatPos = (k) => typeof k.x === "number" && typeof k.y === "number";
  const kinder = new Map();
  for (const k of d.knoten) {
    if (k.parent) { if (!kinder.has(k.parent)) kinder.set(k.parent, []); kinder.get(k.parent).push(k); }
  }
  // 1. Themen: Sonnenblumen-Muster in der Mitte
  const themen = d.knoten.filter((k) => k.typ === "thema");
  const anzahlP = d.knoten.filter((k) => k.typ === "produkt").length;
  // Themen auseinanderziehen, wenn der Produktring wegen vieler Produkte gross wird
  const ringNoetig = (anzahlP * ABSTAND_P) / (2 * Math.PI);
  const c = Math.max((2 * RADIUS.thema + 26) * 0.62,
                     0.85 * (ringNoetig - 200 - RADIUS.thema) / Math.sqrt(Math.max(1, themen.length)));
  const GA = Math.PI * (3 - Math.sqrt(5));
  let clusterR = RADIUS.thema;
  themen.forEach((t, i) => {
    let x, y;
    if (hatPos(t)) { x = t.x; y = t.y; }
    else {
      const rr = themen.length === 1 ? 0 : c * Math.sqrt(i + 0.5);
      x = rr * Math.cos(i * GA); y = rr * Math.sin(i * GA);
    }
    pos.set(t.id, { x, y });
    clusterR = Math.max(clusterR, Math.hypot(x, y) + RADIUS.thema);
  });
  // 2. Produkte: Ring um die Themen
  const produkte = [];
  for (const t of themen) for (const p of kinder.get(t.id) || []) produkte.push(p);
  const R2 = Math.max(clusterR + 150, (produkte.length * ABSTAND_P) / (2 * Math.PI));
  const autoP = produkte.filter((p) => !hatPos(p));
  const wP = verteile(autoP.map((p) => { const t = pos.get(p.parent); return Math.atan2(t.y, t.x); }), ABSTAND_P / R2);
  const sP = schichten(wP);
  autoP.forEach((p, i) => {
    const r = R2 + sP[i] * VERSATZ_P;
    pos.set(p.id, { x: r * Math.cos(wP[i]), y: r * Math.sin(wP[i]) });
  });
  produkte.filter(hatPos).forEach((p) => pos.set(p.id, { x: p.x, y: p.y }));
  // 3. Abhängigkeiten: äusserer Ring, beim jeweiligen Produkt
  const abhs = [];
  for (const p of produkte) for (const a of kinder.get(p.id) || []) abhs.push(a);
  const R3 = Math.max(R2 + VERSATZ_P + 150, (abhs.length * ABSTAND_A) / (2 * Math.PI));
  const autoA = abhs.filter((a) => !hatPos(a));
  const wA = verteile(autoA.map((a) => { const p = pos.get(a.parent); return Math.atan2(p.y, p.x); }), ABSTAND_A / R3);
  const sA = schichten(wA);
  autoA.forEach((a, i) => {
    const p = pos.get(a.parent);
    const r = Math.max(R3, Math.hypot(p.x, p.y) + 130) + sA[i] * VERSATZ_A;
    pos.set(a.id, { x: r * Math.cos(wA[i]), y: r * Math.sin(wA[i]) });
  });
  abhs.filter(hatPos).forEach((a) => pos.set(a.id, { x: a.x, y: a.y }));
  return pos;
}

function opAnwenden(d, op) {
  const finde = (id) => d.knoten.find((k) => k.id === id);
  if (op.art === "add") {
    if (finde(op.id)) return;
    const k = { id: op.id, typ: op.typ, parent: op.parent || null, titel: op.titel || "", person: "", datum: "", erledigt: false };
    if (typeof op.x === "number") { k.x = op.x; k.y = op.y; }
    d.knoten.push(k);
  } else if (op.art === "update") {
    const k = finde(op.id); if (k) Object.assign(k, op.felder);
  } else if (op.art === "move") {
    const k = finde(op.id); if (k) { k.x = op.x; k.y = op.y; }
  } else if (op.art === "delete") {
    const weg = new Set([op.id]);
    let mehr = true;
    while (mehr) { mehr = false; for (const k of d.knoten) if (weg.has(k.parent) && !weg.has(k.id)) { weg.add(k.id); mehr = true; } }
    d.knoten = d.knoten.filter((k) => !weg.has(k.id));
  } else if (op.art === "relayout") {
    for (const k of d.knoten) { delete k.x; delete k.y; }
  }
}

class PlanApp {
  constructor(root) {
    this.root = root;
    this.server = null;
    this.lokal = null;
    this.offen = [];          // noch nicht bestätigte Änderungen
    this.letztesSenden = 0;
    this.auswahl = null;
    this.ziehen = null;
    this.aufgeschoben = null;
    this.ansicht = window.__planAnsicht || null;
    this.renderGeplant = false;
    this.aufbauen();
  }

  aufbauen() {
    const wrap = h("div", { class: "plan" }, this.root);
    this.wrap = wrap;
    this.svg = el("svg", { class: "flaeche" }, wrap);
    this.welt = el("g", {}, this.svg);
    this.gLinien = el("g", {}, this.welt);
    this.gKnoten = el("g", {}, this.welt);

    const leiste = h("div", { class: "leiste" }, wrap);
    const neuThema = h("button", { class: "haupt" }, leiste, "+ Thema");
    neuThema.onclick = () => this.neu("thema", null);
    h("button", {}, leiste, "Einpassen").onclick = () => this.einpassen();
    h("button", {}, leiste, "Automatisch anordnen").onclick = () => {
      if (confirm("Alle von Hand verschobenen Positionen zurücksetzen?")) this.op({ art: "relayout" });
    };
    this.legende = h("div", { class: "legende" }, leiste);
    this.status = h("div", { class: "status" }, leiste, "");
    h("div", { class: "hinweis" }, wrap,
      "Klick = bearbeiten · Ziehen = verschieben · Mausrad = zoomen · Hintergrund ziehen = Ansicht verschieben");

    // Bearbeitungsfeld
    const p = h("div", { class: "panel", hidden: "" }, wrap);
    this.panel = p;
    const kopf = h("div", { class: "kopf" }, p);
    this.pTyp = h("span", { class: "typ" }, kopf);
    const zu = h("button", { class: "zu", title: "Schliessen" }, kopf, "×");
    zu.onclick = () => { this.auswahl = null; this.zeichnen(); };
    const lT = h("label", {}, p, "Titel");
    this.pTitel = h("textarea", { rows: "2" }, lT);
    this.pTitel.onchange = () => this.feld("titel", this.pTitel.value.trim());
    this.pTitel.onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); this.pTitel.blur(); } };
    this.pAufgabe = h("div", {}, p);
    const lP = h("label", {}, this.pAufgabe, "Zuständigkeit");
    this.pPerson = h("select", {}, lP);
    this.pPerson.onchange = () => this.feld("person", this.pPerson.value);
    const lD = h("label", {}, this.pAufgabe, "Fällig am");
    this.pDatum = h("input", { type: "date" }, lD);
    this.pDatum.onchange = () => this.feld("datum", this.pDatum.value || "");
    const lE = h("label", { class: "chk" }, this.pAufgabe);
    this.pErledigt = h("input", { type: "checkbox" }, lE);
    h("span", {}, lE, "erledigt");
    this.pErledigt.onchange = () => this.feld("erledigt", this.pErledigt.checked);
    const kn = h("div", { class: "knoepfe" }, p);
    this.pKind = h("button", {}, kn, "+ Produkt");
    this.pKind.onclick = () => {
      const k = this.knoten(this.auswahl); if (!k) return;
      this.neu(k.typ === "thema" ? "produkt" : "abh", k.id);
    };
    const weg = h("button", { class: "weg" }, kn, "Löschen");
    weg.onclick = () => {
      const k = this.knoten(this.auswahl); if (!k) return;
      const n = this.lokal.knoten.filter((x) => x.parent === k.id).length;
      const frage = n ? `«${k.titel}» und alles darunter löschen?` : `«${k.titel}» löschen?`;
      if (confirm(frage)) { this.auswahl = null; this.op({ art: "delete", id: k.id }); }
    };

    this.ereignisse();
  }

  ereignisse() {
    const svg = this.svg;
    svg.addEventListener("wheel", (e) => {
      e.preventDefault();
      const r = svg.getBoundingClientRect();
      const mx = e.clientX - r.left, my = e.clientY - r.top;
      const f = Math.exp(-e.deltaY * 0.0015);
      const v = this.ansicht;
      if (!v) return;
      const k2 = Math.min(3, Math.max(0.15, v.k * f));
      v.x = mx - ((mx - v.x) * k2) / v.k;
      v.y = my - ((my - v.y) * k2) / v.k;
      v.k = k2;
      this.ansichtSetzen();
    }, { passive: false });

    svg.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      const ziel = e.target.closest ? e.target.closest("[data-aktion]") : null;
      const aktion = ziel ? ziel.getAttribute("data-aktion") : null;
      const g = e.target.closest ? e.target.closest(".knoten-g") : null;
      const id = g ? g.getAttribute("data-id") : null;
      if (aktion === "haken" && id) {
        const k = this.knoten(id);
        if (k) this.op({ art: "update", id, felder: { erledigt: !k.erledigt } });
        e.stopPropagation();
        return;
      }
      if (!this.ansicht) this.ansicht = { x: 0, y: 0, k: 1 };
      try { svg.setPointerCapture(e.pointerId); } catch (_) { /* ohne Capture weiter */ }
      const p0 = this.pos.get(id) || null;
      this.ziehen = { id, aktion, sx: e.clientX, sy: e.clientY, vx: this.ansicht.x, vy: this.ansicht.y,
                      px: p0 ? p0.x : 0, py: p0 ? p0.y : 0, bewegt: false };
      if (!id) svg.classList.add("zieht");
    });

    svg.addEventListener("pointermove", (e) => {
      const z = this.ziehen; if (!z) return;
      const dx = e.clientX - z.sx, dy = e.clientY - z.sy;
      if (!z.bewegt && Math.hypot(dx, dy) < 4) return;
      z.bewegt = true;
      if (z.id) {
        const k = this.knoten(z.id); if (!k) return;
        k.x = z.px + dx / this.ansicht.k; k.y = z.py + dy / this.ansicht.k;
        this.planeZeichnen();
      } else {
        this.ansicht.x = z.vx + dx; this.ansicht.y = z.vy + dy;
        this.ansichtSetzen();
      }
    });

    const ende = (e) => {
      const z = this.ziehen; if (!z) return;
      this.ziehen = null;
      svg.classList.remove("zieht");
      if (z.id && z.bewegt) {
        const k = this.knoten(z.id);
        if (k) this.op({ art: "move", id: z.id, x: Math.round(k.x), y: Math.round(k.y) });
      } else if (!z.bewegt) {
        this.auswahl = z.id;   // Klick auf Element = auswählen, auf Hintergrund = abwählen
        this.zeichnen();
        if (z.id && z.aktion === "datum") setTimeout(() => this.pDatum.focus(), 0);
        if (z.id && z.aktion === "person") setTimeout(() => this.pPerson.focus(), 0);
      }
      if (this.aufgeschoben) { const d = this.aufgeschoben; this.aufgeschoben = null; this.empfange(d); }
    };
    svg.addEventListener("pointerup", ende);
    svg.addEventListener("pointercancel", ende);
  }

  knoten(id) { return this.lokal ? this.lokal.knoten.find((k) => k.id === id) : null; }

  // ---- Daten vom Server ---------------------------------------------------
  empfange(d) {
    if (!d || !d.knoten) return;
    if (this.ziehen) { this.aufgeschoben = d; return; }
    const bestaetigt = new Set(d.applied || []);
    const vorher = this.offen.length;
    this.offen = this.offen.filter((o) => !bestaetigt.has(o.opid));
    const neu = !this.server || this.server.version !== d.version || this.offen.length !== vorher
                || this.server.status !== d.status;
    this.server = d;
    if (neu || !this.lokal) {
      this.lokal = JSON.parse(JSON.stringify(d));
      for (const o of this.offen) opAnwenden(this.lokal, o);
      this.zeichnen();
    }
    // nicht bestätigte Änderungen nach ein paar Sekunden erneut senden
    if (this.offen.length && Date.now() - this.letztesSenden > 4000) this.senden();
  }

  op(o) {
    o.opid = uid();
    this.offen.push(o);
    opAnwenden(this.lokal, o);
    this.zeichnen();
    this.senden();
  }
  senden() {
    this.letztesSenden = Date.now();
    if (this.sendeOps) this.sendeOps(this.offen.slice());
  }
  feld(name, wert) {
    if (!this.auswahl) return;
    const k = this.knoten(this.auswahl);
    if (!k || k[name] === wert) return;
    this.op({ art: "update", id: this.auswahl, felder: { [name]: wert } });
  }
  neu(typ, parent) {
    const id = uid();
    const titel = typ === "thema" ? "Neues Thema" : typ === "produkt" ? "Neues Produkt" : "Neue Abhängigkeit";
    this.auswahl = id;
    this.op({ art: "add", id, typ, parent, titel });
    setTimeout(() => { this.pTitel.focus(); this.pTitel.select(); }, 0);
  }

  // ---- Ansicht ------------------------------------------------------------
  ansichtSetzen() {
    const v = this.ansicht;
    this.welt.setAttribute("transform", `translate(${v.x},${v.y}) scale(${v.k})`);
    window.__planAnsicht = v;
  }
  einpassen() {
    const r = this.svg.getBoundingClientRect();
    if (!r.width || !this.pos || !this.pos.size) return;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const k of this.lokal.knoten) {
      const p = this.pos.get(k.id); if (!p) continue;
      const rr = RADIUS[k.typ] + 34;
      x0 = Math.min(x0, p.x - rr); y0 = Math.min(y0, p.y - rr);
      x1 = Math.max(x1, p.x + rr); y1 = Math.max(y1, p.y + rr);
    }
    const oben = 50;
    const k = Math.min(1.4, Math.min(r.width / (x1 - x0), (r.height - oben - 20) / (y1 - y0)));
    this.ansicht = { k, x: r.width / 2 - ((x0 + x1) / 2) * k, y: oben + (r.height - oben) / 2 - ((y0 + y1) / 2) * k };
    this.ansichtSetzen();
  }

  planeZeichnen() {
    if (this.renderGeplant) return;
    this.renderGeplant = true;
    requestAnimationFrame(() => { this.renderGeplant = false; this.zeichnen(); });
  }

  // ---- Zeichnen -----------------------------------------------------------
  zeichnen() {
    const d = this.lokal; if (!d) return;
    const farbe = d.disziplinen || {};
    const personFarbe = {};
    for (const p of d.personen || []) personFarbe[p.name] = farbe[p.disziplin] || "#8a929c";
    const pos = anordnen(d);
    this.pos = pos;

    // Legende + Status
    this.legende.replaceChildren();
    for (const [name, f] of Object.entries(farbe)) {
      const s = h("span", {}, this.legende);
      h("i", { style: `background:${f}` }, s);
      s.appendChild(document.createTextNode(name));
    }
    const offen = this.offen.length ? " · überträgt …" : "";
    this.status.textContent = (this.server ? this.server.status : "") + offen;

    // Linien
    this.gLinien.replaceChildren();
    for (const k of d.knoten) {
      if (!k.parent) continue;
      const a = pos.get(k.parent), b = pos.get(k.id);
      if (!a || !b) continue;
      el("line", { x1: a.x, y1: a.y, x2: b.x, y2: b.y,
        stroke: k.typ === "produkt" ? "#9aa3ad" : "#bcc3cb", "stroke-width": k.typ === "produkt" ? 1.8 : 1.3 }, this.gLinien);
    }

    // Knoten (Themen zuletzt, damit sie oben liegen)
    this.gKnoten.replaceChildren();
    const reihe = [...d.knoten].sort((a, b) => ({ abh: 0, produkt: 1, thema: 2 }[a.typ] - { abh: 0, produkt: 1, thema: 2 }[b.typ]));
    for (const k of reihe) {
      const p = pos.get(k.id); if (!p) continue;
      const r = RADIUS[k.typ];
      const g = el("g", { class: "knoten-g", "data-id": k.id, transform: `translate(${p.x},${p.y})` }, this.gKnoten);
      if (k.id === this.auswahl)
        el("circle", { r: r + 8, fill: "none", stroke: "#1d2430", "stroke-width": 2, "stroke-dasharray": "5 4" }, g);

      if (k.typ === "thema") {
        el("circle", { r, fill: "#e9ecf0", stroke: "#56606b", "stroke-width": 2 }, g);
        this.text(g, k.titel, 1.55 * r, 15, 4, "700");
        continue;
      }
      const pf = personFarbe[k.person];
      el("circle", { r, fill: pf ? hell(pf, 0.62) : "#f3f4f6", stroke: k.erledigt ? GRUEN : ROT, "stroke-width": 4 }, g);
      this.text(g, k.titel, 1.45 * r, k.typ === "produkt" ? 12 : 11, k.typ === "produkt" ? 4 : 3, "600");

      // Haken oben rechts
      const hx = r * 0.62, hy = -r * 0.9;
      const hg = el("g", { "data-aktion": "haken", transform: `translate(${hx},${hy})` }, g);
      el("rect", { x: -9, y: -9, width: 18, height: 18, rx: 3, fill: k.erledigt ? GRUEN : "#fff",
                   stroke: k.erledigt ? GRUEN : "#56606b", "stroke-width": 1.5 }, hg);
      if (k.erledigt) el("path", { d: "M-5 0 L-1.5 4 L5 -4", fill: "none", stroke: "#fff", "stroke-width": 2.4,
                                   "stroke-linecap": "round", "stroke-linejoin": "round" }, hg);

      // Datum unten links, Zuständigkeit unten rechts
      const bx = Math.max(r * 0.78, 31), by = r * 0.92, bw = 58, bh = 19;
      const dg = el("g", { "data-aktion": "datum", transform: `translate(${-bx},${by})` }, g);
      el("rect", { x: -bw / 2, y: -bh / 2, width: bw, height: bh, rx: 4, fill: "#fff", stroke: "#56606b", "stroke-width": 1.2 }, dg);
      const dt = el("text", { "text-anchor": "middle", "dominant-baseline": "central", "font-size": 11,
                              fill: k.datum ? "#1d2430" : "#9aa3ad" }, dg);
      dt.textContent = k.datum ? datumKurz(k.datum) : "Datum";

      const pg = el("g", { "data-aktion": "person", transform: `translate(${bx},${by})` }, g);
      el("rect", { x: -bw / 2, y: -bh / 2, width: bw, height: bh, rx: 4, fill: pf || "#fff",
                   stroke: pf || "#56606b", "stroke-width": 1.2 }, pg);
      const pt = el("text", { "text-anchor": "middle", "dominant-baseline": "central", "font-size": 11,
                              "font-weight": pf ? 600 : 400, fill: pf ? "#fff" : "#9aa3ad" }, pg);
      const name = k.person || "Wer?";
      pt.textContent = name.length > 9 ? name.slice(0, 8) + "…" : name;
    }

    if (this.ansicht) this.ansichtSetzen();
    else {
      this.einpassen();
      if (!this.ansicht) requestAnimationFrame(() => { if (!this.ansicht) { this.einpassen(); } });
    }
    this.panelFuellen(personFarbe);
  }

  text(g, titel, breite, schrift, maxZeilen, gewicht) {
    schrift = passendeSchrift(titel, breite, schrift);
    const zeilen = umbrechen(titel, breite, schrift, maxZeilen);
    const t = el("text", { "text-anchor": "middle", "font-size": schrift, "font-weight": gewicht, fill: "#1d2430" }, g);
    const y0 = -((zeilen.length - 1) * schrift * 1.15) / 2;
    zeilen.forEach((z, i) => {
      const s = el("tspan", { x: 0, y: y0 + i * schrift * 1.15, "dominant-baseline": "central" }, t);
      s.textContent = z;
    });
  }

  panelFuellen() {
    const k = this.knoten(this.auswahl);
    if (!k) { this.auswahl = null; this.panel.hidden = true; return; }
    this.panel.hidden = false;
    const fokus = this.root.activeElement || document.activeElement;
    this.pTyp.textContent = TYPNAME[k.typ];
    if (fokus !== this.pTitel) this.pTitel.value = k.titel;
    const aufgabe = k.typ !== "thema";
    this.pAufgabe.style.display = aufgabe ? "" : "none";
    this.pKind.style.display = k.typ === "abh" ? "none" : "";
    this.pKind.textContent = k.typ === "thema" ? "+ Produkt" : "+ Abhängigkeit";
    if (aufgabe) {
      if (fokus !== this.pPerson) {
        this.pPerson.replaceChildren();
        h("option", { value: "" }, this.pPerson, "– niemand –");
        const gruppen = {};
        for (const p of this.lokal.personen || []) (gruppen[p.disziplin] = gruppen[p.disziplin] || []).push(p.name);
        for (const [dis, namen] of Object.entries(gruppen)) {
          const og = h("optgroup", { label: dis }, this.pPerson);
          for (const n of namen) h("option", { value: n }, og, n);
        }
        if (k.person && !(this.lokal.personen || []).some((p) => p.name === k.person))
          h("option", { value: k.person }, this.pPerson, k.person + " (entfernt)");
        this.pPerson.value = k.person || "";
      }
      if (fokus !== this.pDatum) this.pDatum.value = k.datum || "";
      this.pErledigt.checked = !!k.erledigt;
    }
  }
}

export default function (component) {
  const { data, parentElement, setTriggerValue } = component;
  let app = parentElement.__planApp;
  if (!app) { app = new PlanApp(parentElement); parentElement.__planApp = app; }
  app.sendeOps = (ops) => setTriggerValue("ops", ops);
  app.empfange(typeof data === "string" ? JSON.parse(data) : data);
}
"""

try:
    import streamlit.components.v2 as components_v2
except ImportError:
    st.error(
        f"Diese App braucht Streamlit 1.68 oder neuer, installiert ist {st.__version__}. "
        "Im Terminal ausführen: `python3 -m pip install --upgrade -r requirements.txt` "
        "und danach mit `python3 -m streamlit run app.py` starten."
    )
    st.stop()

plan_komponente = components_v2.component("terminplan", css=PLAN_CSS, js=PLAN_JS)


def ops_empfangen():
    wert = st.session_state.get("plan")
    ops = None
    if wert is not None:
        ops = wert.get("ops") if hasattr(wert, "get") else getattr(wert, "ops", None)
    if ops:
        planung.ops_anwenden(ops)


# ---------------------------------------------------------------------------
# Seite
# ---------------------------------------------------------------------------

with st.sidebar:
    st.header("Personen")
    personen = planung.schnappschuss()["personen"]
    for dis, farbe in DISZIPLINEN.items():
        namen = [p["name"] for p in personen if p["disziplin"] == dis]
        st.markdown(
            f"<span style='display:inline-block;width:11px;height:11px;border-radius:3px;"
            f"background:{farbe};margin-right:6px'></span><b>{dis}</b>",
            unsafe_allow_html=True,
        )
        st.caption(", ".join(namen) if namen else "–")

    with st.expander("Person hinzufügen / entfernen"):
        with st.form("neue_person", clear_on_submit=True):
            name = st.text_input("Name")
            disziplin = st.selectbox("Disziplin", list(DISZIPLINEN))
            if st.form_submit_button("Hinzufügen") and name.strip():
                if planung.person_hinzufuegen(name, disziplin):
                    st.rerun()
                st.warning("Diesen Namen gibt es schon.")
        weg = st.selectbox("Person entfernen", ["–"] + [p["name"] for p in personen])
        if weg != "–" and st.button(f"{weg} entfernen"):
            planung.person_entfernen(weg)
            st.rerun()

    st.divider()
    st.caption(f"Speicherort: {planung.speicher.beschreibung}")
    if AUF_STREAMLIT_CLOUD and isinstance(planung.speicher, LokalSpeicher):
        st.error("Keine GitHub-Secrets gefunden: Änderungen gehen beim Neustart verloren.")
    if planung.fehler:
        st.error(planung.fehler)
    st.download_button(
        "Planung als JSON herunterladen",
        data=json.dumps(planung.schnappschuss(), ensure_ascii=False, indent=1),
        file_name="planung.json",
        mime="application/json",
    )

st.markdown("#### Termin- und Abhängigkeitsplanung")
if AUF_STREAMLIT_CLOUD and isinstance(planung.speicher, LokalSpeicher):
    st.error(
        "**Achtung: Es wird nicht dauerhaft gespeichert.** In Streamlit Cloud fehlen die Secrets "
        "`GITHUB_TOKEN` und `GITHUB_REPO` (genau so geschrieben). Ohne sie landet der Plan nur im "
        "Container und ist nach dem Einschlafen der App weg. Eintragen unter *Manage app → Settings → Secrets*."
    )
elif not planung.geladen:
    st.error(f"Der Plan konnte nicht von GitHub geladen werden. Bearbeiten ist gesperrt, "
             f"bis die Verbindung klappt. Fehler: {planung.fehler}")


@st.fragment(run_every=AKTUALISIERUNG_S)
def planansicht():
    plan_komponente(key="plan", data=planung.schnappschuss(), on_ops_change=ops_empfangen)


planansicht()
