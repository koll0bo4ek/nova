"""Собирает Nova.exe и архив для раздела Releases.

    py -m pip install pyinstaller
    py build_exe.py

Результат: ../nova-build/Nova-windows-x64.zip
"""
import shutil
from pathlib import Path

import PyInstaller.__main__

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "nova-build"

PyInstaller.__main__.run([
    str(HERE / "nova.py"),
    "--name", "Nova",
    "--noconsole", "--noconfirm", "--clean",
    "--icon", str(HERE / "assets" / "nova.ico"),
    "--add-data", f"{HERE / 'assets'};assets",
    "--distpath", str(OUT / "dist"),
    "--workpath", str(OUT / "work"),
    "--specpath", str(OUT),
])

# Лицензия GPL должна ехать вместе с программой
shutil.copy(HERE / "LICENSE", OUT / "dist" / "Nova" / "LICENSE.txt")
print(shutil.make_archive(str(OUT / "Nova-windows-x64"), "zip", OUT / "dist", "Nova"))
