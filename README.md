# Asterisk VoIP Billing System

Hybridní real-time účtovací systém (**Prepaid** kreditní účty + **Postpaid** fakturace) integrovaný s open-source telefonní ústřednou **Asterisk PBX (22.5.2)**. Systém zajišťuje autorizaci hovorů před jejich sestavením, kontrolu přístupu k prémiovým linkám, automatické odpojení hovoru ze strany ústředny (`SIP BYE`) při vyčerpání kreditu a generování fakturačních podkladů.

---

## Hlavní funkce

* **Správa zákaznických účtů (`3001–4999`):**
  * **Prepaid (Kredit):** Okamžité dobíjení zůstatku přes webové rozhraní/API, výpočet maximální povolené délky hovoru v reálném čase a vynucené ukončení hovoru ústřednou po vyčerpání kreditu.
  * **Postpaid (Faktura):** Průběžná evidence hovorů a generování souhrnných faktur za zvolené období (pouze z dosud nevyfakturovaných hovorů).
* **Tarifikace a prémiové linky:**
  * Nastavitelné minutové sazby s přesností na 4 desetinná místa (např. standardní linky `1.0000 Kč/min`, `2.0000 Kč/min`, prémiová linka `6001` za `100.0000 Kč/min`).
  * Ochrana proti neoprávněnému volání na prémiové destinace podle oprávnění konkrétního účtu (`premium_allowed`).
* **Real-time integrace s Asterisk Dialplanem:**
  * Komunikace přes lehké HTTP REST API (FastAPI) bez nutnosti kompilace externích C modulů.
  * Deterministické ukončení hovoru pomocí parametru `L(ms)` v aplikaci `Dial()`.
* **Webová administrace:**
  * Přehled zůstatků, historie posledních hovorů (CDR), správa tarifů a správa faktur na jednom místě.

---

## Architektura systému

Systém je rozdělen do tří logických vrstev běžících na serveru `10.10.0.60`:

| Komponenta | Technologie | Port / Rozhraní | Popis |
| :--- | :--- | :--- | :--- |
| **VoIP Ústředna** | Asterisk PBX 22.5.2 (PJSIP) | `10.10.0.60:5060` (UDP) | Registrace SIP klientů, směrování hovorů, vynucení časového limitu a odeslání `SIP BYE`. |
| **Billing Backend & UI** | Python 3, FastAPI, Uvicorn, SQLite | `10.10.0.60:8000` (HTTP) | Autorizace hovorů, výpočet ceny, odečet kreditu, správa účtů a webové rozhraní. |
| **SIP Klienti** | Linphone (Desktop / iOS) | LAN / VPN (`10.8.0.0/24`) | Koncoví účastníci v rozsahu `3001–4999`. |

### Životní cyklus hovoru (Prepaid)
1. **Autorizace (`INVITE`):** Účastník (např. `3001`) vytáčí cílové číslo (`4001`). Asterisk zavolá endpoint `/api/authorize`.
2. **Výpočet limitu:** Backend ověří aktivitu účtu, oprávnění k destinaci a vypočítá maximální délku hovoru v sekundách:
   $$T_{\max} = \left\lfloor \frac{\text{Kredit}}{\text{Sazba za minutu}} \times 60 \right\rfloor$$
3. **Spojení a přenos hlasu:** Asterisk sestaví hovor (`200 OK` / `ACK`, kodek `PCMA/8000`) s nastaveným časovým stropem $T_{\max}$.
4. **Ukončení a zaúčtování (`BYE`):** Při vyčerpání kreditu (např. po `60 s` při kreditu `2.00 Kč` a sazbě `2.00 Kč/min`) pošle Asterisk zprávu `BYE` oběma stranám a v bloku `h` odešle skutečnou délku hovoru na `/api/cdr`.

---

## Struktura repozitáře

```text
├── app/                    # Zdrojové kódy FastAPI backendu a webového rozhraní
│   ├── main.py             # Hlavní vstupní bod aplikace, API endpointy
│   ├── models.py           # Databázové modely (Accounts, Rates, Calls, Invoices)
│   └── templates/          # HTML šablony pro webovou administraci
├── asterisk/               # Ukázkové konfigurační soubory pro Asterisk
│   ├── extensions.conf     # Dialplan s integrací billingu
│   └── pjsip.conf          # Konfigurace SIP endpointů (3001–4999)
├── docs/                   # Projektová dokumentace, PCAP záznamy a snímky obrazovky
│   ├── index.html          # Kompletní projektová dokumentace
│   └── *.png               # Důkazové snímky (Git historie, Wireshark SIP/RTP)
├── requirements.txt        # Python závislosti
└── README.md               # Tento soubor
```

---

## Instalace a spuštění

### 1. Požadavky
* Linux server (Debian/Ubuntu) s nainstalovaným **Asterisk 22+** (`res_pjsip`, `func_curl`, `func_math`)
* **Python 3.10+**

### 2. Spuštění Billing Backendu
```bash
# Klonování repozitáře
git clone https://github.com/vas-ucet/asterisk-billing-system.git
cd asterisk-billing-system

# Vytvoření virtuálního prostředí a instalace závislostí
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Spuštění Uvicorn serveru
uvicorn app.main:app --host 0.0.0.0 --port 8000
```
Webové rozhraní je následně dostupné na adrese `http://10.10.0.60:8000`.

### 3. Konfigurace Asterisku (`/etc/asterisk/extensions.conf`)
Do kontextu pro odchozí hovory přidejte volání billing API:

```ini
[from-internal]
exten => _XXXX,1,NoOp(Odchozi hovor z ${CALLERID(num)} na ${EXTEN})
 same => n,Set(BILLING_RES=${CURL(http://127.0.0.1:8000/api/authorize?src=${CALLERID(num)}&dst=${EXTEN}&callid=${UNIQUEID})})
 same => n,GotoIf($["${BILLING_RES}" = "DENY"]?reject,1)
 same => n,Set(MAX_SEC=${BILLING_RES})
 same => n,Dial(PJSIP/${EXTEN},30,L(${MATH(${MAX_SEC}*1000,int)}))
 same => n,Hangup()

exten => reject,1,Playback(ss-noservice)
 same => n,Hangup()

exten => h,1,NoOp(Zapis CDR - delka hovoru ${ANSWEREDTIME}s)
 same => n,Set(POST_RES=${CURL(http://127.0.0.1:8000/api/cdr,callid=${UNIQUEID}&src=${CALLERID(num)}&dst=${EXTEN}&duration=${ANSWEREDTIME})})
```
Po úpravě načtěte dialplan v konzoli Asterisku příkazem `dialplan reload`.

---

## Ověření a testovací scénáře

* **Test vyčerpání kreditu:** Účet `3001` dobit na `2.00 Kč` (`POST /web/accounts/1/topup`), následné volání na `4001` (sazba `2.0000 Kč/min`). Ověřeno pomocí zachycení provozu ve Wiresharku (`pcap_ukocenihovoru_zustredny.png`), že přesně po `60 s` RTP přenosu ústředna sama odesílá `SIP BYE` oběma klientům.
* **Test prémiové linky:** Volání na číslo `6001` (`100.0000 Kč/min`) z účtu bez příznaku `premium_allowed` je okamžitě zamítnuto před sestavením hovoru.
* **Test fakturace:** Hovory z fakturačních účtů (`4001`, `4002`, `4005`) se korektně propisují do generovaných faktur za zvolené období.

---

## Dokumentace a podklady
Kompletní dokumentace projektu včetně síťové analýzy a důkazového balíčku je dostupná v souboru [`docs/index.html`](docs/index.html).

další zdroje:
https://gitlab.vsb.cz/par0038/ a využívání AI ve smyslu TUO_LEG_24_002 verze: C