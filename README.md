<div align="center">

<img src="https://cdn.jsdelivr.net/gh/twitter/twemoji@14.0.2/assets/svg/1f1e9-1f1ea.svg" width="18" alt="DE"> <b>Deutsch</b> &nbsp;·&nbsp; <img src="https://cdn.jsdelivr.net/gh/twitter/twemoji@14.0.2/assets/svg/1f1ec-1f1e7.svg" width="18" alt="GB"> <a href="README.en.md">English</a>

<img src="https://cdn.jsdelivr.net/gh/Hiarni/Gimbo-Bench@main/docs/icon.png" width="96" alt="Gimbo Bench">

# Gimbo Bench · Ergebnisse

**Die Online-Liste von [Gimbo Bench](https://github.com/Hiarni/Gimbo-Bench): Ergebnisse, die Nutzer bewusst geteilt haben.**

</div>

## So funktioniert es

- **Ansehen und vergleichen** geht in Gimbo Bench unter *Online*, ohne Konto: suchen, filtern, nach Punkten sortieren und jedes Ergebnis Test für Test mit dem eigenen vergleichen. Nach jedem Test zeigt Gimbo Bench ähnliche Systeme.
- **Teilen:** in Gimbo Bench unter *Ergebnisse* das eigene Ergebnis wählen und *Online teilen* klicken. Gimbo Bench zeigt vorher, was gesendet wird, und öffnet dann dieses Formular fertig ausgefüllt. Zum Absenden braucht es ein GitHub-Konto.
- **Prüfung:** Eine Action rechnet jeden Punktwert aus dem Messwert nach und prüft Testversion, Art des Laufs und Plausibilität. Passt alles, kommt das Ergebnis in die Liste und das Issue wird geschlossen; sonst steht im Issue, was nicht stimmt.
- **Entfernen:** im Issue des Ergebnisses `/entfernen` kommentieren.

## Was gespeichert wird

Hardware (Prozessor, Grafikkarte, Arbeitsspeicher, Mainboard, Laufwerke, Windows-Version und leistungsrelevante Einstellungen), Messwerte, Punkte, Testversion und Datum der Messung, dazu dein GitHub-Name und die Nummer des Issues. **Nicht** gesendet werden: Namen, PC-Name, Seriennummern, Netzwerk, Laufwerkspfade und die Notiz zum Lauf.

## Aufbau

| Pfad | Inhalt |
|:--|:--|
| `index.json` | Liste aller Ergebnisse mit Eckdaten und Punkten (lädt die App) |
| `results/<id>.json` | ein Ergebnis mit allen Messwerten und dem System-Setup |
| `tools/accept.py` | Prüfung und Aufnahme (läuft in der Action) |
| `tools/scoring.json` | Bezugswerte je Testversion, wie in Gimbo Bench |
| `tools/config.json` | Freigabe vor dem Aufnehmen, Höchstzahl pro Tag und Konto |
