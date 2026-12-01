# Co się zmieniło — CMDAI CODE (demo)

Data: 2026-12-01
Zakres: zmiany od taga `v1.2.0-demo` (9 commitów) + zmiany niezacommitowane w working tree.

Ten plik jest opisany słownie — bez kodu. Służy jako źródło do napisania
GitHub Release. Aplikacja i tak pobiera oficjalne release notes z GitHuba,
więc ten plik nie jest potrzebny do działania programu.

---

## 1. Zmiany już zacommitowane na `demo` (od `v1.2.0-demo`)

### Web UI w Rust
Dodano pełnoprawny interfejs webowy: czat z agentem, edytor plików, mapę
projektu i układ mobilny. Interfejs jest wizualnie spójny z wersją terminalową.

### Tunelowanie i udostępnianie
Dodano `/tunnel` — bezpieczny, read-only podgląd sesji przez tunel, oraz
`/share` — udostępnianie sesji. Oba działają bez wystawiania lokalnego portu
publicznie.

### Browser Subagent v2
Dodano izolowaną przeglądarkę dla subagenta: własny silnik, terminal ConPTY,
bramkę PIN oraz mobilny interfejs webowy. Subagent może klikać, przewijać i
zbierać zrzuty bez zaśmiecania głównego czatu.

### Shots i galeria zrzutów
Dodano subagenta Shots, przeglądarkę zrzutów ekranu, galerię po sesji oraz
trwałe drzewo replay. Zrzuty można przeglądać także po restarcie aplikacji.

### /live
Dodano podgląd sesji na żywo w trybie read-only przez SSE. Druga osoba może
obserwować pracę agenta bez możliwości ingerencji.

### Obrazy w prompcie
Dodano wklejanie obrazów przez Ctrl+V, przeciąganie i upuszczanie plików oraz
wybór załączników z pickera. Modele multimodalne dostają obrazy bezpośrednio.

### /rules
Dodano edytor pliku AGENTS.md w CLI i w Web UI. Reguły projektu można zmieniać
bez wychodzenia z aplikacji.

### Git Diff Review
Dodano akcje Stage, Discard/Revert i Commit w przeglądzie diffów w Web UI.

### Pozostałe
- Ciemny motyw „obsidian” i dopracowanie wyglądu Web UI.
- Subagenty w Web UI mają funkcjonalność zbliżoną do CLI.
- Poprawki README i metadanych projektu.

---

## 2. Zmiany niezacommitowane (to wejdzie do najbliższego commita)

### Subagenty — czytelność i poprawne okno
- Dodano osobny, tylko-dopisywalny strumień zdarzeń dla każdego subagenta.
  Zdarzenia mają rosnący numer i znacznik czasu, więc po zamknięciu i ponownym
  otwarciu okna nic nie ginie i nic się nie duplikuje.
- Okno subagenta pokazuje teraz osobny blok „Thinking” dla każdej rundy
  rozumowania. Zegar startuje na pierwszym chunku i zatrzymuje się, gdy runda
  się kończy.
- Kolejne rundy rozumowania tworzą nowe bloki z własnym licznikiem, zamiast
  dopisywać się do pierwszego bloku.
- Usunięto efekt, w którym blok „Thinking” zjeżdżał w dół, bo raport rósł nad
  nim. Teraz tekst po rozumowaniu trafia do nowego bloku pod nim.
- Ujednolicono zachowanie podglądu na żywo i odtwarzania po ponownym otwarciu
  okna.
- Dodano znacznik końca rozumowania, dzięki czemu licznik zatrzymuje się
  dokładnie w momencie przejścia na odpowiedź lub wywołanie narzędzia.
- Oczyszczanie tekstu z wewnętrznych znaczników modelu odbywa się teraz
  wspólnym filtrem, także dla strumieniowanych fragmentów.
- Poprawiono przekazywanie identyfikatora subagenta, thanks czemu dwie role o
  tej samej nazwie nie mieszają swoich okien.

### Subagenty — logika pracy
- Orkiestrator obsługuje strumień zdarzeń i znacznik końca rozumowania.
- Gdy model zwróci sam reasoning bez treści, subagent dostaje kolejkę z prośbą
  o konkretny kolejny krok, zamiast kończyć pracę jako błąd.
- Poprawiono liczenie nieudanych narzędzi: trzy porażki z rzędu przerywają
  zapętlenie, a powtarzane wywołanie z tym samym błędem dostaje instrukcję
  zmiany argumentów.
- Subagent nie może tworzyć innych subagentów ani zadań w tle — dostaje jasny
  komunikat i wykonuje pracę sam.
- Dodano obsługę worktree dla subagentów oraz sprzątanie niezmienionych
  worktree po zakończeniu.
- Wynik subagenta zawiera pełną historię, zdarzenia, notatki, znaleziska,
  zużyte tokeny i czas pracy.

### Tryb Plan
- Tryb Plan jest teraz read-only przez całą turę: Planner przedstawia plan i
  nie przekazuje pracy do Codera, nawet przez „exit_plan_mode”.
- W trybie Plan zablokowane są zapisy, edycje i uruchamianie komend.
- Planner dostaje wyraźne instrukcje, jak zakończyć odpowiedź planem.
- Przejście do wykonania następuje dopiero po zmianie trybu na Code/Auto.

### Powiadomienia i komunikaty
- Powiadomienia (toasty) są odkładane, gdy otwarte jest okno modalne, i
  pokazują się po jego zamknięciu.
- Zduplikowane powiadomienia są filtrowane.
- Błędy akcji są pokazywane jako toast, zamiast kończyć się cichym niepowodzeniem.
- Dodano ostrzeżenie, gdy model może nie obsługiwać obrazów — obraz i tak
  zostaje wysłany, ale użytkownik jest świadomy ryzyka.
- Poprawiono marginesy i pozycję powiadomień w prawym górnym rogu.

### Wykrywanie możliwości modeli
- Rozpoznawanie reasoning opiera się na metadanych modelu, a nie na nazwie.
- Obsługiwane są style „reasoning effort”, „thinking budget” i przełącznik
  reasoning.
- Providerzy strumieniujący reasoning osobnym kanałem są obsługiwani tak samo
  jak ci, którzy wstawiają znaczniki w treści.
- Poprawiono wykrywanie vision i rozmiaru kontekstu.

### Interfejs TUI
- Poprawiono menu akcji, obsługę sesji, kopiowanie tekstu i przewijanie.
- Okno subagenta przejmuje przewijanie, gdy jest otwarte, i nie rusza czatu
  głównego.
- Poprawiono odtwarzanie transkryptu, w tym bloków rozumowania.
- Dodano drobne poprawki stylów i układu.

### Edytor
- Drobne poprawki w interfejsie edytora i integracji z resztą aplikacji.

### Testy i higiena
- Dodano testy regresyjne dla bloków rozumowania subagentów: podział rund,
  zamrażanie czasu, znacznik końca, odtwarzanie i brak duplikatów.
- `.cmdaicode/` dopisano do ignorowanych.

---

## 3. Dlaczego `web/` nie ma

`web/` **jest** w ostatnim commicie na `demo`. Brakuje go tylko lokalnie,
w working tree — wszystkie pliki Web UI są zaznaczone jako usunięte, ale
usunięcie nie zostało jeszcze zacommitowane.

Stało się to przed rozpoczęciem moich zmian; nie usuwałem `web/`.
Jeśli usunięcie było przypadkowe, wystarczy przywrócić pliki. Jeśli celowe,
wejdzie do commita jako pozycja „Removed”.

---

## 4. Plan dalszych działań

1. Przełączyć na tryb Build (teraz jest Plan — nie wolno zmieniać plików).
2. Zdecydować, czy `web/` ma zostać przywrócone, czy usunięte.
3. Poprawić marginesy:
   - w głównym oknie usunąć podwójną linię marginesu u góry i na dole,
   - w oknie subagenta zostawić jedną linię na dole (góra jest już poprawna).
4. Uruchomić testy subagentów i sprawdzić ręcznie oba okna.
5. Zrobić **tylko commit** (bez taga i bez pusha), z pominięciem runtime
   (`app/`), i z decyzją o `web/`.
6. Po commicie przygotować tekst release'u do wklejenia — bez pliku
   CHANGELOG, chyba że będzie wyraźna prośba.

### Automatyzacja wersji (później, opcjonalnie)
- Wersja wyświetlana w aplikacji już pochodzi z GitHuba i lokalnych tagów.
- `pyproject.toml` można ustawić jako dynamiczny (wersja z taga).
- `package.json` wymaga pola wersji, więc może być synchronizowany w CI.
- Docelowo tag staje się jedynym źródłem prawdy, bez ręcznego bumpowania.
