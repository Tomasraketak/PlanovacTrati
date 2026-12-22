# 🚄 Plánovač tratí

**Automatický návrh osy vysokorychlostní trati nad výškovým modelem terénu a mapou OpenStreetMap.**

## 🖥️ Zástupce s ikonou na ploše (Windows – 1 příkaz v `cmd`)

Otevřete **Příkazový řádek (`cmd`)** (klávesa `Win`, napište `cmd`, Enter) a vložte tento příkaz:

```bat
powershell -NoProfile -ExecutionPolicy Bypass -Command "iex ((irm 'https://raw.githubusercontent.com/Tomasraketak/PlanovacTrati/main/zastupce.ps1') -join [Environment]::NewLine)"
```

Na ploše se vytvoří **zástupce „Plánovač tratí“ s ikonou vlaku**. Kdykoli ho rozkliknete, program sám **stáhne nebo aktualizuje repozitář** na nejnovější verzi (při prvním spuštění si doinstaluje vše potřebné) a rovnou se **spustí** v prohlížeči.

---

Zadáte stanice, zastávky a průjezdní body (klikáním do mapy – **v ČR i ve všech sousedních zemích: Slovensko, Rakousko, Německo, Polsko** včetně přeshraničních tras), návrhovou rychlost, maximální sklon,
o kolik % smí být trať delší než vzdušná čára a co je pro vás důležité (málo tunelů a estakád, nebourat domy,
vyhnout se vesnicím bez zastávky…). Program sám vybere optimální metrickou projekci UTM (31N–35N), stáhne výškový model a mapová data, **najde optimální trasu**,
vloží oblouky, navrhne niveletu a spočítá:

- 🗺️ **interaktivní mapu** trasy obarvenou podle typu stavby (násyp, zářez, estakáda, most, tunel) s rychlým přepínáním na ČR, SK, AT, DE a PL,
- 🏗️ **statistiku staveb** – kolik a jak dlouhých tunelů, estakád a mostů, objemy zemních prací, demolice budov,
  křížení silnic a železnic, obce u trati, průchod chráněnými územími (česká i zahraniční klasifikace OSM),
- 💰 **orientační cenu** po položkách,
- ⏱️ **jízdní doby** a jízdní řád pro zvolený vlak (**RegioPanter, Railjet, ComfortJet, Pendolino ČD/PKP, ICE, TGV** nebo vlastní)
  s reálným zrychlením a brzděním, pobyt v zastávce 90 s, porovnání všech vlaků,
- 🛤️ **souběh se stávající tratí** (osa do ±4 m od koleje → −50 % ceny, bez penalizací a demolic) a **se silnicí**
  (do 10 m od okraje dálnice / silnice pro motorová vozidla / I. třídy → −25 %),
- 🚉 **linky**: zastávkový vlak, expres bez zastavení nebo rychlík jen ve vybraných stanicích – tabulka vlak × linka,
- 🏙️ **tunel pod městem místo obchvatu** – obě varianty se porovnají podle ceny **i jízdní doby** (500 mil. Kč / min, nastavitelné),
- 🚏 **malé zastávky** a **podzemní / vyvýšené stanice i zastávky** – u každé stanice či zastávky lze zvolit
  `auto`, `povrchová`, `podzemní` (s vlastní hloubkou 3–150 m pod terénem) nebo `vyvýšená` (na estakádě),
- ⚖️ **porovnání variant** – uložení více návrhů (např. povrchová vs. podzemní stanice, 200 vs. 320 km/h) se
  srovnávací tabulkou s rozdíly Δ, společnou mapou všech tras, překrytými podélnými profily, grafem cen a exportem HTML/CSV,
- 🎛️ samostatná karta **Koeficienty** se všemi cenami, váhami a penalizacemi + rychlé technické předvolby (VRT 320 / 200 / 160 / 120),
- ⚡ rastr **20 m**, optimalizovaný výpočet na **všech jádrech** (vč. paralelního stahování DEM/OSM a chytré rotace serverů Overpass),
- 🐢 **úseky se sníženou rychlostí** (max. 4 × 3 km, min. 120 km/h) tam, kde výrazně ušetří nebo zachrání domy,
- 📈 **podélný profil**, tabulka výškového umístění stanic a sklony,
- 📥 import bodů z **GPX / KML** a ⬇️ export do **HTML reportu, GeoJSON, KML (Google Earth), CSV (Excel)**.

![Výsledek](docs/img/vysledek.png)

> ⚠️ Jde o **koncepční studii** pro porovnání variant, ne o projektovou dokumentaci. Ceny jsou orientační.

---

## ⚡ Instalace, aktualizace a spuštění jedním příkazem

Otevřete **nový terminál**, vložte jediný příkaz a stiskněte Enter. Příkaz sám (jen to, co chybí) doinstaluje
Python a Git, stáhne program, nainstaluje knihovny, **při každém spuštění stáhne novou verzi** a otevře aplikaci
v prohlížeči (<http://localhost:8501>). Celý program se pak ovládá z okna prohlížeče.

### 🪟 Windows (PowerShell nebo cmd)

```bat
powershell -NoProfile -ExecutionPolicy Bypass -Command "iex ((irm 'https://raw.githubusercontent.com/Tomasraketak/PlanovacTrati/HEAD/start.ps1') -join [Environment]::NewLine)"
```

### 🐧 Linux / 🍎 macOS

```bash
curl -fsSL https://raw.githubusercontent.com/Tomasraketak/PlanovacTrati/HEAD/start.sh | bash
```

- Program se uloží do `%USERPROFILE%\PlanovacTrati` (Windows) / `~/PlanovacTrati`; ten samý příkaz ho příště
  **aktualizuje a spustí** (knihovny se přeinstalují jen tehdy, když se změnily – další starty jsou rychlé).
- **Spuštění bez aktualizace:** před příkaz nastavte `PLANOVAC_BEZ_AKTUALIZACE=1`
  (Windows: `set PLANOVAC_BEZ_AKTUALIZACE=1 &&` před `powershell …`; Linux/macOS: `PLANOVAC_BEZ_AKTUALIZACE=1 curl … | bash`),
  nebo dvojklik na `run.bat` / `./run.sh` ve složce programu.
- **Ovládání z GUI:** v levém panelu **⚙️ Aplikace** – kontrola a instalace aktualizací, restart, ukončení,
  smazání stažených dat, otevření složky výstupů. Po aktualizaci se aplikace sama restartuje.
- Co je potřeba: Windows 10/11 s `winget` (Python 3.12 a Git se doinstalují samy; bez nich se použije ZIP),
  Linux/macOS: Python 3.10+ a git (`sudo apt install python3 python3-venv git` / `brew install python git`).
- Ve složce programu jsou i `install.bat`, `run.bat`, `update.bat` (Linux/macOS `*.sh`) – jen volají `start.ps1` / `start.sh`.

<details>
<summary>Ruční instalace (bez skriptů)</summary>

```bat
git clone https://github.com/Tomasraketak/PlanovacTrati.git
cd PlanovacTrati
py -3 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m streamlit run app.py
```
</details>

---

## 🆕 Novinky v 2.1

- **Plynulejší trať bez propadů rychlosti u stanic** – opraven prudký oblouk (i pod 100 m poloměru), který vznikal
  hned vedle mezilehlé stanice po dlouhé rovině. Zbytečné oblouky se odebírají a menší oblouky smějí být jen u první
  a poslední stanice, kde vlak stejně teprve zrychluje.
- **Mnohem méně stahování** – data se berou jen pro území, kudy trasa smí vést; z výškového modelu jen potřebné bloky,
  z Overture Maps bez indexu celého světa (dříve stovky MB) a z Overpassu všechny vrstvy jedním dotazem.
- **Rychlejší výpočet** nákladové mapy; stejné varianty osy se nepočítají dvakrát.
- **Srozumitelná varování** – když jsou body moc blízko sebe, program řekne kde a na kolik musí vlak zpomalit.

## 🆕 Novinky v 2.0

- **Podzemní a vyvýšené stanice i zastávky s nastavitelnou hloubkou** – u každé stanice či zastávky lze v panelu
  vybraného bodu, v tabulce i v YAML (`umisteni: podzemní`, `hloubka_m: 25`) zadat hloubku pod terénem (3–150 m)
  nebo výšku nad terénem (estakáda). Hluboké stanice se vedou v raženém tunelu bez povrchových demolic, mělčí jako hloubené.
- **⚖️ Porovnání variant** – nová karta porovná libovolný počet spočítaných variant (rozdíly Δ ceny, délky,
  jízdní doby, tunelů a demolic, společná mapa, překryté podélné profily, graf cen, obnovení zadání jedním klikem a HTML/CSV export).
- **Rychlejší výpočty a stahování** – ~3× rychlejší výpočty (optimalizovaná niveleta DP, trakční simulace,
  prostorové indexy STRtree, sdílená paměť mezi procesy, znovupoužití vrstev nákladové mapy) a paralelní stahování
  DEM + OSM s chytrým obcházením přetížených serverů Overpass a atomickou cache.
- **Pohodlnější ovládání** – mapa zadání už při klikání neresetuje přiblížení/posun (tlačítko *🎯 Vycentrovat*),
  rychlé předvolby parametrů (VRT 320 / 200 / 160 / 120), rychlý start prázdného projektu a import tras z **GPX / KML**.

## 🆕 Novinky v 1.6

- **Limit rychlosti po úsecích** – v tabulce bodů lze ke každému bodu zadat max. rychlost úseku k dalšímu bodu; ovlivní
  jízdní dobu i nejmenší poloměr oblouků v úseku.
- **Vlak × auto** – porovnání jízdních dob vlaku a auta mezi stanicemi (Mapy.cz API s klíčem, jinak OSRM).

## 🩺 Když se něco pokazí (např. bílá obrazovka)

- Otevřete v levém panelu **⚙️ Aplikace → 🩺 Diagnostika** (pokud se aplikace načte): ukáže poslední chyby (včetně chyb
  prohlížeče) a umožní stáhnout `diagnostika.zip` k odeslání. Chyby se ukládají do `data/gui_chyby.log`.
- Při bílé obrazovce stiskněte **F5**; chyba bude v logu. Případně `F12` → záložka *Console* → zkopírujte červený text.
- **Program neinstalujte do složky synchronizované OneDrivem** (`Desktop`, `Dokumenty`): synchronizace zpomaluje
  `.venv` a `data/cache` a může soubory zamykat. Doporučeno `C:\PlanovacTrati` (to dělá `start.ps1` sám,
  výchozí složka `%USERPROFILE%\PlanovacTrati` je mimo OneDrive).

## 🧭 Jak se to používá

1. Začněte rovnou **klikáním do mapy** (prázdný projekt), nebo vlevo v **📁 Projekt** vyberte ukázku – `demo` (bez
   internetu, hotovo za pár sekund) či `priklad_jizni_cechy` (reálná data) – a klikněte **Načíst projekt**.
2. Na kartě **🗺️ Trasa a zastávky** zvolte režim a klikáním do mapy přidávejte **stanice** (vlak zastavuje, trať smí do města)
   a **průjezdní body** (trať jimi povede, vlak nezastaví) – program je sám zařadí do pořadí a pojmenuje
   a **průjezdní body** (trasa tudy musí vést). Body lze i vyhledat podle názvu nebo upravit v tabulce.
3. Vlevo nastavte **rychlost, max. sklon, max. prodloužení proti vzdušné čáře**, priority a ceny.
4. Klikněte **🚀 Navrhnout trať**. První výpočet v nové oblasti stahuje data (výškový model,
   OpenStreetMap) – obvykle do několika minut. Další výpočty už jedou z cache za desítky sekund.
5. Prohlédněte výsledky na kartách **Výsledek, Profil, Stavby, Rozpočet, Jízdní doby** a stáhněte **Export**.

![Zadání trasy](docs/img/zadani.png)

Podrobný návod: **[docs/NAVOD.md](docs/NAVOD.md)** (je i přímo v aplikaci na kartě ❓ Nápověda).

| | |
|---|---|
| ![Profil](docs/img/profil.png) | ![Stavby](docs/img/stavby.png) |
| ![Jízdní doby](docs/img/jizdni_doby.png) | |

### Hlavní nastavitelné parametry

| Parametr | Výchozí | Poznámka |
|---|---|---|
| Návrhová rychlost | 200 km/h | určuje min. poloměr oblouku R = 11,8·V²/(D+I) |
| Max. sklon | 25 ‰ | osobní VRT 25–35 ‰, smíšený provoz 12,5–18 ‰ |
| Max. prodloužení proti vzdušné čáře | 20 % | pro každý úsek mezi sousedními body |
| Priority | 1,0 | obce, domy, tunely/estakády, voda, chráněná území, délka |
| Penalizace demolice | +40 mil. Kč/dům | jen pro optimalizaci, do rozpočtu se nepočítá |
| Souběh | trať ±4 m −50 %, silnice 10 m −25 % | dálnice, silnice pro motorová vozidla, I. třída |
| Linky | zastávkový, expres, rychlík | stanice zastavení volitelné |
| Snížená rychlost | max. 4 úseky × 3 km, ≥ 120 km/h | použije se při úspoře ≥ 300 mil. Kč nebo ≥ 5 domech |
| Jednotkové ceny | ČR ~2025 | tunel 1,3 mld./km, estakáda 650 mil./km, … |
| Vlak | ICE 3 | na výběr RegioPanter, Railjet, ComfortJet, Pendolino, ICE 3, TGV, vlastní; pobyt 90 s |
| Rozlišení | 20 m | 100 m rychlý náhled / 20 m detail / 10–15 m jen s velkou RAM (≥ 32 GB) |
| Vlákna | všechna | koridory úseků i zkoušky úseků běží souběžně |
| Hodnota času | 500 mil. Kč/min | kolik se vyplatí za minutu jízdní doby (tunel × obchvat) |

## 💻 Příkazová řádka

```bat
planovac.bat run projekty\cb_jh_jihlava.yaml              :: spočítá a uloží výstupy do vystupy\
planovac.bat run projekty\demo.yaml -o vystupy\demo       :: vlastní výstupní složka
planovac.bat run projekty\cb_jh_jihlava.yaml --rozliseni 100
planovac.bat novy projekty\moje_trat.yaml                 :: šablona nového projektu
```
(Linux/macOS: `./planovac.sh run projekty/demo.yaml`.) Projekt je čitelný YAML soubor – lze ho upravit
i v Poznámkovém bloku:

```yaml
nazev: Moje trať
body:
- {nazev: Město A, lat: 49.00, lon: 14.50, typ: stanice, umisteni: podzemní, hloubka_m: 25}
- {nazev: Zastávka B, lat: 49.10, lon: 14.80, typ: zastávka}
- {nazev: Bod u řeky, lat: 49.20, lon: 15.00, typ: průjezdní bod}
- {nazev: Město C, lat: 49.40, lon: 15.60, typ: stanice}
navrh:
  rychlost_kmh: 200
  max_sklon_promile: 25
  max_prodlouzeni_pct: 20
vahy: {obce: 1.0, budovy: 1.0, teren: 1.0, voda: 1.0, chranena_uzemi: 1.0, delka: 1.0}
```

---

## 🔬 Jak to funguje

1. **Data** – výškový model Copernicus GLO-30 (AWS Open Data) a OpenStreetMap (Overpass API; při jeho výpadku záložně Overture Maps): zástavba, budovy,
   vody, silnice, železnice, chráněná území. Vše se ukládá do `data/cache/` po pevných dlaždicích (výškový model 1°, vrstvy OSM 0,5°, budovy 0,3°), takže jednou stažené území využije každý další výpočet i projekt a cache přežije i aktualizaci programu.
2. **Nákladová mapa** – každé buňce rastru se přiřadí „cena za metr trati“ podle zástavby, budov, členitosti terénu,
   vody a ochrany přírody (s vahami z GUI). Okolí stanic se nepenalizuje; kolem podzemních stanic se navíc vytváří bezdemoliční tunelová zóna.
3. **Koridor** – Dijkstrův algoritmus najde nejlevnější cestu v elipse povoleného prodloužení; pokud je trasa
   delší než limit, přitlačí se na délku (Lagrangeův multiplikátor).
4. **Oblouky** – lomená čára → přímé + kružnicové oblouky s R ≥ R_min, stanice na přímé.
5. **Niveleta** – dynamické programování najde globálně nejlevnější výškové vedení (násyp / zářez / estakáda /
   tunel / most) při dodržení max. sklonu a zadané hloubky podzemních či výšky vyvýšených stanic.
6. **Úseky se sníženou rychlostí** – kde osa s velkými oblouky nemůže sledovat koridor, zkusí se na max. 3 km
   menší oblouky (nižší rychlost); použijí se jen při výrazné úspoře nebo menším počtu demolic.
7. **Analýza** – klasifikace staveb, demolice, křížení, rozpočet, simulace jízdy vybraného vlaku i porovnání vlaků.

Podrobně: **[docs/ALGORITMUS.md](docs/ALGORITMUS.md)** · Upřesněné zadání a vývojové podmínky:
**[docs/ZADANI.md](docs/ZADANI.md)**

## 📂 Struktura projektu

```
app.py                 webové GUI (Streamlit)
planovac/              výpočetní jádro
  config.py            parametry projektu (YAML)
  dem.py, osm.py       stahování výškového modelu a OSM (paralelně + cache)
  costsurface.py       nákladová mapa
  corridor.py          hledání koridoru
  horizontal.py        přímé a oblouky
  vertical.py          niveleta (dynamické programování)
  structures.py        tunely, estakády, mosty, demolice, křížení
  costs.py             rozpočet
  traction.py          simulace jízdy, předvolby vlaků, jízdní doby
  omezeni.py           úseky se sníženou rychlostí
  report.py            mapa, grafy, HTML report, exporty
  varianty.py          snímky a interaktivní porovnání více variant
  pipeline.py, cli.py  orchestrace a příkazová řádka
projekty/              uložené projekty (YAML)
docs/                  dokumentace
tests/                 automatické testy (pytest)
start.ps1 / start.sh (instalace a spuštění), zastupce.ps1 / zastupce.bat + planovac.ico (zástupce na ploše),
install/run/update.bat|.sh, planovac.bat|.sh
```

## 🧪 Testy (pro vývojáře)

```bat
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```
Testy běží bez internetu na syntetickém terénu.

## ❓ Časté problémy

| Problém | Řešení |
|---|---|
| Výpočet na 20 m je pomalý / dochází paměť | Snižte rozlišení (50 m), nebo zmenšete *max. prodloužení*; 20 m potřebuje ~6 GB RAM, 10 m přes 25 GB. Počet vláken lze omezit v *Výpočet a data*. |
| `Python nebyl nalezen` | Nainstalujte Python z python.org a zaškrtněte *Add python.exe to PATH*, pak znovu vložte instalační příkaz. |
| Varování *Overpass API nedostupné* | Servery OSM bývají přetížené. V režimu *Zdroj dat = Automaticky* se data samy doplní z **Overture Maps**; pokud ani ten nejde, výpočet doběhne bez dané vrstvy – zopakujte ho později (stažená data zůstávají v cache). |
| Výpočet je pomalý | Zvolte rozlišení 100 m, vypněte *Stahovat budovy v celé oblasti*, nebo zmenšete *max. prodloužení* (menší oblast). |
| Málo paměti | Velké oblasti (stovky km) počítejte na 100 m. |
| Chci přesnější terén | Stáhněte DMR 5G (ČÚZK) jako GeoTIFF a zadejte cestu v *Výpočet a data → Vlastní DEM*. |
| Smazat stažená data | Smažte složku `data\cache`. |

## 📜 Licence a data

Kód: MIT. Data: Copernicus DEM GLO-30 © DLR e.V. 2010–2014 a © Airbus Defence and Space GmbH 2014–2018,
poskytnuto v rámci programu Copernicus; © přispěvatelé OpenStreetMap (ODbL); vyhledávání Nominatim.
