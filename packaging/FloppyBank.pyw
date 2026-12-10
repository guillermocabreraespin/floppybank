"""Arranque en Windows. Sin consola, así que un fallo se guarda y se muestra en una ventana."""
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(sys.argv[0] if sys.argv[0] else __file__)))
try:
    from fbsimple.app import main

    main()
except Exception:
    text = traceback.format_exc()
    folder = os.path.join(os.path.expanduser("~"), "FloppyBank")
    if not os.path.isdir(folder):
        os.makedirs(folder)
    with open(os.path.join(folder, "error.txt"), "a") as f:
        f.write(text + "\n")
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, text[-900:], "FloppyBank", 0x10)
