#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Autorzy: Jakub Worek, Dawid Zawiślak
"""
route_leaking.py
================

Interaktywne narzędzie do WŁĄCZANIA / WYŁĄCZANIA przeciekania tras (route
leaking) w MP-BGP na centralnym przełączniku Cisco Nexus 9000v, konfigurowane
PROGRAMOWO przez interfejs REST.

Aspekt edukacyjny
-----------------
Skrypt pokazuje krok po kroku, JAK wygląda model-driven konfiguracja urządzenia
przez REST:
  * logowanie (token sesji),
  * budowanie ładunku JSON zgodnego z modelem danych (DME -> ten sam obiekt co
    YANG `Cisco-NX-OS-device` udostępniany przez RESTCONF),
  * wysłanie PATCH/POST (konfiguracja) oraz odczyt GET (weryfikacja stanu).

Dlaczego NX-API REST, a nie "czysty" RESTCONF?
----------------------------------------------
Zadanie preferuje RESTCONF. Na NX-OS RESTCONF (`feature restconf`) udostępnia
DOKŁADNIE TO SAMO drzewo obiektów (DME) co NX-API REST (`feature nxapi`), tylko
opakowane w YANG pod adresem /restconf/data/Cisco-NX-OS-device:System/...
Operacja "route-target import" w VRF jest w pełni i jednoznacznie udokumentowana
w wariancie NX-API REST (endpoint /api/mo/sys.json), dlatego skrypt używa jego -
jest najbardziej niezawodny na darmowym obrazie n9kv. Ścieżka modelu jest
identyczna, więc cała wiedza przenosi się 1:1 na RESTCONF (patrz students_lab.md,
Dodatek A).

Model danych (DME) wykorzystany do przeciekania:
    sys
     └─ l3Inst        [name = RED|BLUE]           (instancja VRF)
        └─ rtctrlDom  [name = RED|BLUE]
           └─ rtctrlDomAf [type = ipv4-ucast]
              └─ rtctrlAfCtrl [type = ipv4-ucast]
                 └─ rtctrlRttP [type = import]     (profil route-target IMPORT)
                    └─ rtctrlRttEntry [rtt = route-target:as2-nn2:AS:NN]

Włączenie leakingu  = dodanie wpisów rtctrlRttEntry (import RT sąsiada).
Wyłączenie leakingu = usunięcie tych wpisów (atrybut status=deleted).

Uruchomienie:
    pip install requests pyyaml
    python route_leaking.py                  # menu interaktywne
    python route_leaking.py --enable         # tryb nieinteraktywny
    python route_leaking.py --disable
    python route_leaking.py --status
"""

import argparse
import json
import sys

try:
    import requests
    import urllib3
    import yaml
except ImportError as exc:  # czytelny komunikat zamiast tracebacka
    sys.exit("Brak biblioteki: {}. Zainstaluj:  pip install requests pyyaml".format(exc.name))

# Obraz NX-OSv ma certyfikat self-signed -> wyciszamy ostrzeżenia TLS.
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

DEFAULT_TOPOLOGY = "topology.yaml"


# --------------------------------------------------------------------------- #
#  Wczytanie parametrów z topology.yaml (sekcja lab_parameters)
# --------------------------------------------------------------------------- #
def load_params(path):
    """Parametry trzymamy w polu lab.notes (linia 'PARAMS: {JSON}'), bo CML nie
    pozwala na dodatkowe klucze najwyższego poziomu w topologii. Dla wstecznej
    zgodności obsługujemy też dawny klucz top-level 'lab_parameters'."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except FileNotFoundError:
        sys.exit("Nie znaleziono pliku '{}'. Uruchom skrypt w katalogu z topologią "
                 "lub podaj --topology.".format(path))

    # 1) preferowane źródło: lab.notes -> PARAMS: {...}
    notes = (data.get("lab") or {}).get("notes", "") or ""
    if "PARAMS:" in notes:
        blob = notes.split("PARAMS:", 1)[1]
        start, end = blob.find("{"), blob.rfind("}")
        if start != -1 and end != -1:
            try:
                return json.loads(blob[start:end + 1])
            except json.JSONDecodeError as exc:
                sys.exit("Nie udało się sparsować linii PARAMS w lab.notes: {}".format(exc))

    # 2) fallback: dawny klucz top-level lab_parameters
    if data.get("lab_parameters"):
        return data["lab_parameters"]

    sys.exit("W pliku '{}' brak parametrów: oczekiwano linii 'PARAMS: {{...}}' "
             "w polu lab.notes.".format(path))


def rtt_value(rt):
    """ '65000:2' -> 'route-target:as2-nn2:65000:2'  (format DME). """
    return "route-target:as2-nn2:{}".format(rt)


# --------------------------------------------------------------------------- #
#  Klient NX-API REST (model DME)
# --------------------------------------------------------------------------- #
class NexusClient:
    def __init__(self, host, username, password, af="ipv4-ucast", verify=False):
        self.host = host
        self.username = username
        self.password = password
        self.af = af
        self.base = "https://{}".format(host)
        self.session = requests.Session()
        self.session.verify = verify

    # --- logowanie: aaaLogin zwraca token sesji w cookie APIC-cookie -------- #
    def login(self):
        url = "{}/api/aaaLogin.json".format(self.base)
        payload = {"aaaUser": {"attributes": {"name": self.username,
                                              "pwd": self.password}}}
        try:
            resp = self.session.post(url, json=payload, timeout=15)
        except requests.exceptions.RequestException as exc:
            sys.exit("Nie można połączyć się z Nexusem ({}): {}\n"
                     "Sprawdź: ping {}, 'feature nxapi', adres mgmt0."
                     .format(self.base, exc, self.host))
        if resp.status_code != 200:
            sys.exit("Logowanie nieudane (HTTP {}). Sprawdź login/hasło ({}/{}).\n{}"
                     .format(resp.status_code, self.username, self.password, resp.text[:300]))
        print("[+] Zalogowano do Nexusa {} jako '{}'.".format(self.host, self.username))

    # --- budowa ładunku DME dla jednego VRF -------------------------------- #
    def _vrf_import_payload(self, vrf, rt, delete=False):
        entry_attrs = {"rtt": rtt_value(rt)}
        if delete:
            entry_attrs["status"] = "deleted"
        return {
            "l3Inst": {"attributes": {"name": vrf}, "children": [
                {"rtctrlDom": {"attributes": {"name": vrf}, "children": [
                    {"rtctrlDomAf": {"attributes": {"type": self.af}, "children": [
                        {"rtctrlAfCtrl": {"attributes": {"type": self.af}, "children": [
                            {"rtctrlRttP": {"attributes": {"type": "import"}, "children": [
                                {"rtctrlRttEntry": {"attributes": entry_attrs}}
                            ]}}
                        ]}}
                    ]}}
                ]}}
            ]}
        }

    def _apply(self, vrfs, delete, action_name):
        children = [self._vrf_import_payload(v["name"], v["import_rt"], delete) for v in vrfs]
        payload = {"topSystem": {"children": children}}

        print("\n[>] Wysyłany ładunek JSON (POST {}/api/mo/sys.json):".format(self.base))
        print(json.dumps(payload, indent=2))

        url = "{}/api/mo/sys.json".format(self.base)
        resp = self.session.post(url, json=payload, timeout=20)
        if resp.status_code == 200:
            print("\n[+] {} - urządzenie zaakceptowało konfigurację (HTTP 200).".format(action_name))
        else:
            print("\n[!] Błąd (HTTP {}):\n{}".format(resp.status_code, resp.text[:500]))
        return resp.status_code == 200

    def enable_leaking(self, vrfs):
        for v in vrfs:
            print("    VRF {:<5} import RT {}  ({})".format(
                v["name"], v["import_rt"], rtt_value(v["import_rt"])))
        return self._apply(vrfs, delete=False, action_name="WŁĄCZONO przeciekanie")

    def disable_leaking(self, vrfs):
        for v in vrfs:
            print("    VRF {:<5} usuń import RT {}".format(v["name"], v["import_rt"]))
        return self._apply(vrfs, delete=True, action_name="WYŁĄCZONO przeciekanie")

    # --- odczyt stanu: GET listy importowanych RT dla każdego VRF ----------- #
    def status(self, vrfs):
        print("\n=== STAN PRZECIEKANIA TRAS ===")
        for v in vrfs:
            vrf = v["name"]
            dn = "sys/inst-{0}/dom-{0}/af-{1}/ctrl-{1}/rttp-import".format(vrf, self.af)
            url = "{}/api/mo/{}.json?rsp-subtree=children".format(self.base, dn)
            resp = self.session.get(url, timeout=15)
            imported = []
            if resp.status_code == 200:
                for item in resp.json().get("imdata", []):
                    rtp = item.get("rtctrlRttP", {})
                    for child in rtp.get("children", []):
                        rtt = child.get("rtctrlRttEntry", {}).get("attributes", {}).get("rtt")
                        if rtt:
                            imported.append(rtt)
            wanted = rtt_value(v["import_rt"])
            leaking = wanted in imported
            print("  VRF {:<5} import RT = {:<40} -> leaking {}".format(
                vrf, (", ".join(imported) or "(brak)"),
                "[WLACZONY]" if leaking else "[wylaczony]"))
        print("==============================\n")

    # --- pomocniczo: 'show ip route vrf ...' przez NX-API CLI -------------- #
    @staticmethod
    def _as_list(obj):
        """NX-API zwraca pojedynczy element jako dict, a wiele jako listę -
        normalizujemy zawsze do listy."""
        if obj is None:
            return []
        return obj if isinstance(obj, list) else [obj]

    def _print_route_table(self, body):
        """Ładnie formatuje strukturę 'show ip route vrf' do tabeli."""
        for vrf_row in self._as_list((body.get("TABLE_vrf") or {}).get("ROW_vrf")):
            vrf = vrf_row.get("vrf-name-out", "?")
            print("\n  Tablica routingu - VRF {}".format(vrf))
            print("  {:<18} {:<8} {:<20} {:<10} {:>6}".format(
                "Prefiks", "Proto", "Next-hop", "Iface", "Pr/Me"))
            print("  " + "-" * 66)
            rows = 0
            for af_row in self._as_list((vrf_row.get("TABLE_addrf") or {}).get("ROW_addrf")):
                for pfx in self._as_list((af_row.get("TABLE_prefix") or {}).get("ROW_prefix")):
                    prefix = pfx.get("ipprefix", "?")
                    paths = self._as_list((pfx.get("TABLE_path") or {}).get("ROW_path"))
                    for i, path in enumerate(paths):
                        proto = path.get("clientname", "")
                        nh = path.get("ipnexthop", "")
                        nh_vrf = path.get("nh-vrf") or path.get("ipnexthop-vrf")
                        if nh_vrf and nh_vrf != vrf:
                            nh = "{}%{}".format(nh, nh_vrf)
                        iface = path.get("ifname") or "-"
                        prme = "{}/{}".format(path.get("pref", ""), path.get("metric", ""))
                        # trasa z BGP w VRF = trasa, która "przeciekła" z drugiego VRF
                        flag = "  <- LEAKED" if proto == "bgp" else ""
                        print("  {:<18} {:<8} {:<20} {:<10} {:>6}{}".format(
                            prefix if i == 0 else "", proto, nh, iface, prme, flag))
                        rows += 1
            if rows == 0:
                print("  (brak tras)")
        print("  " + "-" * 66)

    def show_routes(self, command):
        url = "{}/ins".format(self.base)
        payload = {"ins_api": {"version": "1.0", "type": "cli_show", "chunk": "0",
                               "sid": "1", "input": command, "output_format": "json"}}
        try:
            resp = self.session.post(url, json=payload,
                                     auth=(self.username, self.password), timeout=20)
        except requests.exceptions.RequestException as exc:
            print("\n[!] Błąd połączenia: {}".format(exc))
            return

        print("\n===== {} =====".format(command))
        if resp.status_code != 200:
            print("HTTP {}: {}".format(resp.status_code, resp.text[:300]))
            return

        output = (resp.json().get("ins_api") or {}).get("outputs", {}).get("output", {})
        if isinstance(output, list):                       # gdyby było wiele wyjść
            output = output[0] if output else {}
        if output.get("code") not in ("200", 200, None):
            print("Urządzenie: {} (code {})".format(output.get("msg"), output.get("code")))
        body = output.get("body")
        if isinstance(body, dict) and "TABLE_vrf" in body:
            self._print_route_table(body)
        else:                                              # fallback: surowy JSON
            print(json.dumps(body, indent=2))


# --------------------------------------------------------------------------- #
#  Menu interaktywne (CLI)
# --------------------------------------------------------------------------- #
MENU = """
============================================================
   ROUTE LEAKING (MP-BGP) - sterowanie przez NX-API REST
   Nexus: {host}   VRF-y: {vrfs}
============================================================
  1) Pokaż stan przeciekania (GET)
  2) WŁĄCZ przeciekanie tras (RED <-> BLUE)
  3) WYŁĄCZ przeciekanie tras
  4) Pokaż tablicę routingu VRF RED   (show ip route vrf RED)
  5) Pokaż tablicę routingu VRF BLUE  (show ip route vrf BLUE)
  0) Wyjście
------------------------------------------------------------
Wybór: """


def interactive(client, vrfs):
    names = ", ".join(v["name"] for v in vrfs)
    while True:
        try:
            choice = input(MENU.format(host=client.host, vrfs=names)).strip()
        except (EOFError, KeyboardInterrupt):
            print("\nDo widzenia.")
            return
        if choice == "1":
            client.status(vrfs)
        elif choice == "2":
            client.enable_leaking(vrfs)
        elif choice == "3":
            client.disable_leaking(vrfs)
        elif choice == "4":
            client.show_routes("show ip route vrf RED")
        elif choice == "5":
            client.show_routes("show ip route vrf BLUE")
        elif choice == "0":
            print("Do widzenia.")
            return
        else:
            print("Nieznany wybór.")


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="Sterowanie route leakingiem MP-BGP na Nexus 9000v (NX-API REST).")
    ap.add_argument("--topology", default=DEFAULT_TOPOLOGY,
                    help="ścieżka do topology.yaml (domyślnie: %(default)s)")
    ap.add_argument("--host", help="adres mgmt Nexusa (nadpisuje topology.yaml)")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--enable", action="store_true", help="włącz przeciekanie i zakończ")
    g.add_argument("--disable", action="store_true", help="wyłącz przeciekanie i zakończ")
    g.add_argument("--status", action="store_true", help="pokaż stan i zakończ")
    args = ap.parse_args()

    params = load_params(args.topology)
    nx = params["nexus"]
    host = args.host or nx["host"]
    vrfs = params["vrfs"]

    client = NexusClient(host=host, username=nx["username"], password=nx["password"],
                         af=params.get("address_family", "ipv4-ucast"),
                         verify=nx.get("verify_tls", False))
    client.login()

    if args.enable:
        client.enable_leaking(vrfs)
    elif args.disable:
        client.disable_leaking(vrfs)
    elif args.status:
        client.status(vrfs)
    else:
        interactive(client, vrfs)


if __name__ == "__main__":
    main()
