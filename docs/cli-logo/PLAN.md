# Plan: logo CMDAI CODE w terminalu

Status: **odłożone**. W CLI zostaje napis CMDAI CODE, a znak jest tylko w web.
Wybór: Settings → Appearance → Start Screen Logo: `classic` (domyślne) albo `hidden`.
Ostatnia wersja znaku dla terminala, nieużywana przez aplikację, jest w [mark.py](mark.py).

Wszystko poniżej to **pierwotny plan i pierwsze szkice**, zostawione dla historii.

Ten sam znak co w web (dwa C, jedno w drugim) narysowany znakami terminala.
Podgląd wszystkich wersji: [examples/preview.png](examples/preview.png).

## Jak obejrzeć

```powershell
python docs/cli-logo/generate.py
python docs/cli-logo/generate.py --animate
python docs/cli-logo/generate.py --style quadrant --rows 14
```

`--color 256`, `--color 16` i `--color none` pokazują wygląd w starszych konsolach.
`--save` zapisuje przykłady do `examples/` (`.ans` z kolorem, `.txt` bez).

## Przykłady

| Nr | Wersja | Wysokość | Gdzie pasuje |
|---|---|---|---|
| 1 | Pół-bloki | 12 linii | Ekran startowy w dużym oknie |
| 2 | Ćwiartki | 10 linii | Ekran startowy, gładsze krawędzie |
| 3 | Braille | 8 linii | Cienka wersja, zależy od czcionki |
| 4 | Braille z opisem | 7 linii | Logo, model i folder obok siebie |
| 5 | Mini z bloków | 3 linie | Wąskie okno, `cmdai --help` |
| 6 | Mini z linii | 4 linie | Wąskie okno, najprostsze znaki |
| 7 | ASCII | 11 linii | Stare konsole i pliki z logami |
| 8 | Animacja | 6 linii | Start aplikacji |

## Propozycja

- **Ekran startowy:** nr 2, a pod nim nazwa `CMDAI CODE` zwykłym tekstem.
- **Małe okno** (poniżej 60 kolumn lub 24 linii): nr 6 z opisem obok.
- **Bez Unicode albo kolorów:** nr 7.
- **Praca agenta:** zostaje jednoznakowe `⌬`. Duża animacja przesuwałaby czat,
  więc pasuje tylko do startu, raz, przez mniej niż sekundę.

## Kroki, gdy zapadnie decyzja

1. Przenieść gotowe linie wybranych wersji do `src/cmdai/core/branding.py`, obok
   obecnego napisu. Generator zostaje w `docs`, CLI nie liczy logo przy starcie.
2. Dodać w ustawieniu `ui.hero_logo` (dziś `full`, `compact`, `hidden`) wartość
   `mark`. Obecny napis zostaje domyślny, dopóki nowy znak się nie sprawdzi.
3. Podłączyć ekran startowy (`tui/app_parts/ui_mixin.py`) i ekran uśpienia
   (`tui/modals/idle_sleep.py`), z wyborem wersji według rozmiaru okna.
4. Potem `cmdai --help`, `doctor` i start web, które używają tego samego pliku.
5. Animacja na końcu i tylko gdy animacje są włączone.

## Co sprawdzić

- Windows Terminal, stara konsola `cmd` i terminal w VS Code.
- Jasne tło: białe C trzeba tam zamienić na ciemne.
- `NO_COLOR` i przekierowanie do pliku: bez kodów kolorów.
- Czcionki bez znaków Braille'a (dotyczy nr 3 i 4).

## Do wyboru

Która wersja na start (1, 2 czy 3) i czy znak ma zastąpić duży napis
`CMDAI CODE`, czy stać nad nim.
