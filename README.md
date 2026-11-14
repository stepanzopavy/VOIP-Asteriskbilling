# T1 – Asterisk v Dockeru, registrace SIP telefonu, první hovor

## Cíl
Spustit SIP ústřednu (Asterisk 22) v kontejneru, zaregistrovat dva telefony a uskutečnit hovor.
Naučit se číst SIP signalizaci (`sngrep`, Wireshark).

```mermaid
graph LR
    SW["Softphone<br/>(Linphone/Zoiper)<br/>endpoint 1001"] <-->|SIP/RTP UDP| VM
    HW["HW telefon<br/>endpoint 1002"] <-->|SIP/RTP UDP| VM
    subgraph VM["VM 10.100.0.XX (ens160)"]
        D["Docker: asterisk<br/>network_mode: host"]
    end
```

## 1. Bootstrap (cca 5 min)
VM je v laboratoři EB211 (`10.100.0.41–55`), uživatel `student` má `sudo` bez hesla.
```bash
ssh student@10.100.0.XX          # tvoje VM
wget -qO setup.sh https://gitlab.vsb.cz/par0038/voip-lab/-/raw/main/setup.sh
sudo bash setup.sh
```

Skript nejprve zkontroluje, jestli na VM neběží **nativní (systémový) Asterisk** – některé VM ho mají
předinstalovaný jako službu, která by jinak blokovala port 5060 a kolidovala s Asteriskem v kontejneru.
Pokud ho najde, odinstaluje ho. Poté naklonuje repozitář do `/home/student/voip-lab` a spustí Asterisk
(`docker compose up -d --build` v `T1/`). Konfigurace je v `T1/etc/`.

Ověření:
```bash
docker ps
docker exec asterisk asterisk -rx "pjsip show endpoints"
docker exec asterisk asterisk -rx "dialplan show internal"
```

> 💡 Na VM je `docker compose` (s mezerou, plugin v2). `docker-compose` (s pomlčkou, v1) tu **není**.

## 2. Registrace telefonu (Linphone / HW telefon)

- **Username:** `1001` (druhý telefon `1002`)
- **Password:** `voip1001` (`voip1002`)
- **Domain / SIP server:** IP tvé VM (`ip -4 a show ens160`)
- **Transport:** UDP

V Linphone vypni ICE/STUN a IPv6 (Settings → Network).

Kontrola: `docker exec asterisk asterisk -rx "pjsip show contacts"` → stav `Avail`/`NonQual`.

## 3. Hovory
- **600** – echo test (slyšíš sám sebe, `#` ukončí)
- **1001 ↔ 1002** – hovor mezi telefony

Živý log: `docker logs -f asterisk` (Ctrl+C ukončí).

Živá konzole Asterisku (vidíš hovory v reálném čase):
```bash
docker exec -it asterisk asterisk -rvvvvv
```
Uvnitř `pjsip set logger on` zobrazí i kompletní SIP zprávy. Odpojení (`quit`/Ctrl+C) Asterisk nezastaví.

Rychlý živý pohled na SIP: `sngrep -d ens160 port 5060` (Enter = flow diagram, F2 = uložit, q = konec).

## 4. Zachycení a analýza ve Wiresharku

### 4.1 Zachycení na VM (tcpdump)
```bash
sudo tcpdump -i ens160 -n -w /home/student/t1_call.pcap 'port 5060 or udp portrange 10000-10100'
```
- `-i ens160` – síťové rozhraní VM
- `-n` – nepřekládat IP na hostname (rychlejší, žádné zbytečné DNS dotazy)
- `-w …` – zapisuj do souboru (binární pcap) místo výpisu na obrazovku
- filtr `port 5060 or udp portrange 10000-10100` – jen SIP signalizace a RTP/RTCP

Během záznamu: přepni telefon offline→online (REGISTER), zavolej **600**, ~10 s hovor, zavěs. Ukonči **Ctrl+C**
(vypíše `N packets captured`, `0 packets dropped by kernel`).

Kontrola:
```bash
ls -la /home/student/t1_call.pcap
tcpdump -n -r /home/student/t1_call.pcap | grep -c SIP
```

### 4.2 Kopírování na PC (scp)
Z **vlastního PC** (ne z VM), `4X` = číslo tvé VM:
```bash
scp student@10.100.0.XX:/home/student/t1_call.pcap .
```
Soubor se uloží do aktuálního adresáře (ve Windows PowerShellu typicky `C:\Users\<jméno>\`).

Pokud nejsi fyzicky v EB211 (mimo laboratoř, ale ve VŠB síti / VPN), jde to přes port-forward:
```bash
scp -P XX22 student@158.196.244.134:/home/student/t1_call.pcap .
```
kde `XX` jsou poslední dvě číslice tvé VM (např. VM `.41` → port `4122`).

Alternativa – **WinSCP**: protokol SFTP, Host `10.100.0.XX` (nebo `158.196.244.134` s portem `XX22` mimo laboratoř),
uživatel/heslo `student`/`student`.

### 4.3 Wireshark
- Filtr `sip` – signalizace; `sip || rtp` – všechno; `sip.CSeq.method == "INVITE"`.
- **Telephony → VoIP Calls** → vyber hovor → **Flow Sequence** (ladder diagram).
- **Telephony → RTP → RTP Streams** → Analyze (loss, jitter, delta) → Play Streams (přehraje hovor).
- **Telephony → SIP Flows** / **SIP Statistics** – počty zpráv podle metody/odpovědi.
- U REGISTER si všimni `WWW-Authenticate` (401) a `Authorization` (Digest).

Alternativa bez kopírování: `sngrep -I /home/student/t1_call.pcap` přímo na VM.

### 4.4 Otázky k záznamu

Průběh registrace, na který se ptá otázka 1:

```mermaid
sequenceDiagram
    participant C as SIP klient (1001)
    participant P as Asterisk (PBX)
    C->>P: REGISTER
    P-->>C: 401 Unauthorized (WWW-Authenticate)
    C->>P: REGISTER (Authorization)
    P-->>C: 200 OK (REGISTER)
```

1. Kolik zpráv tvoří úspěšnou registraci? Proč je první odpověď 401?
2. Který kodek se použil a proč ne opus? (→ `allow=` v `etc/pjsip.conf`)
3. Na jakém UDP portu teče RTP ze strany Asterisku a ze strany telefonu? Kde jsou tyto porty v SDP?
4. Proč při hovoru na 600 chybí 180 Ringing? Porovnej s hovorem 1001 ↔ 1002.
5. Která zpráva ukončuje hovor a kdo ji poslal?
6. Co znamená `rport` / `received` ve Via hlavičce odpovědi?

## 5. Úkoly
Konfigurační soubory upravuješ na VM v `/home/student/voip-lab/T1/etc/` (`nano pjsip.conf`).

1. Přidej endpoint **1003** do `etc/pjsip.conf` (podle vzoru 1001) a zaregistruj třetí telefon.
2. Přidej do `etc/extensions.conf` klapku **601**, která přehraje `hello-world` a zavěsí.
3. Aplikuj změny: `docker exec asterisk asterisk -rx "core reload"` a ověř funkčnost.
4. Zachyť hovor **1001 ↔ 1002** postupem ze sekce 4, otevři ho ve Wiresharku a odpověz na otázky 4.4.

## Poznámky
- Po restartu kontejneru (`cd /home/student/voip-lab/T1 && docker compose restart`) se telefon musí znovu
  zaregistrovat – chvíli počkej nebo přepni účet offline/online.
- Konfigurace je v `etc/` a mountuje se do `/etc/asterisk` v kontejneru – edituj soubory na VM (`nano`),
  ne v kontejneru.
- HW telefon si nastavení (SIP server, účet) pamatuje i po vypnutí – pokud sedíš u telefonu, který už byl
  na této VM dřív nastaven, může se zaregistrovat automaticky. Vždy si to ověř (`pjsip show contacts`),
  neber to jako samozřejmost.
- `.pcap` soubory jsou v `.gitignore` – do repozitáře se necommitují.