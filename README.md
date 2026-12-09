# strava-to-garmin (s2g)

Strava (trening z trenażera) lub plik `.fit` -> przepisanie na Garmin Edge 520 -> Garmin Connect.

## Instalacja
```bash
pip install -r requirements.txt
```

## Komendy
| Komenda | Opis |
|---|---|
| `python s2g.py import [--days N] [--activity ID] [--dry-run] [--no-sheet]` | pobiera ze Stravy tylko treningi z flagą „Trainer”, a gdy flagi brak w danych, typu `VirtualRide` i wysyła do Garmin Connect |
| `python s2g.py push [--dry-run] plik.fit ...` | przepisuje pliki `.fit` na Edge 520 i wysyła do Garmin Connect (pomija duplikaty, okno ±120 s) |
| `python s2g.py log [--dry-run] plik.fit ...` | dopisuje trening z pliku `.fit` do arkusza, bez wysyłki do Garmina |
| `python s2g.py patch IN.fit OUT.fit` | tylko przepisuje plik, bez wysyłki |
| `python s2g.py garmin-login` | lokalnie: loguje do Garmina; z `GARMIN_TOKENS_KEY` zapisuje tokeny w gałęzi `garmin-tokens`, bez niego wypisuje wartość `GARMINTOKENS` |
| `python s2g.py garmin-refresh` | odświeża tokeny Garmina i zapisuje je w gałęzi `garmin-tokens` (codziennie robi to GitHub Action) |
| `python s2g.py garmin-keygen` | generuje klucz `GARMIN_TOKENS_KEY` |

## Zmienne środowiskowe (wartości NIE trafiają do repo)
- `GARMIN_TOKENS_KEY` – klucz Fernet; gdy jest ustawiony, tokeny Garmina są czytane z zaszyfrowanego pliku w gałęzi `garmin-tokens` i zapisywane tam z powrotem po każdym odświeżeniu
- `GARMINTOKENS` – JSON z `garmin-login`; z kluczem służy tylko jako zapas i do pierwszego zapisu w gałęzi (pola `di_token`, `di_refresh_token`, `di_client_id`; `di_token` wygasa po ok. dobie, odświeżany refresh tokenem)
- `STRAVA_CLIENT_ID`, `STRAVA_CLIENT_SECRET`, `STRAVA_REFRESH_TOKEN` – tylko dla `import`
- `GOOGLE_SERVICE_ACCOUNT_JSON` – JSON konta usługi Google; arkusz trzeba mu udostępnić z prawem edycji. Bez tej zmiennej `push` i `import` pomijają zapis do arkusza.
- `SHEET_ID`, `SHEET_TAB`, `SHEET_START_ROW`, `SHEET_TZ` – opcjonalnie; domyślnie arkusz „Rower i bieżnia”, zakładka `Rower`, wiersz 106, `Europe/Warsaw`

## Uwagi
- Pliki `.fit` i tokeny są w `.gitignore`.
- Duplikaty: jeśli aktywność o tym samym starcie (±120 s) jest już w Garmin Connect, upload jest pomijany. Aby ją zastąpić, trzeba najpierw usunąć ją ręcznie w Garmin Connect.

## Arkusz treningów
Po udanym `push` i `import` skrypt dopisuje trening do arkusza (można wyłączyć przez `--no-sheet`):
- wpis idzie do pierwszego pustego wiersza od `SHEET_START_ROW`, przed nagłówkiem tabeli „Bieżnia”; wypełnionych wierszy nie nadpisuje, a gdy brakuje miejsca, nic nie zapisuje i zgłasza błąd (miejsce zapewnia użytkownik),
- kolumny: Date (dd.mm.rrrr, czas lokalny), Time (min), Elevation (`n/a`), Weighted Avg Power, Avg Power, Avg HR, komentarz; formuły w G i H są już w wolnych wierszach, kolumna I zostaje pusta,
- moc ważona pochodzi ze Stravy (`weighted_average_watts`), a gdy aktywności tam jeszcze nie ma, z mocy znormalizowanej policzonej z pliku `.fit` (zwykle o 1–2 W wyższej),
- komentarz to tytuł aktywności ze Stravy bez prefiksu „MyWhoosh - ”, a bez Stravy nazwa pliku,
- trening, który już jest w arkuszu (ta sama data, czas i średnia moc), jest pomijany.

## Automatyczne odświeżanie tokenów Garmina
Garmin przy każdym odświeżeniu wydaje nowy refresh token, a stary przestaje działać, więc tokeny ze zmiennej środowiskowej szybko się dezaktualizują. Dlatego:
- aktualne tokeny leżą zaszyfrowane (Fernet) w pliku `garmintokens.enc` w gałęzi `garmin-tokens`; bez klucza są bezużyteczne,
- `push`, `import` i `garmin-refresh` czytają je stamtąd i po użyciu wypychają odświeżone tokeny z powrotem,
- workflow `.github/workflows/garmin-refresh.yml` codziennie odświeża tokeny, żeby refresh token nie wygasł; jeśli się nie uda, GitHub wyśle e-mail o nieudanym przebiegu i trzeba ponownie uruchomić lokalnie `garmin-login` z ustawionym `GARMIN_TOKENS_KEY`.

Konfiguracja (jednorazowo): wygeneruj klucz `python s2g.py garmin-keygen` i wpisz tę samą wartość jako `GARMIN_TOKENS_KEY` w sekretach repo (Settings → Secrets and variables → Actions) i w zmiennych środowiska, w którym uruchamiasz skrypt. Pierwszy zapis do gałęzi zrobi pierwsze uruchomienie z kluczem i aktualnym `GARMINTOKENS`.
