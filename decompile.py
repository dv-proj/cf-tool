# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Декомпилятор образов модулей 1С (*.image.txt -> *.bsl).

Запуск:  python decompile.py [папка]   (по умолчанию - папка скрипта)

Таблица кодов команд восстановлена по смыслу из самих образов и сверена
с макетом из обработки Ассемблер.epf (https://github.com/ProhorP/1C-inversion) , официального описания формата нет.
"""
import glob
import io
import os
import re
import sys

TOKEN = re.compile(r'\s*(?:(\{)|(\})|(,)|"((?:[^"]|"")*)"|([^{},"\s][^{},]*))')


# ---------------------------------------------------------------- чтение образа

def parse_braces(text):
    stack = [[]]
    pos = 0
    text = text.strip()
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            raise ValueError('не разобран образ, позиция %d' % pos)
        pos = m.end()
        if m.group(1):
            item = []
            stack[-1].append(item)
            stack.append(item)
        elif m.group(2):
            stack.pop()
        elif m.group(3):
            pass
        elif m.group(4) is not None:
            stack[-1].append(m.group(4).replace('""', '"'))
        else:
            stack[-1].append(m.group(5).strip())
    return stack[0][0]


class Image:
    def __init__(self, source):
        """source - путь к файлу образа или сам образ (bytes)."""
        if isinstance(source, bytes):
            text = source.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')
        else:
            with open(source, encoding='utf-8-sig') as f:
                text = f.read()
        tree = parse_braces(text)
        sec = {x[0]: x for x in tree[1:] if isinstance(x, list) and x}
        self.code = [(int(a), int(b)) for a, b in sec['Cmd'][3:]]
        # в образе пустого модуля есть только команды
        self.consts = sec.get('Const', [])[2:]
        self.mvars = sec.get('Var', [])[2:]
        self.procs = sec.get('Proc', [])[2:]


def section(proc, name):
    """Элементы раздела процедуры ('Var', 'DefPrm', 'Lbl'); разделы могут отсутствовать."""
    for item in proc[4:]:
        if isinstance(item, list) and item and item[0] == name:
            return item[2:]
    return []


# ---------------------------------------------------------------- выражения

P_OR, P_AND, P_NOT, P_CMP, P_ADD, P_MUL, P_NEG, P_ATOM = range(1, 9)

BINARY = {24: ('+', P_ADD), 25: ('-', P_ADD), 26: ('*', P_MUL), 27: ('/', P_MUL),
          28: ('%', P_MUL), 33: ('=', P_CMP), 34: ('<>', P_CMP), 35: ('>', P_CMP),
          36: ('<', P_CMP), 37: ('>=', P_CMP), 38: ('<=', P_CMP)}

LITERALS = {6: 'Ложь', 7: 'Истина', 8: 'Неопределено', 9: 'NULL', 10: ''}

# код: (имя, число параметров)
BUILTINS = {
    53: ('СтрДлина', 1), 54: ('СокрЛ', 1), 55: ('СокрП', 1), 56: ('СокрЛП', 1),
    57: ('Лев', 2), 58: ('Прав', 2), 59: ('Сред', 3), 60: ('Найти', 2),
    61: ('ВРег', 1), 62: ('НРег', 1), 63: ('Символ', 1), 64: ('КодСимвола', 2), 65: ('ПустаяСтрока', 1),
    66: ('Цел', 1), 67: ('Окр', 2), 70: ('Число', 1), 71: ('Строка', 1),
    72: ('Дата', 1), 73: ('Дата', 3), 75: ('ДобавитьМесяц', 2),
    76: ('НачалоМесяца', 1), 77: ('КонецМесяца', 1), 80: ('НачалоГода', 1),
    81: ('КонецГода', 1), 82: ('Год', 1), 83: ('Месяц', 1), 84: ('День', 1),
    85: ('Час', 1), 86: ('Минута', 1), 88: ('ДеньГода', 1), 90: ('ДеньНедели', 1),
    91: ('НачалоНедели', 1), 92: ('КонецНедели', 1), 93: ('НачалоДня', 1), 94: ('КонецДня', 1),
    95: ('НачалоЧаса', 1), 96: ('КонецЧаса', 1), 97: ('НачалоМинуты', 1),
    99: ('ТекущаяДата', 0), 100: ('СтрЗаменить', 3), 101: ('СтрЧислоСтрок', 1),
    102: ('СтрПолучитьСтроку', 2),
    106: ('ОписаниеОшибки', 0), 107: ('ТипЗнч', 1), 108: ('Тип', 1),
    110: ('Формат', 2), 117: ('Log', 1), 128: ('ИнформацияОбОшибке', 0),
}
# вместо пропущенного последнего параметра компилятор подставляет -1
OMITTED_AS_MINUS_ONE = {'Сред', 'КодСимвола'}
VARARG_BUILTINS = {103: 'Мин', 104: 'Макс'}


class E:
    def __init__(self, text, prec=P_ATOM):
        self.text = text
        self.prec = prec

    def wrap(self, need):
        return '(' + self.text + ')' if self.prec < need else self.text


class Unknown(Exception):
    pass


# ---------------------------------------------------------------- декомпиляция

class Decompiler:
    def __init__(self, img):
        self.img = img
        self.code = img.code
        self.locals = img.mvars
        self.out = []          # (номер строки или None, отступ, текст)
        self.line = 0
        self.proc_end = None
        self.labels = []       # (имя, позиция) меток текущей процедуры
        self.placed = set()    # уже выведенные метки

    def set_proc(self, p):
        self.locals = section(p, 'Var')
        self.labels = [(name, int(pos)) for name, pos in section(p, 'Lbl')]
        self.placed = set()

    def place_labels(self, i, depth):
        for name, pos in self.labels:
            if pos == i and name not in self.placed:
                self.placed.add(name)
                number = self.arg(i) - 1 if self.op(i) == 1 else None
                self.emit(number, depth, name + ':')

    # -- вспомогательное
    def op(self, i):
        return self.code[i][0] if 0 <= i < len(self.code) else None

    def arg(self, i):
        return self.code[i][1]

    def skip_lines(self, i):
        while self.op(i) == 1:
            i += 1
        return i

    def fail(self, i, why):
        raise Unknown('%s (команда %d: %s, строка исходника %d)'
                      % (why, i, self.code[i] if i < len(self.code) else None, self.line))

    def literal(self, c):
        kind = c[0]
        val = c[1] if len(c) > 1 else ''
        if kind == 'S':
            val = val.replace('\r\n', '\n').replace('\r', '\n').replace('"', '""')
            return '"' + val.replace('\n', '\n|') + '"'
        if kind == 'N':
            return val
        if kind == 'B':
            return 'Истина' if val == '1' else 'Ложь'
        if kind == 'D':
            return "'" + (val[:8] if val.endswith('000000') else val) + "'"
        if kind == 'U':
            return 'Неопределено'
        if kind == 'L':
            return 'NULL'
        raise Unknown('неизвестный тип константы %s' % kind)

    # -- один шаг вычисления выражения; None, если команда не относится к выражению
    def step(self, i, stack, pending):
        o, a = self.code[i]
        img = self.img

        def pop():
            if not stack:
                self.fail(i, 'пустой стек')
            return stack.pop()

        def pop_args(n):
            items = [pop() for _ in range(n)][::-1]
            return items

        def argc():
            top = pop()
            if not isinstance(top, int):
                self.fail(i, 'нет числа параметров')
            return top

        def call_text(name, items):
            return name + '(' + ', '.join(x.text for x in items) + ')'

        if o == 1:
            return i + 1
        if o == 2:
            stack.append(E(img.mvars[a][0]))
        elif o == 3:
            stack.append(E(self.locals[a][0]))
        elif o == 4:
            c = img.consts[a]
            stack.append(E(self.literal(c)))
        elif o in LITERALS:
            stack.append(E(LITERALS[o]))
        elif o == 12:
            stack.append(E(pop().wrap(P_ATOM) + '.' + img.consts[a][1]))
        elif o == 13:
            idx = pop()
            stack.append(E(pop().wrap(P_ATOM) + '[' + idx.text + ']'))
        elif o == 17:
            pass
        elif o == 18:
            stack.append(a)
        elif o in (19, 20, 21):
            # вызов процедуры - это действие, стек не трогаем
            if o == 20 or (o == 19 and self.op(i + 1) != 5):
                return None
            n = argc()
            items = pop_args(n)
            if o == 19:
                text = call_text(img.procs[a][0], items)
            else:
                text = call_text(pop().wrap(P_ATOM) + '.' + img.consts[a][1], items)
                if self.op(i + 1) != 5:
                    self.fail(i, 'функция без получения результата')
            stack.append(E(text))
            return i + 2
        elif o == 51:
            n = argc()
            items = pop_args(n)
            name = 'Новый ' + img.consts[a][1]
            stack.append(E(call_text(name, items) if items else name))
        elif o == 111:
            items = pop_args(2)
            if items[1].text == 'Неопределено':
                items = items[:1]
            stack.append(E(call_text('Новый', items)))
        elif o in BUILTINS:
            name, n = BUILTINS[o]
            items = pop_args(n)
            if name in OMITTED_AS_MINUS_ONE and items[-1].text == '-1':
                items.pop()
            while items and items[-1].text == '':
                items.pop()
            stack.append(E(call_text(name, items)))
        elif o in VARARG_BUILTINS:
            stack.append(E(call_text(VARARG_BUILTINS[o], pop_args(argc()))))
        elif o in BINARY:
            sym, prec = BINARY[o]
            right = pop()
            left = pop()
            stack.append(E('%s %s %s' % (left.wrap(prec), sym, right.wrap(prec + 1)), prec))
        elif o == 23:
            stack.append(E('-' + pop().wrap(P_NEG), P_NEG))
        elif o == 29:
            stack.append(E('Не ' + pop().wrap(P_NOT), P_NOT))
        elif o in (30, 31):
            pending.append((a, 'И' if o == 30 else 'ИЛИ', P_AND if o == 30 else P_OR))
        elif o == 69:
            if not pending or pending[-1][0] != i + 1:
                self.fail(i, 'логическая операция без пары')
            _, word, prec = pending.pop()
            right = pop()
            left = pop()
            stack.append(E('%s %s %s' % (left.wrap(prec), word, right.wrap(prec + 1)), prec))
        elif o == 40:
            # тернарный оператор ?(условие, да, нет)
            parts = self.ternary(i)
            if parts is None:
                return None
            yes, no, end = parts
            cond = pop()
            stack.append(E('?(%s, %s, %s)' % (cond.text, yes.text, no.text)))
            return end
        else:
            return None
        return i + 1

    def pure(self, i, end):
        """Значение участка [i, end), если это чистое выражение, иначе None."""
        stack, pending = [], []
        while i < end:
            try:
                nxt = self.step(i, stack, pending)
            except Unknown:
                return None
            if nxt is None:
                return None
            i = nxt
        if i == end and len(stack) == 1 and isinstance(stack[0], E):
            return stack[0]
        return None

    def ternary(self, i):
        f = self.arg(i)
        if f <= i or self.op(f - 1) != 39 or self.arg(f - 1) <= f:
            return None
        end = self.arg(f - 1)
        yes = self.pure(i + 1, f - 1)
        if yes is None:
            return None
        no = self.pure(f, end)
        if no is None:
            return None
        return yes, no, end

    def expr(self, i):
        """Читает выражения до первой команды-действия. Возвращает (стек, позиция)."""
        stack, pending = [], []
        while i < len(self.code):
            nxt = self.step(i, stack, pending)
            if nxt is None:
                break
            i = nxt
        return stack, i

    def emit(self, line, depth, text):
        self.out.append((line, depth, text))

    # -- блок операторов [i, end)
    def block(self, i, end, depth, loop):
        while i < end:
            self.place_labels(i, depth)
            nxt = self.statement(i, end, depth, loop)
            if nxt <= i:
                self.fail(i, 'разбор не продвигается')
            i = nxt
        if i != end:
            self.fail(i - 1, 'блок вышел за границу %d' % end)
        self.place_labels(end, depth)

    def statement(self, i, end, depth, loop):
        start = i
        first_line = None
        while i < end and self.op(i) == 1:
            first_line = self.line = self.arg(i)
            i += 1
        if i >= end:
            return i
        if first_line is None:
            first_line = self.line
        o, a = self.code[i]

        if o == 22:
            return i + 1
        if o == 50 and self.op(i + 1) == 42:      # выход из цикла перед переходом
            i += 1
            o, a = self.code[i]
        if o == 42:
            self.emit(first_line, depth, 'Перейти %s;' % self.labels[a][0])
            return i + 1
        if o == 44:
            return self.try_block(i, first_line, depth, loop)
        if o == 46:
            self.fail(i, 'неожиданный КонецПопытки')
        if o == 48:
            return self.for_loop(i, first_line, depth)
        if o == 45:
            j = self.skip_lines(i + 1)
            if self.op(j) != 39:
                self.fail(i, 'выход из Попытки без перехода')
            if self.skip_lines(self.arg(j)) == self.proc_end:
                self.emit(first_line, depth, 'Возврат;')
                return j + 1
            return j                          # Прервать / Продолжить из Попытки
        if o == 39:
            if loop and a in loop[0]:
                self.emit(first_line, depth, 'Прервать;')
            elif loop and a in loop[1]:
                self.emit(first_line, depth, 'Продолжить;')
            else:
                self.fail(i, 'неразобранный переход')
            return i + 1
        stack, i = self.expr(i)
        o, a = self.code[i]

        if o == 16:
            if len(stack) != 2:
                self.fail(i, 'присваивание: в стеке %d значений' % len(stack))
            target, value = stack
            if not target.text.startswith('0'):
                self.emit(first_line, depth, '%s = %s;' % (target.text, value.text))
            return i + 1
        if o in (19, 20):
            n = stack.pop()
            items = [stack.pop() for _ in range(n)][::-1]
            if o == 19:
                name = self.img.procs[a][0]
            else:
                name = stack.pop().text + '.' + self.img.consts[a][1]
            if stack:
                self.fail(i, 'лишние значения перед вызовом')
            self.emit(first_line, depth, '%s(%s);' % (name, ', '.join(x.text for x in items)))
            return i + 1
        if o == 45 and len(stack) == 1:
            self.emit(first_line, depth, 'Возврат %s;' % stack[0].text)
            return self.after_return(i + 1)
        if o == 52 and len(stack) == 1:
            self.emit(first_line, depth, 'Выполнить(%s);' % stack[0].text)
            return i + 1
        if o == 47:
            text = 'ВызватьИсключение %s;' % stack[0].text if a else 'ВызватьИсключение;'
            self.emit(first_line, depth, text)
            return i + 1
        if o == 40 and len(stack) == 1:
            f = a
            back = self.arg(f - 1) if self.op(f - 1) == 39 else None
            if back is None:
                self.fail(i, 'условие без парного перехода')
            if back < i:                      # обратный переход - это цикл Пока
                if back < start:
                    self.fail(i, 'переход назад за начало цикла')
                return self.while_loop(i, stack[0], first_line, depth, back)
            return self.if_block(i, stack[0], first_line, depth, loop)
        self.fail(i, 'неизвестная команда')

    def after_return(self, i):
        j = self.skip_lines(i)
        if self.op(j) == 39 and self.skip_lines(self.arg(j)) == self.proc_end:
            return j + 1
        self.fail(j, 'Возврат без перехода в конец')

    def closer(self, i):
        """Строка и позиция после отметки строки закрывающего слова."""
        if self.op(i) == 1:
            self.line = self.arg(i)
            return self.arg(i), i + 1
        return self.line, i

    def if_block(self, i, cond, line, depth, loop):
        self.emit(line, depth, 'Если %s Тогда' % cond.text)
        f = self.arg(i)
        e = self.arg(f - 1)
        self.block(i + 1, f - 1, depth + 1, loop)
        while e > f:
            j = f
            else_line = None
            while self.op(j) == 1:
                if else_line is None:
                    else_line = self.arg(j)
                j += 1
            stack, pending = [], []
            k = j
            try:
                while k < e:
                    nxt = self.step(k, stack, pending)
                    if nxt is None:
                        break
                    k = nxt
            except Unknown:
                stack = []
            is_elseif = False
            if len(stack) == 1 and self.op(k) == 40:
                f2 = self.arg(k)
                is_elseif = (k < f2 <= e and self.op(f2 - 1) == 39
                             and self.arg(f2 - 1) == e)
            if not is_elseif:
                self.emit(else_line - 1 if else_line else None, depth, 'Иначе')
                self.block(f, e, depth + 1, loop)
                break
            self.line = else_line or self.line
            self.emit(else_line, depth, 'ИначеЕсли %s Тогда' % stack[0].text)
            f = self.arg(k)
            self.block(k + 1, f - 1, depth + 1, loop)
        end_line, nxt = self.closer(e)
        self.emit(end_line, depth, 'КонецЕсли;')
        return nxt

    def while_loop(self, i, cond, line, depth, start):
        self.emit(line, depth, 'Пока %s Цикл' % cond.text)
        e = self.arg(i)
        tail = e - 1                       # обратный переход
        close = tail
        if self.op(close - 1) == 1:
            close -= 1
        end_line = self.arg(close) if close < tail else None
        self.block(i + 1, close, depth + 1, ({e}, set(range(close, tail)) | {start}))
        self.emit(end_line, depth, 'КонецЦикла;')
        return e

    def for_loop(self, i, line, depth):
        if self.op(i + 1) != 49:
            self.fail(i, 'неизвестный вид цикла')
        stack, j = self.expr_until(i + 2, (14, 16))
        if self.op(j) == 14:                                   # Для Каждого
            collection = stack[-1]
            start = j + 2
            k = self.skip_lines(start)
            while self.op(k) != 40:
                k += 1
            e = self.arg(k)
            body = k + 1
            body = self.skip_lines(body)
            var = self.locals[self.arg(body)][0]
            body += 6                 # X = 0X; 0X = Неопределено;
            tail = e - 1              # 39>start
            head = 'Для Каждого %s Из %s Цикл' % (var, collection.text)
        else:                                                  # Для ... По
            limit = stack[-1]
            if not self.out or ' = ' not in self.out[-1][2]:
                self.fail(i, 'нет начального значения счётчика')
            line, depth_prev, init = self.out.pop()
            start = j + 1
            k = start
            while self.op(k) != 40:
                k += 1
            e = self.arg(k)
            body = k + 1
            tail = e - 3              # X, 43, 39>start
            head = 'Для %s По %s Цикл' % (init.rstrip(';'), limit.text)
        self.emit(line, depth, head)
        close = tail
        if close > body and self.op(close - 1) == 1:
            close -= 1
        end_line = self.arg(close) if close < tail else None
        loop = ({e}, set(range(close, tail + 1)) | {start})
        self.block(body, close, depth + 1, loop)
        self.emit(end_line, depth, 'КонецЦикла;')
        return e + 1

    def expr_until(self, i, stops):
        stack, pending = [], []
        while self.op(i) not in stops:
            i = self.step(i, stack, pending)
            if i is None:
                self.fail(0, 'не разобран заголовок цикла')
        return stack, i

    def try_block(self, i, line, depth, loop):
        handler = self.arg(i)
        j = handler - 1                    # 39>после КонецПопытки
        if self.op(j) != 39 or self.op(j - 1) != 45 or self.arg(j - 1) != 1:
            self.fail(i, 'неизвестное устройство Попытки')
        e = self.arg(j)
        # перед командой 44 стоит отметка предыдущего оператора,
        # поэтому строку "Попытка" берём по первому оператору внутри блока
        if self.op(i + 1) == 1:
            line = self.arg(i + 1) - 1
        self.emit(line, depth, 'Попытка')
        self.block(i + 1, j - 1, depth + 1, loop)
        if self.op(e - 1) != 46:
            self.fail(e - 1, 'нет КонецПопытки')
        k = self.skip_lines(handler)
        except_line = self.arg(handler) - 1 if k > handler else None
        self.emit(except_line, depth, 'Исключение')
        close = e - 1
        if close > handler and self.op(close - 1) == 1:
            close -= 1
        end_line = self.arg(close) if close < e - 1 else None
        self.block(handler, close, depth + 1, loop)
        self.emit(end_line, depth, 'КонецПопытки;')
        return e

    # -- модуль целиком
    def header(self, p):
        name, flags, nparams = p[0], int(p[1]), int(p[2])
        variables = section(p, 'Var')
        defaults = section(p, 'DefPrm')
        params = []
        for n in range(nparams):
            text = variables[n][0]
            if int(variables[n][1]) == 13:          # передача параметра по значению
                text = 'Знач ' + text
            d =defaults[n] if n < len(defaults) else ['']
            if d and d[0] != '':
                text += ' = ' + self.literal(d)
            params.append(text)
        kind = 'Функция' if flags & 1 else 'Процедура'
        export = ' Экспорт' if flags & 16 else ''
        return kind, '%s %s(%s)%s' % (kind, name, ', '.join(params), export)

    def run(self):
        own = sorted((p for p in self.img.procs if not int(p[1]) & 32), key=lambda p: int(p[3]))
        module_vars = [v for v in self.img.mvars if int(v[1]) != 2]
        for v in module_vars:
            self.emit(None, 0, 'Перем %s%s;' % (v[0], ' Экспорт' if int(v[1]) & 16 else ''))

        covered = 0
        for p in own:
            start = int(p[3])
            end = start
            while self.op(end) != 22:
                end += 1
            self.module_body(covered, start)
            self.set_proc(p)
            self.proc_end = end
            kind, head = self.header(p)
            first = self.arg(start) if self.op(start) == 1 else None
            mark = len(self.out)
            self.emit(None, 0, '')
            self.emit(first - 1 if first else None, 0, head)
            body_end = end
            if body_end > start and self.op(body_end - 1) == 1:
                body_end -= 1
            end_line = self.arg(body_end) if body_end < end else None
            body_mark = len(self.out)
            self.block(start, body_end, 1, None)
            self.declare_locals(p, body_mark)
            self.emit(end_line, 0,'Конец%s' % ('Функции' if kind == 'Функция' else 'Процедуры'))
            if mark == 0:
                del self.out[0]
            covered = end + 1
        self.module_body(covered, len(self.code))
        return self.render()

    def declare_locals(self, p, mark):
        """Добавляет Перем для локальных переменных, которые без объявления не определятся.

        Объявление не порождает команд, поэтому восстанавливается по тексту: оно нужно,
        если первое упоминание переменной - не присваивание ей и не заголовок цикла,
        или если одноимённое имя есть в контексте модуля.
        """
        variables = section(p, 'Var')
        body = '\n'.join(text for _, _, text in self.out[mark:])
        body = re.sub(r'"(?:[^"]|"")*"', '""', body)       # строки не считаются
        body = re.sub(r'\bНовый \w+', 'Новый', body)       # имена типов тоже
        context = {v[0].lower() for v in self.img.mvars}
        names = []
        for v in variables[int(p[2]):]:                    # параметры пропускаем
            name = v[0]
            if int(v[1]) != 1 or name.startswith('0'):     # 0... - служебные
                continue
            word = r'(?<![\w.])%s(?![\w(])' % re.escape(name)
            first = re.search(word, body, re.IGNORECASE)
            if not first:
                continue
            if name.lower() not in context:
                before = body[body.rfind('\n', 0, first.start()) + 1:first.start()]
                after = body[first.end():].split(';\n')[0].split(';')[0]
                if re.fullmatch(r'\t*Для (Каждого )?', before):
                    continue
                if (not before.strip() and after.startswith(' = ')
                        and not re.search(word, after, re.IGNORECASE)):
                    continue
            names.append(name)
        if not names:
            return
        # строка заголовка сдвигается вверх, чтобы не поехала нумерация тела
        number, depth, head = self.out[mark - 1]
        if number and number > 1:
            self.out[mark - 1] = (number - 1, depth, head)
        self.out.insert(mark, (number, 1, 'Перем %s;' % ', '.join(names)))

    def module_body(self, i, end):
        if not any(o not in (1, 22) for o, _ in self.code[i:end]):
            return
        self.locals = self.img.mvars
        self.labels = []
        self.proc_end = end - 1
        self.emit(None, 0, '')
        while end > i and self.op(end - 1) in (1, 22):
            end -= 1
        self.proc_end = end
        while self.proc_end < len(self.code) and self.op(self.proc_end) != 22:
            self.proc_end += 1
        self.block(i, end, 0, None)

    def render(self):
        """Расставляет строки по номерам исходника (там были пустые строки и комментарии)."""
        lines = []
        for number, depth, text in self.out:
            if text == '':
                continue
            if number:
                while len(lines) < number - 1:
                    lines.append('')
            if re.match(r'(Процедура|Функция) ', text) and lines and lines[-1] != '':
                lines.append('')
            parts = ('\t' * depth + text).split('\n')
            lines.append(parts[0])
            lines.extend('\t' * depth + part for part in parts[1:])
        return '\n'.join(lines).rstrip() + '\n'


def main():
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    folder = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__))
    paths = sorted(glob.glob(os.path.join(folder, '*.image.txt')))
    failed = 0
    for path in paths:
        name = os.path.basename(path)
        target = path[:-len('.image.txt')] + '.bsl'
        try:
            text = Decompiler(Image(path)).run()
        except Exception as error:
            failed += 1
            print('ОШИБКА %s: %s: %s' % (name, type(error).__name__, error))
            continue
        with open(target, 'w', encoding='utf-8-sig', newline='\n') as f:   # LF, как в конфигурации
            f.write(text)
    print('Всего: %d, успешно: %d, с ошибками: %d' % (len(paths), len(paths) - failed, failed))


if __name__ == '__main__':
    main()
