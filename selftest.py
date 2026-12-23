#!/usr/bin/env python3
"""Офлайн-тесты mwnote: конфиг, sqlite, MediaWiki, диалоги, MUC-права."""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from slixmpp import JID, Message, Presence

import bot as bot_module
from bot import (MwnoteBot, attach_markup, build_markup, match_addressed,
                 split_chunks)
from config import Config
from core import MwnoteCore
from mediawiki import MediaWikiClient, MediaWikiError
from notes import (NoteAlreadyDeletedError, NoteEmptyError, NoteIndexError,
                   NoteService, make_summary, parse_items)
from storage import Storage
import texts

FAILED = []


def check(name, condition, extra=''):
    status = 'ok' if condition else 'FAIL'
    print('[%s] %s %s' % (status, name, extra))
    if not condition:
        FAILED.append(name)


CONFIG_TEXT = '''# mwnote test config
[jabber]
jid = bot@example.com
password = secret
resource = test
host =
port =

[admins]
# keep this comment
list = admin@example.com

[muc]
min_role = moderator
default_nick =
autojoin = true
editor_hat_title = Editor

[wiki]
url =
user =
password =

[storage]
db_path = test.sqlite3

[interface]
language = ru
chat_markers = true
'''


class FakeWiki:

    def __init__(self):
        self.pages = {}
        self.revision = 0
        self.logged_in = False
        self.requests = []
        self.summaries = []

    @staticmethod
    def _get(params, key, default=''):
        values = params.get(key)
        return values[0] if values else default

    def handle(self, method, path, query, form):
        self.requests.append((method, path, query, form))
        if path != '/w/api.php':
            return 404, {'error': {'code': 'http404', 'info': 'not found'}}
        params = form if method == 'POST' else query
        action = self._get(params, 'action')
        if action == 'query':
            meta = self._get(params, 'meta')
            if meta == 'siteinfo':
                return 200, {'query': {'general': {'sitename': 'Fake'}}}
            if meta == 'tokens':
                if self._get(params, 'type') == 'login':
                    return 200, {'query': {'tokens': {
                        'logintoken': 'LOGIN'}}}
                return 200, {'query': {'tokens': {'csrftoken': 'CSRF'}}}
            if self._get(params, 'prop') == 'revisions':
                title = self._get(params, 'titles')
                page = self.pages.get(title)
                if page is None:
                    return 200, {'query': {'pages': {'-1': {
                        'title': title, 'missing': ''}}}}
                return 200, {'query': {'pages': {'1': {
                    'pageid': 1,
                    'title': page['title'],
                    'revisions': [{
                        'timestamp': page['timestamp'],
                        'slots': {'main': {'content': page['text']}},
                    }],
                }}}}
        if action == 'login':
            user = self._get(params, 'lgname')
            password = self._get(params, 'lgpassword')
            token = self._get(params, 'lgtoken')
            if token != 'LOGIN':
                return 200, {'login': {'result': 'NeedToken',
                                       'token': 'LOGIN'}}
            if user == 'admin' and password == 'secret':
                self.logged_in = True
                return 200, {'login': {'result': 'Success'}}
            return 200, {'login': {'result': 'Failed',
                                   'reason': 'bad password'}}
        if action == 'edit':
            if self._get(params, 'token') != 'CSRF':
                return 200, {'error': {'code': 'badtoken',
                                       'info': 'bad token'}}
            title = self._get(params, 'title')
            text = self._get(params, 'text')
            createonly = self._get(params, 'createonly') == '1'
            basetimestamp = self._get(params, 'basetimestamp')
            if createonly and title in self.pages:
                return 200, {'error': {'code': 'articleexists',
                                       'info': 'exists'}}
            if basetimestamp and title in self.pages:
                if self.pages[title]['timestamp'] != basetimestamp:
                    return 200, {'error': {'code': 'editconflict',
                                           'info': 'conflict'}}
            self.summaries.append(
                (title, self._get(params, 'summary'), createonly))
            self.revision += 1
            timestamp = '2026-01-01T00:00:%02dZ' % self.revision
            self.pages[title] = {
                'title': title,
                'text': text,
                'timestamp': timestamp,
            }
            return 200, {'edit': {'result': 'Success', 'title': title}}
        return 200, {'error': {'code': 'unknown', 'info': str(params)}}


class FakeHandler(BaseHTTPRequestHandler):

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        self._serve('GET')

    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        body = self.rfile.read(length).decode('utf-8') if length else ''
        self._serve('POST', body)

    def _serve(self, method, body=''):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query, keep_blank_values=True)
        form = parse_qs(body, keep_blank_values=True) if body else {}
        status, payload = self.server.state.handle(
            method, parsed.path, query, form)
        data = json.dumps(payload).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeServer:

    def __init__(self):
        self.state = FakeWiki()
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), FakeHandler)
        self.httpd.state = self.state
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.url = 'http://127.0.0.1:%d' % self.httpd.server_port

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


async def test_config_and_storage(tmp):
    config_path = os.path.join(tmp, 'mwnote.conf')
    with open(config_path, 'w', encoding='utf-8') as handle:
        handle.write(CONFIG_TEXT)
    cfg = Config(config_path)
    check('config: jid', cfg.jabber_jid == 'bot@example.com')
    check('config: admins', cfg.admins == ['admin@example.com'])
    check('config: db path absolute', os.path.isabs(cfg.db_path))
    check('config: min role', cfg.muc_min_role == 'moderator')
    check('config: editor hat title', cfg.muc_editor_hat_title == 'Editor')
    cfg.set_admins(['admin@example.com', 'second@example.com'])
    with open(config_path, 'r', encoding='utf-8') as handle:
        text = handle.read()
    check('config: comment preserved', '# keep this comment' in text)
    cfg2 = Config(config_path)
    check('config: admins persisted',
          cfg2.admins == ['admin@example.com', 'second@example.com'])

    storage = Storage(cfg2.db_path)
    storage.save_wiki('https://wiki.example.com', 'admin', 'secret')
    settings = storage.wiki_settings()
    check('storage: wiki settings', settings['user'] == 'admin')
    storage.set_page('user:admin@example.com', 'Page')
    check('storage: page', storage.get_page('user:admin@example.com') == 'Page')
    storage.add_room('room@conf.example.com', 'bot')
    check('storage: room list',
          storage.list_rooms() == [('room@conf.example.com', 'bot')])
    storage.remove_room('room@conf.example.com')
    check('storage: room removed', storage.list_rooms() == [])
    mode = oct(os.stat(cfg2.db_path).st_mode & 0o777)
    check('storage: db mode 600', mode == '0o600', mode)
    storage.save_wiki('', '', '')
    storage.close()


async def test_notes_and_mediawiki(tmp, server):
    client = MediaWikiClient(server.url)
    ok = await asyncio.to_thread(client.login, 'admin', 'secret')
    check('mediawiki: login', ok is True)
    check('mediawiki: api discovery', client.api_url.endswith('/w/api.php'),
          client.api_url)
    page = await asyncio.to_thread(client.get_page, 'Test page')
    check('mediawiki: missing page', not page.exists)
    await asyncio.to_thread(client.edit_page, 'Test page', 'hello',
                            'create', True)
    page = await asyncio.to_thread(client.get_page, 'Test page')
    check('mediawiki: created page', page.exists and page.text == 'hello')
    await asyncio.to_thread(client.edit_page, 'Test page', 'hello world',
                            'update', False, page.timestamp)
    page = await asyncio.to_thread(client.get_page, 'Test page')
    check('mediawiki: edited page', page.text == 'hello world')

    bad = MediaWikiClient(server.url)
    try:
        await asyncio.to_thread(bad.login, 'admin', 'wrong')
        failed = False
    except MediaWikiError:
        failed = True
    check('mediawiki: wrong password rejected', failed)

    check('notes: summary without actor',
          make_summary('изменение заметок') == 'mwnote: изменение заметок')
    check('notes: summary normalized actor',
          make_summary('добавление заметки', ' bad\n nick ')
          == 'mwnote: добавление заметки (bad nick)')

    service = NoteService(client)
    title, items = await service.list_notes('Note page', actor='testnick')
    check('notes: new page empty', title == 'Note page' and items == [])
    check('notes: creation summary actor',
          server.state.summaries[-1] == (
              'Note page',
              'mwnote: создана страница заметок (testnick)', True),
          server.state.summaries[-1])
    _, number, value = await service.add_note(
        'Note page', 'Первая', actor='testnick')
    check('notes: add first', (number, value) == (1, 'Первая'))
    check('notes: add summary actor',
          server.state.summaries[-1][1]
          == 'mwnote: добавление заметки (testnick)',
          server.state.summaries[-1])
    _, number, _ = await service.add_note('Note page', 'Вторая')
    check('notes: add second', number == 2)
    check('notes: add summary without actor',
          server.state.summaries[-1][1] == 'mwnote: добавление заметки',
          server.state.summaries[-1])
    _, items = await service.list_notes('Note page')
    check('notes: list',
          [item.text for item in items]
          == ['Первая (добавлено testnick)', 'Вторая'], items)
    _, number, value = await service.delete_note(
        'Note page', 2, actor='testnick')
    check('notes: delete', (number, value) == (2, 'Вторая'))
    check('notes: delete summary actor',
          server.state.summaries[-1][1]
          == 'mwnote: удаление заметки (testnick)',
          server.state.summaries[-1])
    text = server.state.pages['Note page']['text']
    check('notes: soft delete line',
          '# <s>Вторая (удалено testnick)</s>' in text, text)
    _, items = await service.list_notes('Note page')
    check('notes: list after delete',
          [item.text for item in items]
          == ['Первая (добавлено testnick)'], items)
    _, all_items = await service.list_notes('Note page', full=True)
    check('notes: full list after delete',
          [(item.number, item.text, item.deleted) for item in all_items]
          == [(1, 'Первая (добавлено testnick)', False),
              (2, 'Вторая (удалено testnick)', True)], all_items)
    try:
        await service.delete_note('Note page', 2)
        already_deleted = False
    except NoteAlreadyDeletedError as exc:
        already_deleted = exc.number == 2
    check('notes: already deleted', already_deleted)

    server.state.pages['Preserve'] = {
        'title': 'Preserve',
        'text': '== Заголовок ==\n# one\n## nested\n# two\n\nХвост\n',
        'timestamp': '2026-01-01T00:00:00Z',
    }
    await service.add_note('Preserve', 'three')
    text = server.state.pages['Preserve']['text']
    check('notes: heading preserved', '== Заголовок ==' in text)
    check('notes: nested list preserved', '## nested' in text)
    check('notes: tail preserved', 'Хвост' in text)
    check('notes: added after list', text.index('# three') < text.index('Хвост'))
    await service.delete_note('Preserve', 2)
    text = server.state.pages['Preserve']['text']
    check('notes: deleted line', '# two' not in text)
    check('notes: soft delete markup', '# <s>two</s>' in text)
    check('notes: delete preserved heading', '== Заголовок ==' in text)
    parsed = parse_items(text)
    check('notes: soft delete numbering',
          [(item.number, item.text, item.deleted) for item in parsed]
          == [(1, 'one', False), (2, 'two', True),
              (3, 'three', False)], parsed)
    _, active = await service.list_notes('Preserve')
    check('notes: active list numbers',
          [(item.number, item.text) for item in active]
          == [(1, 'one'), (3, 'three')], active)
    _, full = await service.list_notes('Preserve', full=True)
    check('notes: full list includes deleted',
          [(item.number, item.text, item.deleted) for item in full]
          == [(1, 'one', False), (2, 'two', True),
              (3, 'three', False)], full)
    _, number, _ = await service.add_note('Preserve', 'four')
    check('notes: add after deleted gets next number', number == 4)
    text = server.state.pages['Preserve']['text']
    check('notes: new note after last',
          text.index('# <s>two</s>') < text.index('# three')
          < text.index('# four'), text)
    parsed = parse_items('# a\n## nested\n# b\n')
    check('notes: parser ignores nested',
          [item.text for item in parsed] == ['a', 'b'])
    parsed = parse_items('# a\n# <S>b</S>\n# c\n')
    check('notes: parser recognizes deleted',
          [(item.number, item.text, item.deleted) for item in parsed]
          == [(1, 'a', False), (2, 'b', True),
              (3, 'c', False)], parsed)

    server.state.pages['Attr'] = {
        'title': 'Attr',
        'text': '# старая строка\n',
        'timestamp': '2026-01-01T00:00:10Z',
    }
    _, number, value = await service.add_note(
        'Attr', 'тестовая строка', actor=' rain\n name ')
    check('notes: attribution add result',
          (number, value) == (2, 'тестовая строка'))
    text = server.state.pages['Attr']['text']
    check('notes: attribution added',
          '# тестовая строка (добавлено rain name)' in text, text)
    _, active = await service.list_notes('Attr')
    check('notes: attribution in list',
          [item.text for item in active]
          == ['старая строка', 'тестовая строка (добавлено rain name)'],
          active)
    await service.delete_note('Attr', 2, actor='rain2')
    text = server.state.pages['Attr']['text']
    check('notes: attribution deleted',
          '# <s>тестовая строка (добавлено rain name, '
          'удалено rain2)</s>' in text, text)
    await service.delete_note('Attr', 1, actor='rain2')
    text = server.state.pages['Attr']['text']
    check('notes: attribution old note',
          '# <s>старая строка (удалено rain2)</s>' in text, text)
    _, full = await service.list_notes('Attr', full=True)
    check('notes: attribution full list',
          [(item.number, item.text, item.deleted) for item in full]
          == [(1, 'старая строка (удалено rain2)', True),
              (2, 'тестовая строка (добавлено rain name, '
                  'удалено rain2)', True)], full)

    server.state.pages['Edit'] = {
        'title': 'Edit',
        'text': ('# строка (добавлено rain)\n'
                 '# старая строка\n'
                 '  # с отступом (добавлено rain)\n'),
        'timestamp': '2026-01-01T00:00:20Z',
    }
    _, number, value, changed = await service.edit_note(
        'Edit', 1, 'новая строка', actor='rain2')
    check('notes: edit replace result',
          (number, value, changed) == (1, 'новая строка', True))
    text = server.state.pages['Edit']['text']
    check('notes: edit replace markup',
          '# новая строка (добавлено rain, '
          'изменено rain2)' in text, text)
    check('notes: edit summary actor',
          server.state.summaries[-1][1]
          == 'mwnote: изменение заметки (rain2)',
          server.state.summaries[-1])
    _, number, value, changed = await service.edit_note(
        'Edit', 1, 'дополнение', actor='rain3', append=True)
    check('notes: append result',
          (number, value, changed)
          == (1, 'новая строка дополнение', True))
    text = server.state.pages['Edit']['text']
    check('notes: append markup',
          '# новая строка дополнение (добавлено rain, '
          'изменено rain3)' in text, text)
    check('notes: append replaces last editor',
          'изменено rain2' not in text, text)
    _, number, value, changed = await service.edit_note(
        'Edit', 2, 'обновлённая старая', actor='rain2')
    check('notes: edit old note result',
          (number, value, changed)
          == (2, 'обновлённая старая', True))
    text = server.state.pages['Edit']['text']
    check('notes: edit old note markup',
          '# обновлённая старая (изменено rain2)' in text, text)
    summary_count = len(server.state.summaries)
    _, number, value, changed = await service.edit_note(
        'Edit', 2, 'обновлённая старая', actor='rain2')
    check('notes: edit unchanged',
          changed is False
          and len(server.state.summaries) == summary_count)
    _, number, value, changed = await service.edit_note(
        'Edit', 2, 'обновлённая старая', actor='rain3')
    check('notes: edit same text new editor', changed is True)
    text = server.state.pages['Edit']['text']
    check('notes: edit same text updates editor',
          '# обновлённая старая (изменено rain3)' in text, text)
    _, number, value, changed = await service.edit_note(
        'Edit', 3, 'с новым отступом', actor='rain2')
    text = server.state.pages['Edit']['text']
    check('notes: edit preserves indent',
          '\n  # с новым отступом (добавлено rain, '
          'изменено rain2)\n' in text, text)
    try:
        await service.edit_note('Edit', 1, '   ', actor='rain2')
        empty_rejected = False
    except NoteEmptyError:
        empty_rejected = True
    check('notes: edit empty rejected', empty_rejected)
    try:
        await service.edit_note('Edit', 99, 'нет', actor='rain2')
        missing_rejected = False
    except NoteIndexError:
        missing_rejected = True
    check('notes: edit missing rejected', missing_rejected)
    await service.delete_note('Edit', 1, actor='rain4')
    text = server.state.pages['Edit']['text']
    check('notes: delete after edit markup',
          '# <s>новая строка дополнение (добавлено rain, '
          'изменено rain3, удалено rain4)</s>' in text, text)
    try:
        await service.edit_note('Edit', 1, 'нельзя', actor='rain2')
        deleted_edit_rejected = False
    except NoteAlreadyDeletedError as exc:
        deleted_edit_rejected = exc.number == 1
    check('notes: edit deleted rejected', deleted_edit_rejected)
    await service.delete_note('Edit', 2, actor='rain4')
    text = server.state.pages['Edit']['text']
    check('notes: delete edited old note markup',
          '# <s>обновлённая старая '
          '(изменено rain3, удалено rain4)</s>' in text, text)


async def test_core_dialogs(tmp, cfg, storage, server):
    async def join_room(room, nick):
        return True, nick

    async def leave_room(room):
        return True, None

    core = MwnoteCore(cfg, storage, 'bot', join_room=join_room,
                      leave_room=leave_room)
    user = 'admin@example.com'
    other = 'nobody@example.com'

    answer = await core.handle_direct(other, 'status')
    check('core: status empty', answer == texts.STATUS_EMPTY, answer)
    answer = core._status('user:%s' % user)
    check('core: status no wiki',
          answer == texts.STATUS_NO_WIKI % 'Page', answer)

    answer = await core.handle_direct(user, 'wiki')
    check('core: wiki prompt', answer == texts.ASK_WIKI_URL, answer)
    answer = await core.handle_direct(user, server.url)
    check('core: wiki user prompt', answer == texts.ASK_WIKI_USER, answer)
    answer = await core.handle_direct(user, 'admin')
    check('core: wiki password prompt', answer == texts.ASK_WIKI_PASSWORD,
          answer)
    answer = await core.handle_direct(user, 'secret')
    check('core: wiki saved', answer == texts.WIKI_SAVED % (
        server.url, 'admin'), answer)
    check('core: wiki persisted',
          storage.wiki_settings()['url'] == server.url)
    answer = await core.handle_direct(other, 'status')
    check('core: status no page',
          answer == texts.STATUS_NO_PAGE % server.url, answer)

    answer = await core.handle_direct(user, 'switch')
    check('core: switch prompt', answer == texts.ASK_SWITCH, answer)
    answer = await core.handle_direct(user, 'Заметки')
    check('core: switch page',
          answer == texts.SWITCHED % 'Заметки', answer)
    check('core: page stored',
          storage.get_page('user:%s' % user) == 'Заметки')
    check('core: summary direct switch',
          server.state.summaries[-1][1]
          == 'mwnote: создана страница заметок (admin)',
          server.state.summaries[-1])
    answer = await core.handle_direct(user, 'status')
    check('core: status direct',
          answer == texts.STATUS % ('Заметки', server.url), answer)

    answer = await core.handle_direct(user, '+ Сходить в магазин')
    check('core: add note', answer == texts.NOTE_ADDED % (1,
          'Сходить в магазин'), answer)
    check('core: summary direct add',
          server.state.summaries[-1][1]
          == 'mwnote: добавление заметки (admin)',
          server.state.summaries[-1])
    answer = await core.handle_direct(user, '+ Убрать в доме')
    check('core: add second note', 'Добавлен пункт 2' in answer, answer)
    answer = await core.handle_direct(user, 'list')
    check('core: list header', answer.startswith(
        texts.NOTE_LIST_HEADER % 'Заметки'), answer)
    check('core: list items', '1. Сходить в магазин' in answer
          and '2. Убрать в доме' in answer, answer)
    answer = await core.handle_direct(user, '- 2')
    check('core: delete note',
          answer == texts.NOTE_DELETED % (
              2, 'Убрать в доме (добавлено admin)'), answer)
    check('core: summary direct delete',
          server.state.summaries[-1][1]
          == 'mwnote: удаление заметки (admin)',
          server.state.summaries[-1])
    answer = await core.handle_direct(user, 'list')
    check('core: list after delete',
          'Убрать в доме' not in answer, answer)
    answer = await core.handle_direct(user, 'list-full')
    check('core: list-full header',
          answer.startswith(texts.NOTE_LIST_FULL_HEADER % 'Заметки'),
          answer)
    check('core: list-full deleted',
          '2. [удалён] Убрать в доме '
          '(добавлено admin, удалено admin)' in answer, answer)

    answer = await core.handle_direct(user, '1 = Купить продукты')
    check('core: edit direct replace',
          answer == texts.NOTE_EDITED % (1, 'Купить продукты'), answer)
    check('core: edit direct summary',
          server.state.summaries[-1][1]
          == 'mwnote: изменение заметки (admin)',
          server.state.summaries[-1])
    answer = await core.handle_direct(user, '1 + срочно')
    check('core: edit direct append',
          answer == texts.NOTE_APPENDED % (
              1, 'Купить продукты срочно'), answer)
    answer = await core.handle_direct(user, '1=Купить продукты срочно')
    check('core: edit direct unchanged',
          answer == texts.NOTE_UNCHANGED % 1, answer)
    answer = await core.handle_direct(user, '2 = Нельзя')
    check('core: edit direct deleted',
          answer == texts.NOTE_EDIT_DELETED % 2, answer)
    answer = await core.handle_direct(user, '1 =')
    check('core: edit direct empty', answer == texts.NOTE_EMPTY, answer)
    answer = await core.handle_direct(user, 'list')
    check('core: list after edit',
          '1. Купить продукты срочно '
          '(добавлено admin, изменено admin)' in answer, answer)

    answer = await core.handle_direct(user, 'add')
    check('core: add admin prompt', answer == texts.ASK_ADMIN_ADD, answer)
    answer = await core.handle_direct(user, 'second@example.com')
    check('core: add admin', answer == texts.ADMIN_ADDED, answer)
    cfg2 = Config(cfg.config_file)
    check('core: admin persisted', 'second@example.com' in cfg2.admins,
          cfg2.admins)
    answer = await core.handle_direct(user, 'del')
    check('core: del admin list', '1.' in answer and '2.' in answer, answer)
    answer = await core.handle_direct(user, '1')
    check('core: del admin', 'Адрес удалён' in answer, answer)
    answer = await core.handle_direct(user, 'del')
    answer = await core.handle_direct(user, '1')
    check('core: last admin protected', answer == texts.ADMIN_LAST, answer)

    if 'second@example.com' not in cfg.admins:
        cfg.set_admins(['admin@example.com'])

    answer = await core.handle_direct(user, 'join')
    check('core: join prompt', answer == texts.ASK_JOIN, answer)
    answer = await core.handle_direct(user, 'room@conf.example.com')
    check('core: join default nick', 'под ником bot' in answer, answer)
    check('core: room stored', storage.list_rooms() == [
        ('room@conf.example.com', 'bot')])
    answer = await core.handle_direct(user, 'join room@conf.example.com')
    check('core: already joined', answer == texts.ALREADY_JOINED %
          'room@conf.example.com', answer)
    answer = await core.handle_direct(user, 'leave')
    check('core: leave list', '1. room@conf.example.com' in answer, answer)
    answer = await core.handle_direct(user, '1')
    check('core: leave', answer == texts.LEFT % 'room@conf.example.com',
          answer)
    check('core: room removed', storage.list_rooms() == [])

    answer = await core.handle_direct(user, 'wiki')
    check('core: wiki current', answer == texts.WIKI_CURRENT % server.url,
          answer)
    answer = await core.handle_direct(user, '0')
    check('core: wiki cancel', answer == texts.WIKI_CANCELLED, answer)

    answer = await core.handle_direct(user, 'switch')
    answer = await core.handle_direct(user, 'Заметки 2')
    check('core: switch again', answer == texts.SWITCHED % 'Заметки 2',
          answer)
    answer = await core.handle_direct(user, '+ Погулять с собакой')
    check('core: add again', 'Добавлен пункт 1' in answer, answer)

    room = 'room@conf.example.com'
    answer = await core.handle_room(room, room + '/admin', 'help')
    check('core: room help detailed',
          'status' in answer and 'list-full' in answer
          and 'N = <текст>' in answer and 'N + <текст>' in answer
          and 'показать текущую страницу и адрес MediaWiki' in answer,
          answer)
    answer = await core.handle_room(room, room + '/admin', 'switch MUC page')
    check('core: room switch', answer == texts.SWITCHED % 'MUC page', answer)
    check('core: room page scope',
          storage.get_page('room:%s' % room) == 'MUC page')
    check('core: summary room switch',
          server.state.summaries[-1][1]
          == 'mwnote: создана страница заметок (admin)',
          server.state.summaries[-1])
    answer = await core.handle_room(room, room + '/admin', 'status')
    check('core: room status',
          answer == texts.STATUS % ('MUC page', server.url), answer)
    answer = await core.handle_room(room, room + '/admin', '+ Заметка в MUC')
    check('core: room add', 'Добавлен пункт 1' in answer, answer)
    check('core: summary room add',
          server.state.summaries[-1][1]
          == 'mwnote: добавление заметки (admin)',
          server.state.summaries[-1])
    answer = await core.handle_room(room, room + '/admin', 'list')
    check('core: room list', '1. Заметка в MUC' in answer, answer)
    answer = await core.handle_room(
        room, room + '/admin', '1 = Изменённая заметка')
    check('core: room edit replace',
          answer == texts.NOTE_EDITED % (
              1, 'Изменённая заметка'), answer)
    check('core: room edit summary',
          server.state.summaries[-1][1]
          == 'mwnote: изменение заметки (admin)',
          server.state.summaries[-1])
    answer = await core.handle_room(
        room, room + '/admin', '1 + дополнение')
    check('core: room append',
          answer == texts.NOTE_APPENDED % (
              1, 'Изменённая заметка дополнение'), answer)
    answer = await core.handle_room(room, room + '/admin', 'list')
    check('core: room list after edit',
          '1. Изменённая заметка дополнение '
          '(добавлено admin, изменено admin)' in answer, answer)
    answer = await core.handle_room(room, room + '/admin', '- 1')
    check('core: room delete', answer == texts.NOTE_DELETED % (
        1, 'Изменённая заметка дополнение '
           '(добавлено admin, изменено admin)'), answer)
    check('core: summary room delete',
          server.state.summaries[-1][1]
          == 'mwnote: удаление заметки (admin)',
          server.state.summaries[-1])
    answer = await core.handle_room(room, room + '/admin', 'list-full')
    check('core: room list-full',
          '1. [удалён] Изменённая заметка дополнение '
          '(добавлено admin, изменено admin, удалено admin)'
          in answer, answer)
    answer = await core.handle_room(room, room + '/admin', '1 = нельзя')
    check('core: room edit deleted',
          answer == texts.NOTE_EDIT_DELETED % 1, answer)
    answer = await core.handle_room(room, room + '/alice', 'switch')
    check('core: room switch prompt', answer == texts.ASK_SWITCH, answer)
    answer = await core.handle_room(room, room + '/bob', 'list')
    check('core: other user list works',
          answer == texts.NOTE_LIST_EMPTY % 'MUC page', answer)
    answer = await core.handle_room(room, room + '/alice', 'MUC page 2')
    check('core: other user state preserved',
          answer == texts.SWITCHED % 'MUC page 2', answer)
    check('core: summary room actor',
          server.state.summaries[-1][1]
          == 'mwnote: создана страница заметок (alice)',
          server.state.summaries[-1])
    answer = await core.handle_room(room, room + '/admin', 'add')
    check('core: room admin command blocked', answer == texts.MUC_ONLY, answer)

    answer = await core.handle_direct(user, 'unknown')
    check('core: unknown command', answer == texts.UNKNOWN, answer)


async def test_bot_helpers(tmp, cfg, storage, server):
    async def join_room(room, nick):
        return True, nick

    async def leave_room(room):
        return True, None

    core = MwnoteCore(cfg, storage, 'bot', join_room=join_room,
                      leave_room=leave_room)
    bot = MwnoteBot(cfg, storage, core, 'bot')
    check('bot: addressed with colon',
          match_addressed('бот: list', 'бот') == 'list')
    check('bot: addressed with comma',
          match_addressed('бот, switch X', 'бот') == 'switch X')
    check('bot: not addressed', match_addressed('list', 'бот') is None)
    check('bot: another bot', match_addressed('other: list', 'бот') is None)

    role = {'role': 'participant', 'affiliation': 'none'}
    bot['xep_0045'].get_jid_property = (
        lambda room, nick, prop, pfrom=None: role.get(prop))
    check('bot: participant denied',
          not bot._allowed_in_room(JID('room@conf'), 'user'))

    def hat_presence(title=None, ptype='available'):
        pres = Presence()
        pres['from'] = JID('room@conf/user')
        pres['type'] = ptype
        if title is not None:
            pres['hats'].add_hats([
                ('urn:example:hat#editor', title)])
        return pres

    bot._on_groupchat_presence(hat_presence('Editor'))
    check('bot: editor hat allowed',
          bot._allowed_in_room(JID('room@conf'), 'user'))
    bot._on_groupchat_presence(hat_presence('Other'))
    check('bot: other hat denied',
          not bot._allowed_in_room(JID('room@conf'), 'user'))
    bot._on_groupchat_presence(hat_presence('editor'))
    check('bot: hat title exact',
          not bot._allowed_in_room(JID('room@conf'), 'user'))
    bot._on_groupchat_presence(hat_presence('Editor'))
    cfg.parser.set('muc', 'editor_hat_title', '')
    check('bot: empty hat config disabled',
          not bot._allowed_in_room(JID('room@conf'), 'user'))
    cfg.parser.set('muc', 'editor_hat_title', 'Editor')
    bot._forget_room_hats(JID('room@conf'))
    check('bot: room hats forgotten',
          not bot._allowed_in_room(JID('room@conf'), 'user'))
    bot._on_groupchat_presence(hat_presence('Editor'))
    bot._on_groupchat_presence(hat_presence(None, 'unavailable'))
    check('bot: unavailable hat denied',
          not bot._allowed_in_room(JID('room@conf'), 'user'))

    role.update({'role': 'moderator'})
    check('bot: moderator allowed',
          bot._allowed_in_room(JID('room@conf'), 'user'))
    role.update({'role': 'participant', 'affiliation': 'admin'})
    check('bot: admin affiliation allowed',
          bot._allowed_in_room(JID('room@conf'), 'user'))

    chunks = split_chunks('x' * 7000, 3000)
    check('bot: chunking', len(chunks) >= 3 and all(
        len(chunk) <= 3000 for chunk in chunks), len(chunks))

    direct_lines = texts.HELP_DIRECT.splitlines()
    check('help: direct compact',
          'help - эта справка' in direct_lines
          and 'switch <страница>' not in direct_lines
          and any(line.startswith('switch <страница> - ')
                  for line in direct_lines))
    muc_lines = texts.HELP_MUC.splitlines()
    check('help: muc compact',
          'help - эта справка' in muc_lines
          and 'switch <страница>' not in muc_lines
          and any(line.startswith('switch <страница> - ')
                  for line in muc_lines))
    direct_spans = texts.markup_spans(texts.HELP_DIRECT)
    expected_direct = (
        [command for command, _ in texts.HELP_DIRECT_ENTRIES]
        + list(texts.HELP_DIRECT_COMMANDS))
    check('help: direct spans',
          [texts.HELP_DIRECT[start:end]
           for start, end in direct_spans] == expected_direct)
    muc_spans = texts.markup_spans(texts.HELP_MUC)
    expected_muc = (
        [command for command, _ in texts.HELP_MUC_ENTRIES]
        + ['<ник бота>: <команда>', '<ник бота>, <команда>',
           'wiki', 'add', 'del', 'join', 'leave'])
    check('help: muc spans',
          [texts.HELP_MUC[start:end]
           for start, end in muc_spans] == expected_muc)
    only_spans = texts.markup_spans(texts.MUC_ONLY)
    check('help: muc-only spans',
          [texts.MUC_ONLY[start:end]
           for start, end in only_spans]
          == list(texts.HELP_DIRECT_COMMANDS))
    check('help: muc-only text',
          texts.MUC_ONLY == (
              'В конференции доступны только команды switch, +, list, '
              'list-full, -, N = <текст>, N + <текст>, status и help.'),
          texts.MUC_ONLY)
    all_spans = direct_spans + muc_spans + only_spans
    check('help: spans non-overlapping',
          all(0 <= start < end for start, end in all_spans)
          and all(direct_spans[index][1] <= direct_spans[index + 1][0]
                  for index in range(len(direct_spans) - 1))
          and all(muc_spans[index][1] <= muc_spans[index + 1][0]
                  for index in range(len(muc_spans) - 1))
          and all(only_spans[index][1] <= only_spans[index + 1][0]
                  for index in range(len(only_spans) - 1)))
    check('help: no markup for normal text',
          texts.markup_spans('list') == ())
    check('help: all fit one chunk',
          len(split_chunks(texts.HELP_DIRECT)) == 1
          and len(split_chunks(texts.HELP_MUC)) == 1
          and len(split_chunks(texts.MUC_ONLY)) == 1)
    only_markup = build_markup(only_spans)
    check('bot: muc-only markup',
          only_markup is not None
          and len(only_markup) == len(texts.HELP_DIRECT_COMMANDS))

    markup = build_markup(muc_spans)
    check('bot: no empty markup', build_markup(()) is None)
    check('bot: markup structure',
          markup is not None
          and markup.tag == '{%s}markup' % bot_module.MARKUP_NS
          and len(markup) == len(muc_spans)
          and markup[0].tag == '{%s}span' % bot_module.MARKUP_NS
          and markup[0].get('start') == str(muc_spans[0][0])
          and markup[0].get('end') == str(muc_spans[0][1])
          and markup[0][0].tag == '{%s}strong' % bot_module.MARKUP_NS)
    message = Message()
    message['body'] = texts.HELP_MUC
    attach_markup(message, muc_spans)
    attached = message.xml.find('{%s}markup' % bot_module.MARKUP_NS)
    check('bot: markup attached to message',
          message['body'] == texts.HELP_MUC
          and attached is not None
          and len(attached) == len(muc_spans)
          and '<strong' in str(message)
          and 'urn:xmpp:markup:0' in str(message))

    class FakePresence:

        def __init__(self, jid, nick, error=None):
            self.jid = JID(jid)
            self.nick = nick
            self.error = error

        def __getitem__(self, key):
            if key == 'from':
                return self.jid
            if key == 'muc':
                return {'item_nick': self.nick}
            if key == 'error':
                return {'condition': self.error}
            raise KeyError(key)

    class FakeMUC:

        def __init__(self, owner, event=None, role=None):
            self.owner = owner
            self.event = event
            self.role = role
            self.our_nicks = {None: {}}
            self.cancelled = False

        async def join_muc_wait(self, room, nick, **kwargs):
            self.our_nicks[None][room] = nick
            if self.event == 'self':
                self.owner.event(
                    'muc::%s::self-presence' % room,
                    FakePresence('%s/%s' % (room, nick), nick))
            elif self.event == 'error':
                self.owner.event(
                    'muc::%s::presence-error' % room,
                    FakePresence('%s/%s' % (room, nick), nick,
                                 error='conflict'))
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                self.cancelled = True
                raise

        def get_jid_property(self, room, nick, prop, pfrom=None):
            if prop == 'role':
                return self.role
            return None

    original = bot.plugin._plugins['xep_0045']
    fake = FakeMUC(bot, 'self')
    bot.plugin._plugins['xep_0045'] = fake
    ok, value = await bot._join_room('room@conf', 'nick')
    check('bot: join self-presence without subject',
          ok and value == 'nick', (ok, value))
    check('bot: join task cancelled', fake.cancelled)

    fake = FakeMUC(bot, 'error')
    bot.plugin._plugins['xep_0045'] = fake
    ok, value = await bot._join_room('room@conf', 'nick')
    check('bot: join presence error',
          not ok and value == 'conflict', (ok, value))

    old_timeout = bot_module.JOIN_TIMEOUT
    bot_module.JOIN_TIMEOUT = 0.05
    try:
        fake = FakeMUC(bot, role='moderator')
        bot.plugin._plugins['xep_0045'] = fake
        ok, value = await bot._join_room('room@conf', 'nick')
        check('bot: join timeout fallback role',
              ok and value == 'nick', (ok, value))

        fake = FakeMUC(bot)
        bot.plugin._plugins['xep_0045'] = fake
        ok, value = await bot._join_room('room@conf', 'nick')
        check('bot: join timeout without role',
              not ok and value == 'TimeoutError', (ok, value))
    finally:
        bot_module.JOIN_TIMEOUT = old_timeout
        bot.plugin._plugins['xep_0045'] = original


async def main():
    tmp = tempfile.mkdtemp(prefix='mwnote-selftest-')
    server = FakeServer()
    try:
        config_path = os.path.join(tmp, 'mwnote.conf')
        with open(config_path, 'w', encoding='utf-8') as handle:
            handle.write(CONFIG_TEXT)
        cfg = Config(config_path)
        storage = Storage(cfg.db_path)
        await test_config_and_storage(tmp)
        cfg.set_admins(['admin@example.com'])
        await test_notes_and_mediawiki(tmp, server)
        await test_core_dialogs(tmp, cfg, storage, server)
        await test_bot_helpers(tmp, cfg, storage, server)
        storage.close()
    finally:
        server.close()
        shutil.rmtree(tmp, ignore_errors=True)

    if FAILED:
        print('\nFAILED: %d' % len(FAILED))
        for name in FAILED:
            print('  - %s' % name)
        return 1
    print('\nAll checks passed')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
