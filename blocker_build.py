"""Собирает базу блокировщика из текстовых списков. Nova запускает этот файл
отдельным процессом: при сборке память подскакивает на 130 МБ, и вернуть её
можно, только завершив процесс. Сама Nova загружает уже готовый файл.

    py blocker_build.py <куда.dat> <список.txt> [ещё списки...]
"""

import os
import sys

import adblock

from video_ads import popup_domains


def main():
    out, *lists = sys.argv[1:]
    filters = adblock.FilterSet()
    popups = set()
    for path in lists:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        filters.add_filter_list(text)
        popups |= popup_domains([text])
    popup_file = os.path.join(os.path.dirname(out), "popups.txt")
    with open(popup_file + ".tmp", "w", encoding="utf-8") as f:
        f.write("\n".join(sorted(popups)))
    os.replace(popup_file + ".tmp", popup_file)
    adblock.Engine(filters, True).serialize_to_file(out + ".tmp")
    os.replace(out + ".tmp", out)       # подменяем целиком: недописанный файл не останется


if __name__ == "__main__":
    main()
