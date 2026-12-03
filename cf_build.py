# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Сборка каталога, созданного cf_unpack.py, обратно в один файл .cf.

Запуск:  python -B cf_build.py <каталог> <результат.cf>

Платформа 1С не нужна. Содержимое файлов берётся как есть: концы строк
и кодировка не преобразуются. Существующий файл не перезаписывается.
"""
import argparse
import json
import os
import sys

from cf_container import MANIFEST, deflate, safe_name, write_container


def load(folder, listing, used_files):
    """Читает элементы по описанию и возвращает их в виде для write_container."""
    items = []
    for item in listing:
        name = item['file']
        if name != safe_name(name):
            raise ValueError('недопустимое имя файла в %s: %r' % (MANIFEST, name))
        path = os.path.join(folder, name)
        if 'entries' in item:
            content = write_container(item['header'], load(path, item['entries'], used_files))
        elif item.get('empty'):
            content = None
        else:
            with open(path, 'rb') as f:
                content = f.read()
            used_files.add(os.path.normcase(path))
        if item.get('deflate') and content is not None:
            content = deflate(content)
        items.append((item['name'], bytes.fromhex(item['attr']), content))
    return items


def unused_files(folder, used_files):
    skip = os.path.normcase(os.path.join(folder, MANIFEST))
    for current, _, files in os.walk(folder):
        for name in files:
            path = os.path.normcase(os.path.join(current, name))
            if path != skip and path not in used_files:
                yield os.path.join(current, name)


def main():
    parser = argparse.ArgumentParser(description='Сборка распакованной конфигурации в .cf')
    parser.add_argument('folder', help='каталог, созданный cf_unpack.py')
    parser.add_argument('target', help='результирующий файл (.cf), не должен существовать')
    args = parser.parse_args()
    folder, target = args.folder, args.target
    manifest_path = os.path.join(folder, MANIFEST)
    if not os.path.isfile(manifest_path):
        sys.exit('В каталоге нет %s - он не создан cf_unpack.py: %s' % (MANIFEST, folder))
    if os.path.lexists(target):
        sys.exit('Файл уже существует, перезапись запрещена: %s' % target)
    parent = os.path.dirname(os.path.abspath(target))
    if not os.path.isdir(parent):
        sys.exit('Нет каталога для результата: %s' % parent)

    try:
        with open(manifest_path, encoding='utf-8') as f:
            manifest = json.load(f)
        if manifest.get('format') != 1:
            raise ValueError('неизвестная версия %s' % MANIFEST)
        used_files = set()
        data = write_container(manifest['header'], load(folder, manifest['entries'], used_files))
        # режим 'x' откажет, даже если файл появился после проверки выше
        with open(target, 'xb') as f:
            f.write(data)
    except (OSError, ValueError, KeyError) as error:
        sys.exit('Ошибка сборки: %s' % error)

    extra = list(unused_files(folder, used_files))
    if extra:
        print('Внимание: файлы не из распаковки в сборку не вошли (%d):' % len(extra))
        print('\n'.join(extra[:20]))
    print('Собрано файлов: %d' % len(used_files))
    print('Результат: %s (%d байт)' % (os.path.abspath(target), len(data)))


if __name__ == '__main__':
    main()
