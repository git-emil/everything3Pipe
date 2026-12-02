# everything3Pipe

Python-Paket für die Interaktion mit der everything3 API.

## Struktur

- `api.py` — API-Client und Anfragen
- `client.py` — Client-Logik
- `search.py` — Suchfunktionen
- `batcher.py` — Stapelverarbeitung
- `constants.py` — Konstanten
- `errors.py` — Fehlerdefinitionen
- `util.py` — Hilfsfunktionen
- `test.py` — Tests

## Installation

Keine externen Abhängigkeiten erforderlich. Das Paket nutzt ausschließlich die Python-Standardbibliothek.

```bash
pip install -r requirements.txt
# oder einfach direkt importieren, da requirements.txt leer ist
```

## Verwendung

```python
from everything3Pipe import client
```

## Lizenz

MIT