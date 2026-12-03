# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Чтение и запись контейнера 1С 8 (.cf) и общие функции для cf_unpack.py и cf_build.py.

Поддерживается формат с 32-битными адресами (платформа 8.2 и 8.3 в режиме
совместимости с ним).
"""
import re
import struct
import zlib

END = 0x7FFFFFFF
PAGE = 0x200
BLOCK = re.compile(rb'\r\n([0-9a-fA-F]{8}) ([0-9a-fA-F]{8}) ([0-9a-fA-F]{8}) \r\n')
MANIFEST = '_container.json'

# Раскрываются в папки только контейнеры модулей и форм. Остальные вложенные
# контейнеры (макеты и т.п.) сохраняются файлом как есть, чтобы не менять их байты.
EXPANDABLE = ({'info', 'image'}, {'info', 'text'}, {'form', 'module'})


def is_container(data):
    return data[:4] == b'\xff\xff\xff\x7f' and BLOCK.match(data[16:47]) is not None


def read_document(data, addr):
    """Собирает документ из цепочки блоков, начинающейся по адресу addr."""
    out, size, seen = bytearray(), None, set()
    while addr != END:
        match = BLOCK.match(data[addr:addr + 31])
        if not match or addr in seen:
            raise ValueError('повреждён блок по адресу %d' % addr)
        seen.add(addr)
        total, page, next_addr = (int(x, 16) for x in match.groups())
        if size is None:
            size = total
        out += data[addr + 31:addr + 31 + min(page, size - len(out))]
        addr = next_addr
    if size is not None and len(out) != size:
        raise ValueError('документ обрезан')
    return bytes(out)


def read_container(data):
    """Возвращает (заголовок, [(имя, атрибуты, содержимое или None)])."""
    if not is_container(data):
        raise ValueError('это не контейнер 1С 8 (или формат не поддерживается)')
    _, page, version, _ = struct.unpack_from('<IIII', data, 0)
    toc = read_document(data, 16)
    items = []
    for offset in range(0, len(toc) - 11, 12):
        header, body, _ = struct.unpack_from('<III', toc, offset)
        if header in (0, END):
            continue
        attributes = read_document(data, header)
        name = attributes[20:].decode('utf-16-le').rstrip('\0')
        content = read_document(data, body) if body != END else None
        items.append((name, attributes[:20], content))
    return (page, version), items


def block(data, page):
    return b'\r\n%08x %08x %08x \r\n' % (len(data), page, END) + data.ljust(page, b'\0')


def write_container(header, items):
    """Собирает контейнер: каждый документ записывается одним блоком."""
    page, version = header
    toc_size = 12 * len(items)
    toc_page = max(toc_size, PAGE)
    address = 16 + 31 + toc_page
    toc, parts = bytearray(), []
    for name, attributes, content in items:
        head = attributes + name.encode('utf-16-le') + b'\0' * 4
        head_block = block(head, len(head))
        head_address = address
        parts.append(head_block)
        address += len(head_block)
        body_address = END
        if content is not None:
            body_block = block(content, max(len(content), PAGE))
            body_address = address
            parts.append(body_block)
            address += len(body_block)
        if address >= END:
            raise ValueError('контейнер больше 2 ГБ')
        toc += struct.pack('<III', head_address, body_address, END)
    return (struct.pack('<IIII', END, page, version, 0)
            + b'\r\n%08x %08x %08x \r\n' % (toc_size, toc_page, END)
            + bytes(toc).ljust(toc_page, b'\0')
            + b''.join(parts))


def inflate(body):
    """Элементы верхнего уровня .cf сжаты. Возвращает (данные, был ли сжат)."""
    try:
        unpacker = zlib.decompressobj(-15)
        plain = unpacker.decompress(body) + unpacker.flush()
    except zlib.error:
        return body, False
    if not unpacker.eof or unpacker.unused_data:
        return body, False
    return plain, True


def deflate(data):
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    return packer.compress(data) + packer.flush()


def safe_name(name):
    """Имя файла на диске: не даёт имени из контейнера выйти за пределы папки."""
    cleaned = re.sub(r'[^\w.\-{}]', '_', name)
    return '_' + cleaned if cleaned in ('', '.', '..') else cleaned


def unique_name(name, used):
    base = candidate = safe_name(name)
    number = 1
    while candidate.lower() in used:
        number += 1
        candidate = '%s~%d' % (base, number)
    used.add(candidate.lower())
    return candidate
