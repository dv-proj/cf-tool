# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Распаковка .cf в отдельные файлы с декодированием скомпилированных модулей.

Запуск:  python -B cf_unpack.py <файл.cf> <каталог>
Каталог должен быть новым или пустым.

Тексты, которые уже были в конфигурации, записываются байт в байт.
Декодированные модули записываются в UTF-8 с BOM, концы строк LF.
"""
import argparse
import json
import os
import sys

from cf_container import (EXPANDABLE, MANIFEST, inflate, is_container,
                          read_container, unique_name)
from decompile import Decompiler, Image

BOM = b'\xef\xbb\xbf'
INFO_IMAGE = BOM + b'{3,2,0,"",0}'     # модуль только скомпилированный
INFO_TEXT = BOM + b'{3,1,0,"",0}'      # модуль с исходным текстом


def parse(data):
    """Разбирает .cf в дерево элементов."""
    header, items = read_container(data)
    used = {MANIFEST.lower()}
    tree = []
    for name, attributes, content in items:
        node = {'name': name, 'file': unique_name(name, used), 'attr': attributes.hex(),
                'deflate': False, 'data': content}
        if content is not None:
            plain, node['deflate'] = inflate(content)
            node['data'] = plain
            if is_container(plain):
                inner_header, inner = read_container(plain)
                if {n for n, _, _ in inner} in EXPANDABLE:
                    inner_used = set()
                    node['header'] = inner_header
                    node['entries'] = [
                        {'name': n, 'file': unique_name(n, inner_used), 'attr': a.hex(), 'data': c}
                        for n, a, c in inner]
                    del node['data']
        tree.append(node)
    return header, tree


def decode(tree):
    """Заменяет в дереве образы модулей текстами. Возвращает (список модулей, ошибки)."""
    decoded, errors = [], []
    for node in tree:
        children = {child['name']: child for child in node.get('entries', [])}
        if set(children) != {'info', 'image'}:
            continue
        image, info = children['image'], children['info']
        try:
            if info['data'] != INFO_IMAGE:
                raise ValueError('неизвестный вид info: %r' % info['data'])
            text = Decompiler(Image(image['data'])).run()
        except Exception as error:
            errors.append('%s: %s: %s' % (node['name'], type(error).__name__, error))
            continue
        if not text.strip():
            text = ''
        image['name'] = image['file'] = 'text'
        image['data'] = BOM + text.encode('utf-8')
        info['data'] = INFO_TEXT
        decoded.append((node['file'], bool(text)))
    return decoded, errors


def save(folder, nodes):
    """Записывает дерево на диск и возвращает его описание для сборки."""
    listing = []
    for node in nodes:
        item = {key: node[key] for key in ('name', 'file', 'attr')}
        if node.get('deflate'):
            item['deflate'] = True
        target = os.path.join(folder, node['file'])
        if 'entries' in node:
            os.mkdir(target)
            item['header'] = node['header']
            item['entries'] = save(target, node['entries'])
        elif node['data'] is None:
            item['empty'] = True
        else:
            with open(target, 'xb') as f:
                f.write(node['data'])
        listing.append(item)
    return listing


def main():
    parser = argparse.ArgumentParser(description='Распаковка .cf с декодированием модулей')
    parser.add_argument('source', help='файл конфигурации (.cf)')
    parser.add_argument('folder', help='каталог распаковки (новый или пустой)')
    args = parser.parse_args()
    source, folder = args.source, args.folder
    if not os.path.isfile(source):
        sys.exit('Файл не найден: %s' % source)
    if os.path.exists(folder):
        if not os.path.isdir(folder):
            sys.exit('Это не каталог: %s' % folder)
        if os.listdir(folder):
            sys.exit('Каталог не пустой: %s' % folder)

    try:
        with open(source, 'rb') as f:
            header, tree = parse(f.read())
        decoded, errors = decode(tree)
        os.makedirs(folder, exist_ok=True)
        manifest = {'format': 1, 'header': header, 'entries': save(folder, tree)}
        # описание пишется последним: без него незаконченную распаковку собрать нельзя
        with open(os.path.join(folder, MANIFEST), 'x', encoding='utf-8', newline='\n') as f:
            json.dump(manifest, f, ensure_ascii=False, indent=1)
    except (OSError, ValueError) as error:
        sys.exit('Ошибка распаковки: %s' % error)

    with_code = sum(1 for _, code in decoded if code)
    print('Элементов конфигурации: %d' % len(tree))
    print('Декодировано модулей: %d (с кодом: %d, пустых: %d)'
          % (len(decoded), with_code, len(decoded) - with_code))
    print('Распаковано в: %s' % os.path.abspath(folder))
    if errors:
        print('\nНЕ декодированы (оставлены скомпилированными): %d' % len(errors))
        print('\n'.join(errors))
        sys.exit(1)


if __name__ == '__main__':
    main()
