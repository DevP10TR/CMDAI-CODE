# Pomysł: graf gita z kropek

Status: tylko pomysł, nic z tego nie jest w aplikacji.

Źródło: https://x.com/stoicdesignn/status/2136375716141015521 (stoic, „git graph in dithered dot matrix style”, 25 grudnia 2026)

## Jak to wygląda

- Ciemna, zaokrąglona karta z tytułem, na wzorze „Merge queue”.
- U góry `feature/checkout → main`, stan „Merging 1 of 3” i pasek postępu z kropek.
- Gałęzie to linie z małych kropek. `main` biegnie u góry, pozostałe odchodzą od niego w dół.
- Commity to małe kwadraty złożone z kropek. Każda gałąź ma swój kolor: zielony, fioletowy, niebieski, różowy.
- Pod grafem lista: nazwa gałęzi, liczba commitów, `+288 −24` i stan (Merging, Queued).
- Czcionka o stałej szerokości i dużo pustego miejsca.

## Gdzie to może się przydać

| Miejsce | Co pokazuje | Ocena |
|---|---|---|
| **Gałęzie i worktrees** (dymek nad inputem albo panel Changes) | Skąd wyszła każda kopia projektu, ile ma zmian i co czeka na połączenie | Najlepsze: dane już mamy, a dziś trudno to zobaczyć |
| **Subagenci** | Główny agent jako linia u góry, każdy subagent jako odnoga, która wraca po zakończeniu | Dobre: widać, co działa równolegle |
| **Checkpoints** | Punkty na osi, do których można wrócić | Dobre, prostsza wersja z jedną linią |
| **Puste stany i ładowanie** | Sam wzór kropek jako delikatne tło lub animacja | Tylko ozdoba |

## Gdyby to robić

1. Zacząć od gałęzi i worktrees, z danymi z `git log --graph` i `/api/worktrees`.
2. Rysować w SVG: linia to `stroke-dasharray` z okrągłymi końcami, commit to siatka 3×3 kropek.
3. Użyć kolorów z motywu, żeby graf działał w jasnym i ciemnym.
4. Animować tylko to, co właśnie trwa, i wyłączać ruch przy `prefers-reduced-motion`.
5. Na telefonie pokazać samą listę, bez grafu.
