# Laboratorium: Programowa konfiguracja route leaking (MP-BGP) przez REST

> **Autorzy:** Jakub Worek, Dawid Zawiślak

> **Cel dydaktyczny.** Nauczyć się sterować urządzeniem sieciowym **programowo**
> (interfejs REST / model danych), na przykładzie klasycznego problemu:
> *przeciekania tras (route leaking)* pomiędzy dwoma VRF-ami w MP-BGP na
> przełączniku Cisco Nexus.
>
> **Scenariusz.** Dwa routery w odseparowanych VRF-ach (**RED** i **BLUE**)
> domyślnie **nie widzą się** w warstwie L3. Uruchamiając skrypt w Pythonie,
> który przez REST dodaje krzyżowy *route-target import* na centralnym Nexusie,
> sprawiamy, że trasy zaczynają „przeciekać" i routery **zaczynają się pingować**.

---

## Spis treści
1. [Wymagania i topologia logiczna](#1-wymagania-i-topologia-logiczna)
2. [Postawienie CML na Hyper-V](#2-postawienie-cml-na-hyper-v)
3. [Krytyczne ustawienie Hyper-V: MAC address spoofing](#3-krytyczne-ustawienie-hyper-v-mac-address-spoofing)
4. [Dodanie obrazu NX-OS 9000v (qcow2) do node definition](#4-dodanie-obrazu-nx-os-9000v-qcow2-do-node-definition)
5. [Import topologii i adresacja](#5-import-topologii-i-adresacja)
6. [Uruchomienie laboratorium i weryfikacja stanu „przed"](#6-uruchomienie-laboratorium-i-weryfikacja-stanu-przed)
7. [Przygotowanie hosta i skryptu Pythona](#7-przygotowanie-hosta-i-skryptu-pythona)
8. [Uruchomienie skryptu i włączenie przeciekania](#8-uruchomienie-skryptu-i-włączenie-przeciekania)
9. [Weryfikacja stanu „po" — dokładne komendy](#9-weryfikacja-stanu-po--dokładne-komendy)
10. [Wyłączenie przeciekania i sprzątanie](#10-wyłączenie-przeciekania-i-sprzątanie)
11. [Rozwiązywanie problemów](#11-rozwiązywanie-problemów)
12. [Dodatek A — to samo przez „czysty" RESTCONF](#dodatek-a--to-samo-przez-czysty-restconf)
13. [Dodatek B — jak działa przeciekanie w MP-BGP](#dodatek-b--jak-działa-przeciekanie-w-mp-bgp)

---

## 1. Wymagania i topologia logiczna

**Potrzebne:**
- Windows 11 z włączonym **Hyper-V**, ok. 16 GB RAM (Nexus 9000v jest „ciężki").
- Obraz **Cisco Modeling Labs (CML) Free Tier** (plik OVA/VHD lub instalacja w VM).
- Plik obrazu **NX-OS 9000v w formacie `.qcow2`** (free tier nie zawiera obrazu
  z obsługą programowalności — patrz rozdział 4).
- Python 3.8+ na hoście (komputerze z Windows).

**Topologia (plik [topology.yaml](topology.yaml)):**

```mermaid
flowchart TB
    HOST["Host Windows<br/>route_leaking.py<br/>172.18.64.1/20"]
    EXT(["External connector<br/>System Bridge"])
    SW{{"MGMT-SW<br/>(switch)"}}
    N1["N1 / Nexus 9000v<br/>VRF RED + VRF BLUE<br/>mgmt0 172.18.64.10"]
    R1["R1 / IOSv - VRF RED<br/>Lo0 172.16.1.1/32"]
    R2["R2 / IOSv - VRF BLUE<br/>Lo0 172.16.2.1/32"]

    HOST ---|"REST / telnet"| EXT
    EXT --- SW
    SW ---|"mgmt0 .10"| N1
    SW ---|"Gi0/1 .11"| R1
    SW ---|"Gi0/1 .12"| R2
    N1 ---|"VRF RED<br/>Eth1/1 10.1.1.1/30 ↔ Gi0/0 10.1.1.2/30"| R1
    N1 ---|"VRF BLUE<br/>Eth1/2 10.2.2.1/30 ↔ Gi0/0 10.2.2.2/30"| R2

    classDef mgmt fill:#f0f0f0,stroke:#888,color:#000;
    classDef red  fill:#ffe0e0,stroke:#cc0000,color:#000;
    classDef blue fill:#e0e8ff,stroke:#0000cc,color:#000;
    class HOST,EXT,SW mgmt;
    class R1 red;
    class R2 blue;
    linkStyle 5 stroke:#cc0000,stroke-width:3px;
    linkStyle 6 stroke:#0000cc,stroke-width:3px;
```

> Górna część (szary) to **sieć zarządzania** `172.18.64.0/20` (Hyper-V Default
> Switch) — tędy host steruje Nexusem przez REST. Pogrubione, kolorowe łącza to
> **płaszczyzna danych** rozdzielona na VRF **RED** i **BLUE**.

| Urządzenie | Interfejs | Adres | VRF / rola |
|---|---|---|---|
| Host (Windows) | vEthernet (Default Switch) | `172.18.64.1/20` | uruchamia skrypt |
| N1 (Nexus 9000v) | mgmt0 | `172.18.64.10/20` | zarządzanie / REST |
| N1 | Ethernet1/1 | `10.1.1.1/30` | VRF **RED** |
| N1 | Ethernet1/2 | `10.2.2.1/30` | VRF **BLUE** |
| R1 (IOSv) | Gi0/0 | `10.1.1.2/30` | strona RED |
| R1 | Gi0/1 | `172.18.64.11/20` | mgmt (telnet z hosta) |
| R1 | Lo0 | `172.16.1.1/32` | cel pingu |
| R2 (IOSv) | Gi0/0 | `10.2.2.2/30` | strona BLUE |
| R2 | Gi0/1 | `172.18.64.12/20` | mgmt (telnet z hosta) |
| R2 | Lo0 | `172.16.2.1/32` | cel pingu |

**Dane logowania:** Nexus `admin / cisco`, routery `cisco / cisco` (enable `cisco`).

> **Skąd ta adresacja?** Sieć zarządzania `172.18.64.0/20` to dokładnie podsieć
> hosta na adapterze **vEthernet (Default Switch)** w Hyper-V (`ipconfig`:
> `172.18.64.1`, maska `255.255.240.0` = /20). Dzięki `external connector` w
> trybie *System Bridge* węzły labu trafiają na ten sam segment, więc host widzi
> `mgmt0` Nexusa bezpośrednio (ta sama podsieć, bez NAT-u).

---

## 2. Postawienie CML na Hyper-V

Postępuj zgodnie z filmem:
**https://www.youtube.com/watch?v=xmJ43ZVU1kU** (instalacja CML na Hyper-V).

Skrót kroków (szczegóły i kliknięcia — w filmie):

1. **Włącz Hyper-V** w Windows (Funkcje systemu Windows → *Hyper-V*), zrestartuj.
2. W **Menedżerze funkcji Hyper-V** utwórz nową maszynę wirtualną **Generacji 2**.
3. Wyłącz **Secure Boot** (Ustawienia VM → Zabezpieczenia) — wymagane dla CML.
4. Przydziel zasoby: min. **8–12 GB RAM** i **4 vCPU** (Nexus + 2× IOSv).
5. Włącz **zagnieżdżoną wirtualizację** dla tej VM (z PowerShell jako admin):
   ```powershell
   Set-VMProcessor -VMName "CML" -ExposeVirtualizationExtensions $true
   ```
6. Podłącz dysk CML i jako kartę sieciową wybierz **Default Switch**
   (to ten z podsieci `172.18.64.0/20`).
7. Uruchom VM, zaloguj się do konsoli CML, sprawdź adres IP (`ip a` lub na
   ekranie powitalnym) — pod tym adresem otworzysz panel CML w przeglądarce
   (`https://<ip-cml>`).

> **Uwaga o Default Switch.** Hyper-V Default Switch jest dynamiczny — po
> restarcie HOSTA podsieć `172.18.x.x` **może się zmienić**. Jeśli po restarcie
> `ipconfig` pokaże inny adres niż `172.18.64.1`, zaktualizuj adresy `mgmt0`/
> `Gi0/1` oraz linię `PARAMS` w `lab.notes` w `topology.yaml` na nową podsieć
> (patrz rozdział 11).

---

## 3. Krytyczne ustawienie Hyper-V: MAC address spoofing

> **To najczęstsza przyczyna „external connector nie działa".** Bez tego host
> **nie dopinguje** Nexusa i skrypt nie połączy się przez REST.

External connector w trybie *bridge* przepuszcza ramki z **wieloma adresami MAC**
(MAC-i węzłów labu) przez jedną kartę sieciową VM. Hyper-V domyślnie to blokuje.

W PowerShell (jako administrator), przy **wyłączonej** lub włączonej VM:

```powershell
Get-VMNetworkAdapter -VMName "CML" | Set-VMNetworkAdapter -MacAddressSpoofing On
```

Weryfikacja:
```powershell
Get-VMNetworkAdapter -VMName "CML" | Select-Object VMName, MacAddressSpoofing
# MacAddressSpoofing ma być: On
```

---

## 4. Dodanie obrazu NX-OS 9000v (qcow2) do node definition

Free Tier CML **nie zawiera** obrazu Nexusa z obsługą REST/RESTCONF, dlatego
dograny `.qcow2` trzeba ręcznie powiązać z definicją węzła `nxosv9000`.

1. W panelu CML: **Tools → Node and Image Definitions** (lub *Workbench →
   Definitions*).
2. Wejdź w zakładkę **Image Definitions**.
3. **Add** → wybierz **Node Definition: `Cisco NX-OSv 9000`** (`nxosv9000`).
4. Nadaj **Image Definition ID**, np. `nxosv9000-10` i **wgraj plik `.qcow2`**
   (upload przez przeglądarkę lub `scp` do `/var/lib/libvirt/images/...` zgodnie
   z instrukcją CML).
5. Zapisz. Po dodaniu obraz pojawi się jako dostępny dla węzłów typu `nxosv9000`.

> W `topology.yaml` celowo **nie** wpisano konkretnego `image_definition` dla
> Nexusa — CML użyje domyślnego obrazu dla node definition `nxosv9000`, czyli
> tego, który właśnie dodałeś. Jeśli masz kilka obrazów, w węźle N1 (po imporcie)
> wybierz właściwy: *Node N1 → Edit → Image Definition*.

**Sprawdzenie, że obraz wspiera REST** (po starcie Nexusa, w konsoli):
```
N1# show feature | include nxapi|restconf
```
Oczekiwane: pozycje `nxapi` i `restconf` ze statusem **enabled** (włącza je
startup-config z topologii).

---

## 5. Import topologii i adresacja

1. W panelu CML: **Import** (Dashboard) → wskaż plik [topology.yaml](topology.yaml).
2. Otworzy się laboratorium z 5 węzłami: `N1-Nexus`, `R1-RED`, `R2-BLUE`,
   `MGMT-SW`, `ext-host`.
3. Sprawdź, że węzeł `ext-host` (external connector) ma tryb **System Bridge**
   (kliknij węzeł → *Edit*; gdyby było inaczej, ustaw *System Bridge*).
4. Cała adresacja i konfiguracja startowa urządzeń jest już zaszyta w
   `topology.yaml` (pole `configuration` każdego węzła) — **nie trzeba nic
   konfigurować ręcznie na urządzeniach**.

> Parametry skryptu są zaszyte w polu `lab.notes` (linia `PARAMS: {…JSON…}`) —
> CML traktuje to jako zwykły opis, więc import przechodzi bez problemu i cała
> konfiguracja pozostaje w jednym pliku `topology.yaml`.

---

## 6. Uruchomienie laboratorium i weryfikacja stanu „przed"

1. **Start All Nodes** (▶). Poczekaj, aż Nexus w pełni wstanie
   (kilka minut — `show ip interface brief vrf management` pokaże `mgmt0` UP).
2. Otwórz **konsolę R1** (klik na R1 → *Console*) i wykonaj test **PRZED**
   włączeniem przeciekania:

   ```
   R1> enable
   R1# ping 172.16.2.1 source 172.16.1.1
   ```
   **Oczekiwany wynik: NIEUDANY** (`.....` / 0% success) — VRF RED nie zna trasy
   do `172.16.2.1`, bo siedzi ona w VRF BLUE.

3. (Opcjonalnie) na Nexusie potwierdź izolację:
   ```
   N1# show ip route 172.16.2.1 vrf RED
   % Network not in table        <-- brak trasy w RED (przed leakingiem)
   N1# show ip route 172.16.2.1 vrf BLUE
   ... 172.16.2.1/32 ...          <-- jest tylko w BLUE
   ```

---

## 7. Przygotowanie hosta i skryptu Pythona

Skrypt [route_leaking.py](route_leaking.py) uruchamiamy **na hoście Windows**
(nie w CML). Czyta on parametry z linii `PARAMS` w polu `lab.notes` w `topology.yaml`.

1. Zainstaluj zależności:
   ```powershell
   pip install requests pyyaml
   ```
2. Sprawdź łączność host → Nexus:
   ```powershell
   ping 172.18.64.10
   ```
   Musi odpowiadać. Jeśli nie — patrz rozdział 3 (MAC spoofing) i 11.

---

## 8. Uruchomienie skryptu i włączenie przeciekania

W katalogu z plikami:

```powershell
python route_leaking.py
```

Pojawi się menu:

```
============================================================
   ROUTE LEAKING (MP-BGP) - sterowanie przez NX-API REST
   Nexus: 172.18.64.10   VRF-y: RED, BLUE
============================================================
  1) Pokaż stan przeciekania (GET)
  2) WŁĄCZ przeciekanie tras (RED <-> BLUE)
  3) WYŁĄCZ przeciekanie tras
  4) Pokaż tablicę routingu VRF RED
  5) Pokaż tablicę routingu VRF BLUE
  0) Wyjście
```

Kolejność dydaktyczna:

1. Wybierz **`1`** — zobaczysz, że oba VRF-y mają `import RT = (brak)` →
   `leaking [wylaczony]`.
2. Wybierz **`2`** — skrypt **wypisze wysyłany JSON** (model DME) i wyśle go do
   `https://172.18.64.10/api/mo/sys.json`. To moment, w którym RED zaczyna
   importować RT `65000:2` (BLUE), a BLUE — RT `65000:1` (RED).
3. Wybierz ponownie **`1`** — teraz `leaking [WLACZONY]` dla obu VRF-ów.

Tryb nieinteraktywny (np. do skryptów/CI):
```powershell
python route_leaking.py --status      # tylko pokaż stan
python route_leaking.py --enable      # włącz i zakończ
python route_leaking.py --disable     # wyłącz i zakończ
```

---

## 9. Weryfikacja stanu „po" — dokładne komendy

**A) Z konsoli routerów (w CML).** Otwórz konsolę R1 i R2:

Na **R1**:
```
R1# ping 172.16.2.1 source 172.16.1.1
```
Na **R2**:
```
R2# ping 172.16.1.1 source 172.16.2.1
```
**Oczekiwany wynik: UDANY** — `!!!!!` (success rate 100%). Trasy przeciekły
między VRF-ami, więc routery z RED i BLUE się pingują.

**B) Z hosta Windows przez telnet** (alternatywa, bez klikania w CML):
```powershell
telnet 172.18.64.11
# login: cisco / cisco, enable: cisco
R1# ping 172.16.2.1 source 172.16.1.1
```

**C) Potwierdzenie na Nexusie**, że trasa przeciekła (z konsoli N1 lub opcją
`4`/`5` w skrypcie):
```
N1# show ip route 172.16.2.1 vrf RED
   172.16.2.1/32, ... via 10.2.2.2%BLUE ...   <-- trasa z BLUE widoczna w RED
N1# show ip route 172.16.1.1 vrf BLUE
   172.16.1.1/32, ... via 10.1.1.2%RED  ...   <-- trasa z RED widoczna w BLUE
N1# show vrf RED detail            # zobaczysz import map / route-target import 65000:2
```

**Podsumowanie testu:**

| Komenda na routerze | PRZED (`--disable`) | PO (`--enable`) |
|---|---|---|
| `R1# ping 172.16.2.1 source 172.16.1.1` | ❌ 0% (`.....`) | ✅ 100% (`!!!!!`) |
| `R2# ping 172.16.1.1 source 172.16.2.1` | ❌ 0% (`.....`) | ✅ 100% (`!!!!!`) |

---

## 10. Wyłączenie przeciekania i sprzątanie

Aby wrócić do stanu izolacji (i pokazać, że ping znów przestaje działać):

```powershell
python route_leaking.py --disable
```
albo opcja **`3`** w menu. Skrypt wysyła ten sam model DME z atrybutem
`status: deleted` na wpisach `rtctrlRttEntry` — czyli usuwa import RT.
Po tym `ping 172.16.2.1 source 172.16.1.1` na R1 znów **nie przechodzi**.

---

## 11. Rozwiązywanie problemów

| Objaw | Przyczyna / rozwiązanie |
|---|---|
| `ping 172.18.64.10` z hosta nie działa | **MAC spoofing** wyłączony (rozdz. 3). Sprawdź też, czy `ext-host` = *System Bridge* i czy `mgmt0` UP (`show ip int brief vrf management`). |
| Skrypt: „Nie można połączyć się z Nexusem" | Nexus jeszcze wstaje / zły adres. Poczekaj, `ping 172.18.64.10`, sprawdź `--host`. |
| Skrypt: „Logowanie nieudane (HTTP 401/403)" | Złe `admin/cisco` lub brak `feature nxapi`. Na N1: `show feature \| include nxapi`. |
| Po restarcie HOSTA host ma inny adres niż `172.18.64.1` | Default Switch wygenerował nową podsieć. Podmień adresy w `topology.yaml` (mgmt0, Gi0/1 R1/R2, linia `PARAMS` w `lab.notes`, brama) na nową podsieć, re-importuj/zaktualizuj węzły. |
| `feature restconf`/`nxapi` nie ma w `show feature` | Obraz qcow2 bez programowalności — użyj obrazu NX-OS 9.3+/10.x (rozdz. 4). |
| Ping nie działa mimo `[WLACZONY]` | Sprawdź `show ip route 172.16.2.1 vrf RED` na N1; upewnij się, że BGP wstało (`show bgp ipv4 unicast vrf RED`) i że redystrybucja działa. Daj 10–20 s na rekonwergencję. |
| Konsola routera prosi o hasło | login `cisco`, hasło `cisco`, enable `cisco`. |

Szybka diagnostyka REST z hosta (PowerShell):
```powershell
# Test logowania NX-API (powinno zwrócić token w odpowiedzi)
curl.exe -k -s -X POST https://172.18.64.10/api/aaaLogin.json `
  -H "Content-Type: application/json" `
  -d '{\"aaaUser\":{\"attributes\":{\"name\":\"admin\",\"pwd\":\"cisco\"}}}'
```

---

## Dodatek A — to samo przez „czysty" RESTCONF

Zadanie preferuje **RESTCONF**. Na NX-OS RESTCONF (`feature restconf`) udostępnia
**to samo drzewo obiektów (DME)** co NX-API REST, tylko jako YANG
(`Cisco-NX-OS-device`). Skrypt używa NX-API REST, bo dla operacji *route-target
import* jest ona w pełni i jednoznacznie udokumentowana i najbardziej niezawodna
na darmowym n9kv — ale wiedza przenosi się 1:1.

Mapowanie ścieżki (te same nazwy obiektów, inny „opakowujący" URL):

- **NX-API REST (użyte w skrypcie):**
  `POST https://<nexus>/api/mo/sys.json` z ładunkiem
  `topSystem → l3Inst → rtctrlDom → rtctrlDomAf → rtctrlAfCtrl → rtctrlRttP(import) → rtctrlRttEntry(rtt)`

- **RESTCONF (równoważnie):**
  ```
  PATCH https://<nexus>/restconf/data/Cisco-NX-OS-device:System
  Content-Type: application/yang-data+json
  ```
  W modelu Device YANG nazwy kontenerów to `...-items`, a wpisy list to `...-list`
  (np. `inst-items/Inst-list`, `dom-items/Dom-list`, `rttp-items/RttP-list`,
  `ent-items/RttEntry-list`). Wartość RT ma ten sam format:
  `route-target:as2-nn2:65000:2`.

> Praktyczna wskazówka edukacyjna: zanim wyślesz PATCH, zrób **GET** poddrzewa
> (`/restconf/data/Cisco-NX-OS-device:System/...`) i podejrzyj realne nazwy
> kontenerów na swoim obrazie — to najszybszy sposób poznania modelu YANG danego
> urządzenia.

---

## Dodatek B — jak działa przeciekanie w MP-BGP

1. Każdy VRF na Nexusie ma **Route Distinguisher (RD)** i **Route Target (RT)**:
   - RED: `rd 65000:1`, `route-target export 65000:1`
   - BLUE: `rd 65000:2`, `route-target export 65000:2`
2. Pod `router bgp 65000` trasy z każdego VRF-u są **redystrybuowane** do BGP
   (`redistribute direct/static`) i przy eksporcie oznaczane RT danego VRF-u.
3. **Domyślnie** żaden VRF nie **importuje** RT sąsiada → trasy się nie mieszają
   → routery RED i BLUE są odseparowane (ping nie działa).
4. **Włączenie leakingu** = dodanie krzyżowego `route-target import`:
   - RED `import 65000:2` (zaciąga trasy BLUE),
   - BLUE `import 65000:1` (zaciąga trasy RED).
   To właśnie ten jeden, mały element konfiguracji ustawia skrypt przez REST —
   reszta (RD, eksport RT, redystrybucja) jest stała w `topology.yaml`.
5. Po imporcie trasy `172.16.1.1/32` i `172.16.2.1/32` (oraz sieci łączy)
   pojawiają się w obu VRF-ach → routery zaczynają się pingować.

---

## Zadanie samodzielne — dodaj trzeci VRF (R3 / GREEN)

> **Cel:** samodzielnie rozszerzyć laboratorium o trzeci router **R3** w nowym
> VRF **GREEN** i skonfigurować **pełną siatkę** przeciekania
> (`RED ↔ BLUE ↔ GREEN`), tak aby **R1, R2 i R3 pingowały się nawzajem**.

### Co dostajesz
| Plik | Rola |
|---|---|
| [topology_student.yaml](topology_student.yaml) | szkielet topologii — RED/BLUE gotowe, GREEN/R3 jako `TU DODAJ` |
| [route_leaking_student.py](route_leaking_student.py) | **gotowy, działający** skrypt — włącza leaking od razu; rozbudowa o GREEN opcjonalna |
| [topology_full.yaml](topology_full.yaml) | **rozwiązanie wzorcowe** topologii (zajrzyj po próbie) |
| [route_leaking_full.py](route_leaking_full.py) | **rozwiązanie wzorcowe** skryptu |

### Plan adresacji dla GREEN
| Element | Adres |
|---|---|
| Nexus Ethernet1/3 (VRF GREEN) | `10.3.3.1/30` |
| R3 Gi0/0 | `10.3.3.2/30` |
| R3 Lo0 | `172.16.3.1/32` |
| R3 Gi0/1 (mgmt) | `172.18.64.13/20` |
| VRF GREEN | `rd 65000:3`, `route-target export 65000:3` |

### Część A — topologia (`topology_student.yaml`)
Znajdź znaczniki `=== TU DODAJ ===` i uzupełnij:
1. W configu Nexusa: `vrf context GREEN` (rd + export 65000:3 + statyk do `172.16.3.1`),
   `interface Ethernet1/3` (no switchport, vrf member GREEN, `10.3.3.1/30`),
   oraz blok `vrf GREEN` pod `router bgp 65000` (redystrybucja direct/static).
2. W interfejsach Nexusa: pozycja `i3` (slot 3, `Ethernet1/3`).
3. Nowy węzeł `R3-GREEN` (`node_definition: iosv`) wg planu adresacji.
4. W `MGMT-SW`: dodatkowy port `i4`.
5. Łącza: GREEN data-plane (Nexus `i3` ↔ R3 `i0`) i mgmt (switch `i4` ↔ R3 `i1`).
6. W linii `PARAMS`: dodaj VRF GREEN oraz rozszerz `import_rts` w RED i BLUE o `65000:3`
   (pełna siatka — każdy VRF importuje RT **dwóch** pozostałych).

### Część B — skrypt (`route_leaking_student.py`)
Skrypt jest **gotowy i działa od razu** — obsługuje pole `import_rts` (LISTĘ
route-targetów na VRF), więc gdy w PARAMS rozszerzysz listy i dopiszesz GREEN,
zacznie konfigurować pełną siatkę **bez zmian w logice**. (To jest właśnie różnica
względem bazowego `route_leaking.py`, który obsługiwał tylko pojedynczy `import_rt`.)

Jedyna **opcjonalna** zmiana w kodzie: dodać pozycję menu `6) ... VRF GREEN` —
patrz znacznik `=== TU DODAJ (opcjonalnie) ===` w funkcji `interactive()`. Pominięcie
jej niczego nie psuje (włączanie/wyłączanie leakingu działa dla wszystkich VRF-ów
z PARAMS niezależnie od menu).

### Kryterium zaliczenia
Po imporcie `topology_student.yaml`, włączeniu skryptem przeciekania i wykonaniu:
```
R1# ping 172.16.3.1 source 172.16.1.1     (RED  -> GREEN)
R3# ping 172.16.2.1 source 172.16.3.1     (GREEN -> BLUE)
R2# ping 172.16.1.1 source 172.16.2.1     (BLUE -> RED)
```
**wszystkie trzy pingi muszą przejść** (`!!!!!`). Przed włączeniem — żaden.

---

### Pliki w projekcie
- [topology.yaml](topology.yaml) — laboratorium bazowe (2 VRF) + parametry skryptu.
- [route_leaking.py](route_leaking.py) — interaktywny skrypt sterujący przez REST (2 VRF).
- [topology_student.yaml](topology_student.yaml) / [route_leaking_student.py](route_leaking_student.py) — **zadanie samodzielne** (3 VRF, do uzupełnienia).
- [topology_full.yaml](topology_full.yaml) / [route_leaking_full.py](route_leaking_full.py) — **rozwiązanie wzorcowe** zadania (3 VRF).
- [students_lab.md](students_lab.md) — ten dokument.
- [task.md](task.md) — treść zadania.
