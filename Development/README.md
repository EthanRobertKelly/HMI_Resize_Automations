# PanelView HMI Maintenance Tool

A three-tab desktop utility for maintaining FactoryTalk ME HMI programs across
10" and 12" PanelView terminals at Watsonville Produce.

---

## Folder Structure

```
moss-landing/
├── Automations/
│   ├── pv_updater.py              ← Source / run directly with Python
│   ├── pv_updater.exe             ← Compiled executable (distribute this)
│   ├── config.json                ← Auto-generated on first save (terminal IPs, MER paths)
│   ├── requirements.txt
│   ├── Needs to be updated PV/    ← 10" PanelView XML exports (800×600)
│   ├── Updated PV/                ← 12" PanelView XML exports (1280×800)
│   └── Output - Updated 10in PV/ ← All tool output lands here (created automatically)
└── Updated HMI Programs/          ← Compiled .mer files for deployment
```

> **Source files are never modified.** All output is written to `Output - Updated 10in PV/`.

---

## Features

### Tab 1 — Content Sync
Port text labels and PLC tag bindings from the 12" program to the 10" program.

1. Screens with differences appear in the left panel with a count
2. Click a screen to load its diff table
3. Filter by **Tag** (PLC bindings) or **Text** (captions)
4. Check the rows you want to apply, then click **Apply This File**
5. **Apply ALL Files** processes every screen at once (auto-selects all diffs)

**What gets compared:**
- `caption` — display text on labels, buttons, indicators
- `expression` — PLC tag bindings on `<connection>` elements

**What is intentionally skipped (geometry):**
- `height`, `width`, `left`, `top`, `fontSize`, `charHeight`, `charWidth`
- `borderWidth`, `lineWidth`, `gradientStop`

---

### Tab 2 — Screen Editor

#### Background Color
Apply a new background color to any selection of 10" screens.

1. Check the screens to update
2. Click **Pick Color** to choose a hex color
3. Click **Apply to Selected** — updated XMLs are written to the Output folder

#### Screen Rename
Rename screens and automatically update all cross-references (`gotoButton` links).

1. Double-click the **New Name** cell for any screen and type the new name
2. Leave blank to skip that screen
3. Click **Apply Renames** — all 10" XMLs are copied to Output, files are renamed,
   and every `display="OldName"` reference is updated across the entire project

---

### Tab 3 — Deploy
Push compiled `.mer` files directly to PanelView terminals via ME Transfer Utility.

#### Setup (one-time)
1. Add terminal IPs and labels for each 10" and 12" panel using **+ Add**
2. Click **💾 Save** — configuration persists to `config.json`
3. Verify the **ME Transfer Utility Path** points to `METU_LNG.exe` on this machine

#### Deploying
1. Click **↺ Refresh MER List** to scan `../Updated HMI Programs/` for `.mer` files
2. Select the correct `.mer` for the 10" group and the 12" group
3. Click **Deploy to All 10" Terminals**, **Deploy to All 12" Terminals**, or **Deploy to ALL**
4. Watch the Deploy Log for per-terminal status

> **Requires:** FactoryTalk View ME or the standalone ME Transfer Utility installed
> on the machine running this tool.

> **METU Calibration Note:** The automated UI interaction with `METU_LNG.exe` uses
> `pywinauto` and may need adjustment if your Transfer Utility version differs.
> Use Windows Inspect or Spy++ to verify control names if automation fails, then
> update the `deploy_mer()` function in `pv_updater.py`.

---

## Running from Source

```bash
pip install -r requirements.txt
python pv_updater.py
```

Requires Python 3.7+ and tkinter (included with standard Python on Windows).

---

## Building the Executable

```bash
pip install pyinstaller
pyinstaller --onefile --windowed --name "PV Maintenance Tool" pv_updater.py
```

The compiled `.exe` will appear in the `dist/` folder. Copy it into the
`Automations/` directory alongside the XML folders and `config.json`.

```
dist/
└── PV Maintenance Tool.exe   ← copy this to Automations/
```

> `config.json` is generated next to the `.exe` on first save. The tool expects
> `../Updated HMI Programs/` relative to its own location for `.mer` files.

---

## Notes

- Output XML may have slightly different whitespace than originals (functionally identical)
- Backup originals before running if concerned
- Files that exist only in the 10" folder are copied to Output unchanged (pass-through)
- The `config.json` file stores terminal IPs and MER selections — keep it with the `.exe`
