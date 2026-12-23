"""Тексты ответов mwnote."""

UNAUTHORIZED = 'Не авторизован'


def _command_list_line(prefix, commands, suffix):
    parts = [(prefix, False)]
    last = len(commands) - 1
    for index, command in enumerate(commands):
        if index:
            parts.append((' и ' if index == last else ', ', False))
        parts.append((command, True))
    parts.append((suffix, False))
    return tuple(parts)


def _render_lines(lines):
    text_lines = []
    spans = []
    offset = 0
    for parts in lines:
        line = []
        for part, bold in parts:
            if bold and part:
                spans.append((offset, offset + len(part)))
            line.append(part)
            offset += len(part)
        text_lines.append(''.join(line))
        offset += 1
    return '\n'.join(text_lines), tuple(spans)


def _help_lines(header, entries, footer_lines):
    lines = [[(line, False)] for line in header.splitlines()]
    for command, description in entries:
        lines.append(((command, True),
                      (' - %s' % description, False)))
    lines.extend(footer_lines)
    return lines


HELP_DIRECT_HEADER = 'mwnote — заметки на MediaWiki.\nКоманды:'
HELP_DIRECT_ENTRIES = (
    ('switch <страница>', 'выбрать или создать страницу'),
    ('+ <текст>', 'добавить пункт'),
    ('list', 'показать активные пункты'),
    ('list-full', 'показать все пункты, включая удалённые'),
    ('- <номер>', 'удалить пункт'),
    ('N = <текст>', 'заменить текст активного пункта'),
    ('N + <текст>', 'дописать текст к активному пункту'),
    ('status', 'показать страницу и адрес MediaWiki'),
    ('wiki', 'настроить MediaWiki'),
    ('add [JID]', 'добавить администратора'),
    ('del [JID]', 'удалить администратора'),
    ('join <комната> [ник]', 'войти в конференцию'),
    ('leave [комната]', 'выйти из конференции'),
    ('help', 'эта справка'),
)
HELP_DIRECT_COMMANDS = (
    'switch', '+', 'list', 'list-full', '-', 'N = <текст>',
    'N + <текст>', 'status', 'help',
)
HELP_DIRECT_FOOTER_LINES = (
    _command_list_line(
        'В конференции доступны только ', HELP_DIRECT_COMMANDS, '.'),
)

HELP_MUC_HEADER = 'В конференции доступны команды:'
HELP_MUC_ENTRIES = (
    ('switch <страница>',
     'выбрать или создать страницу заметок для этой конференции'),
    ('+ <текст>', 'добавить заметку в текущую страницу'),
    ('list', 'показать активные заметки текущей страницы с номерами'),
    ('list-full', 'показать все заметки, включая удалённые'),
    ('- <номер>', 'удалить заметку по номеру'),
    ('N = <текст>', 'заменить текст активного пункта, сохранив автора'),
    ('N + <текст>', 'дописать текст к активному пункту'),
    ('status', 'показать текущую страницу и адрес MediaWiki'),
    ('help', 'эта справка'),
)
HELP_MUC_FOOTER_LINES = (
    (
        ('Обращение: ', False),
        ('<ник бота>: <команда>', True),
        (' или ', False),
        ('<ник бота>, <команда>', True),
        ('.', False),
    ),
    _command_list_line(
        'Команды ', ('wiki', 'add', 'del', 'join', 'leave'),
        ' доступны только в личных сообщениях.'),
)


HELP_DIRECT, HELP_DIRECT_SPANS = _render_lines(_help_lines(
    HELP_DIRECT_HEADER, HELP_DIRECT_ENTRIES, HELP_DIRECT_FOOTER_LINES))
HELP_MUC, HELP_MUC_SPANS = _render_lines(_help_lines(
    HELP_MUC_HEADER, HELP_MUC_ENTRIES, HELP_MUC_FOOTER_LINES))

ASK_ADMIN_ADD = 'Кого добавляем?'
ASK_ADMIN_DEL = 'Кого удаляем? Отправьте номер или JID.'
ADMIN_ADDED = 'Адрес добавлен'
ADMIN_DELETED = 'Адрес удалён: %s'
ADMIN_ALREADY = 'Этот адрес уже в списке администраторов.'
ADMIN_NOT_FOUND = 'Адрес не найден в списке администраторов.'
ADMIN_LAST = 'Нельзя удалить последнего администратора.'
ADMIN_INVALID = 'Некорректный JID: %s'
ADMIN_LIST_EMPTY = 'Список администраторов пуст.'
ADMIN_LIST_HEADER = 'Администраторы:'

ASK_JOIN = 'Укажите конференцию: join адрес@конференции [ник]'
JOINED = 'Вошёл в конференцию %s под ником %s.'
JOIN_ERROR = 'Не удалось войти в %s: %s'
ALREADY_JOINED = 'Уже нахожусь в %s.'
LEAVE_LIST_HEADER = 'Нахожусь в следующих конференциях, выберите вариант:'
LEAVE_NONE = 'Нет активных конференций.'
LEFT = 'Вышел из %s.'
LEAVE_NOT_JOINED = 'Не нахожусь в %s.'
LEAVE_ERROR = 'Не удалось выйти из %s: %s'
ROOM_INVALID = 'Некорректный адрес конференции: %s'

ASK_WIKI_URL = 'Введите URL MediaWiki (например, https://wiki.example.com):'
ASK_WIKI_USER = 'Введите имя пользователя MediaWiki:'
ASK_WIKI_PASSWORD = 'Введите пароль MediaWiki:'
WIKI_LOGIN_FAILED = 'Не удалось подключиться к MediaWiki: %s'
WIKI_SAVED = 'MediaWiki настроена: %s (пользователь %s).'
WIKI_CURRENT = ('Текущая MediaWiki: %s. Введите новый URL '
                'или 0 для отмены.')
WIKI_CANCELLED = 'Настройка MediaWiki отменена.'
WIKI_NOT_CONFIGURED = ('MediaWiki ещё не настроена. '
                       'Выполните команду wiki.')
WIKI_EMPTY_URL = 'URL не может быть пустым. Введите URL или 0 для отмены.'
WIKI_EMPTY_USER = 'Имя пользователя не может быть пустым. Введите имя:'
WIKI_EMPTY_PASSWORD = 'Пароль не может быть пустым. Введите пароль:'

ASK_SWITCH = 'Введите адрес страницы:'
SWITCHED = 'Переключился на страницу "%s"'
SWITCH_ERROR = 'Не удалось переключиться на страницу "%s": %s'
PAGE_TITLE_EMPTY = 'Адрес страницы не может быть пустым. Введите адрес:'
PAGE_NOT_SELECTED = 'Сначала выберите страницу: switch <название>.'
STATUS = 'Текущая страница: %s\nMediaWiki: %s'
STATUS_NO_PAGE = 'Текущая страница не выбрана.\nMediaWiki: %s'
STATUS_NO_WIKI = 'Текущая страница: %s\nMediaWiki не настроена.'
STATUS_EMPTY = 'Текущая страница не выбрана.\nMediaWiki не настроена.'

ASK_DELETE_NOTE = 'Какой пункт удалить? Отправьте номер.'
NOTE_ADDED = 'Добавлен пункт %d: "%s"'
NOTE_LIST_HEADER = 'На странице "%s" следующие заметки:'
NOTE_LIST_FULL_HEADER = 'На странице "%s" все заметки:'
NOTE_LIST_EMPTY = 'На странице "%s" пока нет заметок.'
NOTE_DELETED_MARK = '[удалён] '
NOTE_DELETED = 'Удален пункт %d "%s"'
NOTE_EDITED = 'Изменён пункт %d: "%s"'
NOTE_APPENDED = 'Дополнен пункт %d: "%s"'
NOTE_UNCHANGED = 'Пункт %d не изменён.'
NOTE_EDIT_DELETED = 'Пункт %d удалён и недоступен для редактирования.'
NOTE_ALREADY_DELETED = 'Пункт %d уже удалён.'
NOTE_BAD_NUMBER = 'Нет пункта с номером %d (доступно 1-%d).'
NOTE_NONE_DELETE = 'На странице нет заметок для удаления.'
NOTE_EMPTY = 'Текст заметки не может быть пустым.'

UNKNOWN = 'Не понял команду. Отправьте help для справки.'
MUC_ONLY, MUC_ONLY_SPANS = _render_lines((
    _command_list_line(
        'В конференции доступны только команды ',
        HELP_DIRECT_COMMANDS, '.'),
))
MARKUP_SPANS = {
    HELP_DIRECT: HELP_DIRECT_SPANS,
    HELP_MUC: HELP_MUC_SPANS,
    MUC_ONLY: MUC_ONLY_SPANS,
}

WIKI_ERROR = 'Ошибка MediaWiki: %s'
INTERNAL_ERROR = 'Внутренняя ошибка. Подробности в логе.'
CANCELLED = 'Отменено.'
INVALID_JID = 'Некорректный JID: %s'

ASK_NOTE_ADD = 'Введите текст заметки:'
LEAVE_BAD_NUMBER = 'Нет конференции с номером %d.'


def markup_spans(text):
    return MARKUP_SPANS.get(text, ())
