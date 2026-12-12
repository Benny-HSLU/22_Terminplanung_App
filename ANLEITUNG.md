# Terminplanung – Einrichtung

Das Projekt besteht aus drei Dateien:

- `app.py`: die ganze App
- `requirements.txt`: was Streamlit Cloud installieren muss
- `.gitignore`: verhindert, dass lokale Testdaten auf GitHub landen

## 1. Lokal in PyCharm testen

1. In PyCharm ein neues Projekt anlegen (*New Project → Pure Python*, mit neuer virtueller Umgebung).
2. Die drei Dateien in den Projektordner kopieren.
3. Im PyCharm-Terminal eingeben:

   ```bash
   python3 -m pip install --upgrade -r requirements.txt
   ```

   ```bash
   python3 -m streamlit run app.py
   ```

   `python3 -m …` sorgt dafür, dass Installation und Start dieselbe Python-Version verwenden. Ein blosses `streamlit run` kann eine ältere Streamlit-Installation erwischen.

4. Der Browser öffnet sich mit der App. Ohne GitHub-Zugang speichert die App lokal in die Datei `planung.json` im Projektordner. Diese Datei wird nicht mit hochgeladen.

## 2. Projekt auf GitHub stellen

In PyCharm *Git → GitHub → Share Project on GitHub*, Repository **öffentlich** (Public), z. B. mit dem Namen `terminplanung`.

## 3. Token erstellen (Schreibrecht für die App)

1. Auf github.com: Profilbild → *Settings* → *Developer settings* → *Personal access tokens* → *Fine-grained tokens* → *Generate new token*.
2. **Repository access:** *Only select repositories* → nur das Repo `terminplanung` wählen.
3. **Permissions → Repository permissions → Contents:** *Read and write*.
4. Ablaufdatum wählen (z. B. 1 Jahr) und *Generate token*. Den Token (`github_pat_…`) gleich kopieren, er wird nur einmal angezeigt.

Wenn der Token abläuft, erscheint links in der App eine Fehlermeldung. Dann einen neuen Token erstellen und in Streamlit Cloud bei den Secrets ersetzen.

## 4. Auf Streamlit Community Cloud veröffentlichen

1. Auf share.streamlit.io mit GitHub anmelden → *Create app* → *Deploy a public app from GitHub*.
2. Repository `dein-benutzername/terminplanung`, Branch `main`, Datei `app.py`.
3. *Advanced settings* → **Secrets** einfügen:

   ```toml
   GITHUB_TOKEN = "github_pat_hier_den_token_einfuegen"
   GITHUB_REPO = "dein-benutzername/terminplanung"
   ```

4. *Deploy*. Links unten in der App steht danach «Speicherort: GitHub …».

## So funktioniert das Speichern

- Alle, die die Seite offen haben, arbeiten am selben Plan. Änderungen anderer erscheinen nach etwa 2 Sekunden.
- Die App speichert automatisch in die Datei `planung.json` im Branch **`daten`** des Repos. Den Branch legt sie beim ersten Start selbst an. Weil die Daten nicht im Branch `main` liegen, löst ein Speichern keinen Neustart der App aus.
- Gespeichert wird höchstens alle 15 Sekunden (Grenze der GitHub-API). Startet die App neu, zum Beispiel nach einem Code-Update, können die Änderungen der letzten paar Sekunden fehlen.
- Jede Speicherung ist ein Commit. Über die Commit-Historie des Branches `daten` lässt sich jeder frühere Stand wiederherstellen.
- `planung.json` im Branch `daten` nicht von Hand ändern, solange die App läuft: Die App überschreibt sie beim nächsten Speichern. Wer etwas von Hand ändern will, startet die App danach in Streamlit Cloud neu (*Manage app → Reboot*). Dann liest sie die Datei frisch ein.
- Nach einiger Zeit ohne Besucher schläft die App ein. Sie wacht mit einem Klick auf. Die Daten bleiben erhalten.

## Bedienung

- **+ Thema:** neues Thema in der Mitte.
- **Klick auf ein Element:** Bearbeitungsfeld rechts (Titel, Zuständigkeit, Datum, erledigt, + Produkt / + Abhängigkeit, Löschen).
- **Kästchen oben rechts** am Kreis: direkt abhaken. Der Rahmen wechselt von rot zu grün.
- **Kästchen unten links / unten rechts:** öffnet Datum bzw. Zuständigkeit im Bearbeitungsfeld.
- **Ziehen:** Element verschieben (Position wird gespeichert). **Automatisch anordnen** setzt alle Positionen zurück.
- **Mausrad:** zoomen. **Hintergrund ziehen:** Ansicht verschieben. **Einpassen:** alles ins Bild holen.
- **Personen** links in der Seitenleiste hinzufügen oder entfernen. Die Farben der Disziplinen stehen oben in `app.py` (`DISZIPLINEN`).
