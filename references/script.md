# Скрипт `pm.py`: як скіли працюють з даними

Усі записи в дані користувача роблять лише через `scripts/pm.py`. Скіл не пише файли сховища сам: тоді працюють журнал, скасування, перевірка приватності й правила доказів.

## Де корінь плагіна

Шукай по черзі: `${PLUGIN_ROOT}`, `${CLAUDE_PLUGIN_ROOT}`, тека, що містить `skills/` (піднімайся від теки скіла). Якщо в тексті лишився буквальний `${...}`, хост його не підставив: бери наступний варіант. Команда завжди така:

```
python3 "<корінь>/scripts/pm.py" <команда> [параметри]
```

Скрипт друкує JSON. Поле `status: "error"` і `message` — помилка, яку треба показати користувачу своїми словами, а не обходити.

## Де дані

За замовчуванням `~/.product-mastery/`. Інше місце задає змінна `PM_HOME` (тека у сховищі нотаток, приватний git-репозиторій). Без файлової системи (немає FS або SHELL) скіл працює в межах сесії і в кінці пропонує вивантажити результат одним файлом — див. `references/storage.md`.

## Команди

| Команда | Що робить |
|---|---|
| `init` | створює сховище (один раз) |
| `status` | профіль, сезон, фокус, перевірка рівнів, XP (лише «Повна гра») |
| `framework-show [--brief]` / `framework-set --file` | модель навичок / замінити її своєю матрицею |
| `profile-set --stage --target-stage --game-mode --learning-formats` | профіль; щаблі лише рекомендаційні |
| `assess-save --file` | зберегти діагностику |
| `season-start --focus a,b[,c] --levels a=3,b=2` | почати сезон на пів року |
| `season-show` / `season-close` | стан сезону / завершити його |
| `evidence-add --file` | додати доказ (JSON у stdin або файлі) |
| `evidence-confirm <id> --kind --role` | додати зовнішнє підтвердження |
| `evidence-list [--skill] [--season]` | докази |
| `evidence-dispute <id> --facts` / `evidence-delete <id>` | оскаржити фактами / видалити |
| `verdict-draft [--skill]` / `verdict-set --skill --verdict` | чернетка висновку / висновок користувача |
| `pack-build` | пакет доказів у сховищі, нікуди не надсилається |
| `quest-library [--skill] [--type] [--level]` | шаблони квестів |
| `quest-add --file` | видати квест (JSON у stdin; `template` або власні поля, для «Практики» обовʼязково `work`) |
| `quest-list [--status] [--season]` | квести сезону |
| `quest-link <id> --evidence <ev-id>` | привʼязати доказ; «Практика» закривається підтвердженим доказом |
| `quest-edit <id> --file` | змінити назву, задачу, критерії чи строк активного квесту (тип, навичка й XP не змінюються) |
| `quest-done <id> [--note]` / `quest-drop <id> [--reason]` | закрити вправу, рефлексію чи знання / зняти квест |
| `badges` | значки сезону з прогресом (лише «Повна гра») |
| `map-build` | карта прогресу HTML у сховищі (не в режимі «Мінімум») |
| `growth-show` | блок growth/v1 без запису |
| `growth-plan --target` / `growth-write --target --confirm` | зміни в профілі Grow PM і код підтвердження / запис лише з цим кодом (`references/growth-contract.md`) |
| `growth-undo` / `growth-remove [--confirm]` | повернути профіль, як був до запису / прибрати блок |
| `learn-save --file` / `learn-list [--skill] [--format]` | зберегти навчальний матеріал (візуальний — ще й HTML) / список матеріалів |
| `cards-add --file` / `cards-due [--skill]` / `cards-review <id> --result again\|hard\|good` | картки з інтервальним повторенням |
| `coach-log --file` / `coach-history [--skill]` | запис тренування (може закрити вправу, рефлексію чи знання) / історія |
| `notebooklm-pack --skill [--material]` | тека для ручного завантаження в NotebookLM, нічого не надсилає |
| `observe-connect --kind --path --mode [--me]` / `observe-list` / `observe-revoke --source` | підключити джерело (локальний контекст, рішення, експерименти чи ритм команди Grow PM) / список / відкликати згоду |
| `observe-due` / `observe-scan --source` | які джерела пора синхронізувати / прочитати зміни одного джерела |
| `observe-add --file` / `observe-review` / `observe-accept <id>` / `observe-delete <id>` | виписки на перегляд |
| `journal` / `undo [--id]` / `backup` | журнал змін, скасування, резервна копія |

Текст доказу передавай через stdin (`--file -` або без `--file`), а не в командному рядку: так у рядок команди не потрапляють слова з документів.
