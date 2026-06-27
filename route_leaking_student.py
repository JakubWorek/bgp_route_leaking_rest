#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Autorzy: Jakub Worek, Dawid Zawiślak
"""
route_leaking_student.py  (ZADANIE SAMODZIELNE - punkt startowy)
================================================================

To jest GOTOWY, DZIAŁAJĄCY skrypt. Od razu po uruchomieniu potrafi włączać i
wyłączać przeciekanie tras dla VRF-ów zdefiniowanych w topology_student.yaml
(domyślnie RED i BLUE). Twoim zadaniem NIE jest naprawianie tego pliku, tylko
ROZBUDOWA laboratorium o trzeci VRF GREEN.

Co masz zrobić (szczegóły w students_lab.md, rozdział "Zadanie samodzielne"):
  1. W topology_student.yaml dołóż router R3 i VRF GREEN, a w linii PARAMS
     rozszerz import_rts do pełnej siatki (każdy VRF importuje RT dwóch pozostałych).
  2. (Opcjonalnie) w tym pliku dodaj pozycję menu do podglądu tras VRF GREEN -
     patrz znacznik "=== TU DODAJ (opcjonalnie) ===" w funkcji interactive().

Jak to działa: skrypt obsługuje pole "import_rts" (LISTA route-targetów na VRF),
więc po dopisaniu GREEN i rozszerzeniu list w PARAMS - zacznie konfigurować pełną
siatkę bez żadnych zmian w logice. To jest właśnie różnica względem bazowego
route_leaking.py, który obsługiwał tylko pojedynczy "import_rt".

Uruchomienie:
    pip install requests pyyaml
    python route_leaking_student.py --topology topology_student.yaml
    python route_leaking_student.py --topology topology_student.yaml --enable
    python route_leaking_student.py --topology topology_student.yaml --status
"""

import argparse
import json
import sys

try:
    import requests
    import urllib3
    import yaml
except ImportError as exc:
    sys.exit("Brak biblioteki: {}. Zainstaluj:  pip install requests pyyaml".format(exc.name))

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

DEFAULT_TOPOLOGY = "topology_student.yaml"


def load_params(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except FileNotFoundError:
        sys.exit("Nie znaleziono pliku '{}'.".format(path))
    notes = (data.get("lab") or {}).get("notes", "") or ""
    if "PARAMS:" in notes:
        blob = notes.split("PARAMS:", 1)[1]
        start, end = blob.find("{"), blob.rfind("}")
        if start != -1 and end != -1:
            try:
                return json.loads(blob[start:end + 1])
            except json.JSONDecodeError as exc:
                sys.exit("Nie udało się sparsować linii PARAMS: {}".format(exc))
    if data.get("lab_parameters"):
        return data["lab_parameters"]
    sys.exit("W pliku '{}' brak parametrów (oczekiwano 'PARAMS: {{...}}').".format(path))


def rtt_value(rt):
    """ '65000:2' -> 'route-target:as2-nn2:65000:2'  (format DME). """
    return "route-target:as2-nn2:{}".format(rt)


def vrf_import_rts(vrf):
    """LISTA route-targetów, które dany VRF ma importować.
    Obsługuje 'import_rts' (lista) oraz - zgodność wstecz - 'import_rt' (jedna wartość)."""
    if vrf.get("import_rts"):
        return list(vrf["import_rts"])
    if vrf.get("import_rt"):
        return [vrf["import_rt"]]
    return []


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

    def login(self):
        url = "{}/api/aaaLogin.json".format(self.base)
        payload = {"aaaUser": {"attributes": {"name": self.username, "pwd": self.password}}}
        try:
            resp = self.session.post(url, json=payload, timeout=15)
        except requests.exceptions.RequestException as exc:
            sys.exit("Nie można połączyć się z Nexusem ({}): {}".format(self.base, exc))
        if resp.status_code != 200:
            sys.exit("Logowanie nieudane (HTTP {}).".format(resp.status_code))
        print("[+] Zalogowano do Nexusa {} jako '{}'.".format(self.host, self.username))

    # Buduje obiekt DME dla jednego VRF z LISTĄ wpisów route-target import.
    def _vrf_import_payload(self, vrf, rts, delete=False):
        entries = []
        for rt in rts:
            attrs = {"rtt": rtt_value(rt)}
            if delete:
                attrs["status"] = "deleted"
            entries.append({"rtctrlRttEntry": {"attributes": attrs}})
        return {
            "l3Inst": {"attributes": {"name": vrf}, "children": [
                {"rtctrlDom": {"attributes": {"name": vrf}, "children": [
                    {"rtctrlDomAf": {"attributes": {"type": self.af}, "children": [
                        {"rtctrlAfCtrl": {"attributes": {"type": self.af}, "children": [
                            {"rtctrlRttP": {"attributes": {"type": "import"}, "children": entries}}
                        ]}}
                    ]}}
                ]}}
            ]}
        }

    def _apply(self, vrfs, delete, action_name):
        children = [self._vrf_import_payload(v["name"], vrf_import_rts(v), delete) for v in vrfs]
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
            print("    VRF {:<6} import RT: {}".format(v["name"], ", ".join(vrf_import_rts(v))))
        return self._apply(vrfs, delete=False, action_name="WŁĄCZONO przeciekanie")

    def disable_leaking(self, vrfs):
        for v in vrfs:
            print("    VRF {:<6} usuń import RT: {}".format(v["name"], ", ".join(vrf_import_rts(v))))
        return self._apply(vrfs, delete=True, action_name="WYŁĄCZONO przeciekanie")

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
            wanted = {rtt_value(rt) for rt in vrf_import_rts(v)}
            leaking = bool(wanted) and wanted.issubset(set(imported))
            print("  VRF {:<6} import RT = {:<46} -> leaking {}".format(
                vrf, (", ".join(imported) or "(brak)"),
                "[WLACZONY]" if leaking else "[wylaczony]"))
        print("==============================\n")

    # --- 'show ip route vrf ...' - gotowe, nie wymaga zmian ---------------- #
    @staticmethod
    def _as_list(obj):
        if obj is None:
            return []
        return obj if isinstance(obj, list) else [obj]

    def _print_route_table(self, body):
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
        if isinstance(output, list):
            output = output[0] if output else {}
        if output.get("code") not in ("200", 200, None):
            print("Urządzenie: {} (code {})".format(output.get("msg"), output.get("code")))
        body = output.get("body")
        if isinstance(body, dict) and "TABLE_vrf" in body:
            self._print_route_table(body)
        else:
            print(json.dumps(body, indent=2))


# --------------------------------------------------------------------------- #
#  Menu interaktywne (działa od razu dla RED/BLUE)
# --------------------------------------------------------------------------- #
def interactive(client, vrfs):
    names = ", ".join(v["name"] for v in vrfs)
    menu = (
        "\n============================================================\n"
        "   ROUTE LEAKING (MP-BGP) - ZADANIE STUDENCKIE\n"
        "   VRF-y: {}\n"
        "============================================================\n"
        "  1) Pokaż stan przeciekania (GET)\n"
        "  2) WŁĄCZ przeciekanie tras\n"
        "  3) WYŁĄCZ przeciekanie tras\n"
        "  4) Pokaż tablicę routingu VRF RED\n"
        "  5) Pokaż tablicę routingu VRF BLUE\n"
        "  0) Wyjście\n"
        "------------------------------------------------------------\n"
        "Wybór: "
    ).format(names)
    while True:
        try:
            choice = input(menu).strip()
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
        # === TU DODAJ (opcjonalnie) ===
        # Po dołożeniu VRF GREEN dodaj pozycję menu do podglądu jego tras, np.:
        #   1) dopisz w tekście menu wyżej linię: "  6) Pokaż tablicę routingu VRF GREEN\n"
        #   2) obsłuż wybór tutaj:
        #        elif choice == "6":
        #            client.show_routes("show ip route vrf GREEN")
        elif choice == "0":
            print("Do widzenia.")
            return
        else:
            print("Nieznany wybór.")


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="Route leaking MP-BGP - zadanie studenckie (NX-API REST).")
    ap.add_argument("--topology", default=DEFAULT_TOPOLOGY, help="ścieżka do topologii (domyślnie: %(default)s)")
    ap.add_argument("--host", help="adres mgmt Nexusa (nadpisuje topologię)")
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
