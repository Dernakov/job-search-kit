# Проверенные факты

Дата проверки всех пунктов: **2026-12-16**. Факты меняются: перепроверяйте перед важными изменениями.

## ИИ-агенты и файлы правил

| Агент | Читает `AGENTS.md` | Примечание | Источник |
|---|---|---|---|
| Claude Code | Да (новые версии), но по умолчанию только если рядом нет `CLAUDE.md` | Надёжный вариант для репозитория: `CLAUDE.md` со строкой `@AGENTS.md` | [memory](https://code.claude.com/docs/en/memory) |
| OpenAI Codex CLI | Да: глобальный `~/.codex/AGENTS.md`, затем папки от корня проекта до текущей | Есть хуки `PreToolUse`; сами OpenAI называют их «guardrail, not a complete enforcement boundary» | [agents-md](https://learn.chatgpt.com/docs/agent-configuration/agents-md), [hooks](https://learn.chatgpt.com/docs/hooks) |
| Google Antigravity (и Antigravity CLI) | Да: `AGENTS.md`, `GEMINI.md`, `.agents/rules/*.md` в рабочей папке и выше | | [rules](https://antigravity.google/docs/rules/) |
| Gemini CLI | Через настройку `context.fileName` | С 2026-06-18 не обслуживает личные аккаунты (переход на Antigravity CLI); работает по API-ключу | [объявление](https://github.com/google-gemini/gemini-cli/discussions/28017), [gemini-md](https://geminicli.com/docs/cli/gemini-md/) |

Вывод: `GEMINI.md` не нужен. Достаточно `AGENTS.md` и `CLAUDE.md` с `@AGENTS.md`.

## Бесплатные варианты и доступность

- **Claude Code:** в бесплатном плане Claude недоступен, нужен платный план ([pricing](https://claude.com/pricing)).
- **Codex:** входит в планы ChatGPT, включая Free, но с ограниченным доступом; лимиты не опубликованы ([help](https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan)).
- **Antigravity:** есть бесплатный индивидуальный план с недельной квотой ([plans](https://antigravity.google/docs/plans/)).
- **Qwen Code:** бесплатный вход через OAuth закрыт 2026-04-15; сама программа открытая, модель подключается своя или через API ([issue](https://github.com/QwenLM/qwen-code/issues/3203)).
- **Страны:** Россия и Беларусь отсутствуют в списках поддерживаемых стран Anthropic, OpenAI и Google ([Anthropic](https://www.anthropic.com/supported-countries), [OpenAI](https://help.openai.com/en/articles/7947663-chatgpt-supported-countries), [Gemini API](https://aistudio.google.com/docs/available-regions), [Antigravity FAQ](https://antigravity.google/docs/faq/)).

## Claude Code: права и хуки

Источники: [permissions](https://code.claude.com/docs/en/permissions), [hooks](https://code.claude.com/docs/en/hooks).

- Запрет команды по префиксу: `Bash(orca click *)` (равнозначно `Bash(orca click:*)`). Не срабатывает, если программа вызвана по полному пути или внутри `sh -c` — защита от случайностей, а не от обхода.
- `WebFetch(domain:hh.ru)` совпадает только с `hh.ru`; для поддоменов отдельное правило `WebFetch(domain:*.hh.ru)`.
- Домен вне allow-списка не запрещается: агент спрашивает подтверждение (в auto-режиме решает классификатор). Порядок: deny → ask → allow.
- MCP-инструмент в правилах: `mcp__<server>__<tool>`.
- **Хук, который упал или не запустился, по умолчанию НЕ блокирует вызов.** Чтобы сбой блокировал, нужно `"onFailure": "block"` (Claude Code v2.1.295+). Блокирует вызов `exit 2` (причина в stderr).

## Hirify

Источники: [plus](https://hirify.me/plus), [mcp-api](https://hirify.me/mcp-api).

- Plus: 1 месяц — 399 ₽, 3 месяца — 990 ₽, год — 1990 ₽. Разовый платёж, не продлевается сам.
- MCP и API доступны только с Plus.
- Лимиты в день: 1000 чтений вакансий, 100 контактов, 100 откликов, 5000 запросов поиска и чтения.
- Инструмент отклика на странице называется `applications.apply`. Точное имя MCP-инструмента для правила `deny` нужно сверить после подключения.

## hh.ru и аналоги

- Справочник регионов `https://api.hh.ru/areas` открыт без авторизации (200). Корневые id: 113 Россия, 16 Беларусь, 40 Казахстан.
- rabota.by и hh.kz работают на том же движке, формат `/search/vacancy?text=...&area=...` одинаковый.
- Открытые страницы выдачи и вакансий читаются без входа: в выдаче по 20 карточек на страницу; данные выдачи — во встроенном JSON страницы (`HH-Lux-InitialState`), текст вакансии — в разметке `JobPosting`. Хватает стандартной библиотеки Python.
- **Правила сайта** ([Условия использования](https://hh.ru/article/33986)): п. 6.1.38 — «не производить автоматизированный сбор и структурирование информации с Сайта»; п. 6.1.34 — «не использовать программные средства, имитирующие работу пользователя на Сайте». Поэтому hh в kit — «серый» источник: выключен по умолчанию, включается только с согласия пользователя, на его риск.

## LinkedIn и Хабр Карьера

- LinkedIn, [User Agreement](https://www.linkedin.com/legal/user-agreement), раздел 8.2: запрещено использовать программы и скрипты, чтобы «scrape or copy the Services», и ботов для доступа к сервису. Серый источник.
- Хабр Карьера: в [пользовательском соглашении](https://career.habr.com/info/legal/agreement) явного запрета автосбора не найдено; есть отдельные [правила API](https://career.habr.com/info/legal/api_rules).

