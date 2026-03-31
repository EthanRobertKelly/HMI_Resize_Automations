#!/usr/bin/env python3
"""
PanelView HMI Maintenance Tool

Three-tab utility for maintaining FactoryTalk ME HMI programs across
10" and 12" PanelView terminals at Watsonville Produce.

  Tab 1 — Content Sync:  Port text labels and PLC tag bindings from 12" to 10" XML exports.
  Tab 2 — Screen Editor: Edit background colors and rename screens with cross-reference updates.
  Tab 3 — Deploy:        Push compiled .mer files to PanelView terminals via ME Transfer Utility.

Output is always written to 'Output - Updated 10in PV/' — source files are never modified.
"""

import json
import shutil
import sys
import threading
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk, messagebox, colorchooser, scrolledtext, filedialog

try:
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()   # fallback for older Windows
    except Exception:
        pass

try:
    from pywinauto import Application as WinApp
    PYWINAUTO_AVAILABLE = True
except ImportError:
    PYWINAUTO_AVAILABLE = False

try:
    import sv_ttk
    SV_TTK_AVAILABLE = True
except ImportError:
    SV_TTK_AVAILABLE = False

ET.register_namespace("xsi", "http://www.w3.org/2001/XMLSchema-instance")

# ── Paths ──────────────────────────────────────────────────────────────────────
# When frozen by PyInstaller (--onefile), __file__ is inside a temp extraction
# folder. Use the exe's actual location instead so it finds the data folders.
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).parent
else:
    BASE_DIR = Path(__file__).parent
DIR_10IN      = BASE_DIR / "Needs to be updated PV"
DIR_12IN      = BASE_DIR / "Updated PV"
OUTPUT_DIR    = BASE_DIR / "Output - Updated 10in PV"
MER_DIR       = BASE_DIR.parent / "Updated HMI Programs"
CONFIG_PATH   = BASE_DIR / "config.json"
BATCH_GLOBAL  = DIR_10IN / "BatchImport_Global_WPI_v11_10in.xml"
BATCH_NORMAL  = DIR_10IN / "BatchImport_WPI_v11_10in.xml"

METU_DEFAULT = (
    r"C:\Program Files (x86)\Rockwell Software"
    r"\FactoryTalk View\ME\TransferUtility\METU_LNG.exe"
)

CHECK   = "☑"
UNCHECK = "☐"


# ── Config ────────────────────────────────────────────────────────────────────
DEFAULT_CONFIG = {
    "terminals_10in": [],   # [{"ip": "...", "label": "..."}]
    "terminals_12in": [],
    "metu_path": METU_DEFAULT,
    "mer_10in": "",
    "mer_12in": "",
}

def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH) as f:
                cfg = json.load(f)
            # Fill any missing keys from defaults
            for k, v in DEFAULT_CONFIG.items():
                cfg.setdefault(k, v)
            return cfg
        except Exception:
            pass
    return dict(DEFAULT_CONFIG)

def save_config(cfg: dict):
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


# ── Content diff — what to compare ───────────────────────────────────────────
def _should_compare(attr: str, val_10: str, val_12: str) -> bool:
    if attr == "expression":
        return "{" in val_10 or "{" in val_12
    if attr == "caption":
        return bool(val_10.strip()) or bool(val_12.strip())
    return False


# ── Data model ────────────────────────────────────────────────────────────────
@dataclass
class DiffItem:
    file_name: str
    elem_name: str
    elem_tag:  str
    state_id:  str
    attr:      str
    val_10:    str
    val_12:    str
    apply:     bool = False
    _node:     object = field(default=None, repr=False)

    @property
    def category(self) -> str:
        return "Tag" if self.attr == "expression" else "Text"

    @property
    def display_location(self) -> str:
        parts = [self.elem_name]
        if self.state_id:
            parts.append(f"[{self.state_id}]")
        return " › ".join(parts)


# ── XML comparison ────────────────────────────────────────────────────────────
def _name_index(root: ET.Element) -> Dict[str, ET.Element]:
    return {e.get("name"): e for e in root.iter() if e.get("name")}


def _child_pairs(p10: ET.Element,
                 p12: ET.Element) -> List[Tuple[ET.Element, ET.Element]]:
    g10: Dict[str, List[ET.Element]] = defaultdict(list)
    g12: Dict[str, List[ET.Element]] = defaultdict(list)
    for c in p10: g10[c.tag].append(c)
    for c in p12: g12[c.tag].append(c)

    pairs: List[Tuple[ET.Element, ET.Element]] = []
    for tag in set(g10) | set(g12):
        l10, l12 = g10[tag], g12[tag]
        if tag == "state":
            d10 = {e.get("stateId", ""): e for e in l10}
            d12 = {e.get("stateId", ""): e for e in l12}
            for sid in set(d10) & set(d12):
                pairs.append((d10[sid], d12[sid]))
        elif tag == "connection":
            d10 = {e.get("name", ""): e for e in l10}
            d12 = {e.get("name", ""): e for e in l12}
            for n in set(d10) & set(d12):
                pairs.append((d10[n], d12[n]))
        else:
            pairs.extend(zip(l10, l12))
    return pairs


def _diff_elem(e10: ET.Element, e12: ET.Element,
               fname: str, elem_name: str,
               state_id: str = "", depth: int = 0) -> List[DiffItem]:
    if depth > 7:
        return []
    cur_state = e10.get("stateId", state_id) if e10.tag == "state" else state_id
    diffs: List[DiffItem] = []
    a10, a12 = e10.attrib, e12.attrib
    for attr in ("expression", "caption"):
        v10 = a10.get(attr, "")
        v12 = a12.get(attr, "")
        if v10 != v12 and _should_compare(attr, v10, v12):
            diffs.append(DiffItem(
                file_name=fname, elem_name=elem_name, elem_tag=e10.tag,
                state_id=cur_state, attr=attr, val_10=v10, val_12=v12,
                _node=e10,
            ))
    for c10, c12 in _child_pairs(e10, e12):
        diffs.extend(_diff_elem(c10, c12, fname, elem_name, cur_state, depth + 1))
    return diffs


# ── File session (content sync) ───────────────────────────────────────────────
class FileSession:
    def __init__(self, path_10: Path, path_12: Path):
        self.path_10 = path_10
        self.path_12 = path_12
        self.diffs: List[DiffItem] = []
        self._tree_10: Optional[ET.ElementTree] = None
        self._loaded = False

    def load(self):
        if self._loaded:
            return
        self._loaded = True
        try:
            self._tree_10 = ET.parse(self.path_10)
            tree_12       = ET.parse(self.path_12)
        except Exception as exc:
            print(f"Parse error ({self.path_10.name}): {exc}")
            return
        idx_10 = _name_index(self._tree_10.getroot())
        idx_12 = _name_index(tree_12.getroot())
        for name in sorted(set(idx_10) & set(idx_12)):
            e10, e12 = idx_10[name], idx_12[name]
            if e10.tag == e12.tag:
                self.diffs.extend(_diff_elem(e10, e12, self.path_10.name, name))

    def apply_selected(self) -> int:
        selected = [d for d in self.diffs if d.apply]
        if not selected or not self._tree_10:
            return 0
        for diff in selected:
            diff._node.set(diff.attr, diff.val_12)
            diff.val_10 = diff.val_12
            diff.apply  = False
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        out_path = OUTPUT_DIR / self.path_10.name
        ET.indent(self._tree_10.getroot(), space="    ")
        self._tree_10.write(str(out_path), encoding="UTF-8", xml_declaration=True)
        return len(selected)


# ── Screen Editor — background color ─────────────────────────────────────────
def get_screen_backcolor(path: Path) -> str:
    try:
        ds = ET.parse(path).getroot().find("displaySettings")
        if ds is not None:
            return ds.get("backColor", "#E0E0E0")
    except Exception:
        pass
    return "#E0E0E0"


def apply_backcolor(filenames: List[str], new_color: str) -> int:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    count = 0
    for fname in filenames:
        src = DIR_10IN / fname
        if not src.exists():
            continue
        try:
            tree = ET.parse(src)
            root = tree.getroot()
            ds = root.find("displaySettings")
            if ds is not None:
                ds.set("backColor", new_color)
                ET.indent(root, space="    ")
                tree.write(str(OUTPUT_DIR / fname), encoding="UTF-8", xml_declaration=True)
                count += 1
        except Exception as e:
            print(f"Error processing {fname}: {e}")
    return count


# ── Screen Editor — rename ────────────────────────────────────────────────────
def count_display_references(old_name: str) -> int:
    count = 0
    for f in DIR_10IN.iterdir():
        if f.suffix.lower() != ".xml":
            continue
        try:
            for elem in ET.parse(f).getroot().iter():
                if elem.get("display") == old_name:
                    count += 1
        except Exception:
            pass
    return count


def apply_renames(rename_map: Dict[str, str]) -> Tuple[int, int]:
    """
    Apply multiple renames at once. rename_map = {old_name: new_name}.
    Copies all 10in XMLs to OUTPUT_DIR, renames files, updates all references.
    Returns (files_renamed, refs_updated).
    """
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # Copy all 10in XML files to OUTPUT_DIR
    for f in DIR_10IN.iterdir():
        if f.suffix.lower() == ".xml":
            shutil.copy2(f, OUTPUT_DIR / f.name)

    files_renamed = 0
    for old_name, new_name in rename_map.items():
        old_path = OUTPUT_DIR / f"{old_name}.xml"
        new_path = OUTPUT_DIR / f"{new_name}.xml"
        if old_path.exists() and not new_path.exists():
            old_path.rename(new_path)
            files_renamed += 1

    # Update all cross-references in OUTPUT_DIR
    refs_updated = 0
    for f in OUTPUT_DIR.iterdir():
        if f.suffix.lower() != ".xml":
            continue
        try:
            tree = ET.parse(f)
            changed = False
            for elem in tree.getroot().iter():
                disp = elem.get("display")
                if disp and disp in rename_map:
                    elem.set("display", rename_map[disp])
                    changed = True
                    refs_updated += 1
            if changed:
                ET.indent(tree.getroot(), space="    ")
                tree.write(str(f), encoding="UTF-8", xml_declaration=True)
        except Exception as e:
            print(f"Error updating refs in {f.name}: {e}")

    return files_renamed, refs_updated


# ── Batch import generation ───────────────────────────────────────────────────
import re as _re

def _parse_batch_import(path: Path) -> List[str]:
    """Read a UTF-16 batch import XML and return ordered list of importFile values."""
    if not path.exists():
        return []
    try:
        content = path.read_text(encoding="utf-16")
        return _re.findall(r'importFile="([^"]+)"', content)
    except Exception:
        return []


def generate_batch_imports() -> Tuple[int, int]:
    """
    Scan OUTPUT_DIR for XML files and write two filtered batch import files:
      - BatchImport_Global_WPI_v11_10in.xml  (global screens)
      - BatchImport_WPI_v11_10in.xml         (non-global screens)
    Only screens present in OUTPUT_DIR are included.
    Returns (global_count, normal_count).
    """
    if not OUTPUT_DIR.exists():
        return 0, 0

    output_files = {
        f.name for f in OUTPUT_DIR.iterdir()
        if f.suffix.lower() == ".xml" and not f.name.startswith("BatchImport")
    }

    global_screens = _parse_batch_import(BATCH_GLOBAL)
    normal_screens = _parse_batch_import(BATCH_NORMAL)

    # Preserve original ordering, filter to what's in OUTPUT_DIR
    out_global = [f for f in global_screens if f in output_files]
    out_normal = [f for f in normal_screens if f in output_files]

    def _write(screens: List[str], out_path: Path):
        lines = ["<gfxImport>"]
        for fname in screens:
            lines.append(f'    <import importFile="{fname}"/>')
        lines.append("</gfxImport>")
        out_path.write_text("\n".join(lines), encoding="utf-16")

    if out_global:
        _write(out_global, OUTPUT_DIR / BATCH_GLOBAL.name)
    if out_normal:
        _write(out_normal, OUTPUT_DIR / BATCH_NORMAL.name)

    return len(out_global), len(out_normal)


# ── Deploy — MER file scanning ────────────────────────────────────────────────
def scan_mer_files() -> List[str]:
    if not MER_DIR.exists():
        return []
    return sorted(f.name for f in MER_DIR.iterdir() if f.suffix.lower() == ".mer")


# ── Deploy — METU automation ──────────────────────────────────────────────────
def deploy_mer(mer_path: str, terminal_ip: str, metu_path: str,
               log_fn) -> bool:
    """
    Launch ME Transfer Utility and automate a MER download to a terminal.

    NOTE: The pywinauto UI interactions below are based on the known METU
    interface structure. If METU_LNG.exe changes version or layout, use
    pywinauto's inspect tool (or Spy++) to re-identify control names/types
    and update accordingly.
    """
    if not PYWINAUTO_AVAILABLE:
        log_fn("  ERROR: pywinauto not installed — run: pip install pywinauto")
        return False

    if not Path(metu_path).exists():
        log_fn(f"  ERROR: METU not found at:\n    {metu_path}")
        log_fn("  Update the METU path in Deploy → Settings.")
        return False

    try:
        log_fn(f"  Launching ME Transfer Utility...")
        app = WinApp(backend="uia").start(f'"{metu_path}"', wait_for_idle=False)

        # Wait for the main Transfer Utility window
        main_win = app.window(title_re=".*Transfer.*")
        main_win.wait("ready", timeout=20)
        log_fn(f"  Transfer Utility ready.")

        # ── Set source MER file ──────────────────────────────────────────────
        # CALIBRATION NEEDED: verify control name with inspect tool
        try:
            src_field = main_win.child_window(auto_id="txtSource")
            src_field.set_edit_text(mer_path)
        except Exception:
            # Fallback: try by control type
            src_field = main_win.Edit
            src_field.set_edit_text(mer_path)

        # ── Set destination terminal IP ──────────────────────────────────────
        # CALIBRATION NEEDED: verify control name with inspect tool
        try:
            dst_field = main_win.child_window(auto_id="txtDestination")
            dst_field.set_edit_text(terminal_ip)
        except Exception:
            log_fn(f"  WARNING: Could not set destination automatically.")
            log_fn(f"  Manually enter IP {terminal_ip} and click Download.")
            return False

        # ── Click Download ───────────────────────────────────────────────────
        # CALIBRATION NEEDED: verify button title
        try:
            main_win.child_window(title_re=".*Download.*", control_type="Button").click()
        except Exception:
            main_win.Button.click()

        # Wait for completion (progress dialog appears then closes)
        try:
            main_win.wait("ready", timeout=120)
        except Exception:
            pass

        log_fn(f"  Transfer complete → {terminal_ip}")
        app.kill()
        return True

    except Exception as e:
        log_fn(f"  ERROR during transfer: {e}")
        return False


# ── GUI ───────────────────────────────────────────────────────────────────────
FILTER_OPTIONS = ("All", "Tag", "Text")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PanelView HMI Maintenance Tool  —  Watsonville Produce")
        self.geometry("1280x780")
        self.minsize(960, 580)

        # Scale all named fonts by ~15%
        for _fname in ("TkDefaultFont", "TkTextFont", "TkFixedFont", "TkMenuFont",
                       "TkHeadingFont", "TkCaptionFont", "TkSmallCaptionFont",
                       "TkIconFont", "TkTooltipFont"):
            try:
                _f = tkfont.nametofont(_fname)
                _sz = _f.cget("size")
                _f.configure(size=max(1, round(abs(_sz) * 1.15)) * (-1 if _sz < 0 else 1))
            except Exception:
                pass

        self._cfg = load_config()

        # Content Sync state
        self._sessions: List[FileSession] = []
        self._session: Optional[FileSession] = None
        self._only_10: List[Path] = []
        self._filter = tk.StringVar(value="All")

        # Screen Editor state
        self._sel_color = "#E0E0E0"
        self._bg_checked: Dict[str, bool] = {}

        self._editor_loaded = False
        self._build_ui()
        self._scan_all()

    # ── Top-level UI ─────────────────────────────────────────────────────────
    def _build_ui(self):
        self._nb = ttk.Notebook(self)
        self._nb.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        home_frame   = ttk.Frame(self._nb)
        sync_frame   = ttk.Frame(self._nb)
        editor_frame = ttk.Frame(self._nb)

        self._nb.add(home_frame,   text="   Home   ")
        self._nb.add(sync_frame,   text="   Content Sync   ")
        self._nb.add(editor_frame, text="   Screen Editor   ")

        # NOTE: Deploy tab removed pending safety review (v1.0).
        # Code preserved in _build_deploy_tab / deploy_mer / _start_deploy etc.

        self._build_home_tab(home_frame)
        self._build_sync_tab(sync_frame)
        self._build_editor_tab(editor_frame)
        self._nb.bind("<<NotebookTabChanged>>", self._on_tab_change)

    def _on_tab_change(self, _event=None):
        tab = self._nb.index(self._nb.select())
        if tab == 2 and not self._editor_loaded:
            self._editor_loaded = True
            self._load_bg_screens()
            self._load_rn_screens()

    # ══════════════════════════════════════════════════════════════════════════
    # TAB 0 — HOME
    # ══════════════════════════════════════════════════════════════════════════
    def _build_home_tab(self, parent):
        outer = ttk.Frame(parent)
        outer.pack(fill=tk.BOTH, expand=True, padx=24, pady=20)

        # ── Title ─────────────────────────────────────────────────────────────
        ttk.Label(outer, text="PanelView HMI Maintenance Tool",
                  font=("", 16, "bold")).pack(anchor="w")
        ttk.Label(outer, text="Watsonville Produce",
                  font=("", 11), foreground="gray").pack(anchor="w")
        ttk.Label(outer, text="v0.1",
                  font=("", 9), foreground="#aaaaaa").pack(anchor="w", pady=(0, 12))

        ttk.Separator(outer, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(0, 16))

        # ── Stat cards ────────────────────────────────────────────────────────
        self._home_total_screens  = tk.StringVar(value="—")
        self._home_diff_screens   = tk.StringVar(value="—")
        self._home_total_diffs    = tk.StringVar(value="—")
        self._home_output_files   = tk.StringVar(value="—")

        cards_frame = ttk.Frame(outer)
        cards_frame.pack(fill=tk.X, pady=(0, 16))

        card_defs = [
            ("Total Screens",       self._home_total_screens),
            ("Screens w/ Diffs",    self._home_diff_screens),
            ("Total Differences",   self._home_total_diffs),
            ("Output Files",        self._home_output_files),
        ]
        for i, (label, var) in enumerate(card_defs):
            card = ttk.LabelFrame(cards_frame, text=f"  {label}  ", padding=12)
            card.grid(row=0, column=i, padx=(0, 12), sticky="ew")
            cards_frame.columnconfigure(i, weight=1)
            ttk.Label(card, textvariable=var,
                      font=("", 22, "bold"), foreground="#005599").pack()

        ttk.Separator(outer, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(0, 16))

        # ── Folder paths ──────────────────────────────────────────────────────
        paths_frame = ttk.LabelFrame(outer, text="  Folder Paths  ", padding=10)
        paths_frame.pack(fill=tk.X, pady=(0, 16))

        for label, path in [
            ('10" Source',  DIR_10IN),
            ('12" Source',  DIR_12IN),
            ('Output',      OUTPUT_DIR),
        ]:
            row = ttk.Frame(paths_frame)
            row.pack(fill=tk.X, pady=2)
            ttk.Label(row, text=f"{label}:", width=12, anchor="e",
                      foreground="gray").pack(side=tk.LEFT)
            exists = path.exists()
            color  = "#222222" if exists else "#cc0000"
            ttk.Label(row, text=str(path), foreground=color,
                      font=("Consolas", 9)).pack(side=tk.LEFT, padx=(8, 0))
            if not exists:
                ttk.Label(row, text="  ✗ not found", foreground="#cc0000",
                          font=("", 8)).pack(side=tk.LEFT)

        ttk.Separator(outer, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(0, 16))

        # ── Quick guide ───────────────────────────────────────────────────────
        guide_frame = ttk.LabelFrame(outer, text="  Quick Guide  ", padding=10)
        guide_frame.pack(fill=tk.X, pady=(0, 16))

        guide = [
            ("Content Sync",
             "Port PLC tag bindings and text labels from 12\" screens to 10\" screens.\n"
             "Review diffs per screen, check what to apply, then write to Output."),
            ("Screen Editor",
             "Change background colors or rename screens across the whole project.\n"
             "Rename updates every cross-reference automatically."),
        ]
        for title, desc in guide:
            row = ttk.Frame(guide_frame)
            row.pack(fill=tk.X, pady=(0, 8))
            ttk.Label(row, text=title, font=("", 10, "bold"), width=16,
                      anchor="nw").pack(side=tk.LEFT, anchor="n")
            ttk.Label(row, text=desc, foreground="gray", wraplength=600,
                      justify=tk.LEFT).pack(side=tk.LEFT, anchor="n")

        # ── Refresh button ────────────────────────────────────────────────────
        ttk.Button(outer, text="↺  Refresh Status",
                   command=self._scan_all).pack(anchor="e")

    # ══════════════════════════════════════════════════════════════════════════
    # TAB 1 — CONTENT SYNC
    # ══════════════════════════════════════════════════════════════════════════
    def _build_sync_tab(self, parent):
        pw = ttk.PanedWindow(parent, orient=tk.HORIZONTAL)
        pw.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        # Left: file list
        lf = ttk.Frame(pw, width=310)
        pw.add(lf, weight=0)

        ttk.Label(lf, text="Screens with Differences",
                  font=("", 9, "bold")).pack(anchor="w", padx=4, pady=(4, 0))
        self._scan_lbl = ttk.Label(lf, text="Scanning…",
                                   foreground="gray", font=("", 8))
        self._scan_lbl.pack(anchor="w", padx=4)

        self._file_lb = tk.Listbox(lf, font=("Consolas", 9),
                                   activestyle="dotbox",
                                   selectbackground="#CCE0FF")
        sb = ttk.Scrollbar(lf, orient=tk.VERTICAL, command=self._file_lb.yview)
        self._file_lb.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self._file_lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True,
                           padx=(4, 0), pady=4)
        self._file_lb.bind("<<ListboxSelect>>", self._on_file_select)

        # Right: diff table
        rf = ttk.Frame(pw)
        pw.add(rf, weight=1)

        tb = ttk.Frame(rf)
        tb.pack(fill=tk.X, padx=4, pady=(4, 2))
        self._hdr = ttk.Label(tb, text="← Select a screen", font=("", 10, "bold"))
        self._hdr.pack(side=tk.LEFT)
        ttk.Separator(tb, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=10)
        ttk.Label(tb, text="Show:").pack(side=tk.LEFT)
        for opt in FILTER_OPTIONS:
            ttk.Radiobutton(tb, text=opt, variable=self._filter,
                            value=opt, command=self._refresh_table).pack(side=tk.LEFT, padx=2)
        ttk.Separator(tb, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=10)
        ttk.Button(tb, text=f"{CHECK} Select All",
                   command=self._select_all).pack(side=tk.LEFT, padx=2)
        ttk.Button(tb, text=f"{UNCHECK} Select None",
                   command=self._select_none).pack(side=tk.LEFT, padx=2)
        ttk.Separator(tb, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=10)
        ttk.Button(tb, text=f"{CHECK} Select ALL Screens",
                   command=self._select_all_screens).pack(side=tk.LEFT, padx=2)
        ttk.Button(tb, text=f"{UNCHECK} Deselect ALL Screens",
                   command=self._deselect_all_screens).pack(side=tk.LEFT, padx=2)

        # Action bar packed FIRST at the bottom so it always has space when resized.
        ab = ttk.Frame(rf)
        ab.pack(side=tk.BOTTOM, fill=tk.X, padx=4, pady=4)
        ttk.Button(ab, text="▶ Apply This File",
                   command=self._apply_current).pack(side=tk.LEFT, padx=2)
        ttk.Button(ab, text="▶▶ Apply ALL Files",
                   command=self._apply_all).pack(side=tk.LEFT, padx=2)
        self._sync_status = tk.StringVar(value="")
        ttk.Label(ab, textvariable=self._sync_status,
                  foreground="gray").pack(side=tk.RIGHT, padx=6)

        df = ttk.LabelFrame(rf, text="Full values (selected row)")
        df.pack(side=tk.BOTTOM, fill=tk.X, padx=4, pady=2)
        self._det10 = ttk.Label(df, text="", anchor="w", font=("Consolas", 10))
        self._det12 = ttk.Label(df, text="", anchor="w", font=("Consolas", 10),
                                foreground="#005599")
        self._det10.pack(fill=tk.X, padx=6, pady=(2, 0))
        self._det12.pack(fill=tk.X, padx=6, pady=(0, 2))

        # Treeview fills whatever space remains in the middle
        cols   = ("apply", "location", "cat", "attr", "val_10", "val_12")
        hdrs   = ("", "Element", "Type", "Field", '10" — current', '12" — update')
        widths = (28, 220, 55, 85, 280, 280)

        tv_frame = ttk.Frame(rf)
        tv_frame.pack(fill=tk.BOTH, expand=True, padx=4)

        self._tv = ttk.Treeview(tv_frame, columns=cols, show="headings", height=22)
        vsb = ttk.Scrollbar(tv_frame, orient="vertical",   command=self._tv.yview)
        hsb = ttk.Scrollbar(tv_frame, orient="horizontal", command=self._tv.xview)
        self._tv.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        hsb.pack(side=tk.BOTTOM, fill=tk.X)
        self._tv.pack(fill=tk.BOTH, expand=True)

        for col, hdr, w in zip(cols, hdrs, widths):
            self._tv.heading(col, text=hdr)
            self._tv.column(col, width=w, minwidth=20,
                            stretch=(col in ("val_10", "val_12")))

        self._tv.tag_configure("odd",  background="#F7F7F7")
        self._tv.tag_configure("even", background="white")
        self._tv.tag_configure("tag_row",  foreground="#005599")
        self._tv.tag_configure("text_row", foreground="#222222")
        self._tv.bind("<ButtonRelease-1>", self._on_tv_click)
        self._tv.bind("<<TreeviewSelect>>", self._on_row_select)

    # ── Sync: startup scan ────────────────────────────────────────────────────
    def _scan_all(self):
        all_10 = {f.name: f for f in DIR_10IN.iterdir() if f.is_file()}
        all_12 = {f.name: f for f in DIR_12IN.iterdir() if f.is_file()}
        xml_10 = {n for n in all_10 if n.lower().endswith(".xml")}
        xml_12 = {n for n in all_12 if n.lower().endswith(".xml")}
        common = sorted(xml_10 & xml_12)

        self._only_10 = [all_10[n] for n in sorted(xml_10) if n not in xml_12]
        self._sessions = []
        self._file_lb.delete(0, tk.END)

        for fname in common:
            s = FileSession(DIR_10IN / fname, DIR_12IN / fname)
            s.load()
            if s.diffs:
                self._sessions.append(s)
                self._file_lb.insert(tk.END, f"{fname}  ({len(s.diffs)})")

        only_12_count = len(xml_12 - xml_10)
        total_diffs   = sum(len(s.diffs) for s in self._sessions)
        output_count  = len(list(OUTPUT_DIR.glob("*.xml"))) if OUTPUT_DIR.exists() else 0

        self._scan_lbl.config(
            text=f"{len(self._sessions)} of {len(common)} screens have differences"
        )
        self._sync_status.set(
            f"{len(common)} paired  |  "
            f"{len(self._only_10)} pass-through  |  "
            f"{only_12_count} only in 12\""
        )

        # Update home tab stat cards
        if hasattr(self, "_home_total_screens"):
            self._home_total_screens.set(str(len(common)))
            self._home_diff_screens.set(str(len(self._sessions)))
            self._home_total_diffs.set(str(total_diffs))
            self._home_output_files.set(str(output_count))

    # ── Sync: file selection ──────────────────────────────────────────────────
    def _on_file_select(self, _event=None):
        sel = self._file_lb.curselection()
        if not sel:
            return
        self._session = self._sessions[sel[0]]
        self._refresh_table()

    # ── Sync: diff table ──────────────────────────────────────────────────────
    def _visible_diffs(self) -> List[DiffItem]:
        if not self._session:
            return []
        flt = self._filter.get()
        if flt == "All":
            return self._session.diffs
        return [d for d in self._session.diffs if d.category == flt]

    def _refresh_table(self):
        self._tv.delete(*self._tv.get_children())
        self._det10.config(text="")
        self._det12.config(text="")
        if not self._session:
            return
        diffs = self._visible_diffs()
        self._hdr.config(
            text=f"{self._session.path_10.name}  —  {len(diffs)} difference(s)"
        )
        for i, diff in enumerate(diffs):
            v10 = diff.val_10[:90] + "…" if len(diff.val_10) > 90 else diff.val_10
            v12 = diff.val_12[:90] + "…" if len(diff.val_12) > 90 else diff.val_12
            row_tag = "tag_row" if diff.category == "Tag" else "text_row"
            shade   = "odd" if i % 2 else "even"
            self._tv.insert("", tk.END, iid=str(i), tags=(shade, row_tag),
                            values=(CHECK if diff.apply else UNCHECK,
                                    diff.display_location, diff.category,
                                    diff.attr, v10, v12))

    def _on_tv_click(self, event):
        if self._tv.identify_region(event.x, event.y) != "cell":
            return
        if self._tv.identify_column(event.x) != "#1":
            return
        row = self._tv.identify_row(event.y)
        if not row:
            return
        idx  = int(row)
        diff = self._visible_diffs()[idx]
        diff.apply = not diff.apply
        self._tv.set(row, "apply", CHECK if diff.apply else UNCHECK)

    def _on_row_select(self, _event=None):
        sel = self._tv.selection()
        if not sel:
            return
        diff = self._visible_diffs()[int(sel[0])]
        self._det10.config(text=f'10":  {diff.val_10}')
        self._det12.config(text=f'12":  {diff.val_12}')

    # ── Sync: actions ─────────────────────────────────────────────────────────
    def _select_all(self):
        for i, diff in enumerate(self._visible_diffs()):
            diff.apply = True
            self._tv.set(str(i), "apply", CHECK)

    def _select_none(self):
        for i, diff in enumerate(self._visible_diffs()):
            diff.apply = False
            self._tv.set(str(i), "apply", UNCHECK)

    def _select_all_screens(self):
        for s in self._sessions:
            for diff in s.diffs:
                diff.apply = True
        # Refresh visible table to reflect changes on current screen
        for i, diff in enumerate(self._visible_diffs()):
            self._tv.set(str(i), "apply", CHECK)
        total = sum(len(s.diffs) for s in self._sessions)
        self._sync_status.set(f"{total} diff(s) selected across {len(self._sessions)} screens")

    def _deselect_all_screens(self):
        for s in self._sessions:
            for diff in s.diffs:
                diff.apply = False
        for i, diff in enumerate(self._visible_diffs()):
            self._tv.set(str(i), "apply", UNCHECK)
        self._sync_status.set("All selections cleared")

    def _apply_current(self):
        if not self._session:
            return
        n = self._session.apply_selected()
        if n:
            g, nm = generate_batch_imports()
            self._sync_status.set(
                f"Wrote {n} change(s) → {OUTPUT_DIR / self._session.path_10.name}"
                + (f"  |  Batch: {g} global, {nm} normal" if g or nm else "")
            )
            self._refresh_table()
            if not self._session.diffs:
                sel = self._file_lb.curselection()
                if sel:
                    self._file_lb.delete(sel[0])
                    self._sessions.pop(sel[0])
                    self._session = None
                    self._tv.delete(*self._tv.get_children())
                    self._hdr.config(text="← Select a screen")
        else:
            self._sync_status.set("Nothing selected — check boxes to apply changes")

    def _apply_all(self):
        msg = (
            f"Apply ALL checked diffs across {len(self._sessions)} screens?\n\n"
            f"{len(self._only_10)} unmatched 10\" file(s) will be copied as-is.\n\n"
            f"Output → {OUTPUT_DIR}"
        )
        if not messagebox.askyesno("Apply All Files", msg):
            return
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        total = 0
        for s in self._sessions:
            for diff in s.diffs:
                diff.apply = True
            total += s.apply_selected()
        copied = 0
        for src in self._only_10:
            shutil.copy2(src, OUTPUT_DIR / src.name)
            copied += 1
        g, nm = generate_batch_imports()
        self._sync_status.set(
            f"Applied {total} change(s) across {len(self._sessions)} files, "
            f"copied {copied} pass-through file(s) → {OUTPUT_DIR}"
            + (f"  |  Batch: {g} global, {nm} normal" if g or nm else "")
        )
        if self._session:
            self._refresh_table()

    # ══════════════════════════════════════════════════════════════════════════
    # TAB 2 — SCREEN EDITOR
    # ══════════════════════════════════════════════════════════════════════════
    def _build_editor_tab(self, parent):
        pw = ttk.PanedWindow(parent, orient=tk.VERTICAL)
        pw.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        bg_frame = ttk.LabelFrame(pw, text="  Background Color", padding=8)
        pw.add(bg_frame, weight=1)
        self._build_bg_section(bg_frame)

        rn_frame = ttk.LabelFrame(pw, text="  Screen Rename", padding=8)
        pw.add(rn_frame, weight=1)
        self._build_rename_section(rn_frame)

    # ── Background Color ──────────────────────────────────────────────────────
    def _build_bg_section(self, parent):
        pw = ttk.PanedWindow(parent, orient=tk.HORIZONTAL)
        pw.pack(fill=tk.BOTH, expand=True)

        # Screen list
        lf = ttk.Frame(pw)
        pw.add(lf, weight=1)

        ttk.Label(lf, text='10" Source Screens',
                  font=("", 8, "bold")).pack(anchor="w", pady=(0, 2))

        tv_f = ttk.Frame(lf)
        tv_f.pack(fill=tk.BOTH, expand=True)

        cols   = ("check", "screen", "color")
        hdrs   = ("", "Screen", "Current Background")
        widths = (28, 220, 140)

        self._bg_tv = ttk.Treeview(tv_f, columns=cols, show="headings", height=8)
        vsb = ttk.Scrollbar(tv_f, orient="vertical", command=self._bg_tv.yview)
        self._bg_tv.configure(yscrollcommand=vsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self._bg_tv.pack(fill=tk.BOTH, expand=True)

        for col, hdr, w in zip(cols, hdrs, widths):
            self._bg_tv.heading(col, text=hdr)
            self._bg_tv.column(col, width=w, minwidth=20,
                               stretch=(col == "screen"))

        self._bg_tv.bind("<ButtonRelease-1>", self._on_bg_click)

        bf = ttk.Frame(lf)
        bf.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(bf, text=f"{CHECK} All",
                   command=self._bg_select_all).pack(side=tk.LEFT, padx=2)
        ttk.Button(bf, text=f"{UNCHECK} None",
                   command=self._bg_select_none).pack(side=tk.LEFT, padx=2)

        # Color controls
        rf = ttk.Frame(pw, width=200)
        pw.add(rf, weight=0)

        ttk.Label(rf, text="New Background Color",
                  font=("", 8, "bold")).pack(pady=(0, 6))

        self._color_swatch = tk.Label(rf, width=14, height=3,
                                      bg=self._sel_color,
                                      relief="solid", borderwidth=1)
        self._color_swatch.pack(pady=4)
        self._color_hex_lbl = ttk.Label(rf, text=self._sel_color,
                                        font=("Consolas", 9))
        self._color_hex_lbl.pack()

        ttk.Button(rf, text="Pick Color…",
                   command=self._pick_color).pack(pady=8, fill=tk.X, padx=8)
        ttk.Separator(rf, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=4)
        ttk.Button(rf, text="▶ Apply to Selected",
                   command=self._apply_bg).pack(fill=tk.X, padx=8, pady=4)

        self._bg_status = tk.StringVar(value="")
        ttk.Label(rf, textvariable=self._bg_status, foreground="gray",
                  font=("", 8), wraplength=180).pack(pady=4, padx=4)

    def _load_bg_screens(self):
        if not hasattr(self, "_bg_tv"):
            return
        self._bg_tv.delete(*self._bg_tv.get_children())
        self._bg_checked = {}
        for f in sorted(DIR_10IN.iterdir()):
            if f.suffix.lower() != ".xml":
                continue
            color = get_screen_backcolor(f)
            self._bg_checked[f.name] = False
            self._bg_tv.insert("", tk.END, iid=f.name,
                               values=(UNCHECK, f.stem, color))

    def _on_bg_click(self, event):
        if self._bg_tv.identify_region(event.x, event.y) != "cell":
            return
        if self._bg_tv.identify_column(event.x) != "#1":
            return
        row = self._bg_tv.identify_row(event.y)
        if not row:
            return
        self._bg_checked[row] = not self._bg_checked[row]
        self._bg_tv.set(row, "check", CHECK if self._bg_checked[row] else UNCHECK)

    def _bg_select_all(self):
        for fname in self._bg_checked:
            self._bg_checked[fname] = True
            self._bg_tv.set(fname, "check", CHECK)

    def _bg_select_none(self):
        for fname in self._bg_checked:
            self._bg_checked[fname] = False
            self._bg_tv.set(fname, "check", UNCHECK)

    def _pick_color(self):
        result = colorchooser.askcolor(color=self._sel_color,
                                       title="Choose Background Color")
        if result and result[1]:
            self._sel_color = result[1].upper()
            self._color_swatch.config(bg=self._sel_color)
            self._color_hex_lbl.config(text=self._sel_color)

    def _apply_bg(self):
        selected = [fn for fn, checked in self._bg_checked.items() if checked]
        if not selected:
            self._bg_status.set("No screens selected.")
            return
        n = apply_backcolor(selected, self._sel_color)
        self._bg_status.set(
            f"Applied {self._sel_color} to {n} screen(s) → Output folder"
        )
        # Refresh color column
        for fname in selected:
            self._bg_tv.set(fname, "color", self._sel_color)

    # ── Screen Rename ─────────────────────────────────────────────────────────
    def _build_rename_section(self, parent):
        ttk.Label(
            parent,
            text="Enter new names in the 'New Name' column. Leave blank to skip. "
                 "Apply updates the file name and all cross-references across every screen.",
            font=("", 8), foreground="gray"
        ).pack(anchor="w", pady=(0, 4))

        tv_f = ttk.Frame(parent)
        tv_f.pack(fill=tk.BOTH, expand=True)

        cols   = ("current", "type", "new_name", "refs")
        hdrs   = ("Current Name", "Type", "New Name", "Cross-References")
        widths = (240, 80, 240, 110)

        # Bordered outer frame to simulate table outline
        border_f = tk.Frame(tv_f, bg="#aaaaaa", padx=1, pady=1)
        border_f.pack(fill=tk.BOTH, expand=True)

        self._rn_tv = ttk.Treeview(border_f, columns=cols, show="headings", height=8)
        vsb = ttk.Scrollbar(tv_f, orient="vertical", command=self._rn_tv.yview)
        self._rn_tv.configure(yscrollcommand=vsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self._rn_tv.pack(fill=tk.BOTH, expand=True)

        for col, hdr, w in zip(cols, hdrs, widths):
            self._rn_tv.heading(col, text=hdr, anchor="w")
            self._rn_tv.column(col, width=w, minwidth=60,
                               stretch=(col == "new_name"))

        self._rn_tv.tag_configure("evenrow", background="#f5f5f5")
        self._rn_tv.tag_configure("oddrow",  background="#ffffff")
        self._rn_tv.tag_configure("has_new", foreground="#005599")
        self._rn_tv.bind("<Double-ButtonRelease-1>", self._on_rename_edit)

        ab = ttk.Frame(parent)
        ab.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(ab, text="Double-click New Name cell to edit.",
                  font=("", 8), foreground="gray").pack(side=tk.LEFT)
        ttk.Button(ab, text="▶ Apply Renames",
                   command=self._apply_renames).pack(side=tk.RIGHT, padx=2)
        self._rn_status = tk.StringVar(value="")
        ttk.Label(ab, textvariable=self._rn_status,
                  foreground="gray", font=("", 8)).pack(side=tk.RIGHT, padx=8)

    def _load_rn_screens(self):
        if not hasattr(self, "_rn_tv"):
            return
        self._rn_tv.delete(*self._rn_tv.get_children())

        # Single pass: parse each file once to build full reference counts
        ref_counts: Dict[str, int] = defaultdict(int)
        for f in DIR_10IN.iterdir():
            if f.suffix.lower() != ".xml":
                continue
            try:
                for elem in ET.parse(f).getroot().iter():
                    disp = elem.get("display")
                    if disp:
                        ref_counts[disp] += 1
            except Exception:
                pass

        global_names = {
            Path(fn).stem
            for fn in _parse_batch_import(BATCH_GLOBAL)
        }

        screen_files = sorted(
            f for f in DIR_10IN.iterdir() if f.suffix.lower() == ".xml"
        )
        for i, f in enumerate(screen_files):
            screen_type = "Global" if f.stem in global_names else "Display"
            stripe = "evenrow" if i % 2 == 0 else "oddrow"
            self._rn_tv.insert("", tk.END, iid=f.stem, tags=(stripe,),
                               values=(f.stem, screen_type, "",
                                       str(ref_counts.get(f.stem, 0))))

    def _on_rename_edit(self, event):
        region = self._rn_tv.identify_region(event.x, event.y)
        col    = self._rn_tv.identify_column(event.x)
        row    = self._rn_tv.identify_row(event.y)
        if region != "cell" or col != "#3" or not row:
            return

        bbox = self._rn_tv.bbox(row, col)
        if not bbox:
            return
        x, y, w, h = bbox

        entry = ttk.Entry(self._rn_tv, font=("Consolas", 9))
        entry.place(x=x, y=y, width=w, height=h)
        entry.insert(0, self._rn_tv.set(row, "new_name"))
        entry.select_range(0, tk.END)
        entry.focus()

        def save(_e=None):
            val = entry.get().strip()
            self._rn_tv.set(row, "new_name", val)
            rows = self._rn_tv.get_children()
            stripe = "evenrow" if rows.index(row) % 2 == 0 else "oddrow"
            self._rn_tv.item(row, tags=(stripe, "has_new") if val else (stripe,))
            entry.destroy()

        entry.bind("<Return>",   save)
        entry.bind("<Tab>",      save)
        entry.bind("<Escape>",   lambda _e: entry.destroy())
        entry.bind("<FocusOut>", save)

    def _apply_renames(self):
        rename_map = {}
        for iid in self._rn_tv.get_children():
            new_name = self._rn_tv.set(iid, "new_name").strip()
            if new_name and new_name != iid:
                rename_map[iid] = new_name

        if not rename_map:
            self._rn_status.set("No renames entered.")
            return

        preview = "\n".join(f"  {old}  →  {new}"
                            for old, new in rename_map.items())
        if not messagebox.askyesno(
            "Confirm Renames",
            f"Apply {len(rename_map)} rename(s)?\n\n{preview}\n\n"
            f"All 10\" XML files will be copied to Output and references updated."
        ):
            return

        files_renamed, refs_updated = apply_renames(rename_map)
        self._rn_status.set(
            f"Renamed {files_renamed} file(s), updated {refs_updated} reference(s) → Output"
        )
        self._load_rn_screens()

    # ══════════════════════════════════════════════════════════════════════════
    # TAB 3 — DEPLOY
    # ══════════════════════════════════════════════════════════════════════════
    def _build_deploy_tab(self, parent):
        top = ttk.Frame(parent)
        top.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
        top.columnconfigure(0, weight=1)
        top.columnconfigure(1, weight=1)
        top.columnconfigure(2, weight=2)
        top.rowconfigure(0, weight=1)

        # ── 10" terminals ──────────────────────────────────────────────────
        f10 = ttk.LabelFrame(top, text='  10" Terminals', padding=8)
        f10.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        self._build_terminal_list(f10, "10in")

        # ── 12" terminals ──────────────────────────────────────────────────
        f12 = ttk.LabelFrame(top, text='  12" Terminals', padding=8)
        f12.grid(row=0, column=1, sticky="nsew", padx=(0, 4))
        self._build_terminal_list(f12, "12in")

        # ── MER selection + actions + log ─────────────────────────────────
        fr = ttk.Frame(top)
        fr.grid(row=0, column=2, sticky="nsew")
        self._build_deploy_controls(fr)

    def _build_terminal_list(self, parent, size: str):
        """Build terminal IP list for '10in' or '12in'."""
        cols   = ("label", "ip")
        hdrs   = ("Label", "IP Address")
        widths = (110, 110)

        tv_f = ttk.Frame(parent)
        tv_f.pack(fill=tk.BOTH, expand=True)

        tv = ttk.Treeview(tv_f, columns=cols, show="headings", height=8,
                          selectmode="browse")
        vsb = ttk.Scrollbar(tv_f, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=vsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        tv.pack(fill=tk.BOTH, expand=True)

        for col, hdr, w in zip(cols, hdrs, widths):
            tv.heading(col, text=hdr)
            tv.column(col, width=w, stretch=True)

        # Store reference
        setattr(self, f"_tv_{size}", tv)

        # Populate from config
        for entry in self._cfg.get(f"terminals_{size}", []):
            tv.insert("", tk.END, values=(entry.get("label", ""), entry.get("ip", "")))

        # Add / Remove / Edit
        bf = ttk.Frame(parent)
        bf.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(bf, text="+ Add",
                   command=lambda s=size: self._add_terminal(s)).pack(side=tk.LEFT, padx=2)
        ttk.Button(bf, text="− Remove",
                   command=lambda s=size: self._remove_terminal(s)).pack(side=tk.LEFT, padx=2)
        ttk.Button(bf, text="✎ Edit",
                   command=lambda s=size: self._edit_terminal(s)).pack(side=tk.LEFT, padx=2)
        ttk.Button(bf, text="💾 Save",
                   command=self._save_terminal_config).pack(side=tk.RIGHT, padx=2)

    def _build_deploy_controls(self, parent):
        # MER file selection
        mer_f = ttk.LabelFrame(parent, text="  MER Files", padding=8)
        mer_f.pack(fill=tk.X, pady=(0, 6))

        for label, key in [('10" MER', "mer_10in"), ('12" MER', "mer_12in")]:
            row = ttk.Frame(mer_f)
            row.pack(fill=tk.X, pady=2)
            ttk.Label(row, text=label, width=8).pack(side=tk.LEFT)
            var = tk.StringVar(value=self._cfg.get(key, ""))
            cb = ttk.Combobox(row, textvariable=var, font=("Consolas", 8), width=30)
            cb.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)
            setattr(self, f"_mer_{key}", var)
            setattr(self, f"_mer_cb_{key}", cb)
            var.trace_add("write", lambda *_, k=key, v=var: self._cfg.update({k: v.get()}))

        ttk.Button(mer_f, text="↺ Refresh MER List",
                   command=self._refresh_deploy_mers).pack(anchor="e", pady=(4, 0))

        # METU path setting
        metu_f = ttk.LabelFrame(parent, text="  ME Transfer Utility Path", padding=8)
        metu_f.pack(fill=tk.X, pady=(0, 6))
        metu_row = ttk.Frame(metu_f)
        metu_row.pack(fill=tk.X)
        self._metu_var = tk.StringVar(value=self._cfg.get("metu_path", METU_DEFAULT))
        ttk.Entry(metu_row, textvariable=self._metu_var,
                  font=("Consolas", 8)).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(metu_row, text="Browse…",
                   command=self._browse_metu).pack(side=tk.LEFT, padx=4)
        self._metu_var.trace_add("write",
            lambda *_: self._cfg.update({"metu_path": self._metu_var.get()}))

        # Deploy actions
        act_f = ttk.Frame(parent)
        act_f.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(act_f, text='▶ Deploy to All 10" Terminals',
                   command=lambda: self._start_deploy("10in")).pack(
                   fill=tk.X, pady=2)
        ttk.Button(act_f, text='▶ Deploy to All 12" Terminals',
                   command=lambda: self._start_deploy("12in")).pack(
                   fill=tk.X, pady=2)
        ttk.Button(act_f, text="▶▶ Deploy to ALL Terminals",
                   command=lambda: self._start_deploy("all")).pack(
                   fill=tk.X, pady=2)

        # Log
        log_f = ttk.LabelFrame(parent, text="  Deploy Log", padding=4)
        log_f.pack(fill=tk.BOTH, expand=True)
        self._log_box = scrolledtext.ScrolledText(
            log_f, height=10, font=("Consolas", 8),
            state="disabled", wrap=tk.WORD
        )
        self._log_box.pack(fill=tk.BOTH, expand=True)
        ttk.Button(log_f, text="Clear Log",
                   command=self._clear_log).pack(anchor="e", pady=(2, 0))

    # ── Deploy: terminal management ───────────────────────────────────────────
    def _terminal_dialog(self, title: str, label: str = "", ip: str = "") -> Optional[Tuple[str, str]]:
        dlg = tk.Toplevel(self)
        dlg.title(title)
        dlg.resizable(False, False)
        dlg.grab_set()
        result = [None]

        ttk.Label(dlg, text="Label:").grid(row=0, column=0, sticky="w", padx=10, pady=(10, 4))
        lbl_var = tk.StringVar(value=label)
        ttk.Entry(dlg, textvariable=lbl_var, width=24).grid(row=0, column=1, padx=10, pady=(10, 4))

        ttk.Label(dlg, text="IP Address:").grid(row=1, column=0, sticky="w", padx=10, pady=4)
        ip_var = tk.StringVar(value=ip)
        ttk.Entry(dlg, textvariable=ip_var, width=24).grid(row=1, column=1, padx=10, pady=4)

        def ok():
            result[0] = (lbl_var.get().strip(), ip_var.get().strip())
            dlg.destroy()

        bf = ttk.Frame(dlg)
        bf.grid(row=2, column=0, columnspan=2, pady=10)
        ttk.Button(bf, text="OK",     command=ok).pack(side=tk.LEFT, padx=6)
        ttk.Button(bf, text="Cancel", command=dlg.destroy).pack(side=tk.LEFT)

        self.wait_window(dlg)
        return result[0]

    def _add_terminal(self, size: str):
        res = self._terminal_dialog("Add Terminal")
        if res and res[1]:
            tv = getattr(self, f"_tv_{size}")
            tv.insert("", tk.END, values=res)

    def _remove_terminal(self, size: str):
        tv = getattr(self, f"_tv_{size}")
        sel = tv.selection()
        if sel:
            tv.delete(sel[0])

    def _edit_terminal(self, size: str):
        tv = getattr(self, f"_tv_{size}")
        sel = tv.selection()
        if not sel:
            return
        row = sel[0]
        cur_label = tv.set(row, "label")
        cur_ip    = tv.set(row, "ip")
        res = self._terminal_dialog("Edit Terminal", cur_label, cur_ip)
        if res:
            tv.item(row, values=res)

    def _save_terminal_config(self):
        for size in ("10in", "12in"):
            tv = getattr(self, f"_tv_{size}")
            self._cfg[f"terminals_{size}"] = [
                {"label": tv.set(iid, "label"), "ip": tv.set(iid, "ip")}
                for iid in tv.get_children()
            ]
        self._cfg["metu_path"] = self._metu_var.get()
        save_config(self._cfg)
        messagebox.showinfo("Saved", "Terminal configuration saved.")

    # ── Deploy: MER files ─────────────────────────────────────────────────────
    def _refresh_deploy_mers(self):
        mers = scan_mer_files()
        for key in ("mer_10in", "mer_12in"):
            cb = getattr(self, f"_mer_cb_{key}", None)
            if cb:
                cb["values"] = mers

    def _browse_metu(self):
        path = filedialog.askopenfilename(
            title="Locate METU_LNG.exe",
            filetypes=[("Executable", "*.exe"), ("All files", "*.*")]
        )
        if path:
            self._metu_var.set(path)

    # ── Deploy: log helpers ───────────────────────────────────────────────────
    def _log(self, msg: str):
        self._log_box.config(state="normal")
        self._log_box.insert(tk.END, msg + "\n")
        self._log_box.see(tk.END)
        self._log_box.config(state="disabled")

    def _clear_log(self):
        self._log_box.config(state="normal")
        self._log_box.delete("1.0", tk.END)
        self._log_box.config(state="disabled")

    # ── Deploy: run ───────────────────────────────────────────────────────────
    def _start_deploy(self, target: str):
        jobs: List[Tuple[str, str, str]] = []  # (mer_path, ip, label)

        for size in (["10in"] if target == "10in"
                     else ["12in"] if target == "12in"
                     else ["10in", "12in"]):
            mer_name = getattr(self, f"_mer_mer_{size}", None)
            if mer_name is None:
                # Read from StringVar
                var = getattr(self, f"_mer_mer_{size}in", None) or \
                      getattr(self, f"_mer_mer_{size}", None)
            # Get MER var properly
            var_key = f"mer_{size}"
            var = getattr(self, f"_mer_{var_key}", None)
            if not var or not var.get():
                messagebox.showwarning(
                    "No MER Selected",
                    f'Select a .mer file for the {size.replace("in", "\"")} terminals.'
                )
                return
            mer_path = str(MER_DIR / var.get())

            tv = getattr(self, f"_tv_{size}")
            for iid in tv.get_children():
                ip    = tv.set(iid, "ip")
                label = tv.set(iid, "label")
                if ip:
                    jobs.append((mer_path, ip, label))

        if not jobs:
            messagebox.showwarning("No Terminals", "No terminals configured for this group.")
            return

        names = "\n".join(f"  {lbl} ({ip})" for _, ip, lbl in jobs)
        if not messagebox.askyesno(
            "Confirm Deploy",
            f"Deploy to {len(jobs)} terminal(s)?\n\n{names}"
        ):
            return

        metu = self._metu_var.get()
        self._log(f"── Deploy started — {len(jobs)} terminal(s) ──")
        threading.Thread(
            target=self._deploy_worker, args=(jobs, metu), daemon=True
        ).start()

    def _deploy_worker(self, jobs: List[Tuple[str, str, str]], metu: str):
        ok_count = 0
        for mer_path, ip, label in jobs:
            self._log(f"\n▶ {label}  ({ip})")
            success = deploy_mer(mer_path, ip, metu, self._log)
            if success:
                ok_count += 1
        self._log(
            f"\n── Complete: {ok_count}/{len(jobs)} succeeded ──\n"
        )


# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    missing = [d for d in (DIR_10IN, DIR_12IN) if not d.exists()]
    if missing:
        for d in missing:
            print(f"ERROR: folder not found: {d}")
        sys.exit(1)
    app = App()
    if SV_TTK_AVAILABLE:
        sv_ttk.set_theme("light")
    app.mainloop()
