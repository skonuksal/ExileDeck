<p align="center">
  <img src="docs/banner.jpg" alt="ExileDeck — Path of Exile 2 Price Checker & Overlay for Steam Deck" width="100%" />
</p>

<p align="center">
  <a href="https://github.com/skonuksal/ExileDeck/releases/latest"><img src="https://img.shields.io/github/v/release/skonuksal/ExileDeck?style=for-the-badge&color=64d5bd&labelColor=0c1720" alt="Latest Release" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/skonuksal/ExileDeck?style=for-the-badge&color=ffce6b&labelColor=0c1720" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/Steam%20Deck-Decky%20Loader-1a9fff?style=for-the-badge&labelColor=0c1720" alt="Steam Deck Decky Loader" />
</p>

Controller-native **Path of Exile 2** price checker & **PoE Overlay**-style Decky Loader plugin for **Steam Deck** (Gaming Mode).

<p align="center">
  <img src="docs/screenshot.png" alt="ExileDeck on Steam Deck" width="96%" />
</p>

---

## How to Install

Requires **Decky Loader** (and **DeckyHub** for easy install & updates).

1. Open **DeckyHub → Search & Install** and search for `skonuksal/ExileDeck`.
2. Install the latest release and confirm in Decky Loader.
3. *(Optional)* Track `skonuksal/ExileDeck` in DeckyHub for automatic updates.
4. Open **… → Decky → ExileDeck** and select your **League**.
5. In Steam Input for Path of Exile 2, bind a rear grip button (e.g. **`L4`**) to **`F9`** (and optionally **`R4`** to **`F10`** for Expedition Runeshape or the Waystone danger check).

*Beta versions*: track `skonuksal/ExileDeck` in DeckyHub and switch it to the prerelease channel. Betas are published as [pre-releases](https://github.com/skonuksal/ExileDeck/releases) in the same repository.

*Manual install*: download `ExileDeck-x.y.z.zip` from [Releases](https://github.com/skonuksal/ExileDeck/releases/latest) and install via Decky Loader's Developer menu.

---

## How to Use

### Price Check (`F9`)
Hover an item in Path of Exile 2 and press your **`F9`** grip button:
- **D-Pad Left / Right**: Switch between **Lowest Listings** and **Modifiers**.
- **A on a Listing**: Inspect that listed item's full mods & tiers.
- **A on a Modifier**: Toggle the modifier ON/OFF.
- **`−` / `+`**: Adjust a modifier's minimum roll.
- **Default minimum**: on rare and magic items the search starts at the lower end of each modifier's tier, e.g. `45(41-45)%` searches for 41 or higher, and fixed values are searched exactly. In wide tiers it never goes below 80% of the roll, e.g. `150(100-150)` searches for 120 or higher. Pseudo totals add up the lower ends of their sources; item properties use 80%. The `Roll` chip switches to a percentage of the roll instead. If the minimum is too strict, lower single modifiers with **`−`** and search again. To always start at 80%, turn off **… → Decky → ExileDeck → Edit price check settings → Start at tier minimum**.
- **Top Chips**: Quick-toggle `Auto`, `All Mods`, `Clear`, `Min %`, `Any Class / Exact Base`, `iLvl`, `Corrupted`, `Online / All`, then hit **Search**.
- **Pseudo & Item Properties**: resistance and attribute mods are combined into pseudo totals (e.g. *total Elemental Resistance*, *total Attributes*); the `Pseudo totals / Individual mods` chip switches back to the single mods. Armour, Evasion, Energy Shield and weapon DPS / pDPS / eDPS are offered as filters. `Quality: 20% potential` prices defences and physical DPS as if the item were 20% quality, and `Sockets: N potential` searches for the sockets the item can still get. Each row can be toggled and its minimum adjusted like a modifier.
- **B**: Close overlay and return straight to the game.
- **Uniques**: with advanced item info (hold the advanced-description key while copying), unique mods that can roll are shown with their range, e.g. `56% increased Energy Shield (50–70)`, and fixed rolls are hidden. The default minimum is the Min % of the roll's position inside its range, and **Auto** includes the notable variable rolls. Without advanced info the unique is searched by name as before.
- **Unidentified uniques**: the uniques that use this base are listed in the overlay; pick one with the controller to price it. If only one unique uses the base, it is picked automatically.
- **Block, Critical Hit Chance, Attacks per Second, Spirit, Runic Ward** are offered as property filters, in the same rows as Armour and DPS (off by default).
- **Likely price fixed**: a warning appears when most of the lowest listings are priced in unusual currencies. Listings from the same seller at the same price are merged into one row with a `×N` count.

*(Currency items show instant per-unit `poe.ninja` quotes. For a stack, the quote card also shows the value of the stack you hold (`Stack Size: x/y`) and of a full stack. Hotkey can be changed in ExileDeck settings.)*

### Expedition Runeshape or Waystone danger check (`F10`)
**`F10`** depends on what is on screen:
- **Runeshape reward list open**: same as before — scans the screen locally in memory (no Steam screenshots saved) and displays per-stack totals next to each row (**gold** = highest value).
- **Otherwise, hovering a Waystone**: copies the Waystone (like `F9`) and reads the tooltip on screen with local OCR. Dangerous mods are highlighted **in place** on the tooltip: **red** = deadly, **orange** = warning. No separate window. If a line can't be located, a compact red/orange list of the dangerous mods is drawn next to the tooltip.
- Press **`F10`** again to close it; it also hides by itself after about 12 seconds.
- Choose which mods count as dangerous in **… → Decky → ExileDeck → Edit Waystone danger mods** (all on by default).

### Gem Lookup
Open **… → Decky → ExileDeck → Gem lookup** to check any cut/uncut gem by level, quality, sockets, and corruption.

---

## Notes & Credits

- Not affiliated with or endorsed by Grinding Gear Games. No game memory reads, file edits, or login cookies.
- Adapted from [poe2-price-checker](https://github.com/IKrasnodymov/poe2-price-checker), [poe-deck](https://github.com/Stonkszilla/poe-deck), and [scalpel-expedition](https://github.com/portlek/scalpel-expedition/tree/799b0d733e335aa164439d16408e40e367c43e45). Pseudo totals, defence/DPS filters, potential quality/sockets, unique roll ranges, unidentified uniques, stack value, price-fix warning, seller grouping and the Waystone danger list follow the approach of [Exiled Exchange 2](https://github.com/Kvan7/Exiled-Exchange-2) (MIT), reimplemented for ExileDeck. Local OCR via `tesseract.js-core` (see `licenses/`).
