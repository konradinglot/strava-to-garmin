# strava-to-garmin (s2g)

Strava (trening z trenażera) lub plik `.fit` -> przepisanie na Garmin Edge 520 -> Garmin Connect.

## Instalacja
```bash
pip install -r requirements.txt
```

## Komendy
| Komenda | Opis |
|---|---|
| `python s2g.py import [--days N] [--activity ID] [--dry-run] [--trainer-flag]` | pobiera treningi z trenażera ze Stravy i wysyła do Garmin Connect |
| `python s2g.py push [--dry-run] plik.fit ...` | przepisuje pliki `.fit` na Edge 520 i wysyła do Garmin Connect (pomija duplikaty, okno ±120 s) |
| `python s2g.py patch IN.fit OUT.fit` | tylko przepisuje plik, bez wysyłki |
| `python s2g.py garmin-login` | lokalnie, jednorazowo: loguje do Garmina i wypisuje wartość `GARMINTOKENS` |

## Zmienne środowiskowe (wartości NIE trafiają do repo)
- `GARMINTOKENS` – JSON z `garmin-login` (pola `di_token`, `di_refresh_token`, `di_client_id`; `di_token` wygasa po ok. dobie, odświeżany refresh tokenem)
- `STRAVA_CLIENT_ID`, `STRAVA_CLIENT_SECRET`, `STRAVA_REFRESH_TOKEN` – tylko dla `import`
- `GEAR_REGEX` – opcjonalnie, regex na nazwę sprzętu (domyślnie `trena[żz]er|trainer`)

## Uwagi
- Pliki `.fit` i tokeny są w `.gitignore`.
- Duplikaty: jeśli aktywność o tym samym starcie (±120 s) jest już w Garmin Connect, upload jest pomijany. Aby ją zastąpić, trzeba najpierw usunąć ją ręcznie w Garmin Connect.
