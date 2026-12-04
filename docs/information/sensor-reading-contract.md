---
{
  "schema": "wellmanifest.docs/document/v1",
  "id": "sensor-reading-contract",
  "kind": "information",
  "version": 2,
  "title": "Kontrakt odczytu czujników (ADC)",
  "status": "implemented",
  "owner": "oqlos/oqlos",
  "created": "2026-12-04",
  "updated": "2026-12-04",
  "review_after": "2027-01-04",
  "source_revision": "812f92dcfff9bbf89682bd8c2613534c6fa9f561",
  "affected_repositories": [
    "oqlos/oqlos",
    "oqlos/oql-scenario",
    "oqlos/connect-scenario"
  ],
  "evidence": [
    "repo://oqlos/oqlos/oqlos/hardware/client/adc.py",
    "repo://oqlos/oqlos/oqlos/hardware/firmware_adapter.py",
    "repo://oqlos/oqlos/oqlos/hardware/firmware_adapter_boundary.py",
    "repo://oqlos/oqlos/packages/oqlos-core/src/oqlos/core/_firmware_executor.py",
    "repo://oqlos/oqlos/tests/firmware/test_sensor_alias_refresh.py",
    "repo://oqlos/oqlos/tests/firmware/test_unreadable_sensor.py",
    "repo://oqlos/oql-scenario/tests/test_stacknet_calibration.py"
  ],
  "scope": "repository"
}
---

# Kontrakt odczytu czujników (ADC)

<!-- docs:section purpose -->
## Purpose

Ustalić, co znaczy „odczyt czujnika" w OqlOS, i utrzymać to znaczenie stabilne.
2026-12-04 na displaynet test podciśnienia zawsze raportował tę samą wartość
`PI1`, mimo że ciśnienie w masce się zmieniało. Okazało się, że to nie parser
ani scenariusz, tylko cztery niezależne mechanizmy w ścieżce odczytu. Ten
dokument opisuje stan po ich naprawie, żeby kolejna zmiana nie cofnęła kontraktu
po cichu.

<!-- docs:section scope -->
## Scope

Ścieżka odczytu ADC w OqlOS i jej konsumenci: `FirmwareAdapter`, cache
interpretera (`sensor_values`), akcje `WAIT_UNTIL`/`VAL`/`RANGE` oraz kalibracja
`zero`/`scale` w warstwach rig. Nie opisuje topologii riga ani konfiguracji
StackNet — te mają własne pliki (`rig.oql`, `stacknet-node.oql`).

<!-- docs:section evidence -->
## Evidence

| obszar | plik / dowód |
| --- | --- |
| aliasy kanału | `oqlos/hardware/client/adc.py::adc_sensor_aliases()` |
| odczyt i degradacja | `oqlos/hardware/firmware_adapter.py::read_all_sensors()`, `read_sensor()` |
| granica błędów | `oqlos/hardware/firmware_adapter_boundary.py` (`last_read_failures`, `sensor_value_or_none`) |
| cache i raportowanie | `packages/oqlos-core/src/oqlos/core/_firmware_executor.py::refresh_sensors_from_firmware()` |
| niezmiennik kalibracji | `oqlos/oql-scenario/tests/test_stacknet_calibration.py` |

<!-- docs:section content -->
## Content

### 1. Jedno wejście fizyczne, wiele nazw

| kanał | nazwy (= ten sam odczyt) |
| --- | --- |
| 0 | `AI01`, `ai01`, `ai1`, `PI1`, `pi1`, `v1`, `V1`, `vi1`, `VI1`, `ip1`, `IP1` |
| 1 | `AI02`, `ai02`, `PI2`, `v2`, `vi2`, `ip2`, … |
| n | `ai{NN}`, `AI{NN}`, `pi{n}`, `v{n}`, `vi{n}`, `ip{n}` |

Nazwy **logiczne** (`cisnienie`, `pressure`, `nc-sensor`) nie są rozgłaszane
automatycznie — należą do wywołującego (scenariusz, `--sensor`, panel), więc
odświeżenie sprzętowe nigdy nie nadpisze świadomego nadpisania operatora.

### 2. Koszt odświeżenia

`read_all_sensors()` czyta **każdy peripheral raz** i rozdziela wartość na jego
aliasy. Standardowy rig (PaHUB2 + 3× ADS1110) to **3 żądania HTTP**, nie 10.
Jeden odczyt StackNet trwa 500–700 ms, więc `WAIT_UNTIL` z interwałem 500 ms jest
wykonalny tylko dzięki tej deduplikacji.

### 3. Semantyka błędów — brak wartości ≠ zero

| sytuacja | `read_all_sensors()` | cache | efekt w scenariuszu |
| --- | --- | --- | --- |
| odczyt OK | wartość | pod każdym aliasem | `WAIT_UNTIL`/`VAL` widzą odczyt |
| peripheral nieosiągalny | `0.0` (kontrakt zwrotu) + wpis w `last_read_failures` | kanał **usunięty** | „brak wartości" → timeout / FAIL progu |
| wyjątek całego odświeżenia | — | wartości zostają, `sensor_refresh_error` ustawione | `WAIT_UNTIL` **nie przyjmuje** cache |
| `read_sensor()` pojedynczo | rzuca `FirmwareAdapterError` | nic nie zapisane | `ok:false`, `C2004-HW-0012`, `sensor_unreadable` |

**`0.0` nie jest dowodem pomiaru.** Zero może być prawdziwym wynikiem, więc nie
wolno go fabrykować. Czego nie robić: nie zwracaj `0.0` przy błędzie, nie
zapisuj `0.0` dla kanału bez odpowiedzi, nie czytaj peryferium raz na alias, nie
wpisuj `zero`/`scale` ręcznie.

### 4. Kalibracja ciśnienia

```
P[mbar] = (V_aiNN − zero) × scale + offset
```

| element | miejsce |
| --- | --- |
| właściciel (jeden) | `oql-scenario/layers/hardware/stacknet-runtime.oql` → `runtime.stacknet.sensor.aiNN.{channel,unit,zero,scale,offset}` |
| okablowanie | `oql-scenario/layers/hardware/stacknet.oql` → `ALIAS 'aiNN' … USING/TARGET/KIND/OUTPUT_UNIT` (**bez** `ZERO_POINT`/`SCALE`/`OFFSET`) |
| niezmiennik (CI) | `oql-scenario/tests/test_stacknet_calibration.py` — po **wszystkich** `ALIAS … KIND 'sensor'`: ALIAS nie deklaruje kalibracji, a blok runtime jest kompletny i sensowny numerycznie |
| zerowanie | `POST /api/v3/hardware/sensors/zero` — wszystkie obecne kanały, jedna rewizja, odrzuca `absent`/`saturated` |

Kalibracja ma **jednego właściciela**. `stacknet.oql` opisuje tylko, który pin
zasila który kanał i w jakiej jednostce; nie powtarza `zero`/`scale`. Powtórzona
kopia była martwa (żaden runtime jej nie czytał), a jej rozjazd z prawdziwą
wartością dał +89 mbar w spoczynku — dlatego zamiast synchronizować dwie kopie
usunięto drugą (oqlos/oql-scenario#29).

`zero` = napięcie zmierzone przy 0 mbar (atmosfera). Rozdzielczość: 1 LSB =
62.5 µV × dzielnik 6.1 × 34 mbar/V ≈ **0.013 mbar**, czyli 10 mbar ≈ 770 zliczeń.

### 5. Weryfikacja na rigu (read-only)

```bash
curl -s http://192.168.188.58/api/v1/adc | python3 -c 'import json,sys;d=json.load(sys.stdin);[print(c["channel"],c.get("raw"),round(c.get("signed_volts",0),5),c.get("age_ms"),c.get("ok")) for c in d["channels"][:3]]'
curl -s http://192.168.188.116:8108/api/v3/hardware/sensors/batch | python3 -c 'import json,sys;s=json.load(sys.stdin)["sensors"]["ai01"];print(s["value"],s["present"],s.get("calibration"))'
curl -s http://192.168.188.116:8108/api/v3/hardware/stacknet/configuration | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d["sha256"][:16]);print({k:v for k,v in d["configured"].items() if "ai01" in k})'
```

Test „czy sygnał żyje": przyłóż/upuść ciśnienie i patrz na `raw`. Dla 10 mbar
musi skoczyć o ~770 zliczeń. Brak ruchu = przewód, port PaHUB albo czujnik.

### 6. Studium przypadku 2026-12-04

| krok | ustalenie |
| --- | --- |
| 1 | `ai01` = `0.1441 V` → `(0.1441 + 0.0206) × 34 = 5.5998 mbar` — wzór się zgadzał, więc to nie parser |
| 2 | `ALIAS ZERO_POINT` = 2.5788, `runtime.sensor.ai01.zero` = −0.0206 → rozjazd dwóch kopii kalibracji |
| 3 | zerowanie zapisało tylko ALIAS; backend czytał drugą kopię → +89 mbar w spoczynku i odwrócony znak próżni |
| 4 | po wyrównaniu: spoczynek ≈ 0 mbar, próżnia −28 mbar (realna, poza oknem testu) |
| 5 | równolegle: odczyt tylko jako `AI01` (nie `PI1`), cache po błędzie, nieudany kanał jako `0.0` |

### 7. Checklista „wartość się nie zmienia"

1. `…/api/v1/adc` → czy `raw` reaguje i jakie jest `age_ms` (`> sensor.max_age_ms` = nieświeża próbka)?
2. Ta sama chwila: `sensors/batch` → czy `present`/`ok` są `true`?
3. `stacknet/configuration` → czy `zero` odpowiada napięciu spoczynku z punktu 1?
4. Czy w logu węzła nie ma `Control lease expired; all outputs OFF`?
5. Czy na węźle nie pracuje drugi kontroler (dwa stacki na jednym StackNet = jeden control-lease)?
6. Dopiero potem szukaj przyczyny w scenariuszu.

<!-- docs:section limitations -->
## Limitations

- Brak opt-inu `ALLOW_STALE`: przejściowy błąd odczytu czyni kanał niedostępnym
  na czas jednego pollu (świadome użycie ostatniej wartości nie jest wspierane).
- Reguła „jeden kontroler na węzeł StackNet" nie jest wymuszana w kodzie — to
  nadal wymóg operacyjny.
- Specyfikacja driftu (`ssot/maskservice-rig-drift.json`) nie musi już adresować
  `ALIAS … ZERO_POINT` — atrybut nie istnieje, a próba jego przywrócenia wywala
  `test_stacknet_calibration.py` (oqlos/oql-scenario#29). `monag drift` nadal nie
  porównuje wartości `zero` z napięciem spoczynku; to robi `sensors/zero`.
- Pomiary w sekcji 4/6 pochodzą z jednego riga (PaHUB2 + ADS1110, dzielnik 6.1);
  inny sprzęt wymaga własnego `scale`/`zero`.
- Dokumenty w tym repozytorium podlegają standardowi Docs: plik musi leżeć w
  `docs/information/` (albo innym katalogu właściwym dla `kind`), mieć blok
  metadanych JSON w `---` oraz wszystkie wymagane znaczniki `<!-- docs:section … -->`
  z niepustą treścią. Inaczej CI zgłasza `DOCS_METADATA`/`DOCS_SECTIONS`.

<!-- docs:section next_actions -->
## Next actions

1. oqlos/oqlos#11 — decyzja o `ALLOW_STALE` dla scenariuszy odpornych na
   pojedynczy błąd odczytu.
2. oqlos/oql-scenario#29 — jeden zapis kalibracji (generować `ALIAS` z runtime)
   zamiast dwóch kopii; alternatywnie rozszerzyć schemat driftu.
3. maskservice/c2004#886 — trwałość `db/oql-hardware` na displaynet i kolumna
   mbar w `test-hui`; bez tego każdy redeploy kasuje kalibrację.

| PR-y | #9 (aliasy), #10 (nieświeża wartość), #13 (deduplikacja), #14 (brak wartości ≠ zero), #15 (pojedynczy odczyt), #28/#30 (kalibracja) |
| incydent | `oqlos/oql-scenario/.subactor/recovery/adc-zero-ticket/INCIDENT-20261204-db-oql-hardware-wiped.md` |
