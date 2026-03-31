"""
METU Inspector — run this while METU_LNG.exe is open.
Prints every control in the window so we can identify the right IDs
for automating MER path, destination IP, and the Download button.
"""
from pywinauto import Application, findwindows

def dump(elem, indent=0):
    prefix = "  " * indent
    try:
        info = elem.element_info
        print(f"{prefix}[{info.control_type}]  name={info.name!r}  auto_id={info.automation_id!r}")
    except Exception as e:
        print(f"{prefix}ERROR reading element: {e}")
    try:
        for child in elem.children():
            dump(child, indent + 1)
    except Exception:
        pass

print("Looking for METU window...")
try:
    handles = findwindows.find_windows(title_re=".*Transfer.*")
    if not handles:
        handles = findwindows.find_windows(title_re=".*FactoryTalk.*")
    if not handles:
        print("ERROR: METU window not found. Make sure METU_LNG.exe is open and visible.")
        input("Press Enter to exit.")
    else:
        app = Application(backend="uia").connect(handle=handles[0])
        win = app.window(handle=handles[0])
        print(f"\nFound window: {win.element_info.name!r}\n")
        print("=" * 60)
        dump(win)
        print("=" * 60)
        print("\nDone. Copy this output and share it.")
        input("Press Enter to exit.")
except Exception as e:
    print(f"ERROR: {e}")
    input("Press Enter to exit.")
